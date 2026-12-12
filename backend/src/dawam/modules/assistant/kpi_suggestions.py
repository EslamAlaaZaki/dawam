"""AI KPI suggestions for one Source System or, cross-system, for the Data Warehouse, as a
background job (spec §6.13, story 75).

An owner or editor clicks **Suggest KPIs** on a Source System's KPIs page (``start``): a
``kpi_suggest`` job (``run`` is its handler) runs the agent loop as that member with a scope
the server pins. The model gets lookup tools for that system only (its Source Schema,
profiles, relationships and documents; ``system_id`` is filled in by the job and is not an
argument it can set) and ``suggest_kpis`` for that system. The task lists the system's tables
and every KPI documented under it in every review state, so it suggests only different ones.
``KpiService.suggest`` drops a suggestion the data can't compute (it names the columns its
formula reads; one that is not there or holds no data drops it, with the reason, #703) and
skips a name already there. The model may send corrected versions of the dropped ones up to
``MAX_FIX_ROUNDS`` times; the job reports what was created, what stayed dropped (and why) and
what was skipped as its result. Suggesting nothing is a normal outcome. One job per Source
System runs at a time.

**Suggest cross-system KPIs** on the Data Warehouse's KPIs page (``start_dw``) runs the same
job at Data Warehouse scope, pinned by the server too: ``suggest_kpis`` creates the KPIs under
the Data Warehouse (no ``system_id`` the model could set), while the lookups read any Source
System, so the model fetches a summary of each (tables, descriptions, classifications) and
their relationships itself. The task names the Source Systems, the DW model when it exists
and every KPI in the Workspace in every review state. It starts only once the Workspace has
two or more Source Systems or a DW model (``KpiService.cross_system_readiness``); a suggestion
whose tables come from one Source System only is dropped. One such job runs per Workspace.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.auth import User
from dawam.modules.jobs import PRIORITY_NORMAL, Job, JobCancelledError, JobContext
from dawam.modules.kpis import CrossSystemReadiness
from dawam.modules.llm import Message, RoleService, ToolSpec, WorkspaceAiService
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.errors import ApiError
from dawam.platform.pii_validators import redact_text

from .internal.agent import Finished, ToolFinished, ToolOutcome, call_line, run_agent
from .internal.prompt import SYSTEM_PROMPT, quote_data, today_line
from .internal.tools import (
    CROSS_SYSTEM_KPI_RULES,
    KPI_SUGGESTION_RULES,
    KPIS_IN_TASK,
    ToolRegistry,
)

KPI_SUGGEST_JOB = "kpi_suggest"
MAX_TOOL_CALLS = 60
"""A per-system suggestion job reads a few tables and suggests once: below a job cap."""
DW_MAX_TOOL_CALLS = 80
"""A cross-system job reads several systems and their profiles first, so it gets more."""
MAX_LISTED_TABLES = 300
"""Tables named in the task; the model finds the others with ``search_workspace``."""
ACTIVE = ("queued", "running", "paused")
STOP_POLL_SECONDS = 1.0

LOOKUPS = frozenset(
    {
        "search_workspace",
        "get_object",
        "get_profile",
        "get_relationships",
        "search_documents",
        "list_kpis",
        "find_columns",
        "get_kpi_coverage",
        "web_search",
        "web_fetch",
    }
)
DW_LOOKUPS = LOOKUPS | {"workspace_overview"}
"""At Data Warehouse scope: a summary of each Source System and its column profiles, for any
system (the model names it)."""
SUGGEST = "suggest_kpis"
MAX_FIX_ROUNDS = 2
"""Calls of ``suggest_kpis`` after the first that may correct dropped suggestions."""
DW_SCOPE = "data_warehouse"
"""The ``scope`` param of a Data Warehouse (cross-system) job."""

KPI_JOB_PROMPT = """\


Background job, KPI suggestions:
- You suggest KPIs for one Source System, named in the task. Your tools read that system \
only, and suggest_kpis documents KPIs under it.
- Read what you need (tables, columns, relationships, documents), and the profiles of all the \
tables you need in one get_profile call, then call \
suggest_kpis once with your suggestions, each with a short rationale and every column its \
formula reads. Suggest a KPI only when those columns exist and hold data.
- Check list_kpis (also its rejected and suggested KPIs) and get_kpi_coverage so you do not \
suggest a near-duplicate of an existing or rejected KPI. find_columns finds the columns a \
formula needs by name or type. web_search and web_fetch, when offered, give industry KPI \
standards and definitions.
- If some are dropped, send corrected versions of those only (at most twice), or leave \
them out.
- If nothing new fits, do not call suggest_kpis: say so. That is a normal outcome.
- Finish with one short sentence.\
"""

DW_JOB_PROMPT = """\


Background job, cross-system KPI suggestions:
- You suggest KPIs for the Data Warehouse: only KPIs that need two or more Source Systems, \
or the DW model. suggest_kpis documents them under the Data Warehouse.
- Read a summary of each Source System named in the task (search_workspace with a system_id, and \
get_object for a table's description and classification; not every column) and the \
relationships within and between them (get_relationships; shared keys such as a customer id).
- When you need a Core or Mart table's column types or where a column comes from before \
writing formula_sql, read it with get_object (several ids in one call).
- Read the profiles of all the tables you need in one get_profile call per system, and \
compare a column only with values its profile shows, spelled and cased as there: \
never guess a value.
- Check list_kpis and get_kpi_coverage so you do not suggest a near-duplicate of an existing \
or rejected KPI; find_columns finds columns by name or type; web_search and web_fetch, when \
offered, give industry KPI standards.
- Then call suggest_kpis once with your suggestions, each with a short rationale and every \
column its formula reads (and formula_sql when the task shows a DW model). Suggest a KPI only \
when those columns exist and hold data.
- If some are dropped, send corrected versions of those only (at most twice), or leave \
them out.
- If nothing new fits, do not call suggest_kpis: say so. That is a normal outcome.
- Finish with one short sentence.\
"""


class ScopedKpiTools:
    """A job's bound tools narrowed to one Source System: only the lookups and
    ``suggest_kpis`` are offered, ``system_id`` is gone from their schemas and every call
    runs with the job's system. At Data Warehouse scope (``system_id`` ``None``) the lookups
    read any Source System and only ``suggest_kpis`` is pinned, to the Data Warehouse. What
    ``suggest_kpis`` created, dropped and skipped is counted: a suggestion dropped and then
    created in a fix round is not dropped. After ``MAX_FIX_ROUNDS`` fix rounds the tool
    answers that the run is complete."""

    def __init__(self, tools: Any, system_id: uuid.UUID | None) -> None:
        self._tools = tools
        self._system_id = system_id
        self._names = (LOOKUPS if system_id is not None else DW_LOOKUPS) | {SUGGEST}
        self.created = 0
        self.without_sql = 0
        self._dropped: dict[str, str] = {}  # name -> why, until a fix round creates it
        self._skipped: set[str] = set()
        self._made: set[str] = set()
        self._rounds = 0

    @property
    def dropped(self) -> int:
        return len(self._dropped)

    @property
    def skipped(self) -> int:
        return len(self._skipped)

    def why_dropped(self) -> dict[str, str]:
        """The suggestions that stayed dropped, and why."""
        return dict(self._dropped)

    def specs(self) -> Sequence[ToolSpec]:
        if self._system_id is None:
            return [
                _unscoped(s, keep_system=s.name != SUGGEST)
                if s.name in (SUGGEST, "get_object")
                else s
                for s in self._tools.specs()
                if s.name in self._names
            ]
        return [_unscoped(s) for s in self._tools.specs() if s.name in self._names]

    def is_read(self, name: str, arguments: dict[str, Any]) -> bool:
        return name in self._names and name != SUGGEST

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        if name not in self._names:
            return ToolOutcome(f"There is no tool called `{name}`.", "error")
        if name == SUGGEST and arguments.get("suggestions"):
            if self._rounds > MAX_FIX_ROUNDS:
                finished = {
                    "status": "finished",
                    "note": "This run's suggestions are complete: no more fix rounds. Finish "
                    "with one short sentence.",
                }
                return ToolOutcome(json.dumps(finished), "ok")
            self._rounds += 1
        if name == "get_object" and arguments.get("kind") == "kpi":
            return ToolOutcome(KPIS_IN_TASK, "error")
        if self._system_id is not None:
            pinned = {**arguments, "system_id": str(self._system_id)}
        elif name == SUGGEST:  # the Data Warehouse, whatever the model names
            pinned = {k: v for k, v in arguments.items() if k != "system_id"}
        else:
            pinned = arguments
        if name == "search_workspace" and self._system_id is not None:
            pinned = {**pinned, "kinds": ["source"]}  # this system's objects, nothing else
        if name == "get_object":  # a KPI is never read; one system's job reads source objects only
            scope = {"sources_only": True} if self._system_id is not None else {"no_kpis": True}
            pinned = {**pinned, **scope}
        outcome = self._tools.execute(name, pinned)  # as the member, authorised again
        if name == SUGGEST and outcome.status == "ok" and arguments.get("suggestions"):
            result = json.loads(outcome.content)
            made = [str(c.get("name", "")) for c in result.get("created", [])]
            self.created += len(made)
            self.without_sql += len(result.get("without_sql", []))
            self._made.update(made)
            for done in made:
                self._dropped.pop(done, None)
            for d in result.get("dropped", []):
                self._dropped[str(d.get("name", ""))] = str(d.get("reason", ""))
            # A name this run created, sent again, is not one that was there before.
            self._skipped.update(str(n) for n in result.get("skipped", []) if n not in self._made)
        return outcome


def _unscoped(spec: ToolSpec, *, keep_system: bool = False) -> ToolSpec:
    """The spec without ``system_id`` (the job sets it; ``keep_system``: the model chooses it,
    at Data Warehouse scope); ``get_object`` reads source objects only (a Source System's
    job), and ``suggest_kpis`` must be sent suggestions."""
    parameters = json.loads(json.dumps(spec.parameters))
    required = list(parameters.get("required", []))
    if not keep_system:
        parameters.get("properties", {}).pop("system_id", None)
        required = [r for r in required if r != "system_id"]
    if spec.name == "search_workspace" and not keep_system:
        parameters["properties"].pop("kinds", None)  # the job searches its own system only
    if spec.name == "get_object":
        kind = parameters["properties"]["kind"]
        parameters["properties"]["kind"] = {
            "enum": ["table", "column", "routine"],
            "type": "string",
            "description": kind.get("description", ""),
        }
    if spec.name == SUGGEST:
        required.append("suggestions")
    if required:
        parameters["required"] = required
    else:
        parameters.pop("required", None)
    return ToolSpec(spec.name, spec.description, parameters)


class KpiSuggestionJobs:
    """Starts, reads and runs ``kpi_suggest`` jobs. Every method that acts for a user
    authorizes through the workspaces module's policy."""

    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        roles: RoleService,
        ai: WorkspaceAiService,
        tools: ToolRegistry,
        users: Callable[[uuid.UUID], User | None],
        timer: Callable[[], float] = time.monotonic,
        max_tool_calls: int | None = None,
    ) -> None:
        self._engine = engine
        self._workspaces = workspaces
        self._roles = roles
        self._ai = ai
        self._tools = tools
        self._services = tools.services
        self._users = users
        self._timer = timer
        self._cap = max_tool_calls  # ``None``: the scope's own cap

    def start(self, user: User, workspace_id: uuid.UUID, system_id: uuid.UUID) -> Job:
        """Queue a job that suggests KPIs for one Source System (owners and editors who may
        ask the assistant). 404 if the system is not in the Workspace; 409
        ``kpi_suggestions_running`` while one runs for it already."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        self._workspaces.authorize(user, Action.ASK_ASSISTANT, workspace_id)
        system = self._services.systems.get(user, workspace_id, system_id)
        return self._submit(
            user,
            workspace_id,
            {"source_system_id": str(system_id)},
            title=f"Suggest KPIs: {system.name}",
            running="KPIs are already being suggested for this Source System.",
        )

    def start_dw(self, user: User, workspace_id: uuid.UUID) -> Job:
        """Queue a job that suggests cross-system KPIs for the Data Warehouse (owners and
        editors who may ask the assistant). 409 ``kpi_suggestions_unavailable`` unless the
        Workspace has two or more Source Systems or a DW model; 409
        ``kpi_suggestions_running`` while one runs already."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        self._workspaces.authorize(user, Action.ASK_ASSISTANT, workspace_id)
        readiness = self._services.kpis.cross_system_readiness(user, workspace_id)
        if not readiness.ready:
            raise ApiError(
                409,
                "kpi_suggestions_unavailable",
                "Cross-system KPIs need at least two Source Systems or a Data Warehouse model.",
                {"source_systems": readiness.source_systems, "dw_model": readiness.dw_model},
            )
        return self._submit(
            user,
            workspace_id,
            {"scope": DW_SCOPE},
            title="Suggest cross-system KPIs",
            running="Cross-system KPIs are already being suggested for the Data Warehouse.",
        )

    def _submit(
        self,
        user: User,
        workspace_id: uuid.UUID,
        scope: Mapping[str, str],
        *,
        title: str,
        running: str,
    ) -> Job:
        jobs = self._services.jobs
        with Session(self._engine) as db, db.begin():
            # One job per scope: two clicks at once queue one job.
            key = f"kpi_suggest:{workspace_id}:{json.dumps(dict(scope), sort_keys=True)}"
            db.execute(sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtextextended(key, 0))))
            current = jobs.latest(workspace_id, KPI_SUGGEST_JOB, scope, db=db)
            if current is not None and current.status in ACTIVE:
                raise ApiError(409, "kpi_suggestions_running", running, {"job_id": str(current.id)})
            return jobs.submit(
                workspace_id,
                KPI_SUGGEST_JOB,
                {**scope, "workspace_id": str(workspace_id), "user_id": str(user.id)},
                title=title,
                created_by=user.id,
                priority=PRIORITY_NORMAL,
                db=db,
            )

    def latest(self, user: User, workspace_id: uuid.UUID, system_id: uuid.UUID) -> Job | None:
        """The newest suggestion job of a Source System (owners and editors), or ``None``."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        self._services.systems.get(user, workspace_id, system_id)
        return self._services.jobs.latest(
            workspace_id, KPI_SUGGEST_JOB, {"source_system_id": str(system_id)}
        )

    def latest_dw(
        self, user: User, workspace_id: uuid.UUID
    ) -> tuple[Job | None, CrossSystemReadiness]:
        """The newest cross-system suggestion job (owners and editors), or ``None``, and
        whether one may start."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        readiness = self._services.kpis.cross_system_readiness(user, workspace_id)
        job = self._services.jobs.latest(workspace_id, KPI_SUGGEST_JOB, {"scope": DW_SCOPE})
        return job, readiness

    # -- the job ------------------------------------------------------------------------

    def run(self, params: Mapping[str, Any], ctx: JobContext) -> None:
        """The ``kpi_suggest`` job handler: the agent loop over the scoped tools, as the
        member who started it. Its result counts what was created, dropped and skipped."""
        workspace_id = uuid.UUID(str(params["workspace_id"]))
        dw = params.get("scope") == DW_SCOPE
        system_id = None if dw else uuid.UUID(str(params["source_system_id"]))
        user = self._users(uuid.UUID(str(params["user_id"])))
        if user is None or not user.is_active:
            raise RuntimeError("The member who started this job can no longer sign in.")
        try:
            self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
            self._workspaces.authorize(user, Action.ASK_ASSISTANT, workspace_id)
            if system_id is None:
                task, prompt = self._dw_task(user, workspace_id, ctx), DW_JOB_PROMPT
            else:
                task, prompt = self._system_task(user, workspace_id, system_id, ctx), KPI_JOB_PROMPT
            gateway = self._roles.gateway_for_role(
                "agent", workspace_id=workspace_id, user_id=user.id
            )
        except ApiError as exc:
            raise RuntimeError(exc.message) from exc
        bound = self._tools.bind(
            user, workspace_id, self._ai.policy(workspace_id), job=True, web=True
        )
        tools = ScopedKpiTools(bound, system_id)
        finished = Finished("completed", "", [], 0, 0)
        calls = 0
        cap = self._cap or (DW_MAX_TOOL_CALLS if dw else MAX_TOOL_CALLS)
        try:
            for event in run_agent(
                gateway,
                tools,
                system=SYSTEM_PROMPT + prompt + today_line(),
                history=[Message("user", task)],
                max_tool_calls=cap,
                is_cancelled=lambda: ctx.cancelled,
                timer=self._timer,
                delta_poll_seconds=STOP_POLL_SECONDS,
            ):
                if isinstance(event, ToolFinished):
                    calls += 1
                    ctx.log(call_line(event.call))
                    ctx.progress(min(95, calls * 100 // cap))
                elif isinstance(event, Finished):
                    finished = event
                    break
        except ApiError as exc:
            finished = Finished("failed", "", [], 0, 0, exc.code, exc.message)
        if finished.status == "cancelled":
            raise JobCancelledError
        if finished.status == "failed":
            raise RuntimeError(
                redact_text(finished.error_message or "The assistant could not finish.")
            )
        for kpi, why in tools.why_dropped().items():
            ctx.log(f"Dropped {kpi}: {why}")
        ctx.log(
            f"Done: {tools.created} suggested, {tools.dropped} dropped (the data can't compute "
            f"them), {tools.skipped} skipped (names already there)"
            + (f", {tools.without_sql} without SQL." if tools.without_sql else ".")
        )
        ctx.set_result(
            {
                "created": tools.created,
                "dropped": tools.dropped,
                "skipped": tools.skipped,
                "without_sql": tools.without_sql,
            }
        )

    def _system_task(
        self, user: User, workspace_id: uuid.UUID, system_id: uuid.UUID, ctx: JobContext
    ) -> str:
        system = self._services.systems.get(user, workspace_id, system_id)
        existing = self._services.kpis.every_state(user, workspace_id, system_id)
        tables = self._tables(user, workspace_id, system_id)
        ctx.log(f"Started: {len(tables)} tables, {len(existing)} KPIs already documented.")
        return _task(system.name, tables, existing)

    def _dw_task(self, user: User, workspace_id: uuid.UUID, ctx: JobContext) -> str:
        """The cross-system task; refused (as an ``ApiError``) when the Workspace no longer
        has two Source Systems or a DW model."""
        readiness = self._services.kpis.cross_system_readiness(user, workspace_id)
        if not readiness.ready:
            raise ApiError(
                409,
                "kpi_suggestions_unavailable",
                "Couldn't suggest KPIs: the Workspace no longer has two Source Systems or a "
                "Data Warehouse model.",
            )
        systems = self._services.systems.list(user, workspace_id, limit=MAX_LISTED_TABLES).items
        existing = self._services.kpis.every_state(user, workspace_id, None, workspace_wide=True)
        schema = (
            self._services.kpis.link_candidates(user, workspace_id).schema
            if readiness.dw_model
            else None
        )
        ctx.log(
            f"Started: {len(systems)} Source Systems, "
            f"{'a' if schema is not None else 'no'} DW model, {len(existing)} KPIs in the "
            "Workspace."
        )
        return _dw_task(systems, schema, existing)

    def _tables(self, user: User, workspace_id: uuid.UUID, system_id: uuid.UUID) -> list[str]:
        """The system's present tables as ``schema.table``; none before its first Snapshot."""
        try:
            content = self._services.snapshots.source_schema(user, workspace_id, system_id)
        except ApiError:
            return []
        return sorted(f"{t.db_schema}.{t.name}" for t in content.content.tables)


def _kpi_lines(existing: Sequence[Any]) -> str:
    return (
        "\n".join(
            f"- [{k.review_state}] {k.name}" + (f": {k.definition}" if k.definition else "")
            for k in existing
        )
        or "(none yet)"
    )


def _task(system: str, tables: Sequence[str], existing: Sequence[Any]) -> str:
    """The member's message to the job's model: the scope, its tables and every KPI already
    documented under it, quoted as data."""
    listed = "\n".join(tables[:MAX_LISTED_TABLES]) or "(no Snapshot yet)"
    if len(tables) > MAX_LISTED_TABLES:
        more = len(tables) - MAX_LISTED_TABLES
        listed += f"\n... and {more} more: find them with search_workspace."
    return (
        "Suggest KPIs for the Source System named below, from its own data only.\n\n"
        + quote_data("source system", system)
        + "\n\nIts tables (schema.table):\n"
        + quote_data("source tables", listed)
        + "\n\nKPIs already documented under it, in every review state (live, suggested, "
        "accepted, rejected):\n"
        + quote_data("existing KPIs", _kpi_lines(existing))
        + "\n\n"
        + KPI_SUGGESTION_RULES
    )


def _dw_task(systems: Sequence[Any], schema: Any, existing: Sequence[Any]) -> str:
    """The member's message to a cross-system job's model: the Source Systems (to read with
    the lookups), the DW model when it exists and every KPI in the Workspace, quoted as data."""
    listed = "\n".join(f"{s.code} (id {s.id}): {s.name}" for s in systems)
    if schema is None:
        model = "(no DW model yet: suggest KPIs in words only, without formula_sql)"
    else:
        model = "\n".join(
            f"{schema.layer_schemas.get(t.layer, t.layer)}.{t.name} ({t.kind}): "
            + ", ".join(f"{c.name} [{c.role}]" for c in t.columns)
            for t in schema.tables[:MAX_LISTED_TABLES]
        )
    return (
        "Suggest cross-system KPIs for the Data Warehouse.\n\n"
        "The Source Systems (System Code, id and name); read a summary of each and the "
        "relationships between them with your tools:\n"
        + quote_data("source systems", listed)
        + "\n\nThe DW model (Core and Mart tables with their columns"
        + ("" if schema is None else f"; formula_sql is {schema.platform} SQL")
        + "):\n"
        + quote_data("dw model", model)
        + "\n\nEvery KPI in the Workspace, under any Source System or the Data Warehouse, in "
        "every review state (live, suggested, accepted, rejected):\n"
        + quote_data("existing KPIs", _kpi_lines(existing))
        + "\n\n"
        + CROSS_SYSTEM_KPI_RULES
    )
