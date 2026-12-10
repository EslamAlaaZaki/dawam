"""The AI review of the whole Data Warehouse, as a background agent job (spec §6.11, story
122).

An owner or editor presses **Run AI review** on the AI review page (``start``); the
Assistant's ``evaluate_dw`` starts the same job, with the same checks. An ``ai_review`` job
(``run`` is its handler) runs the agent loop as that member, like the DW generation and the
KPI suggestion jobs. Its first message is a compact starting overview built by code, metadata
only: each Layer's tables with their columns and mapping summary
(``EvaluationService.review``, capped at ``MAX_REVIEW_TABLES``), the Data Warehouse's KPIs
(definition, formulas, linked measures, the not-computable mark) and the checks failing now,
kept under ``MAX_PAYLOAD_BYTES`` (``_fit``). The model digs deeper with read-only tools
(``REVIEW_TOOLS``), through the same registry gating as in chat: what they show follows the
Workspace's AI privacy settings. It writes a short plan, then ends by calling
``submit_ai_review`` once, with a score out of 100 and a one-line reason per area and its
findings, which ``EvaluationService.store`` validates and saves. A run that ends without
submitting fails. The run is checkpointed after each step, so a job whose worker died
resumes there. One review runs per Workspace at a time.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.auth import User
from dawam.modules.jobs import PRIORITY_NORMAL, Job, JobCancelledError, JobContext, JobService
from dawam.modules.kpis import KpiService
from dawam.modules.llm import Message, RoleService, ToolSpec, WorkspaceAiService
from dawam.modules.warehouse import AiEvaluation, EvaluationService, ScoreService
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
MAX_FAILED_CHECKS = 100
MAX_PAYLOAD_BYTES = 150_000
"""Past this the overview drops the per-column mapping detail, then descriptions."""
MAX_TOOL_CALLS = 40
STOP_POLL_SECONDS = 1.0
SUBMIT = "submit_ai_review"
REVIEW_TOOLS = frozenset(
    {
        # the map and the model
        "workspace_overview",
        "get_schema",
        "get_object",
        "compare_objects",
        "search_workspace",
        "find_columns",
        "render_diagram",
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
        # the job's plan
        "write_plan",
        "update_plan",
    }
)
"""What the reviewer may read, besides ``submit_ai_review``. Never a source query, a file
query, a write or job-starting tool, ``ask_member`` (the review never pauses) or
``get_ai_review`` (each run is independent of the earlier ones)."""
NOT_SUBMITTED = "The AI finished without submitting a review."

REVIEW_PROMPT = """\


Background job, AI review of the whole Data Warehouse:
- You review the design as a data warehouse architect. The task's starting overview is \
compact: start from it, and use your tools to dig deeper (get_object for a table with its \
column mappings, get_schema, find_columns, list_kpis, get_checks, get_kpi_coverage, \
run_validation, documents).
- The overview: each Layer's tables (Staging, Core, Mart) with kind, fact type, grain, SCD \
type, conformed, aggregate, `generated` (a date or time table DAWAM made), unknown member, \
description, a Staging table's `source_table` (schema.table) and columns (name, type, \
role, `nullable`, `references`, `additivity`, `scd_type_override`, `role_name`, \
`description`, `semantic_type`, `pii`: derived or hashed). `"system": true` marks a \
DAWAM-managed audit or load column such as `load_ts` or `source_system`: no mapping fills \
it. A Core or Mart table's `mapping` names the tables it (each branch, combined by UNION \
ALL) reads and how each column is filled: direct, expression, constant, lookup, \
not_in_branch, system or unmapped. The KPIs come with definition, formula text, Formula \
SQL, unit, aggregation, `linked_measures` (layer.table.column), the not-computable \
reason when marked, and `cross_system` for a Data Warehouse KPI (the others belong to \
one Source System; their Formula SQL runs on the warehouse too). A field that is not set \
is left out. With `truncated`, you see part of it: what the overview leaves out is not \
missing from the warehouse. A table shown with `column_count` instead of its columns is \
read in full with get_object.
- Before you claim something is missing (a system column, a Formula SQL, a mapping), check \
it with a tool.
- `failed_checks` are what the rule-based Checks already report: never repeat them. Judge \
what rules can't: ambiguous grain, dimensions that need SCD type 2, missing conformed \
dimensions, KPIs the model can't compute, tables that duplicate each other, and anything \
else an architect would flag.
- Write a short plan first (write_plan), and keep it up to date. You have {cap} tool \
calls for reading; submit_ai_review does not count and stays available after them.
- Then call submit_ai_review once: a score out of 100 (an integer) with one short reason \
per area (`kpis`, `staging`, `core`, `mart`: score every area that has tables, and \
`kpis` when there are KPIs; leave out only an area with nothing in it) and your \
findings, the most important first. Each finding has a short `title`, a `detail` \
(what is wrong and why it matters), a `category` (a label of at most 40 characters you \
choose, such as "Ambiguous grain" or "SCD2 candidate"), a `severity` \
(high, medium or low), its `area`, the `table_id` at fault (an id from the overview, or \
empty) and a `suggestion` in words. No findings is a normal answer.
- You see only what the Workspace's AI privacy settings share. Never quote a data value \
in a finding.
- After submitting, finish with one short sentence.\
"""

_AREA_SCORE = {
    "type": "object",
    "properties": {"score": {"type": "integer"}, "reason": {"type": "string"}},
    "required": ["score", "reason"],
}
SUBMIT_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "area_scores": {
            "type": "object",
            "properties": {area: _AREA_SCORE for area in ("kpis", "staging", "core", "mart")},
        },
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "detail": {"type": "string"},
                    "category": {"type": "string"},
                    "severity": {"enum": ["high", "medium", "low"]},
                    "area": {"enum": ["kpis", "staging", "core", "mart"]},
                    "table_id": {"type": "string"},
                    "suggestion": {"type": "string"},
                },
                "required": ["title", "detail", "category", "severity", "area"],
            },
        },
    },
    "required": ["area_scores", "findings"],
}
SUBMIT_SPEC = ToolSpec(
    SUBMIT,
    "Submit the review: each area's score and reason, and the findings. Call it once, at the "
    "end; it is the only way the review is saved.",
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


class ReviewTools:
    """The job's ``ToolSet``: the member's bound tools narrowed to ``REVIEW_TOOLS``, plus
    ``submit_ai_review``, which ``store`` saves once; a second call is refused."""

    def __init__(self, tools: Any, store: Callable[[dict[str, Any], bool], AiEvaluation]) -> None:
        self._tools = tools
        self._store = store
        self.review_id: uuid.UUID | None = None
        self.incomplete: dict[str, Any] | None = None
        """A review sent back once for an area it left out: saved as it is if the model
        does not send it again."""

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
        if self.review_id is not None:
            return ToolOutcome(
                "Refused: this run's review is already submitted. Finish with one short sentence.",
                "refused",
            )
        if self.incomplete is not None:  # sent again: what it scored before is not lost
            arguments = _merged(self.incomplete, arguments)
        try:
            stored = self._store(arguments, self.incomplete is None)
        except ApiError as exc:  # an empty or invalid review: the model may send it again
            if exc.code == "missing_area_scores":
                self.incomplete = arguments
            return ToolOutcome(f"{exc.code}: {exc.message}", "error")
        except Exception:
            logger.exception("the AI review could not be saved")
            raise AiReviewError("The review could not be saved.") from None
        self.review_id = stored.id
        result = {
            "status": "submitted",
            "review_id": str(stored.id),
            "ai_score": stored.score,
            "findings": len(stored.findings),
            "note": "Saved. Finish with one short sentence.",
        }
        return ToolOutcome(json.dumps(result), "ok")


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

    def names(self, user_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
        """The display names of the members who ran reviews, by id (gone accounts left out)."""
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
        """The ``ai_review`` job handler, as the member who started it: the agent loop over
        ``ReviewTools``, from the starting overview to ``submit_ai_review``."""
        if self._tools is None or self._ai is None:  # pragma: no cover - wiring
            raise RuntimeError("The AI review job needs the assistant's tools.")
        workspace_id = uuid.UUID(str(params["workspace_id"]))
        user = self._users(uuid.UUID(str(params["user_id"])))
        if user is None or not user.is_active:
            raise AiReviewError("The member who started this review can no longer sign in.")
        saved = ctx.checkpoint
        stored_before = self._evaluations.by_job(workspace_id, ctx.job_id)
        if stored_before is not None:  # submitted before the worker died: never twice
            self._finish(ctx, stored_before)
            return
        resume = Checkpoint.from_json(saved.get("run") or {}) if saved else None
        try:
            self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
            if resume is None:
                task, counts = self._task(user, workspace_id, ctx)
            else:
                task, counts = "", dict(saved.get("counts") or {}) if saved else {}
                ctx.log(f"Resumed after {len(resume.calls)} tool calls.")
            gateway = self._roles.gateway_for_role(
                MODEL_ROLE, workspace_id=workspace_id, user_id=user.id
            )
        except ApiError as exc:
            raise AiReviewError(exc.message) from exc
        gateway.on_fall_back = lambda failed, error, model: ctx.log(
            f"{model} took over from {failed}, which failed."
        )
        if resume and saved:
            gateway.resume_run(saved.get("models"))
        bound = self._tools.bind(user, workspace_id, self._ai.policy(workspace_id), job=True)
        if resume and saved:
            bound.restore_plan(saved.get("plan") or [])
        latest: dict[str, Any] = {"run": saved.get("run") if resume and saved else None}

        def write() -> None:
            # Stored like the run's other records: redacted (ADR 0002).
            ctx.save_checkpoint(
                {
                    "run": latest["run"],
                    "plan": redact_json(bound.saved_plan()),
                    "models": redact_json(gateway.run_state()),
                    "counts": counts,
                }
            )

        def store(answer: dict[str, Any], every_area: bool) -> AiEvaluation:
            found = self._evaluations.by_job(workspace_id, ctx.job_id)
            stored = found or self._evaluations.store(
                user, workspace_id, answer, job_id=ctx.job_id, every_area=every_area, **counts
            )
            tools.review_id = stored.id
            bound.restore_plan(_closed(bound.saved_plan()))  # submitted: the plan is done
            write()  # a worker that dies now does not review again
            return stored

        def save(state: Checkpoint) -> None:  # after each step: a lost worker resumes here
            latest["run"] = redact_json(state.to_json())
            write()

        tools = ReviewTools(bound, store)
        cap = self._cap or MAX_TOOL_CALLS
        calls = len(resume.calls) if resume else 0
        finished = Finished("completed", "", [], 0, 0)
        try:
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
                    calls += 1
                    ctx.log(call_line(event.call))
                    ctx.progress(min(95, calls * 100 // cap))
                elif isinstance(event, Finished):
                    finished = event
                    break
        except ApiError as exc:  # a spent budget, an external model in an internal Workspace
            finished = Finished("failed", "", [], 0, 0, exc.code, exc.message)
        if tools.review_id is None and tools.incomplete is not None and not ctx.cancelled:
            try:  # sent back for an area and not sent again: keep what it scored
                store(tools.incomplete, False)
            except ApiError:
                pass
            except Exception:
                logger.exception("the AI review could not be saved")
                raise AiReviewError("The review could not be saved.") from None
        if tools.review_id is not None:  # saved: what the model did after does not matter
            stored = self._evaluations.get(user, workspace_id, tools.review_id)
            assert stored is not None  # an id that was just stored
            self._finish(ctx, stored)
            return
        if finished.status == "cancelled":
            raise JobCancelledError
        if finished.status == "failed":
            raise AiReviewError(
                redact_text(finished.error_message or "The AI review could not finish.")
            )
        raise AiReviewError(NOT_SUBMITTED)

    def _finish(self, ctx: JobContext, stored: AiEvaluation) -> None:
        ctx.log(
            f"Done: AI score {stored.score if stored.score is not None else 'not scored'}, "
            f"{len(stored.findings)} findings."
        )
        ctx.set_result({"review_id": str(stored.id), "findings": len(stored.findings)})

    def _task(
        self, user: User, workspace_id: uuid.UUID, ctx: JobContext
    ) -> tuple[str, dict[str, Any]]:
        """The member's message to the job's model, the starting overview quoted as data, and
        what it read (``tables_read``, ``kpis_read``, ``truncated``, for ``store``)."""
        review = self._evaluations.review(user, workspace_id)
        # Every KPI in the catalog: a Source System's KPIs are computed on the warehouse too.
        page = self._kpis.list(user, workspace_id, limit=MAX_PAGE_SIZE)
        links = self._kpis.links_of(user, workspace_id, [k.id for k in page.items])
        failed = self._scores.current(user, workspace_id).failed_checks
        kpis = [
            {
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
                "not_computable": k.not_computable_reason if k.not_computable else None,
                **({"cross_system": True} if k.source_system_id is None else {}),
            }
            for k in page.items
        ]
        truncated = bool(review["truncated"] or page.next_cursor)
        overview: dict[str, Any] = {
            "layers": review["layers"],
            "kpis": kpis,
            "failed_checks": [
                {"check": f.check_code, "object": f.object_name} for f in failed[:MAX_FAILED_CHECKS]
            ],
            "truncated": truncated,
        }
        if len(failed) > MAX_FAILED_CHECKS:
            overview["failed_checks_total"] = len(failed)
        if _fit(overview, ctx.log):
            truncated = overview["truncated"] = True
        ctx.log(f"Started: {review['tables_read']} tables and {len(kpis)} KPIs.")
        if truncated:
            ctx.log("The Data Warehouse is larger than the overview: the AI saw part of it.")
        task = "Review this data warehouse. The starting overview:\n" + quote_data(
            "starting overview", _serialized(overview)
        )
        counts = {
            "tables_read": review["tables_read"],
            "kpis_read": len(kpis),
            "truncated": truncated,
        }
        return task, counts


def _scored(entry: Any) -> bool:
    score = entry.get("score") if isinstance(entry, Mapping) else None
    return isinstance(score, int | float) and not isinstance(score, bool)


def _merged(before: dict[str, Any], again: dict[str, Any]) -> dict[str, Any]:
    """A review sent again after it was sent back for an area: each area's new score, else
    the one sent before; the new findings, else the ones sent before."""
    old = before.get("area_scores") if isinstance(before.get("area_scores"), Mapping) else {}
    new = again.get("area_scores") if isinstance(again.get("area_scores"), Mapping) else {}
    scores = {area: entry for area, entry in old.items() if _scored(entry)}
    scores |= {area: entry for area, entry in new.items() if _scored(entry)}
    findings = again.get("findings")
    return {
        "area_scores": scores,
        "findings": findings if isinstance(findings, list) and findings else before.get("findings"),
    }


def _closed(plan: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The plan once the review is submitted: every step still open is done."""
    return [
        step | {"status": "done"} if step.get("status") in ("pending", "in_progress") else step
        for step in plan
    ]


def _reason(error: str | None) -> str:
    """A failed run's reason for the page: its first line, redacted and short."""
    text = (error or "").strip()
    line = text.splitlines()[0] if text else ""
    return redact_text(line)[:FAILURE_MAX_LENGTH] or "The AI review failed."


def _serialized(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _tables(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [t for tables in payload["layers"].values() for t in tables]


def _drop_mapping_columns(payload: dict[str, Any]) -> None:
    for table in _tables(payload):
        mapping = table.get("mapping") or {}
        mapping.pop("columns", None)
        for branch in mapping.get("branches", []):
            branch.pop("columns", None)


def _drop_descriptions(payload: dict[str, Any]) -> None:
    for table in _tables(payload):
        table.pop("description", None)
        for column in table["columns"]:
            column.pop("description", None)


TABLE_OUTLINE = ("id", "name", "kind", "grain")
"""What a table keeps once its column detail is cut from the overview."""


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
    """Keep the overview under ``MAX_PAYLOAD_BYTES``: drop the per-column mapping detail,
    then the descriptions, then cut the largest tables to their outline one by one, while it
    is larger. Whether anything was dropped."""
    steps = (
        (_drop_mapping_columns, "how each column is mapped"),
        (_drop_descriptions, "table and column descriptions"),
    )
    dropped = False
    for drop, what in steps:
        if _size(payload) <= MAX_PAYLOAD_BYTES:
            break
        drop(payload)
        dropped = True
        log(f"The design is too large for the overview: it leaves out {what}.")
    outlined = 0
    while _size(payload) > MAX_PAYLOAD_BYTES and _outline_largest(payload):
        outlined += 1
    if outlined:
        dropped = True
        log(f"The overview shows {outlined} of the largest tables without their columns.")
    if _size(payload) > MAX_PAYLOAD_BYTES:
        log(f"The overview is still {_size(payload)} bytes, over {MAX_PAYLOAD_BYTES}.")
    return dropped
