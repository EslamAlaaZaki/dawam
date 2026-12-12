"""The AI review of the whole Data Warehouse, as a background agent job (spec §6.11, story
122).

An owner or editor presses **Run AI review** on the AI review page (``start``); the
Assistant's ``evaluate_dw`` starts the same job, with the same checks. An ``ai_review`` job
(``run`` is its handler) works as that member through a list of passes the code builds, so
every part of the design is reviewed on every run (``_passes``):

- **table passes**: every table of each Layer, each with its columns and types, keys,
  grain, SCD type and mappings with their SQL (``EvaluationService.review``);
- **KPI passes**: every catalog KPI, with its Formula SQL, linked measures and the DW types
  of the columns its SQL reads;
- **area passes**: one per area (KPIs, Staging, Core, Mart) with something to review, for
  the issues that cross tables, with the titles of what that area's table and KPI passes
  filed (not to file again) and the previous review's findings in that area (never its
  scores) to re-check: each is ``still_open`` (kept, only with the evidence the pass sees
  now), ``fixed``, ``was_wrong`` or ``not_confirmed`` (no evidence; these three are
  dropped), and the job log says which and why.

Every pass of an area also gets the findings of that area a member dismissed in the latest
review (``dismissed_findings``, with the reason), not to file again; they are never
re-checked. The code copies them into the new review as dismissed, and the merge drops a new
finding that repeats one.

A table or KPI pass is filled up to ``PASS_BUDGET_BYTES`` of data, at most
``MAX_PASS_ITEMS`` items. Every pass names the DW's target platform. The table and KPI passes
run ``PARALLEL_PASSES`` at a time, then the area passes (they need the others' findings).

Each pass is an agent run over read-only tools (``REVIEW_TOOLS``, gated like chat by the
Workspace's AI privacy settings) that ends with ``submit_ai_review``: its findings, each with
a free-text category, and its verdicts. The Checks failing on that part come with it, as
input. A pass that does not submit is tried once more; failing again, its plan step is
``failed``, the log names what it left out and so does that area's reason. Then one call
merges duplicate findings across passes and one files each finding under a fixed category
(``Other`` when the answer is unknown or the call fails; the free text stays as ``topic``).
``EvaluationService.store`` scores the findings by rule and saves the review. Every call
uses the Workspace's agent model, a gateway per pass. The job's plan has one step per kind of
pass with its progress; the run is checkpointed (one write at a time) after each pass and
each agent step, so a job whose worker died resumes there. One review runs per Workspace at a time.
"""

from __future__ import annotations

import contextvars
import copy
import json
import logging
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.auth import User
from dawam.modules.jobs import PRIORITY_NORMAL, Job, JobCancelledError, JobContext, JobService
from dawam.modules.kpis import KpiService
from dawam.modules.llm import Done, Message, RoleService, TextDelta, ToolSpec, WorkspaceAiService
from dawam.modules.warehouse import (
    AREAS,
    REVIEW_CATEGORIES,
    AiEvaluation,
    EvaluationService,
    ScoreService,
    is_dismissed,
    statement_columns,
)
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.errors import ApiError
from dawam.platform.pagination import MAX_PAGE_SIZE
from dawam.platform.pii_validators import redact_json, redact_text

from .internal.agent import Checkpoint, Finished, ToolFinished, ToolOutcome, call_line, run_agent
from .internal.prompt import SYSTEM_PROMPT, quote_data, today_line
from .internal.tools import ToolRegistry

logger = logging.getLogger(__name__)

AI_REVIEW_JOB = "ai_review"
JOB_TITLE = "AI review: Data Warehouse"
MODEL_ROLE = "agent"
FAILURE_MAX_LENGTH = 300
"""A failed run's reason, as the page shows it."""
MAX_PAYLOAD_BYTES = 150_000
"""Past this a pass's data drops the per-column mapping detail, then descriptions."""
MAX_TOOL_CALLS = 12
"""Reading calls per pass."""
PASS_BUDGET_BYTES = 120_000
"""A table or KPI pass is filled up to about this much data (some 30k tokens)."""
MAX_PASS_ITEMS = 10
"""The most tables or KPIs one pass reviews, however small they are."""
PARALLEL_PASSES = 3
"""How many passes run at once."""
PASS_TRIES = 2
STOP_POLL_SECONDS = 1.0
SUBMIT = "submit_ai_review"
LAYERS = ("staging", "core", "mart")
LAYER_NAMES = {"staging": "Staging", "core": "Core", "mart": "Mart"}
AREA_NAMES = {"kpis": "KPIs", **LAYER_NAMES}
STATUSES = ("still_open", "fixed", "was_wrong", "not_confirmed")
CROSS_TABLE = "cross-table issues"
"""What an area pass reviews, as a failed one's area reason names it."""
REVIEW_TOOLS = frozenset(
    {
        # the map and the model
        "workspace_overview",
        "get_schema",
        "get_object",
        "compare_objects",
        "search_workspace",
        "find_columns",
        "list_kpis",
        # mappings and checks
        "run_validation",
        "get_checks",
        "get_kpi_coverage",
        "explain_check",
        # sources: structure, and profiles as the AI privacy settings share them
        "get_relationships",
        "get_profile",
        # business context
        "search_documents",
        "list_files",
        "read_file",
        "describe_image",
        "web_search",
        "web_fetch",
    }
)
"""What the reviewer may read, besides ``submit_ai_review``. Never a source query, a file
query, a write or job-starting tool, ``ask_member`` (the review never pauses), the plan tools
(the code keeps the plan), ``get_ai_review`` (the previous findings come with the area
passes, without their scores) or ``render_diagram`` (nobody sees a background review's
diagram)."""
NOT_SUBMITTED = "The AI finished without submitting a review."

CATEGORY_SCOPE = {
    "Grain and additivity": "grain not achievable, fan-out, snapshots, distinct counts, "
    "driving table",
    "KPI formulas": "Formula SQL, populations, ratios, dating, divide by zero",
    "Keys and conformance": "natural keys, crosswalks, conformed dimensions, cross-system "
    "links, unknown members",
    "Coverage": "unmapped columns, missing dimensions, slicing, Mart coverage, change capture",
    "History (SCD)": "SCD type choice, versioning, which date picks the version",
    "Privacy": "PII protection and consistency",
    "Redundancy": "copies of Core, duplicate measures or tables",
    "Governance": "owners, refresh frequency, targets, documentation",
    "Other": "anything that fits none of the above",
}
"""What each fixed category covers, for the classification call."""

REVIEW_PROMPT = """\


Background job, AI review of the whole Data Warehouse, one pass at a time:
- You review the design as a data warehouse architect. Each pass gives you one part of it \
as data: a batch of tables, a batch of KPIs, or one area's tables for the issues that cross \
tables (conformance across Source Systems, redundancy, the Mart against Core, \
reconciliation). Review that part only: other passes cover the rest. Its tables or KPIs \
are in the task already: don't read them again. Read only their neighbours (joined \
tables, referenced dimensions, sources), several at once with one get_object call (`ids`); \
find_columns, list_kpis, get_checks, get_kpi_coverage, run_validation and the documents \
help too.
- `platform` is the Data Warehouse's target platform: judge every type and SQL for that \
platform, not another (on Oracle, for one, a boolean is NUMBER(1), so comparing it with 1 \
is right).
- A table comes with kind, fact type, grain, SCD type, conformed, aggregate, `generated` \
(a date or time table DAWAM made), unknown member, description, a Staging table's \
`source_table` and columns (name, type, role, `nullable`, `references`, `additivity`, \
`scd_type_override`, `role_name`, `description`, `semantic_type`, `pii`: derived or \
hashed). `"system": true` marks a DAWAM-managed audit or load column: no mapping fills it. \
A Core or Mart table's `mapping` names the tables it (each branch, combined by UNION ALL) \
reads, how each column is filled and its `sql`, and a branch's `from`, `joins`, `filters` \
and grouping. A KPI comes with definition, formula text, Formula SQL, unit, aggregation, \
`linked_measures` (layer.table.column), `column_types` (the DW type of each column its \
Formula SQL reads, on the target `platform`), the not-computable reason when marked, and \
`cross_system` for a Data Warehouse KPI. A field that is not set is left out. With \
`truncated`, you see part of it: read the rest with get_object.
- Look for the meaning problems rule-based Checks can't see: a grain the source can't \
produce, fan-out, wrong formulas (populations, ratios, dating, divide by zero, a column \
compared with a value of another type), broken conformance, the wrong SCD type, redundancy, \
and anything else an architect would flag.
- `failed_checks` are the rule-based Checks failing now on this part. They are input, not \
the answer: judge each one's real impact and write a finding that explains it in your own \
words, never copying the check's text. A passing Check is no proof either: a fact with a \
grain statement still needs a grain its source can produce.
- Severity: `high` when the warehouse gives wrong numbers or a load fails; `medium` when it \
limits use or adds risk; `low` for hygiene.
- Before you claim something is missing (a system column, a Formula SQL, a mapping), check \
it with a tool. You have {cap} tool calls for reading; submit_ai_review does not count.
- `dismissed_findings` are findings a user dismissed as wrong, with their reason when \
given. Don't file them again, nor the same problem in other words.
- `filed_findings`, in an area pass, are what this area's table and KPI passes already \
filed (title, and table when there is one). Report only issues that cross tables and are \
not in that list.
- `previous_findings`, when given, are the previous review's findings in this area. \
Re-check each against the current model and give each a verdict in submit_ai_review: \
`still_open`, `fixed`, `was_wrong` or `not_confirmed`. `still_open` needs evidence you see \
in this pass's data or read now (quote the SQL line, the column type or the mapping), never \
an earlier reading; when you can't see it, the verdict is `not_confirmed`. Never file them \
again in `findings`, whatever the verdict.
- End the pass by calling submit_ai_review once, with your findings, the most important \
first. Each finding has a short `title`, a `detail` (what is wrong and why it matters), a \
`category` (a label of at most 40 characters you choose, such as "Ambiguous grain"), a \
`severity`, its `area`, the `table_id` at fault (an id from the data, or empty) and a \
`suggestion` in words. No findings is a normal answer.
- You see only what the Workspace's AI privacy settings share. Never quote a data value \
in a finding.\
"""

MERGE_PROMPT = """\


Background job, the last step of an AI review of a data warehouse. The findings come from \
separate passes, so some may report the same problem: the same issue on the same table or \
KPI, worded differently. Group those. A finding with `"dismissed": true` was dismissed by \
the user: group a finding with it when they report the same problem. Answer with JSON only: \
{"duplicates": [[index, index, ...], ...]}, each group two or more findings, an empty list \
when there are none.\
"""

CLASSIFY_PROMPT = """\


Background job, AI review of a data warehouse. File each finding under exactly one of these \
categories (what each covers):
{categories}
Answer with JSON only: {"categories": [{"index": 0, "category": "..."}, ...]}, one entry \
per finding, each category written exactly as above.\
"""

MERGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "duplicates": {"type": "array", "items": {"type": "array", "items": {"type": "integer"}}}
    },
    "required": ["duplicates"],
}
CLASSIFY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "categories": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "category": {"enum": list(REVIEW_CATEGORIES)},
                },
                "required": ["index", "category"],
            },
        }
    },
    "required": ["categories"],
}

SUBMIT_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "detail": {"type": "string"},
                    "category": {"type": "string"},
                    "severity": {"enum": ["high", "medium", "low"]},
                    "area": {"enum": list(AREAS)},
                    "table_id": {"type": "string"},
                    "suggestion": {"type": "string"},
                },
                "required": ["title", "detail", "category", "severity", "area"],
            },
        },
        "verdicts": {
            "type": "array",
            "description": "One per previous finding, when the pass gives them.",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "status": {"enum": list(STATUSES)},
                    "evidence": {"type": "string"},
                },
                "required": ["index", "status", "evidence"],
            },
        },
    },
    "required": ["findings"],
}
SUBMIT_SPEC = ToolSpec(
    SUBMIT,
    "Submit this pass of the review: your findings and, when the pass gives previous "
    "findings, a verdict on each. Call it once, at the end of the pass.",
    SUBMIT_PARAMETERS,
)


class AiReviewError(Exception):
    """Why an AI review job failed; its message is safe to show."""


@dataclass(frozen=True)
class AiReviewState:
    running_job_id: uuid.UUID | None
    """The review job queued or running now, if any."""
    last_failure_at: datetime | None
    """When the latest review job failed, if it failed after the newest review."""
    last_failure_reason: str | None
    has_agent_model: bool


@dataclass(frozen=True)
class Pass:
    """One pass of the review: the part of the design it gives the AI."""

    key: str
    """Stable within a run, for the checkpoint: ``core:2``, ``kpis:1``, ``area:mart``."""
    group: str
    """Its plan step: ``Core tables``, ``KPIs`` or ``Areas``."""
    title: str
    """``Core tables 2/4``."""
    area: str
    names: tuple[str, ...]
    """What it reviews (``core.fact_loan``, a KPI's name), named when it fails."""
    payload: dict[str, Any]
    previous: tuple[dict[str, Any], ...] = ()
    """The previous review's findings it re-checks (area passes), each with its ``index``."""
    kind: str = "tables"
    """``tables``, ``kpis`` or ``area``."""


@dataclass
class Progress:
    """Where the run stands, as the checkpoint keeps it."""

    done: dict[str, Any] = field(default_factory=dict)
    """Each finished pass's answer (``findings``, ``verdicts``), or ``{"failed": true}``."""
    running: dict[str, dict[str, Any]] = field(default_factory=dict)
    """Each pass under way, by key: its ``tries`` and its agent checkpoint (``run``)."""
    models: dict[str, Any] | None = None
    """Which model serves the run and which failed (``MeteredGateway.run_state``)."""

    @classmethod
    def from_checkpoint(cls, saved: Mapping[str, Any]) -> Progress:
        running = {k: dict(v) for k, v in (saved.get("running") or {}).items()}
        if saved.get("current"):  # a checkpoint from when passes ran one at a time
            running[saved["current"]] = {"tries": saved.get("tries") or 1, "run": saved.get("run")}
        return cls(dict(saved.get("done") or {}), running, saved.get("models"))


class ReviewTools:
    """A pass's ``ToolSet``: the member's bound tools narrowed to ``REVIEW_TOOLS``, plus
    ``submit_ai_review``, which keeps the pass's answer; a second call is refused."""

    def __init__(self, tools: Any) -> None:
        self._tools = tools
        self.answer: dict[str, Any] | None = None

    def specs(self) -> Sequence[ToolSpec]:
        offered = [s for s in self._tools.specs() if s.name in REVIEW_TOOLS]
        return sorted([*offered, SUBMIT_SPEC], key=lambda spec: spec.name)

    def is_read(self, name: str, arguments: dict[str, Any]) -> bool:
        return name in REVIEW_TOOLS and self._tools.is_read(name, arguments)

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        if name == SUBMIT:
            return self._submit(arguments)
        if name not in REVIEW_TOOLS:
            return ToolOutcome(f"There is no tool called `{name}`.", "error")
        return self._tools.execute(name, arguments)  # as the member, authorised again

    def _submit(self, arguments: dict[str, Any]) -> ToolOutcome:
        if self.answer is not None:
            return ToolOutcome("Refused: this pass is already submitted.", "refused")
        findings = arguments.get("findings", [])
        verdicts = arguments.get("verdicts", [])
        if not isinstance(findings, list) or not isinstance(verdicts, list):
            return ToolOutcome("invalid: `findings` and `verdicts` are lists.", "error")
        self.answer = {
            "findings": [f for f in findings if isinstance(f, dict)],
            "verdicts": [v for v in verdicts if isinstance(v, dict)],
        }
        return ToolOutcome(
            json.dumps({"status": "submitted", "findings": len(self.answer["findings"])}), "ok"
        )


class AiReviewJobs:
    """Starts, reads and runs ``ai_review`` jobs. Every method that acts for a user
    authorizes through the workspaces module's policy."""

    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        roles: RoleService,
        jobs: JobService,
        evaluations: EvaluationService,
        kpis: KpiService,
        scores: ScoreService,
        users: Callable[[uuid.UUID], User | None],
        ai: WorkspaceAiService | None = None,
        tools: ToolRegistry | None = None,
        timer: Callable[[], float] = time.monotonic,
        max_tool_calls: int | None = None,
    ) -> None:
        """``ai`` and ``tools``: the Workspace's AI privacy policy and the assistant's
        registry, needed only to run a job."""
        self._engine = engine
        self._workspaces = workspaces
        self._roles = roles
        self._jobs = jobs
        self._evaluations = evaluations
        self._kpis = kpis
        self._scores = scores
        self._users = users
        self._ai = ai
        self._tools = tools
        self._timer = timer
        self._cap = max_tool_calls  # ``None``: ``MAX_TOOL_CALLS``

    def _has_model(self, workspace_id: uuid.UUID) -> bool:
        try:
            self._roles.gateway_for_role(MODEL_ROLE, workspace_id=workspace_id)
        except ApiError:
            return False
        return True

    def start(self, user: User, workspace_id: uuid.UUID) -> Job:
        """Queue a review of the whole Data Warehouse (owners and editors). 409
        ``workspace_archived``; 404 before the Data Warehouse is set up; 409
        ``no_agent_model`` without an agent model; 409 ``ai_review_running`` while one is
        queued or running."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        self._evaluations.get(user, workspace_id)  # 404 before set up
        if not self._has_model(workspace_id):
            raise ApiError(
                409,
                "no_agent_model",
                "This Workspace has no agent model, so an AI review can't run. An owner "
                "chooses one in the Workspace's AI settings.",
            )
        with Session(self._engine) as db, db.begin():
            # One review per Workspace: two clicks at once queue one job.
            key = f"ai_review:{workspace_id}"
            db.execute(sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtextextended(key, 0))))
            current = self._jobs.latest(workspace_id, AI_REVIEW_JOB, {}, db=db, active=True)
            if current is not None:
                raise ApiError(
                    409,
                    "ai_review_running",
                    "An AI review is already running. One runs at a time.",
                    {"job_id": str(current.id)},
                )
            return self._jobs.submit(
                workspace_id,
                AI_REVIEW_JOB,
                {"workspace_id": str(workspace_id), "user_id": str(user.id)},
                title=JOB_TITLE,
                created_by=user.id,
                priority=PRIORITY_NORMAL,
                db=db,
            )

    def reviews(self, user: User, workspace_id: uuid.UUID, *, limit: int) -> list[AiEvaluation]:
        """The stored reviews, newest first (any member); 404 before set up."""
        return self._evaluations.list(user, workspace_id, limit=limit)

    def dismiss(
        self,
        user: User,
        workspace_id: uuid.UUID,
        review_id: uuid.UUID,
        finding_id: uuid.UUID,
        reason: str | None,
    ) -> AiEvaluation:
        """Dismiss a finding of the latest review (owners and editors): it leaves the
        score, and later reviews copy it as dismissed and tell the AI not to file it."""
        return self._evaluations.dismiss(user, workspace_id, review_id, finding_id, reason)

    def restore(
        self, user: User, workspace_id: uuid.UUID, review_id: uuid.UUID, finding_id: uuid.UUID
    ) -> AiEvaluation:
        """Count a dismissed finding of the latest review again (owners and editors)."""
        return self._evaluations.restore(user, workspace_id, review_id, finding_id)

    def names(self, user_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
        """The display names of the members who ran reviews or dismissed findings, by id
        (gone accounts left out)."""
        found = {i: self._users(i) for i in user_ids}
        return {i: u.display_name for i, u in found.items() if u is not None}

    def state(
        self, user: User, workspace_id: uuid.UUID, newest: AiEvaluation | None
    ) -> AiReviewState:
        """The review job running now and the latest one's failure, if it failed after
        ``newest`` (any member)."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        running = self._jobs.latest(workspace_id, AI_REVIEW_JOB, {}, active=True)
        latest = self._jobs.latest(workspace_id, AI_REVIEW_JOB, {})
        failed = (
            latest is not None
            and latest.status == "failed"
            and (newest is None or (latest.finished_at or latest.created_at) > newest.created_at)
        )
        return AiReviewState(
            running.id if running is not None else None,
            (latest.finished_at or latest.created_at) if failed and latest else None,
            _reason(latest.error) if failed and latest else None,
            self._has_model(workspace_id),
        )

    # -- the job ------------------------------------------------------------------------

    def run(self, params: Mapping[str, Any], ctx: JobContext) -> None:
        """The ``ai_review`` job handler, as the member who started it: the table and KPI
        passes, a few at a time, then the area passes, then the merge and the
        classification, then ``EvaluationService.store``."""
        if self._tools is None or self._ai is None:  # pragma: no cover - wiring
            raise RuntimeError("The AI review job needs the assistant's tools.")
        workspace_id = uuid.UUID(str(params["workspace_id"]))
        user = self._users(uuid.UUID(str(params["user_id"])))
        if user is None or not user.is_active:
            raise AiReviewError("The member who started this review can no longer sign in.")
        saved = ctx.checkpoint or {}
        stored_before = self._evaluations.by_job(workspace_id, ctx.job_id)
        if stored_before is not None:  # stored before the worker died: never twice
            self._finish(ctx, stored_before)
            return
        notes: list[str] = []
        try:
            self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
            passes, counts, totals = self._passes(user, workspace_id, notes.append)
            self._roles.gateway_for_role(MODEL_ROLE, workspace_id=workspace_id, user_id=user.id)
        except ApiError as exc:
            raise AiReviewError(exc.message) from exc
        state = Progress.from_checkpoint(saved)
        if saved:
            ctx.log(f"Resumed after {len(state.done)} of {len(passes)} passes.")
        else:
            ctx.log(
                f"Started: {totals['tables']} tables and {totals['kpis']} KPIs in "
                f"{len(passes)} passes."
            )
            for note in notes:
                ctx.log(note)
        lock = threading.RLock()  # the passes' threads share ``state``: one change at a time

        def gateway() -> Any:
            """A gateway of its own for each pass, carrying on with the run's models."""
            made = self._roles.gateway_for_role(
                MODEL_ROLE, workspace_id=workspace_id, user_id=user.id
            )
            made.on_fall_back = lambda failed, error, model: ctx.log(
                f"{model} took over from {failed}, which failed."
            )
            with lock:
                made.resume_run(state.models)
            return made

        def noted(made: Any) -> None:
            """Keep which models failed, so the next pass (or a resumed job) skips them."""
            models = redact_json(made.run_state())
            with lock:
                if models.get("failed") or made.fell_back:
                    state.models = _merged_models(state.models, models)

        def write(final: str | None = None) -> None:
            # Stored like the run's other records: redacted (ADR 0002).
            with lock:
                ctx.save_checkpoint(
                    {
                        "done": state.done,
                        "running": state.running,
                        "plan": _plan_steps(passes, state, final),
                        "models": state.models,
                    }
                )

        registry, ai = self._tools, self._ai

        def made() -> tuple[Any, Any]:
            """A pass's own gateway and tools: nothing is shared between the threads."""
            return gateway(), registry.bind(user, workspace_id, ai.policy(workspace_id), job=True)

        def attempt(review_pass: Pass) -> None:
            """``review_pass`` to its end, tried once more when it does not submit."""
            with lock:
                run = state.running.setdefault(review_pass.key, {"tries": 1, "run": None})
            resume = Checkpoint.from_json(run["run"]) if run.get("run") else None
            answer = None
            while run["tries"] <= PASS_TRIES:
                write()
                answer = self._pass(review_pass, made, noted, ctx, resume, run, lock, write)
                if answer is not None:
                    break
                resume = None
                with lock:
                    run["run"] = None
                    run["tries"] += 1
                if run["tries"] <= PASS_TRIES:
                    ctx.log(f"{review_pass.title} did not finish: trying it once more.")
            if answer is None:
                ctx.log(
                    f"{review_pass.title} failed twice: not reviewed: "
                    f"{', '.join(review_pass.names)}."
                )
            with lock:
                state.done[review_pass.key] = (
                    redact_json(answer) if answer is not None else {"failed": True}
                )
                state.running.pop(review_pass.key, None)
                write()
                ctx.progress(min(90, len(state.done) * 90 // len(passes)))

        def wave(todo: Sequence[Pass]) -> None:
            """``todo``'s passes, ``PARALLEL_PASSES`` at a time; a cancelled job stops them."""
            todo = [p for p in todo if p.key not in state.done]
            if not todo:
                return
            with ThreadPoolExecutor(min(len(todo), PARALLEL_PASSES)) as pool:
                futures = [pool.submit(contextvars.copy_context().run, attempt, p) for p in todo]
                try:
                    for future in as_completed(futures):
                        future.result()
                except BaseException:
                    for future in futures:
                        future.cancel()
                    raise

        wave([p for p in passes if p.kind != "area"])
        wave([_filed(p, passes, state) for p in passes if p.kind == "area"])
        if passes and all(state.done[p.key].get("failed") for p in passes):
            raise AiReviewError(NOT_SUBMITTED)
        findings = _kept(passes, state, ctx.log)
        write("merge")
        try:
            last = gateway()
        except ApiError as exc:
            raise AiReviewError(exc.message) from exc
        findings = _merge(last, findings, ctx.log, self._dismissed(user, workspace_id))
        write("classify")
        findings = _classify(last, findings, ctx.log)
        unreviewed: dict[str, list[str]] = {}
        for p in passes:
            if state.done[p.key].get("failed"):
                unreviewed.setdefault(p.area, []).extend(p.names)
        try:
            stored = self._evaluations.store(
                user,
                workspace_id,
                findings,
                job_id=ctx.job_id,
                unreviewed=unreviewed,
                **counts,
            )
        except Exception:
            logger.exception("the AI review could not be saved")
            raise AiReviewError("The review could not be saved.") from None
        write("done")
        carried = len(stored.findings) - _counted(stored)
        if carried:
            ctx.log(f"Kept {carried} dismissed finding{'' if carried == 1 else 's'} dismissed.")
        reviewed = {
            kind: sum(
                len(p.names)
                for p in passes
                if p.kind == kind and not state.done[p.key].get("failed")
            )
            for kind in ("tables", "kpis")
        }
        ctx.log(
            f"Reviewed {reviewed['tables']} of {totals['tables']} tables, "
            f"{reviewed['kpis']} of {totals['kpis']} KPIs."
        )
        counted = _counted(stored)
        if stored.findings_scored > counted:
            ctx.log(
                f"Stored the first {counted} of {stored.findings_scored} findings, "
                "high severity first; the score counts them all."
            )
        self._finish(ctx, stored)

    def _pass(
        self,
        review_pass: Pass,
        made: Callable[[], tuple[Any, Any]],
        noted: Callable[[Any], None],
        ctx: JobContext,
        resume: Checkpoint | None,
        run: dict[str, Any],
        lock: threading.RLock,
        write: Callable[[], None],
    ) -> dict[str, Any] | None:
        """One agent run over ``review_pass``, with the gateway and tools ``made`` gives it:
        its answer, or ``None`` when it ended without submitting (the reason is logged). Any
        failure, a provider's rate limit too, is this pass's alone."""
        cap = self._cap or MAX_TOOL_CALLS
        task = _task(review_pass) + quote_data("review pass", _serialized(review_pass.payload))
        gateway: Any = None
        tools: ReviewTools | None = None

        def save(checkpoint: Checkpoint) -> None:  # after each step: a lost worker resumes here
            with lock:
                run["run"] = redact_json(checkpoint.to_json())
                noted(gateway)
                write()

        ctx.log(f"{review_pass.title}: started.")
        why = NOT_SUBMITTED
        try:
            gateway, bound = made()
            tools = ReviewTools(bound)
            for event in run_agent(
                gateway,
                tools,
                system=SYSTEM_PROMPT + REVIEW_PROMPT.replace("{cap}", str(cap)) + today_line(),
                history=[Message("user", task)],
                max_tool_calls=cap,
                is_cancelled=lambda: ctx.cancelled,
                timer=self._timer,
                delta_poll_seconds=STOP_POLL_SECONDS,
                checkpoint=save,
                resume=resume,
                exempt=(SUBMIT,),
            ):
                if isinstance(event, ToolFinished):
                    ctx.log(f"{review_pass.title}: {call_line(event.call)}")
                    if tools.answer is not None:
                        break  # submitted: the pass is done
                elif isinstance(event, Finished):
                    if event.status == "failed":
                        why = event.error_message or why
                    elif event.text.strip():
                        ctx.log(f"{review_pass.title}: {_final_line(event.text)}")
                    break
        except ApiError as exc:  # a spent budget, an external model in an internal Workspace
            why = exc.message
        except Exception:  # a rate limit past the gateway's retries, too
            logger.exception("an AI review pass failed")
            why = "The pass failed."
        if gateway is not None:
            noted(gateway)
        if ctx.cancelled:
            raise JobCancelledError
        answer = tools.answer if tools is not None else None
        if answer is None:
            ctx.log(f"{review_pass.title}: {redact_text(why)}")
        return answer

    def _dismissed(self, user: User, workspace_id: uuid.UUID) -> list[dict[str, Any]]:
        """The latest review's dismissed findings, read just before the merge step, which
        drops a new finding that repeats one. ``store`` reads them again, under a lock, for
        what the new review copies."""
        try:
            latest = self._evaluations.get(user, workspace_id)
        except ApiError as exc:
            raise AiReviewError(exc.message) from exc
        return [f for f in latest.findings if is_dismissed(f)] if latest else []

    def _finish(self, ctx: JobContext, stored: AiEvaluation) -> None:
        ctx.log(
            f"Done: AI score {stored.score if stored.score is not None else 'not scored'}, "
            f"{_counted(stored)} findings."
        )
        ctx.set_result({"review_id": str(stored.id), "findings": _counted(stored)})

    def _passes(
        self, user: User, workspace_id: uuid.UUID, log: Callable[[str], None]
    ) -> tuple[list[Pass], dict[str, Any], dict[str, int]]:
        """The passes of this run, in order; what was read (``tables_read``, ``kpis_read``,
        ``truncated``) and the findings dismissed now (``dismissed_at_start``), for
        ``store``; and the totals (``tables``, ``kpis``) for the log."""
        review = self._evaluations.review(user, workspace_id)
        platform = review["platform"]
        # Every KPI in the catalog: a Source System's KPIs are computed on the warehouse too.
        catalog = []
        cursor: str | None = None
        while True:  # every page: no KPI is left out
            page = self._kpis.list(user, workspace_id, limit=MAX_PAGE_SIZE, cursor=cursor)
            catalog.extend(page.items)
            cursor = page.next_cursor
            if not cursor:
                break
        links = self._kpis.links_of(user, workspace_id, [k.id for k in catalog])
        failed = self._scores.current(user, workspace_id).failed_checks
        previous = self._evaluations.get(user, workspace_id)
        earlier = previous.findings if previous else []
        layers: dict[str, list[dict[str, Any]]] = review["layers"]
        by_name: dict[str, dict[str, Any]] = {}
        for layer in ("staging", "mart", "core"):  # Core wins a name both Layers have
            for table in layers[layer]:
                by_name[table["name"].lower()] = table
        routed: set[int] = set()

        def checks(where: Callable[[Any], bool]) -> list[dict[str, Any]]:
            """The failing checks ``where`` picks that no earlier pass took."""
            picked = []
            for i, check in enumerate(failed):
                if i not in routed and where(check):
                    routed.add(i)
                    picked.append(
                        {
                            "check": check.check_code,
                            "severity": check.severity,
                            "object": check.object_name,
                            "problem": redact_text(check.message),
                        }
                    )
            return picked

        def dismissed(area: str) -> dict[str, Any]:
            """The area's findings a member dismissed, for its passes not to file again."""
            shown = [
                {
                    k: redact_text(str(v))
                    for k, v in (
                        ("title", f.get("title")),
                        ("table", f.get("table")),
                        ("detail", f.get("detail")),
                        ("reason", f["dismissed"].get("reason")),
                    )
                    if v
                }
                for f in earlier
                if is_dismissed(f) and f.get("area") == area
            ]
            return {"dismissed_findings": shown} if shown else {}

        truncated = False
        passes: list[Pass] = []
        for layer in LAYERS:
            batches = _packed(layers[layer])
            for i, batch in enumerate(batches, 1):
                batch = copy.deepcopy(batch)  # ``_fit`` cuts the pass's copy, never the model's
                ids = {str(t["id"]) for t in batch}
                title = f"{LAYER_NAMES[layer]} tables {i}/{len(batches)}"
                payload: dict[str, Any] = {
                    "platform": platform,
                    "layers": {layer: batch},
                    "failed_checks": checks(
                        lambda c, ids=ids, layer=layer: c.layer == layer and str(c.table_id) in ids
                    ),
                    **dismissed(layer),
                }
                truncated |= _fit(payload, lambda line, title=title: log(f"{title}: {line}"))
                passes.append(
                    Pass(
                        f"{layer}:{i}",
                        f"{LAYER_NAMES[layer]} tables",
                        title,
                        layer,
                        tuple(f"{layer}.{t['name']}" for t in batch),
                        payload,
                    )
                )
        kpis = [
            {
                "id": str(k.id),
                "name": redact_text(k.name),
                "definition": redact_text(k.definition),
                "formula_text": redact_text(k.formula_text),
                "formula_sql": redact_text(k.formula_sql) if k.formula_sql else None,
                "unit": redact_text(k.unit),
                "aggregation": k.aggregation,
                "linked_measures": [
                    f"{link.layer}.{link.table_name}.{link.column_name}"
                    for link in links.get(k.id, [])
                    if link.role == "measure"
                ],
                "column_types": _column_types(k.formula_sql, platform, by_name),
                "not_computable": k.not_computable_reason if k.not_computable else None,
                **({"cross_system": True} if k.source_system_id is None else {}),
            }
            for k in catalog
        ]
        batches = _packed(kpis)
        for i, batch in enumerate(batches, 1):
            batch = copy.deepcopy(batch)
            ids = {k["id"] for k in batch}
            payload = {
                "platform": platform,
                "kpis": batch,
                "failed_checks": checks(
                    lambda c, ids=ids: c.object_type == "kpi" and str(c.object_id) in ids
                ),
                **dismissed("kpis"),
            }
            title = f"KPIs {i}/{len(batches)}"
            truncated |= _fit(payload, lambda line, title=title: log(f"{title}: {line}"))
            passes.append(
                Pass(
                    f"kpis:{i}",
                    "KPIs",
                    title,
                    "kpis",
                    tuple(k["name"] for k in batch),
                    payload,
                    kind="kpis",
                )
            )
        old = [
            {
                "index": i,
                "title": f.get("title", ""),
                "area": f.get("area"),
                "table": f.get("table"),
                "detail": f.get("detail", ""),
            }
            for i, f in enumerate(earlier)
            if not is_dismissed(f)  # dismissed: copied by code, never re-checked
        ]
        kept = dict(enumerate(earlier))
        areas = [a for a in AREAS if (a == "kpis" and kpis) or (a != "kpis" and layers[a])]
        gone = [o for o in old if o["area"] not in areas]
        for o in gone:
            log(
                f'Previous finding "{redact_text(str(o["title"]))}": dropped, its area has '
                "nothing to review."
            )
        for i, area in enumerate(areas, 1):
            mine = tuple(o | {"kept": kept[o["index"]]} for o in old if o["area"] == area)
            payload = {"platform": platform, **_area_payload(area, layers, kpis)}
            payload["failed_checks"] = checks(
                lambda c, area=area: c.layer == ("dw" if area == "kpis" else area)
            )
            payload.update(dismissed(area))
            if mine:
                payload["previous_findings"] = [
                    {k: v for k, v in o.items() if k != "kept" and v is not None} for o in mine
                ]
            title = f"{AREA_NAMES[area]} area {i}/{len(areas)}"
            truncated |= _fit(payload, lambda line, title=title: log(f"{title}: {line}"))
            passes.append(
                Pass(
                    f"area:{area}",
                    "Areas",
                    title,
                    area,
                    (CROSS_TABLE,),
                    payload,
                    mine,
                    kind="area",
                )
            )
        counts = {
            "dismissed_at_start": [f for f in earlier if is_dismissed(f)],
            "tables_read": review["tables_read"],
            "kpis_read": len(kpis),
            "truncated": truncated,
        }
        return passes, counts, {"tables": review["tables_read"], "kpis": len(kpis)}


def _counted(review: AiEvaluation) -> int:
    """How many of the review's findings count: the ones not dismissed."""
    return sum(1 for f in review.findings if not is_dismissed(f))


GROUPS = ("Staging tables", "Core tables", "Mart tables", "KPIs", "Areas")
FINAL_STEPS = (("merge", "Merge duplicate findings"), ("classify", "File findings by category"))


def _plan_steps(passes: Sequence[Pass], state: Progress, final: str | None) -> list[dict[str, Any]]:
    """The job's plan: one step per kind of pass with its progress (``Core tables 3/4``),
    then the merge and the classification."""
    steps: list[dict[str, Any]] = []
    for group in GROUPS:
        mine = [p for p in passes if p.group == group]
        if not mine:
            continue
        done = [p for p in mine if p.key in state.done]
        if len(done) == len(mine):
            status = "failed" if any(state.done[p.key].get("failed") for p in done) else "done"
        elif done or any(p.key in state.running for p in mine):
            status = "in_progress"
        else:
            status = "pending"
        steps.append({"text": f"{group} {len(done)}/{len(mine)}", "status": status})
    order = [key for key, _ in FINAL_STEPS] + ["done"]
    at = order.index(final) if final in order else -1
    for i, (_, text) in enumerate(FINAL_STEPS):
        status = "pending" if at < i else "in_progress" if at == i else "done"
        steps.append({"text": text, "status": status})
    return [{"id": i, **step} for i, step in enumerate(steps, 1)]


def _merged_models(old: Mapping[str, Any] | None, new: Mapping[str, Any]) -> dict[str, Any]:
    """The run's models state with one pass's added: every model either saw fail stays out,
    and the pass's serving model serves unless it failed for another pass."""
    failed = list((old or {}).get("failed") or [])
    seen = {f.get("model_id") for f in failed}
    failed += [f for f in new.get("failed") or [] if f.get("model_id") not in seen]
    out = {f.get("model_id") for f in failed}
    serving = new.get("serving")
    if serving in out:
        serving = (old or {}).get("serving")
    return {"serving": serving if serving not in out else None, "failed": failed}


def _packed(items: Sequence[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """``items`` in order, in passes filled up to ``PASS_BUDGET_BYTES`` of data and at most
    ``MAX_PASS_ITEMS`` each; an item larger than the budget has a pass of its own."""
    batches: list[list[dict[str, Any]]] = []
    batch: list[dict[str, Any]] = []
    used = 0
    for item in items:
        size = _size(item)
        if batch and (used + size > PASS_BUDGET_BYTES or len(batch) >= MAX_PASS_ITEMS):
            batches.append(batch)
            batch, used = [], 0
        batch.append(item)
        used += size
    if batch:
        batches.append(batch)
    return batches


def _task(review_pass: Pass) -> str:
    """What a pass's task says before its data: the target platform, and that its items are
    in the data already."""
    count = len(review_pass.names)
    what = {"tables": f"Its {count} tables", "kpis": f"Its {count} KPIs"}
    included = what.get(review_pass.kind, "This area's tables or KPIs") + " are included below"
    if review_pass.payload.get("truncated"):
        included += (
            ", shortened to fit (`truncated`): read what was left out with get_object, and "
            "otherwise only their neighbours"
        )
    elif review_pass.kind == "area":
        included += " in outline: read only their neighbours"
    else:
        included += " in full: read only their neighbours"
    return (
        f"{review_pass.title}. Target platform: {review_pass.payload.get('platform')}: judge "
        f"types and SQL for it. {included}. Review this part of the data warehouse:\n"
    )


def _filed(area_pass: Pass, passes: Sequence[Pass], state: Progress) -> Pass:
    """``area_pass`` with the titles (and tables) of what its area's table and KPI passes
    filed, so it reports only what crosses tables and is not filed yet."""
    names = {
        str(t.get("id")): f"{layer}.{t.get('name')}"
        for p in passes
        for layer, tables in p.payload.get("layers", {}).items()
        for t in tables
    }
    filed = []
    for p in passes:
        if p.kind == "area":
            continue
        for f in state.done.get(p.key, {}).get("findings") or []:
            if isinstance(f, dict) and f.get("area") == area_pass.area:
                table = names.get(str(f.get("table_id") or ""))
                filed.append({"title": f.get("title", ""), **({"table": table} if table else {})})
    if not filed:
        return area_pass
    return replace(area_pass, payload={**area_pass.payload, "filed_findings": filed})


def _column_types(
    sql: str | None, platform: str, tables: Mapping[str, dict[str, Any]]
) -> dict[str, Any] | None:
    """The DW type of each column a Formula SQL reads, by ``table.column``; ``None`` without
    SQL, or when it does not parse."""
    read = statement_columns(sql, platform) if sql else None
    types: dict[str, Any] = {}
    for owners, name in read or []:
        for owner in owners:
            table = tables.get(owner)
            columns = table.get("columns", []) if table else []
            column = next((c for c in columns if c["name"].lower() == name), None)
            if table is not None and column is not None:
                types[f"{table['name']}.{column['name']}"] = column.get("type")
    return types or None


AREA_TABLE = (
    "id",
    "name",
    "kind",
    "fact_type",
    "grain",
    "scd_type",
    "is_conformed",
    "is_aggregate",
    "source_table",
)
AREA_COLUMN = ("name", "type", "role", "references")
AREA_KPI = (
    "name",
    "definition",
    "formula_sql",
    "linked_measures",
    "column_types",
    "cross_system",
)


def _outline(table: dict[str, Any]) -> dict[str, Any]:
    shown = {k: v for k, v in table.items() if k in AREA_TABLE}
    if "columns" in table:
        shown["columns"] = [
            {k: v for k, v in c.items() if k in AREA_COLUMN} for c in table["columns"]
        ]
    mapping = table.get("mapping") or {}
    reads = {r for b in mapping.get("branches", [mapping]) for r in b.get("reads", [])}
    if reads:
        shown["reads"] = sorted(reads)
    return shown


def _area_payload(
    area: str, layers: Mapping[str, list[dict[str, Any]]], kpis: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    """What an area pass reads: the area's tables in outline (the Mart's beside Core's, to
    compare them), or every KPI with its Formula SQL, links and the DW types of the columns
    its SQL reads (what a previous KPI finding is re-checked on)."""
    if area == "kpis":
        return {"kpis": [{k: v for k, v in kpi.items() if k in AREA_KPI and v} for kpi in kpis]}
    shown = {area: [_outline(t) for t in layers[area]]}
    if area == "mart" and layers["core"]:
        shown = {"core": [_outline(t) for t in layers["core"]], **shown}
    return {"layers": shown}


def _topical(finding: Mapping[str, Any]) -> dict[str, Any]:
    """A pass's finding with the AI's free-text category kept as its ``topic``."""
    return {k: v for k, v in finding.items() if k != "category"} | {
        "topic": finding.get("category") or ""
    }


def _carried(old: Mapping[str, Any]) -> dict[str, Any]:
    """A previous finding still open, as a finding of this review."""
    stored = old["kept"]
    fields = ("title", "detail", "severity", "area", "table_id", "suggestion")
    return {k: stored.get(k) for k in fields} | {
        "topic": stored.get("topic") or stored.get("category") or "",
        "carried_from": stored.get("id"),  # left out if it is dismissed by the time it is stored
    }


def _kept(passes: Sequence[Pass], state: Progress, log: Callable[[str], None]) -> list[dict]:
    """Every pass's findings (their free-text category as ``topic``) and the previous
    findings still open, each verdict logged with its evidence; ``still_open`` without
    evidence counts as ``not_confirmed``."""
    findings = [
        _topical(f)
        for p in passes
        for f in (state.done[p.key].get("findings") or [])
        if isinstance(f, dict)
    ]
    for p in passes:
        answer = state.done[p.key]
        verdicts: dict[int, dict[str, Any]] = {}
        for verdict in answer.get("verdicts") or []:
            index = verdict.get("index")
            if isinstance(index, int) and verdict.get("status") in STATUSES:
                verdicts.setdefault(index, verdict)
        for old in p.previous:
            verdict = verdicts.get(old["index"])
            title = redact_text(str(old["title"]))
            if verdict is None:
                why = "the pass failed" if answer.get("failed") else "no verdict"
                log(f'Previous finding "{title}": not re-checked ({why}), kept as still open.')
                findings.append(_carried(old))
                continue
            status = verdict["status"]
            evidence = " ".join(redact_text(str(verdict.get("evidence") or "")).split())
            if status == "still_open" and not evidence:  # open only on what it sees now
                status = "not_confirmed"
            log(f'Previous finding "{title}": {status.replace("_", " ")}. {evidence}'.strip())
            if status == "still_open":
                findings.append(_carried(old))
    return findings


def _ask(gateway: Any, system: str, task: str, schema: dict[str, Any]) -> Any:
    """One call to the model, without tools, for a JSON answer (parsed)."""
    messages = [Message("system", SYSTEM_PROMPT + system + today_line()), Message("user", task)]
    reply: list[str] = []
    with closing(gateway.chat(messages, (), False, json_schema=schema)) as events:
        for event in events:
            if isinstance(event, TextDelta):
                reply.append(event.text)
            elif isinstance(event, Done):
                break
    return json.loads("".join(reply))


def _listed(findings: Sequence[Mapping[str, Any]], *fields: str) -> str:
    shown = [
        {"index": i, **{k: f.get(k) for k in fields if f.get(k)}} for i, f in enumerate(findings)
    ]
    return quote_data("findings", _serialized({"findings": shown}))


SEVERITY_ORDER = ("high", "medium", "low")


def _rank(finding: Mapping[str, Any]) -> int:
    severity = finding.get("severity")
    return SEVERITY_ORDER.index(severity) if severity in SEVERITY_ORDER else len(SEVERITY_ORDER)


def _merge(
    gateway: Any,
    findings: list[dict[str, Any]],
    log: Callable[[str], None],
    dismissed: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """The findings with duplicates across passes merged: of each group the model names, the
    most severe (then the first) is kept. A finding grouped with a ``dismissed`` one (listed
    after the findings, marked) is dropped. When the call fails, every finding is kept."""
    if not findings or len(findings) + len(dismissed) < 2:
        return findings
    listed = [*findings, *({**d, "dismissed": True} for d in dismissed)]
    try:
        answer = _ask(
            gateway,
            MERGE_PROMPT,
            "Group the duplicates among these findings:\n"
            + _listed(listed, "title", "area", "table_id", "detail", "dismissed"),
            MERGE_SCHEMA,
        )
        groups = answer["duplicates"]
        if not isinstance(groups, list):
            raise TypeError("not a list")
    except Exception as exc:  # any failure keeps every finding
        log(f"Merging duplicate findings failed ({type(exc).__name__}): every finding is kept.")
        return findings
    dropped: set[int] = set()
    repeats: set[int] = set()
    for group in groups:
        members = sorted(
            {i for i in (group if isinstance(group, list) else []) if isinstance(i, int)}
            & set(range(len(listed))) - dropped - repeats
        )
        if any(i >= len(findings) for i in members):  # repeats a dismissed finding
            repeats |= {i for i in members if i < len(findings)}
        elif len(members) > 1:
            keep = min(members, key=lambda i: (_rank(findings[i]), i))
            dropped |= set(members) - {keep}
    if dropped:
        log(f"Merged {len(dropped)} duplicate findings.")
    if repeats:
        log(f"Dropped {len(repeats)} findings that repeat a dismissed one.")
    return [f for i, f in enumerate(findings) if i not in dropped | repeats]


def _classify(
    gateway: Any, findings: list[dict[str, Any]], log: Callable[[str], None]
) -> list[dict[str, Any]]:
    """Each finding filed under one fixed category by a separate call that reads only the
    findings; an unknown or missing answer, or a failed call, gives ``Other``."""
    if not findings:
        return findings
    filed: dict[int, str] = {}
    scope = "\n".join(f"- {c}: {what}" for c, what in CATEGORY_SCOPE.items())
    try:
        answer = _ask(
            gateway,
            CLASSIFY_PROMPT.replace("{categories}", scope),
            "File these findings:\n" + _listed(findings, "title", "detail", "topic"),
            CLASSIFY_SCHEMA,
        )
        for item in answer["categories"]:
            if isinstance(item, dict) and isinstance(item.get("index"), int):
                filed.setdefault(item["index"], str(item.get("category")))
    except Exception as exc:  # any failure files them under Other
        log(f"Filing findings by category failed ({type(exc).__name__}): they are Other.")
    unknown = sum(1 for i in range(len(findings)) if filed.get(i) not in REVIEW_CATEGORIES)
    if filed and unknown:
        log(f"{unknown} findings got no known category: they are Other.")
    return [
        f | {"category": filed[i] if filed.get(i) in REVIEW_CATEGORIES else "Other"}
        for i, f in enumerate(findings)
    ]


SUBMITTED_LINE_MAX = 1500


def _final_line(text: str) -> str:
    """The job log's record of the AI's closing message, on one line and redacted."""
    return f"AI final message: {redact_text(' '.join(text.split()))}"[:SUBMITTED_LINE_MAX]


def _reason(error: str | None) -> str:
    """A failed run's reason for the page: its first line, redacted and short."""
    text = (error or "").strip()
    line = text.splitlines()[0] if text else ""
    return redact_text(line)[:FAILURE_MAX_LENGTH] or "The AI review failed."


def _serialized(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _tables(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [t for tables in payload.get("layers", {}).values() for t in tables]


def _drop_mapping_columns(payload: dict[str, Any]) -> bool:
    dropped = False
    for table in _tables(payload):
        mapping = table.get("mapping") or {}
        for part in (mapping, *mapping.get("branches", [])):
            dropped |= part.pop("columns", None) is not None
            dropped |= part.pop("sql", None) is not None
    return dropped


def _drop_descriptions(payload: dict[str, Any]) -> bool:
    dropped = False
    for table in _tables(payload):
        dropped |= table.pop("description", None) is not None
        for column in table.get("columns", []):
            dropped |= column.pop("description", None) is not None
    return dropped


def _kpi_dropper(key: str) -> Callable[[dict[str, Any]], bool]:
    def drop(payload: dict[str, Any]) -> bool:
        return any([kpi.pop(key, None) is not None for kpi in payload.get("kpis", [])])

    return drop


TABLE_OUTLINE = ("id", "name", "kind", "grain")
"""What a table keeps once its column detail is cut from a pass."""


def _size(payload: dict[str, Any]) -> int:
    return len(_serialized(payload).encode())


def _outline_largest(payload: dict[str, Any]) -> bool:
    """Cut the largest table still in full to its outline (name, kind, grain and how many
    columns it has); ``False`` when every table is an outline already."""
    full = [t for t in _tables(payload) if "columns" in t]
    if not full:
        return False
    largest = max(full, key=lambda t: len(_serialized(t)))
    count = len(largest["columns"])
    for key in [k for k in largest if k not in TABLE_OUTLINE]:
        del largest[key]
    largest["column_count"] = count
    return True


def _fit(payload: dict[str, Any], log: Callable[[str], None]) -> bool:
    """Keep a pass's data under ``MAX_PAYLOAD_BYTES``: drop the per-column mapping detail
    and SQL, then the descriptions, then the KPIs' Formula SQL and definitions (names and
    linked measures stay), then cut the largest tables to their outline one by one, while it
    is larger. Whether anything was dropped (then the payload says ``truncated``)."""
    steps = (
        (_drop_mapping_columns, "how each column is mapped"),
        (_drop_descriptions, "table and column descriptions"),
        (_kpi_dropper("formula_sql"), "the KPIs' Formula SQL"),
        (_kpi_dropper("definition"), "the KPIs' definitions"),
    )
    dropped = False
    for drop, what in steps:
        if _size(payload) <= MAX_PAYLOAD_BYTES:
            break
        if drop(payload):
            dropped = True
            log(f"too large: it leaves out {what}.")
    outlined = 0
    while _size(payload) > MAX_PAYLOAD_BYTES and _outline_largest(payload):
        outlined += 1
    if outlined:
        dropped = True
        log(f"it shows {outlined} of the largest tables without their columns.")
    if _size(payload) > MAX_PAYLOAD_BYTES:
        log(f"still {_size(payload)} bytes, over {MAX_PAYLOAD_BYTES}.")
    if dropped:
        payload["truncated"] = True
    return dropped
