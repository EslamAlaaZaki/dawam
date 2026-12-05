"""DW generation as a background job, one per Layer (spec §6.9 "AI generation",
"Regeneration"; stories 88, 98, 98a).

An owner or editor presses **Generate Core layer** on Core > Model, or **Generate Mart layer**
on Mart > Model (``start``); **Regenerate this table** in an open table's menu runs the same
job for that one table (``regenerate``). The Assistant's ``generate_dw_schema`` starts the
same jobs, with the same checks. A ``dw_generate`` job (``run`` is its handler) runs the agent
loop as that member: the model reads the inputs with ``generate_dw_schema`` (no ``tables``),
looks up what helps, then sends the whole Layer's model (or the one table) in ``tables``;
``GenerationService.plan`` checks it and the model fixes what it reports. When the job ends,
the plan is stored as suggestions (``DwSuggestionService.replace``) for the member to accept or
reject in Model > Suggested. Nothing in the model changes until then; no Change Set is made.

A Core run writes Core suggestions only (and the built-in date dimension when a fact needs it
and there is none). A Mart run writes Mart suggestions only, reads the Core Layer as it is
(never pending Core suggestions) and is refused until Core has a fact. One run per Layer at
a time, a one-table run included: a second start is refused (409
``dw_generation_running``).
"""

from __future__ import annotations

import dataclasses
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from dawam.modules.auth import User
from dawam.modules.jobs import (
    PRIORITY_NORMAL,
    FinishedNotice,
    Job,
    JobCancelledError,
    JobContext,
    JobService,
)
from dawam.modules.kpis import KpiLinkSuggestionService, KpiService
from dawam.modules.llm import Message, RoleService, ToolSpec, WorkspaceAiService
from dawam.modules.warehouse import (
    DwSuggestionService,
    GenerationPlan,
    GenerationService,
    KpiHint,
    has_indexes,
)
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.errors import ApiError
from dawam.platform.pii_validators import redact_text

from .internal.agent import Finished, ToolFinished, ToolOutcome, run_agent
from .internal.prompt import SYSTEM_PROMPT, today_line
from .internal.tools import (
    GENERATION_NOTE,
    INDEX_NOTE,
    ToolRegistry,
    _drop_titles,
    _generated_table,
    _GenTable,
    _json,
)

DW_GENERATE_JOB = "dw_generate"
LAYER_LABELS = {"core": "Core", "mart": "Mart"}
MAX_TOOL_CALLS = 40
STOP_POLL_SECONDS = 1.0
GENERATE = "generate_dw_schema"
LOOKUPS = frozenset(
    {"search_workspace", "get_object", "get_relationships", "search_documents", "list_kpis"}
)

JOB_PROMPT = """\


Background job, DW generation:
- You design one Layer of the Data Warehouse (or one table of it), named in the task.
- First call generate_dw_schema without `tables` to read the inputs. Look up source tables, \
relationships or documents with your other tools where that helps.
- Then call generate_dw_schema once with the whole design in `tables`. If it lists problems, \
fix them and call it again with the whole design.
- If the result's `notes` list KPIs your design can't compute, add the facts they need from \
Staging, or say in one line why the data isn't there. Notes do not block: do not loop on them.
- `kpi_gaps` in the inputs are open gaps (KPIs marked Needs redesign, or failing their \
checks): cover them.
- Your design is not applied: the member accepts or rejects each change it makes.
- Finish with one short sentence.\
"""

READ_FIRST = " First call generate_dw_schema without `tables` to read the inputs."
CORE_TASK = (
    "Generate the Data Warehouse's Core Layer: Kimball facts and dimensions from the staging "
    "tables, the Source Schemas, the KPIs and the documents. Send every Core table you want, "
    "existing ones by their handle; describe no Mart table." + READ_FIRST
)
MART_TASK = (
    "Generate the Data Warehouse's Mart Layer: facts and aggregates for the KPIs, built on "
    "the Core Layer as it is (read it in `existing`; you cannot change it). A Mart table "
    "references Mart dimensions or Core dimensions; never copy a Core dimension. Send every "
    "Mart table you want, existing ones by their handle; describe no Core table." + READ_FIRST
)
TABLE_TASK = (
    "Regenerate only the Data Warehouse table {table}, following the member's mapping of it "
    "(`regenerate_only` names it, its handle and what its mapping reads). Send only that "
    "table, by its handle." + READ_FIRST
)


class _JobGenerate(BaseModel):
    tables: list[_GenTable] | None = Field(
        default=None,
        max_length=300,
        description="Leave out to read the inputs. Then the whole design of this run.",
    )


def _problem_line(problems: Sequence[Any]) -> str:
    """The job log's line for a design that was not collected."""
    first = "; ".join(str(p) for p in problems[:2])[:300]
    return f"not collected: {len(problems)} problems: {first}"


def _spec() -> ToolSpec:
    schema = _JobGenerate.model_json_schema()
    _drop_titles(schema)
    return ToolSpec(
        GENERATE,
        "Read the inputs of this run (leave out `tables`), then send its whole design in "
        "`tables`: DAWAM checks it and lists any problem to fix. Nothing is applied: the "
        "member reviews each change.",
        schema,
    )


@dataclass(frozen=True)
class DwGenerationStatus:
    job: Job | None
    blocked: str | None
    """Why a run may not start: ``not_set_up``, ``no_model`` or (Mart) ``no_core_fact``."""


def _unavailable(reason: str) -> ApiError:
    messages = {
        "not_set_up": "The Data Warehouse has not been set up yet.",
        "no_model": "This Workspace has no agent model. An owner chooses it in the "
        "Workspace's AI settings.",
        "no_core_fact": "Generate and accept the Core layer first: Mart builds on Core facts.",
    }
    return ApiError(409, "dw_generation_unavailable", messages[reason], {"reason": reason})


class ScopedDwTools:
    """A job's bound tools narrowed to the lookups and this run's ``generate_dw_schema``,
    whose Layer and table the job pins. The last plan the model sent without problems is
    kept."""

    def __init__(
        self,
        tools: Any,
        *,
        generation: GenerationService,
        kpis: KpiService,
        user: User,
        workspace_id: uuid.UUID,
        layer: str,
        table: str | None,
        link_suggestions: KpiLinkSuggestionService | None = None,
    ) -> None:
        self._tools = tools
        self._link_suggestions = link_suggestions
        self._generation = generation
        self._kpis = kpis
        self._user = user
        self._workspace_id = workspace_id
        self._layer = layer
        self._table = table
        self.plan: GenerationPlan | None = None
        self.last_result = ""  # the job log's line for the last design the model sent

    def specs(self) -> Sequence[ToolSpec]:
        return [*(s for s in self._tools.specs() if s.name in LOOKUPS), _spec()]

    def is_read(self, name: str, arguments: dict[str, Any]) -> bool:
        if name == GENERATE:
            return arguments.get("tables") is None
        return name in LOOKUPS

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        if name in LOOKUPS:
            return self._tools.execute(name, arguments)  # as the member, authorised again
        if name != GENERATE:
            return ToolOutcome(f"There is no tool called `{name}`.", "error")
        try:
            args = _JobGenerate.model_validate(arguments)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or 'arguments'}: {e['msg']}"
                for e in exc.errors()
            )
            return ToolOutcome(f"Invalid arguments for `{name}`: {problems}", "error")
        try:
            return ToolOutcome(_json(self._generate(args)), "ok")
        except ApiError as exc:
            status = "refused" if exc.status_code in (401, 403) else "error"
            return ToolOutcome(f"{exc.code}: {exc.message}", status)

    def _gaps(self, kpis: Sequence[Any]) -> list[dict[str, Any]]:
        """The KPIs the model can't compute yet: marked Needs redesign or with a waiting
        suggestion saying so (with their Staging tables), and those whose links name columns
        the DW Schema lacks (the computable check fails)."""
        waiting = {}
        if self._link_suggestions is not None:
            waiting = {
                w.kpi_id: w
                for w in self._link_suggestions.waiting(self._user, self._workspace_id)
                if w.cannot_compute_reason == "needs_redesign"
            }
        gaps: list[dict[str, Any]] = []
        for k in kpis:
            suggestion = waiting.get(k.id)
            if k.link_status == "needs_redesign":
                gaps.append(
                    {
                        "kpi": k.name,
                        "why": "needs_redesign",
                        "note": k.not_computable_note,
                        "staging_tables": k.not_computable_tables,
                    }
                )
            elif suggestion is not None:
                gaps.append(
                    {
                        "kpi": k.name,
                        "why": "needs_redesign",
                        "note": suggestion.cannot_compute_note,
                        "staging_tables": suggestion.staging_tables,
                    }
                )
            elif k.feasibility == "needs_data":
                gaps.append({"kpi": k.name, "why": "check_failing_needs_data"})
        return gaps

    def _generate(self, args: _JobGenerate) -> dict[str, Any]:
        layer = None if self._table else self._layer
        if args.tables is None:
            inputs = self._generation.inputs(
                self._user, self._workspace_id, table=self._table, layer=layer
            )
            kpis = self._kpis.list(self._user, self._workspace_id, limit=100)
            inputs["kpis"] = [
                {
                    "name": k.name,
                    "definition": k.definition,
                    "formula_text": k.formula_text,
                    "unit": k.unit,
                    "aggregation": k.aggregation,
                }
                for k in kpis.items
            ]
            inputs["kpi_gaps"] = self._gaps(kpis.items)
            inputs["note"] = GENERATION_NOTE + (
                INDEX_NOTE if has_indexes(str(inputs["platform"])) else ""
            )
            return inputs
        try:
            plan = self._generation.plan(
                self._user,
                self._workspace_id,
                [_generated_table(t) for t in args.tables],
                table=self._table,
                layer=layer,
                kpis=[
                    KpiHint(k.name, f"{k.formula_text or ''} {k.definition or ''}")
                    for k in self._kpis.list(self._user, self._workspace_id, limit=100).items
                ],
            )
        except ApiError as exc:
            if exc.code != "invalid_generation":
                raise
            problems = (exc.details or {}).get("problems", [])
            self.last_result = _problem_line(problems)
            return {
                "status": "not_collected",
                "problems": problems,
                "note": f"{exc.message} Nothing was collected; call again with the whole design.",
            }
        self.plan = plan
        self.last_result = f"collected ({len(plan.items)} changes)"
        return {
            "status": "collected",
            "changes": len(plan.items),
            "conflicts": plan.conflicts,
            "notes": [
                {"code": n.code, "object": n.object, "message": n.message} for n in plan.notes
            ],
            "note": "When the job ends these become suggestions the member accepts or rejects; "
            "nothing has changed. Calling again replaces them.",
        }


class DwGenerationJobs:
    """Starts, reads and runs ``dw_generate`` jobs. Every method that acts for a user
    authorizes through the workspaces module's policy."""

    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        roles: RoleService,
        ai: WorkspaceAiService,
        jobs: JobService,
        generation: GenerationService,
        suggestions: DwSuggestionService,
        kpis: KpiService,
        users: Callable[[uuid.UUID], User | None],
        link_suggestions: KpiLinkSuggestionService | None = None,
        tools: ToolRegistry | None = None,
        timer: Callable[[], float] = time.monotonic,
        max_tool_calls: int = MAX_TOOL_CALLS,
    ) -> None:
        """``tools``: the assistant's registry, needed only to run a job."""
        self._engine = engine
        self._workspaces = workspaces
        self._roles = roles
        self._ai = ai
        self._jobs = jobs
        self._generation = generation
        self._suggestions = suggestions
        self._kpis = kpis
        self._link_suggestions = link_suggestions
        self._users = users
        self._tools = tools
        self._timer = timer
        self._cap = max_tool_calls

    def _authorize(self, user: User, workspace_id: uuid.UUID) -> None:
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        self._workspaces.authorize(user, Action.ASK_ASSISTANT, workspace_id)

    def _blocked(self, workspace_id: uuid.UUID, layer: str) -> str | None:
        readiness = self._suggestions.readiness(workspace_id)
        if not readiness.set_up:
            return "not_set_up"
        try:
            self._roles.gateway_for_role("agent", workspace_id=workspace_id)
        except ApiError:
            return "no_model"
        if layer == "mart" and not readiness.core_has_fact:
            return "no_core_fact"
        return None

    def status(self, user: User, workspace_id: uuid.UUID, layer: str) -> DwGenerationStatus:
        """The Layer's newest run, and why a run may not start (owners and editors)."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        job = self._jobs.latest(workspace_id, DW_GENERATE_JOB, {"layer": layer})
        return DwGenerationStatus(job, self._blocked(workspace_id, layer))

    def start(self, user: User, workspace_id: uuid.UUID, layer: str) -> Job:
        """Queue a run of the whole Layer (owners and editors who may ask the assistant).
        409 ``dw_generation_unavailable`` (not set up, no agent model, a Mart run before
        Core has a fact); 409 ``dw_generation_running`` while the Layer runs already."""
        self._authorize(user, workspace_id)
        label = LAYER_LABELS[layer]
        return self._submit(user, workspace_id, layer, {}, title=f"Generate the {label} layer")

    def regenerate(self, user: User, workspace_id: uuid.UUID, table: str) -> Job:
        """Queue a run of one existing Core or Mart table (by id, ``layer.name`` or name).
        It takes its Layer's run slot. As ``start``; 422 ``invalid_generation`` for a table
        that is no fact, dimension or bridge."""
        self._authorize(user, workspace_id)
        table_id, layer, name = self._generation.find_table(user, workspace_id, table)
        return self._submit(
            user,
            workspace_id,
            layer,
            {"table_id": str(table_id), "table": f"{layer}.{name}"},
            title=f"Regenerate {layer}.{name}",
        )

    def _submit(
        self,
        user: User,
        workspace_id: uuid.UUID,
        layer: str,
        extra: Mapping[str, str],
        *,
        title: str,
    ) -> Job:
        blocked = self._blocked(workspace_id, layer)
        if blocked is not None:
            raise _unavailable(blocked)
        with Session(self._engine) as db, db.begin():
            # One run per Layer: two clicks at once queue one job.
            key = f"dw_generate:{workspace_id}:{layer}"
            db.execute(sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtextextended(key, 0))))
            # Any run of the Layer that has not ended, not only the newest one: two runs can
            # share a start time.
            current = self._jobs.latest(
                workspace_id, DW_GENERATE_JOB, {"layer": layer}, db=db, active=True
            )
            if current is not None:
                raise ApiError(
                    409,
                    "dw_generation_running",
                    f"A {LAYER_LABELS[layer]} run is already going.",
                    {"job_id": str(current.id), "layer": layer},
                )
            params = {
                "layer": layer,
                **extra,
                "workspace_id": str(workspace_id),
                "user_id": str(user.id),
            }
            job = self._jobs.submit(
                workspace_id,
                DW_GENERATE_JOB,
                params,
                title=title,
                created_by=user.id,
                priority=PRIORITY_NORMAL,
                db=db,
            )
            return dataclasses.replace(job, params=params)  # the caller reads its Layer

    # -- the job ------------------------------------------------------------------------

    @staticmethod
    def finished_notice(
        title: str, params: Mapping[str, Any], result: Mapping[str, Any] | None
    ) -> FinishedNotice:
        """The finish notification: how many suggestions wait, linked to the Layer's Model >
        Suggested."""
        layer = str(params["layer"])
        made = int((result or {}).get("suggestions", 0))
        where = f"{LAYER_LABELS[layer]} layer"
        if params.get("table"):
            where += f" · {params['table']}"
        noun = "suggestion" if made == 1 else "suggestions"
        return FinishedNotice(
            f"{where}: {made} {noun}. Nothing changes until you accept them.",
            f"dw_{layer}_suggestions",
            uuid.UUID(str(params["workspace_id"])),
        )

    def run(self, params: Mapping[str, Any], ctx: JobContext) -> None:
        """The ``dw_generate`` job handler: the agent loop over the scoped tools, as the
        member who started it; its plan becomes the Layer's suggestions."""
        if self._tools is None:  # pragma: no cover - wiring
            raise RuntimeError("DW generation needs the assistant's tools.")
        workspace_id = uuid.UUID(str(params["workspace_id"]))
        layer = str(params["layer"])
        table = params.get("table")
        user = self._users(uuid.UUID(str(params["user_id"])))
        if user is None or not user.is_active:
            raise RuntimeError("The member who started this job can no longer sign in.")
        try:
            self._authorize(user, workspace_id)
            blocked = self._blocked(workspace_id, layer)
            if blocked is not None:
                raise _unavailable(blocked)
            gateway = self._roles.gateway_for_role(
                "agent", workspace_id=workspace_id, user_id=user.id
            )
        except ApiError as exc:
            raise RuntimeError(exc.message) from exc
        bound = self._tools.bind(user, workspace_id, self._ai.policy(workspace_id), job=True)
        tools = ScopedDwTools(
            bound,
            generation=self._generation,
            kpis=self._kpis,
            user=user,
            workspace_id=workspace_id,
            layer=layer,
            table=str(table) if table else None,
            link_suggestions=self._link_suggestions,
        )
        task = (
            TABLE_TASK.format(table=table) if table else CORE_TASK if layer == "core" else MART_TASK
        )
        ctx.log(f"Started: {table or LAYER_LABELS[layer] + ' layer'}.")
        finished = Finished("completed", "", [], 0, 0)
        calls = 0
        try:
            for event in run_agent(
                gateway,
                tools,
                system=SYSTEM_PROMPT + JOB_PROMPT + today_line(),
                history=[Message("user", task)],
                max_tool_calls=self._cap,
                is_cancelled=lambda: ctx.cancelled,
                timer=self._timer,
                delta_poll_seconds=STOP_POLL_SECONDS,
            ):
                if isinstance(event, ToolFinished):
                    calls += 1
                    ctx.log(f"{event.call.name} {event.call.status}")
                    if event.call.name == GENERATE and tools.last_result:
                        ctx.log(f"{GENERATE}: {tools.last_result}")
                        tools.last_result = ""
                    ctx.progress(min(95, calls * 100 // self._cap))
                elif isinstance(event, Finished):
                    finished = event
                    break
        except ApiError as exc:
            finished = Finished("failed", "", [], 0, 0, exc.code, exc.message)
        if finished.status == "cancelled":
            raise JobCancelledError
        if finished.status == "failed":
            if tools.plan is None:
                raise RuntimeError(
                    redact_text(finished.error_message or "The assistant could not finish.")
                )
            error = redact_text(finished.error_message or "The assistant could not finish.")
            ctx.log(
                f"The AI stopped early ({error}); kept the last design it sent without problems."
            )
        if tools.plan is None:
            raise RuntimeError("The AI ended without a design that DAWAM could check.")
        ids = self._suggestions.replace(workspace_id, tools.plan, layer=layer, job_id=ctx.job_id)
        ctx.log(f"Done: {len(ids)} suggestions.")
        ctx.set_result({"suggestions": len(ids), "layer": layer, "table": table})
