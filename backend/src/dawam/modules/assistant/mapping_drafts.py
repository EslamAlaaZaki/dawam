"""Mapping drafts as a background job, one per Layer (spec §6.9 "AI generation", story 101).

An owner or editor presses **Draft Core mappings** on Core > Mappings, or **Draft Mart
mappings** on Mart > Mappings (``start``); **Redraft mappings** in an open table's menu runs
the same job for that table only (``start`` with ``tables``). The Assistant's
``draft_core_mappings`` and ``draft_mart_mappings`` start the same jobs, with the same checks,
for the whole Layer or a list of its tables. A ``mapping_draft`` job (``run`` is its handler)
runs the agent loop as that member: the model reads the inputs a few tables at a time with
``draft_mappings`` (``tables``), looks up what helps, then sends those tables' mappings in
``drafts``; ``MappingDraftService.plan`` checks them as a save would. The branch is the unit of
a skip (#702): valid branches are kept, an invalid one is skipped whole with what depends on
it, and the model gets at most ``MAX_FIX_ROUNDS`` fix rounds per table, each sending back only
the skipped ones. When the job ends, the drafts are stored as suggestions
(``MappingSuggestionService.replace``) for the member to accept or reject in Mappings >
Suggested, and what stayed skipped as the Layer's skipped actions
(``SkippedActionService.replace``). Nothing changes until then.

One run per Layer at a time, a table run included: a second start is refused (409
``mapping_draft_running``). Mart does not wait for Core's mappings.
"""

from __future__ import annotations

import dataclasses
import json
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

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
from dawam.modules.llm import Message, RoleService, ToolSpec, WorkspaceAiService
from dawam.modules.warehouse import (
    MAX_MAPPING_DRAFT_INPUT_TABLES,
    DraftBranch,
    DraftColumn,
    DraftNote,
    DraftTable,
    MappingDraftPlan,
    MappingDraftService,
    MappingSuggestionService,
    PlannedTable,
    SkippedAction,
    SkippedActionService,
)
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.errors import ApiError
from dawam.platform.pii_validators import redact_text

from .dw_generation import outcome_text
from .internal.agent import Finished, ToolFinished, ToolOutcome, call_line, run_agent
from .internal.prompt import SYSTEM_PROMPT, today_line
from .internal.tools import ToolRegistry, _drop_titles, _json

MAPPING_DRAFT_JOB = "mapping_draft"
LAYER_LABELS = {"core": "Core", "mart": "Mart"}
MAX_TOOL_CALLS = 100
MAX_FIX_ROUNDS = 2
DRAFTED_TWICE = "Drafted twice in one answer; send it once."
NO_NAME = "(no table name)"
STOP_POLL_SECONDS = 1.0
DRAFT = "draft_mappings"
LOOKUPS = frozenset(
    {
        "search_workspace",
        "get_object",
        "get_relationships",
        "search_documents",
        "list_kpis",
        "get_profile",
        "compare_objects",
        "find_columns",
        "get_checks",
        "run_validation",
    }
)

MAPPING_DRAFT_NOTE = (
    "Draft each target table as one or more branches (a table fed by several staging tables or "
    "systems has one branch for each; branches are combined with UNION ALL). A branch names "
    "its `driving_input` (a table of the Layer below: staging for Core, Core for Mart), its "
    "`joins` and `filters` (SQL parts in the target platform's dialect) and, for an aggregate "
    "table, `group_by`. Map each column in `columns` with a plain-language `rule_text` and, for "
    "direct, derived or constant, a `sql_expression` in the dialect, writing every input as "
    "table.column of the Layer below. `direct` is one column; `constant` reads none. A Core "
    "fact's foreign key (role fk) is a `lookup` with the staging natural-key columns of its "
    "dimension (and the as-of date for an SCD2 one) as `staging_table.column`; give no SQL. "
    "Use `not_in_branch` for a column a branch cannot supply (it becomes NULL). Skip surrogate "
    "keys and SCD or audit columns: DAWAM maps them. A table fed by two or more branches also "
    "gets its `integration_rule` (how the branches combine, in plain words) and `match_keys` "
    "(its columns that identify one row across them). Reuse an existing branch's name to fill "
    "its unmapped columns (a branch's `unmapped` lists columns it doesn't map yet: send that "
    "branch again with them, or `not_in_branch`); keep a mapping that is right as it is "
    "(`mapped` shows it): a different value is suggested as a change, and a member's edit is "
    "never overwritten unless they accept. A branch that leaves a column unmapped is skipped. "
    "A table that is mapped right as it is: send it with `branches: []` (no changes)."
)

JOB_PROMPT = """\


Background job, mapping drafts:
- You draft the mappings of the Data Warehouse tables named in the task.
- Call draft_mappings with `tables` (at most 10 at a time) to read their inputs. Look up \
source tables, relationships or documents with your other tools where that helps.
- Then call draft_mappings with `drafts` for the tables you read. DAWAM keeps the valid \
branches and skips an invalid one whole (one bad column skips its branch), with the table \
rule that depends on it. If it lists skipped ones, send each such table again with corrected \
versions of the skipped branches (and rule) only; the kept ones stay kept. At most twice per \
table. Leave out what you can't fix: a table sent with `branches: []` then withdraws them.
- A branch of an existing name that leaves a column unmapped is skipped: map it, or use \
not_in_branch.
- Read get_profile (key uniqueness, nulls) to pick joins and lookups, compare_objects to \
see a source table against its target, and get_checks for the Traceability and mapping \
failures of a table. When you have drafted every table, DAWAM runs run_validation on them \
and sends back the errors: redraft only those tables, at most twice.
- Your drafts are not applied: the member accepts or rejects each change they make.
- Finish with one short sentence.\
"""


class _DraftLookup(BaseModel):
    nk_inputs: list[str] = Field(
        min_length=1,
        max_length=10,
        description="The dimension's natural-key staging columns, as `staging_table.column`.",
    )
    as_of_input: str | None = Field(
        default=None,
        max_length=300,
        description="SCD2: the date column, as `staging_table.column`.",
    )


class _DraftColumn(BaseModel):
    column: str = Field(min_length=1, max_length=128, description="The target column's name.")
    mapping_type: Literal["direct", "derived", "constant", "lookup", "not_in_branch"]
    sql_expression: str = Field(default="", max_length=20000)
    rule_text: str = Field(default="", max_length=4000)
    lookup: _DraftLookup | None = None


class _DraftBranch(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    driving_input: str = Field(min_length=1, max_length=500)
    joins: str = Field(default="", max_length=20000)
    filters: str = Field(default="", max_length=20000)
    group_by: str | None = Field(default=None, max_length=20000)
    having: str | None = Field(default=None, max_length=20000)
    columns: list[_DraftColumn] = Field(default_factory=list, max_length=300)


class _DraftTableMappings(BaseModel):
    table: str = Field(min_length=1, max_length=300, description="`name` or `layer.name`.")
    branches: list[_DraftBranch] = Field(
        max_length=20,
        description="Empty: no changes (a table mapped right), or in a fix round withdraws "
        "the skipped branches.",
    )
    integration_rule: str | None = Field(
        default=None,
        max_length=4000,
        description="Two or more branches only: how they combine into one row per key.",
    )
    match_keys: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="Two or more branches only: the columns that identify one row.",
    )


class _JobDraftSpec(BaseModel):
    tables: list[str] | None = Field(
        default=None,
        max_length=MAX_MAPPING_DRAFT_INPUT_TABLES,
        description="Read the inputs of these tables of the run (at most 10).",
    )
    drafts: list[_DraftTableMappings] | None = Field(
        default=None,
        max_length=MAX_MAPPING_DRAFT_INPUT_TABLES,
        description="The mappings of tables you read. In a fix round: only the skipped "
        "branches (and rule) of a table.",
    )


class _JobDraft(BaseModel):
    """What the tool takes: each draft is read on its own, so one malformed field skips
    only what it belongs to."""

    tables: list[str] | None = Field(default=None, max_length=MAX_MAPPING_DRAFT_INPUT_TABLES)
    drafts: list[Any] | None = Field(default=None, max_length=MAX_MAPPING_DRAFT_INPUT_TABLES)


class _DraftHead(BaseModel):
    table: str = Field(min_length=1, max_length=300)
    branches: list[Any] = Field(default_factory=list, max_length=20)
    integration_rule: Any = None
    match_keys: Any = None


class _DraftRule(BaseModel):
    integration_rule: str | None = Field(default=None, max_length=4000)
    match_keys: list[str] = Field(default_factory=list, max_length=20)


def _malformed(exc: ValidationError) -> str:
    return (
        "Malformed: "
        + "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'value'}: {e['msg']}" for e in exc.errors()
        )[:300]
    )


def _branch_of(raw: Any) -> DraftBranch | tuple[str, str]:
    """The model's branch as DAWAM checks it, or ``(name, why)`` when it can't be read."""
    name = str(raw.get("name") or "?")[:200] if isinstance(raw, Mapping) else "?"
    try:
        branch = _DraftBranch.model_validate(raw)
        return DraftBranch(
            **branch.model_dump(exclude={"columns"}),
            columns=[
                DraftColumn(
                    **column.model_dump(exclude={"lookup"}),
                    lookup=column.lookup.model_dump() if column.lookup else None,
                )
                for column in branch.columns
            ],
        )
    except ValidationError as exc:
        return name, _malformed(exc)
    except Exception as exc:  # a field DAWAM could not read
        return name, f"Malformed: {type(exc).__name__}."


@dataclass
class _Answer:
    """One table's answer in one call, read field by field."""

    branches: list[DraftBranch]
    unreadable: list[tuple[str, str]]
    rule: tuple[str | None, list[str]] | None
    rule_unreadable: str | None

    @property
    def empty(self) -> bool:
        return not (self.branches or self.unreadable or self.rule or self.rule_unreadable)


def _answer(head: _DraftHead) -> _Answer:
    branches: list[DraftBranch] = []
    unreadable: list[tuple[str, str]] = []
    for raw in head.branches:
        read = _branch_of(raw)
        if isinstance(read, DraftBranch):
            branches.append(read)
        else:
            unreadable.append(read)
    rule: tuple[str | None, list[str]] | None = None
    rule_unreadable = None
    if head.integration_rule is not None or head.match_keys is not None:
        try:
            r = _DraftRule.model_validate(
                {"integration_rule": head.integration_rule, "match_keys": head.match_keys or []}
            )
            if (r.integration_rule or "").strip() or r.match_keys:
                rule = (r.integration_rule, list(r.match_keys))
        except ValidationError as exc:
            rule_unreadable = _malformed(exc)
    return _Answer(branches, unreadable, rule, rule_unreadable)


@dataclass
class _TableState:
    """A table of the run: what is kept of its answers, and its fix rounds."""

    branches: list[DraftBranch] = dataclasses.field(default_factory=list)
    rule: tuple[str | None, list[str]] | None = None
    waiting_rule: tuple[str | None, list[str]] | None = None
    """A rule skipped only because a branch it combines was: sent again with the fix."""
    planned: PlannedTable | None = None
    notes: list[DraftNote] = dataclasses.field(default_factory=list)
    skips: list[SkippedAction] = dataclasses.field(default_factory=list)
    rounds: int = 0
    done: bool = False


def _spec() -> ToolSpec:
    schema = _JobDraftSpec.model_json_schema()
    _drop_titles(schema)
    return ToolSpec(
        DRAFT,
        "Read the inputs of some of this run's tables (`tables`), then send their mappings "
        "(`drafts`): DAWAM checks them and lists any problem to fix. Nothing is applied: the "
        "member reviews each change.",
        schema,
    )


@dataclass(frozen=True)
class MappingDraftStatus:
    job: Job | None
    blocked: str | None
    """Why a run may not start: ``not_set_up``, ``no_model`` or ``no_tables``."""


def _unavailable(reason: str, layer: str) -> ApiError:
    messages = {
        "not_set_up": "The Data Warehouse has not been set up yet.",
        "no_model": "This Workspace has no agent model. An owner chooses it in the "
        "Workspace's AI settings.",
        "no_tables": f"Generate and accept the {LAYER_LABELS[layer]} layer first: it has no "
        "table to map.",
    }
    return ApiError(409, "mapping_draft_unavailable", messages[reason], {"reason": reason})


def fix_task(layer: str, failing: Mapping[str, Sequence[str]]) -> str:
    """The message of a self-check fix round: the errors validation found in the drafted tables."""
    found = "; ".join(f"{t}: {' / '.join(m[:3])}"[:400] for t, m in failing.items())
    return (
        f"Validation found errors in these {LAYER_LABELS[layer]} tables: {found}. Read their "
        "inputs again with draft_mappings (`tables`), then send corrected drafts of them."
    )


class ScopedMappingTools:
    """A job's bound tools narrowed to the lookups and this run's ``draft_mappings``, whose
    tables the job pins. Per table, the valid branches (and rule) of every answer are kept
    and checked together; the skipped ones go back to the model for at most
    ``MAX_FIX_ROUNDS`` fix rounds (each sends only them), fewer when a round skips nothing or
    the same as the last. An empty fix answer withdraws them."""

    def __init__(
        self,
        tools: Any,
        *,
        drafts: MappingDraftService,
        user: User,
        workspace_id: uuid.UUID,
        tables: Sequence[str],
        on_drafted: Callable[[int, int], None] = lambda done, total: None,
    ) -> None:
        self._tools = tools
        self._drafts = drafts
        self._user = user
        self._workspace_id = workspace_id
        self._tables = list(tables)
        self._allowed = {t.lower() for t in tables}
        self._on_drafted = on_drafted
        self._state: dict[str, _TableState] = {}  # by the run's `layer.name`
        # The state of a table sent back after validation, until its new draft replaces it.
        self._before: dict[str, _TableState] = {}
        # Drafts DAWAM could not tie to a drafted table: a malformed head (cleared once its
        # table, or for one without a name any table, is drafted), or no table of this run.
        self._stray: dict[str, SkippedAction] = {}
        self.last_result = ""  # the job log's line for the last draft the model sent

    @property
    def planned(self) -> dict[uuid.UUID, PlannedTable]:
        """The tables answered so far, with what of them is kept; a table whose answer left
        it with gaps (not fully mapped) is not drafted."""
        both = [*self._before.values(), *self._state.values()]
        return {s.planned.table_id: s.planned for s in both if s.planned}

    @property
    def notes(self) -> list[DraftNote]:
        return [n for s in self._state.values() for n in s.notes]

    @property
    def skips(self) -> list[SkippedAction]:
        """What stayed skipped: drafts of no table of the run, then each table's."""
        return [*self._stray.values(), *(k for s in self._state.values() for k in s.skips)]

    def failing(self) -> dict[str, list[str]]:
        """The validation errors of the run's tables, by table: the Data Warehouse's own
        check, as stored, for the tables this run drafted."""
        outcome = self._tools.execute("run_validation", {})
        if outcome.status != "ok":
            return {}
        errors: dict[str, list[str]] = {}
        for p in json.loads(outcome.content).get("problems", []):
            table = self._canonical(f"{p['layer']}.{p['table_name']}")
            if p.get("severity") == "error" and table is not None:
                errors.setdefault(table, []).append(p["message"])
        return errors

    def reopen(self, tables: Sequence[str]) -> None:
        """Let the model draft ``tables`` again from scratch; the old draft stays until a
        new one replaces it."""
        for table in tables:
            state = self._state.pop(table, None)
            if state is not None:
                self._before[table] = state

    def specs(self) -> Sequence[ToolSpec]:
        return [*(s for s in self._tools.specs() if s.name in LOOKUPS), _spec()]

    def is_read(self, name: str, arguments: dict[str, Any]) -> bool:
        if name == DRAFT:
            return arguments.get("drafts") is None
        return name in LOOKUPS

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        if name in LOOKUPS:
            return self._tools.execute(name, arguments)  # as the member, authorised again
        if name != DRAFT:
            return ToolOutcome(f"There is no tool called `{name}`.", "error")
        try:
            args = _JobDraft.model_validate(arguments)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or 'arguments'}: {e['msg']}"
                for e in exc.errors()
            )
            return ToolOutcome(f"Invalid arguments for `{name}`: {problems}", "error")
        try:
            return ToolOutcome(_json(self._draft(args)), "ok")
        except ApiError as exc:
            status = "refused" if exc.status_code in (401, 403) else "error"
            return ToolOutcome(f"{exc.code}: {exc.message}", status)

    def _ours(self, names: Sequence[str]) -> list[str]:
        """The names that are not tables of this run."""
        return [n for n in names if self._canonical(n) is None]

    def _canonical(self, name: str) -> str | None:
        """The run's ``layer.name`` for a name the model wrote, or None."""
        wanted = name.strip().lower()
        for table in self._tables:
            if wanted in (table.lower(), table.rpartition(".")[2].lower()):
                return table
        return None

    def _draft(self, args: _JobDraft) -> dict[str, Any]:
        if args.drafts is None:
            if not args.tables:
                return {
                    "tables": self._tables,
                    "drafted": sorted(p.name for p in self.planned.values()),
                    "note": "Call again with `tables` set to at most "
                    f"{MAX_MAPPING_DRAFT_INPUT_TABLES} of these to read their inputs.",
                }
            other = self._ours(args.tables)
            if other:
                raise ApiError(
                    422, "invalid_mapping_draft", f"Not tables of this run: {', '.join(other)}."
                )
            inputs = self._drafts.inputs(self._user, self._workspace_id, args.tables)
            inputs["note"] = MAPPING_DRAFT_NOTE
            return inputs
        return self._write(list(args.drafts))

    def _write(self, raws: list[Any]) -> dict[str, Any]:
        """One answer: each table's draft merged with what is kept of it, and checked."""
        answers: dict[str, list[_Answer]] = {}
        stray: list[SkippedAction] = []
        for raw in raws:
            try:
                head = _DraftHead.model_validate(raw)
            except ValidationError as exc:
                target = raw.get("table") if isinstance(raw, Mapping) else None
                name = str(target).strip()[:400] if isinstance(target, str) else ""
                stray.append(SkippedAction("table", name or NO_NAME, _malformed(exc)))
                continue
            table = self._canonical(head.table)
            if table is None:
                stray.append(SkippedAction("table", head.table[:400], "Not a table of this run."))
                continue
            answers.setdefault(table, []).append(_answer(head))
        finished: list[str] = []
        if not raws:  # an empty answer withdraws every skipped branch
            for state in self._state.values():
                if not state.done and state.skips:
                    _withdraw(state)
        for table, given in answers.items():
            state = self._state.setdefault(table, _TableState())
            if state.done:
                finished.append(table)
                continue
            if len(given) > 1:  # a contradiction, not a round
                state.skips = [SkippedAction("table", table, DRAFTED_TWICE)]
                continue
            self._round(table, state, given[0])
            if state.planned is not None:  # its malformed drafts of earlier answers
                for key, skip in list(self._stray.items()):
                    mine = skip.target == NO_NAME or self._canonical(skip.target) == table
                    if mine and skip.reason.startswith("Malformed"):
                        del self._stray[key]
        for skip in stray:  # after: only a later answer clears a malformed draft
            self._stray[f"{skip.target}|{skip.reason}"] = skip
        self._on_drafted(len(self.planned), len(self._tables))
        mine = [t for t in answers if t not in finished]
        skipped = [
            {"action": k.action, "target": k.target, "reason": k.reason}
            for k in [*stray, *(k for t in mine for k in self._state[t].skips)]
        ]
        fixing = [t for t in mine if not self._state[t].done]
        left = len(self._tables) - len(self.planned)
        self.last_result = (
            f"{len(mine)} tables checked, {len(self.planned)} of {len(self._tables)} drafted, "
            f"{len(skipped)} skipped"
        )
        out: dict[str, Any] = {"status": "collected", "drafted": len(self.planned), "left": left}
        if skipped:
            out["skipped"] = skipped
        notes = [dataclasses.asdict(n) for t in mine for n in self._state[t].notes]
        if notes:
            out["notes"] = notes
        if finished:
            out["finished"] = finished
        parts = [
            "When the job ends the kept branches become suggestions the member accepts or "
            "rejects; nothing has changed."
        ]
        if fixing:
            rounds = ", ".join(
                f"{t} (fix round {self._state[t].rounds} of {MAX_FIX_ROUNDS})" for t in fixing
            )
            parts.append(
                f"Send these tables again with corrected versions of the skipped branches "
                f"(and rule) only; the kept ones stay kept: {rounds}. Leave out what you can't "
                "fix: `branches: []` withdraws them."
            )
        if finished:
            parts.append("Finished tables are final; they were not changed.")
        if left:
            parts.append(f"{left} table(s) are still to draft.")
        elif not any(not s.done for s in self._state.values()):
            parts.append("Every table is drafted. Finish with one short sentence.")
        out["note"] = " ".join(parts)
        return out

    def _round(self, table: str, state: _TableState, answer: _Answer) -> None:
        """One round of a table: its answer merged with what is kept, checked, and whether
        the table is done (nothing skipped, the same skips again, or the last fix round)."""
        fix = state.rounds  # 0: the first answer
        state.rounds += 1
        before = {(k.action, k.target, k.reason) for k in state.skips}
        if fix > 0 and answer.empty:
            _withdraw(state)
            return
        skips: list[SkippedAction] = []
        kept = {b.name.strip().lower() for b in state.branches}
        # A kept branch sent again stays as it was kept.
        new = [b for b in answer.branches if b.name.strip().lower() not in kept]
        unreadable = [u for u in answer.unreadable if u[0].strip().lower() not in kept]
        rule = state.rule or answer.rule or state.waiting_rule
        draft = DraftTable(
            table,
            [*state.branches, *new],
            integration_rule=rule[0] if rule else None,
            match_keys=rule[1] if rule else (),
            unreadable=unreadable,
            rule_unreadable=None if state.rule else answer.rule_unreadable,
        )
        plan = self._drafts.plan(self._user, self._workspace_id, [draft])
        skips = list(plan.skipped)
        if plan.tables:
            planned = plan.tables[0]
            skips += planned.skipped
            # A table left with gaps (an empty answer while it isn't fully mapped) is
            # not drafted: what was kept of it before stays.
            if not any(k.action == "table" for k in planned.skipped):
                state.planned = planned
            state.notes = list(plan.notes)
            names = {str(b.values["name"]).strip().lower() for b in planned.branches}
            state.branches = [b for b in draft.branches if b.name.strip().lower() in names]
            state.rule = rule if planned.rule is not None else None
            state.waiting_rule = (
                rule
                if rule and any(k.action == "rule" and "Depends on" in k.reason for k in skips)
                else None
            )
        state.skips = skips
        same = {(k.action, k.target, k.reason) for k in state.skips} == before
        state.done = not state.skips or (fix > 0 and same) or fix >= MAX_FIX_ROUNDS


def _withdraw(state: _TableState) -> None:
    """An empty fix answer: the skipped branches and rule are withdrawn and the table is
    done. A gap of the table itself (not fully mapped) stays skipped."""
    state.skips = [k for k in state.skips if k.action == "table" and k.reason != DRAFTED_TWICE]
    state.done = True


class MappingDraftJobs:
    """Starts, reads and runs ``mapping_draft`` jobs. Every method that acts for a user
    authorizes through the workspaces module's policy."""

    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        roles: RoleService,
        ai: WorkspaceAiService,
        jobs: JobService,
        drafts: MappingDraftService,
        suggestions: MappingSuggestionService,
        users: Callable[[uuid.UUID], User | None],
        skips: SkippedActionService | None = None,
        tools: ToolRegistry | None = None,
        timer: Callable[[], float] = time.monotonic,
        max_tool_calls: int = MAX_TOOL_CALLS,
    ) -> None:
        """``tools``: the assistant's registry, needed only to run a job."""
        self._skips = skips
        self._engine = engine
        self._workspaces = workspaces
        self._roles = roles
        self._ai = ai
        self._jobs = jobs
        self._drafts = drafts
        self._suggestions = suggestions
        self._users = users
        self._tools = tools
        self._timer = timer
        self._cap = max_tool_calls

    def _authorize(self, user: User, workspace_id: uuid.UUID) -> None:
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        self._workspaces.authorize(user, Action.ASK_ASSISTANT, workspace_id)

    def _blocked(self, workspace_id: uuid.UUID, layer: str) -> str | None:
        readiness = self._suggestions.readiness(workspace_id, layer)
        if not readiness.set_up:
            return "not_set_up"
        try:
            self._roles.gateway_for_role("agent", workspace_id=workspace_id)
        except ApiError:
            return "no_model"
        if not readiness.has_tables:
            return "no_tables"
        return None

    def status(self, user: User, workspace_id: uuid.UUID, layer: str) -> MappingDraftStatus:
        """The Layer's newest run, and why a run may not start (owners and editors)."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        job = self._jobs.latest(workspace_id, MAPPING_DRAFT_JOB, {"layer": layer})
        return MappingDraftStatus(job, self._blocked(workspace_id, layer))

    def start(
        self,
        user: User,
        workspace_id: uuid.UUID,
        layer: str,
        tables: Sequence[str] | None = None,
    ) -> Job:
        """Queue a run of the whole Layer, or of ``tables`` of it (ids, names or
        ``layer.name``), for owners and editors who may ask the assistant. 409
        ``mapping_draft_unavailable`` (not set up, no agent model, no table in the Layer);
        409 ``mapping_draft_running`` while the Layer runs already; 422
        ``invalid_mapping_draft`` for a table that is not one of the Layer's."""
        self._authorize(user, workspace_id)
        blocked = self._blocked(workspace_id, layer)
        if blocked is not None:
            raise _unavailable(blocked, layer)
        label = LAYER_LABELS[layer]
        if tables:
            found = dict(self._drafts.resolve(user, workspace_id, list(tables)))
            names = list(found.values())
            other = [n for n in names if not n.startswith(f"{layer}.")]
            if other:
                raise ApiError(
                    422,
                    "invalid_mapping_draft",
                    f"Not {label} tables: {', '.join(other)}.",
                )
            title = (
                f"Draft the mappings of {names[0]}"
                if len(names) == 1
                else f"Draft the mappings of {len(names)} {label} tables"
            )
            extra: dict[str, Any] = {"tables": names, "table_ids": [str(i) for i in found]}
        else:
            self._drafts.resolve(user, workspace_id, layer=layer)
            title = f"Draft the {label} mappings"
            extra = {}
        return self._submit(user, workspace_id, layer, extra, title=title)

    def _submit(
        self,
        user: User,
        workspace_id: uuid.UUID,
        layer: str,
        extra: Mapping[str, Any],
        *,
        title: str,
    ) -> Job:
        with Session(self._engine) as db, db.begin():
            # One run per Layer: two clicks at once queue one job.
            key = f"mapping_draft:{workspace_id}:{layer}"
            db.execute(sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtextextended(key, 0))))
            current = self._jobs.latest(
                workspace_id, MAPPING_DRAFT_JOB, {"layer": layer}, db=db, active=True
            )
            if current is not None:
                raise ApiError(
                    409,
                    "mapping_draft_running",
                    f"A {LAYER_LABELS[layer]} mapping draft is already going.",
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
                MAPPING_DRAFT_JOB,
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
        """The finish notification: how many suggestions wait (and were skipped), linked to
        the Layer's Mappings > Suggested."""
        layer = str(params["layer"])
        made = int((result or {}).get("suggestions", 0))
        skipped = int((result or {}).get("skipped", 0))
        return FinishedNotice(
            f"{LAYER_LABELS[layer]} mappings: {outcome_text(made, skipped, [])} Nothing changes "
            "until you accept them.",
            f"mapping_{layer}_suggestions",
            uuid.UUID(str(params["workspace_id"])),
        )

    def run(self, params: Mapping[str, Any], ctx: JobContext) -> None:
        """The ``mapping_draft`` job handler: the agent loop over the scoped tools, as the
        member who started it; its drafts become the Layer's (or the tables') suggestions."""
        if self._tools is None:  # pragma: no cover - wiring
            raise RuntimeError("Mapping drafts need the assistant's tools.")
        workspace_id = uuid.UUID(str(params["workspace_id"]))
        layer = str(params["layer"])
        only = [str(t) for t in params.get("tables") or []]
        user = self._users(uuid.UUID(str(params["user_id"])))
        if user is None or not user.is_active:
            raise RuntimeError("The member who started this job can no longer sign in.")
        try:
            self._authorize(user, workspace_id)
            blocked = self._blocked(workspace_id, layer)
            if blocked is not None:
                raise _unavailable(blocked, layer)
            names = only or [n for _, n in self._drafts.resolve(user, workspace_id, layer=layer)]
            gateway = self._roles.gateway_for_role(
                "agent", workspace_id=workspace_id, user_id=user.id
            )
        except ApiError as exc:
            raise RuntimeError(exc.message) from exc

        def drafted(done: int, total: int) -> None:
            ctx.set_result({"done": done, "total": total})

        bound = self._tools.bind(user, workspace_id, self._ai.policy(workspace_id), job=True)
        tools = ScopedMappingTools(
            bound,
            drafts=self._drafts,
            user=user,
            workspace_id=workspace_id,
            tables=names,
            on_drafted=drafted,
        )
        ctx.set_result({"done": 0, "total": len(names)})
        task = (
            f"Draft the mappings of these {LAYER_LABELS[layer]} tables: {', '.join(names)}. "
            "Read their inputs with draft_mappings (`tables`, at most 10 at a time), then send "
            "their drafts. Repeat until every table is drafted."
        )
        ctx.log(f"Started: {', '.join(names)[:200]}.")
        finished = Finished("completed", "", [], 0, 0)
        calls = 0
        history = [Message("user", task)]
        failing: dict[str, list[str]] = {}
        fixes = 0
        try:
            while True:
                for event in run_agent(
                    gateway,
                    tools,
                    system=SYSTEM_PROMPT + JOB_PROMPT + today_line(),
                    history=history,
                    max_tool_calls=max(1, self._cap - calls),
                    is_cancelled=lambda: ctx.cancelled,
                    timer=self._timer,
                    delta_poll_seconds=STOP_POLL_SECONDS,
                ):
                    if isinstance(event, ToolFinished):
                        calls += 1
                        ctx.log(call_line(event.call))
                        if event.call.name == DRAFT and tools.last_result:
                            ctx.log(f"{DRAFT}: {tools.last_result}")
                            tools.last_result = ""
                        ctx.progress(min(95, calls * 100 // self._cap))
                    elif isinstance(event, Finished):
                        finished = event
                        break
                if finished.status != "completed" or not tools.planned or calls >= self._cap:
                    break
                # Self-check: the errors of the drafted tables go back for a bounded fix round.
                failing = tools.failing()
                if not failing or fixes >= MAX_FIX_ROUNDS:
                    break
                fixes += 1
                ctx.log(f"Validation found errors in {', '.join(failing)}; fix round {fixes}.")
                tools.reopen(list(failing))
                history = [Message("user", fix_task(layer, failing))]
        except ApiError as exc:
            finished = Finished("failed", "", [], 0, 0, exc.code, exc.message)
        if finished.status == "cancelled":
            raise JobCancelledError
        if finished.status == "failed":
            error = redact_text(finished.error_message or "The assistant could not finish.")
            if not tools.planned and not tools.skips:
                raise RuntimeError(error)
            ctx.log(f"The AI stopped early ({error}); kept the branches it sent that passed.")
        if not tools.planned and not tools.skips:
            raise RuntimeError("The AI ended without a draft that DAWAM could check.")
        plan = MappingDraftPlan(list(tools.planned.values()), tools.notes)
        unsent = sorted(set(names) - {f"{p.layer}.{p.name}" for p in tools.planned.values()})
        if unsent:  # their columns stay unmapped
            ctx.log(f"Not drafted, columns still unmapped: {', '.join(unsent)[:200]}.")
        ids = self._suggestions.replace(
            workspace_id,
            plan,
            layer=layer,
            table_ids=[uuid.UUID(str(i)) for i in params.get("table_ids") or []] if only else None,
            job_id=ctx.job_id,
        )
        skips = tools.skips
        for skip in skips:
            ctx.log(f"Skipped {skip.action} {skip.target}: {skip.reason}"[:500])
        if self._skips is not None:  # a run that skips nothing clears the list
            if only:  # a table run leaves the other tables' skips as they are
                mine = {t.lower() for t in names}
                others = [
                    n
                    for _, n in self._drafts.resolve(user, workspace_id, layer=layer)
                    if n.lower() not in mine
                ]
                self._skips.replace_tables(workspace_id, "mapping", layer, others, skips)  # type: ignore[arg-type]
            else:
                self._skips.replace(workspace_id, "mapping", layer, skips)  # type: ignore[arg-type]
        outcome = outcome_text(len(ids), len(skips), [])
        if failing and finished.status == "completed":
            outcome += f" Still failing validation: {', '.join(failing)}."
        ctx.log(f"Done: {outcome}")
        ctx.set_result(
            {
                "suggestions": len(ids),
                "skipped": len(skips),
                "outcome": outcome,
                "failing": sorted(failing),
                "layer": layer,
                "tables": only or None,
                "done": len(tools.planned),
                "total": len(names),
            }
        )
