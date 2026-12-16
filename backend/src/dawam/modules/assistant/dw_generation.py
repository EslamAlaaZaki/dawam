"""DW generation as a background job, one per Layer (spec §6.9 "AI generation",
"Regeneration"; stories 88, 98, 98a).

An owner or editor presses **Generate Core layer** on Core > Model, or **Generate Mart layer**
on Mart > Model (``start``). The Assistant's ``generate_dw_schema`` starts the
same jobs, with the same checks. A ``dw_generate`` job (``run`` is its handler) runs the agent
loop as that member: the model reads the inputs with ``generate_dw_schema`` (no ``actions``),
looks up what helps, then sends only the changes, as ``actions`` naming objects by their
current name (#702). ``GenerationService.plan_actions`` keeps the valid ones and skips the
invalid ones with their dependents; the model gets at most ``MAX_FIX_ROUNDS`` fix rounds, each
with only the skipped actions (the first also lists the KPIs not covered). When the job ends,
the plan is stored as suggestions (``DwSuggestionService.replace``) for the member to accept or
reject in Model > Suggested, and what stayed skipped as the Layer's skipped actions
(``SkippedActionService.replace``). Nothing in the model changes until then. A job that fails
after an answer keeps its valid actions.

A Core run writes Core suggestions only (and the built-in date dimension when a fact needs it
and there is none). A Mart run writes Mart suggestions only, reads the Core Layer as it is
(never pending Core suggestions) and is refused until Core has a fact. One run per Layer at
a time: a second start is refused (409
``dw_generation_running``).
"""

from __future__ import annotations

import dataclasses
import json
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal, get_args

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field, ValidationError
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
    GENERATION_ACTIONS,
    DesignAction,
    DwSuggestionService,
    GeneratedColumn,
    GeneratedIndex,
    GeneratedTable,
    GenerationPlan,
    GenerationService,
    KpiHint,
    SkippedAction,
    SkippedActionService,
    has_indexes,
)
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.errors import ApiError
from dawam.platform.pii_validators import redact_text

from .internal.agent import Finished, ToolFinished, ToolOutcome, call_line, run_agent
from .internal.prompt import SYSTEM_PROMPT, today_line
from .internal.tools import (
    GENERATION_NOTE,
    INDEX_NOTE,
    ToolRegistry,
    _drop_titles,
    _GenIndex,
    _GenLookup,
    _json,
)

DW_GENERATE_JOB = "dw_generate"
LAYER_LABELS = {"core": "Core", "mart": "Mart"}
MAX_TOOL_CALLS = 80
STOP_POLL_SECONDS = 1.0
GENERATE = "generate_dw_schema"
LOOKUPS = frozenset(
    {
        "search_workspace",
        "get_object",
        "get_relationships",
        "search_documents",
        "list_kpis",
        "get_schema",
        "workspace_overview",
        "find_columns",
        "get_profile",
        "get_checks",
        "get_ai_review",
        "web_search",
        "web_fetch",
    }
)

MAX_FIX_ROUNDS = 2

JOB_PROMPT = """\


Background job, DW generation:
- You change one Layer of the Data Warehouse, named in the task.
- First call generate_dw_schema without `actions` to read the inputs. Look up source tables, \
relationships or documents with your other tools where that helps. Read the Layers as they \
are (get_schema) so you extend them instead of duplicating, and the profiles (get_profile: \
cardinality, nulls, distinct counts) before you choose a grain, keys or SCD type.
- Before you regenerate a Layer, read the latest AI review (get_ai_review) and the failing \
Checks of that Layer (get_checks). Treat both as input, not orders: fix what is really wrong.
- Then call generate_dw_schema once with `actions`: only the changes, never an unchanged \
object; when nothing needs to change, send an empty list (`actions: []`). Whatever you \
leave out stays as it is. Name every existing object by its current name \
(core.dim_customer, core.dim_customer.city), even one another action of the answer renames; \
name a table or column you add by its own name.
- Change an existing object only when it is wrong, or lacks what the sources, the KPIs or \
the rules need. Never reword a description, rename for style, or restate what is already \
right: a model that looks good gets `actions: []`.
- Every table you add carries a business `description`, and every new column too; every \
fact you add also its `grain` and `fact_type`. Leaving them out keeps the table with a \
warning that a person must fix by hand.
- DAWAM keeps suggestions with quality warnings and skips actions it cannot apply, with \
everything that depends on them. If it lists skipped actions, correct those only, at most \
twice; a fix round may add what they need, but its updates, renames and \
removals of other objects are ignored. Leave out an action you can't fix: it is withdrawn \
(an empty list withdraws them all).
- `kpi_gaps` in the inputs are open gaps (KPIs marked Needs redesign, or failing their \
checks): cover them. KPIs listed as not covered are information: add the facts they need from \
Staging, or leave them. A KPI is computed from a fact: a dimension alone covers none.
- Every action carries its details (`table`, `column`, `columns`, `new_name` or `reason`); \
`why` alone is never enough.
- Nothing is applied: the member accepts or rejects each change.
- Finish with one short sentence.\
"""

READ_FIRST = " First call generate_dw_schema without `actions` to read the inputs."
CORE_TASK = (
    "Generate the Data Warehouse's Core Layer: Kimball facts and dimensions from the staging "
    "tables, the Source Schemas, the KPIs and the documents. Send only the changes to the "
    "Core Layer, as actions; change no Mart table." + READ_FIRST
)
MART_TASK = (
    "Generate the Data Warehouse's Mart Layer: facts and aggregates for the KPIs, built on "
    "the Core Layer as it is (read it in `existing`; you cannot change it). A Mart table "
    "references Mart dimensions or Core dimensions; never copy a Core dimension. Send only "
    "the changes to the Mart Layer, as actions; change no Core table." + READ_FIRST
)

_Role = Literal["sk", "nk", "fk", "measure", "attribute", "degenerate_dimension", "audit"]


class _ColumnSpec(BaseModel):
    """A column to add (name, data_type and role at least), or the fields of one to change."""

    name: str | None = Field(
        default=None, max_length=128, description="add_table only: the column's name."
    )
    data_type: dict[str, Any] | None = Field(
        default=None, description="`{type, length?, precision?, scale?}`; see the note."
    )
    role: _Role | None = None
    is_nullable: bool | None = Field(
        default=None,
        description="A new column left without it is nullable: false when every row has it.",
    )
    additivity: Literal["additive", "semi_additive", "non_additive"] | None = Field(
        default=None, description="A measure only. Omitting it on a measure raises a warning."
    )
    scd_type_override: Literal[0, 1, 2] | None = None
    references: str | None = Field(
        default=None,
        max_length=300,
        description="A foreign key's dimension: its current name (core.dim_customer), the "
        "name of a table this answer adds, or `date`.",
    )
    role_name: str | None = Field(default=None, max_length=128)
    description: str | None = Field(
        default=None, max_length=4000, description="Give this for every new column."
    )
    semantic_type: str | None = Field(default=None, max_length=64)
    lookup: _GenLookup | None = Field(default=None, description="A new Core fact FK's lookup.")


class _TableSpec(BaseModel):
    """A table to add (kind and columns at least; a fact also its grain and fact_type), or
    the fields of one to change."""

    kind: Literal["fact", "dimension", "bridge"] | None = Field(
        default=None, description="add_table only."
    )
    description: str | None = Field(
        default=None,
        max_length=4000,
        description="Give this for every new table: what one row holds, in business words.",
    )
    grain: str | None = Field(
        default=None,
        max_length=1000,
        description='For a fact: what one row is ("one row per account per month"). '
        "Omitting it raises a warning.",
    )
    fact_type: (
        Literal["transactional", "periodic_snapshot", "accumulating_snapshot", "factless"] | None
    ) = Field(
        default=None,
        description="Give this for every fact. Omitting it raises a warning and defaults to "
        "periodic_snapshot for a Mart aggregate or transactional otherwise.",
    )
    is_aggregate: bool | None = Field(
        default=None, description="A fact: true for an aggregate (a summary of another fact)."
    )
    scd_type: Literal[0, 1, 2] | None = Field(
        default=None, description="A dimension's SCD type (1 when left out)."
    )
    columns: list[_ColumnSpec] | None = Field(
        default=None, max_length=300, description="add_table only."
    )
    indexes: list[_GenIndex] | None = Field(
        default=None, max_length=30, description="add_table only; DAWAM names them."
    )


class _Action(BaseModel):
    action: Literal[GENERATION_ACTIONS]  # type: ignore[valid-type]
    target: str = Field(
        min_length=1,
        max_length=400,
        description="The object by its current name: core.dim_customer, or "
        "core.dim_customer.city for a column. add_table and add_column: the new name. An "
        "index action: its table.",
    )
    new_name: str | None = Field(
        default=None, max_length=128, description="A rename: the new name, without its Layer."
    )
    table: _TableSpec | None = Field(
        default=None, description="add_table: the table; update_table: only what changes."
    )
    column: _ColumnSpec | None = Field(
        default=None, description="add_column: the column; update_column: only what changes."
    )
    columns: list[str] | None = Field(
        default=None,
        max_length=16,
        description="An index action: the index's columns, in order.",
    )
    why: str = Field(default="", max_length=300, description="add_index: why it helps.")
    reason: str = Field(
        default="", max_length=1000, description="remove_table, remove_column: why."
    )


class _JobGenerate(BaseModel):
    actions: list[Any] | None = Field(
        default=None,
        max_length=300,
        description="Leave out to read the inputs. Then only the changes, as actions.",
    )


_AT_LEAST_ONE = ConfigDict(json_schema_extra={"minProperties": 1})
_TARGET = (
    "The object by its current name: core.dim_customer, or core.dim_customer.city for a "
    "column. add_table and add_column: the new name. An index action: its table."
)


class _NewColumn(_ColumnSpec):
    """A column of an added table: its name, data_type and role."""

    name: str = Field(max_length=128, description="The column's name.")
    data_type: dict[str, Any] = Field(
        description="`{type, length?, precision?, scale?}`; see the note."
    )
    role: _Role


class _AddedColumn(_ColumnSpec):
    """The column of an add_column: its data_type and role (and additivity for a measure)."""

    data_type: dict[str, Any] = Field(
        description="`{type, length?, precision?, scale?}`; see the note."
    )
    role: _Role


class _ColumnChange(_ColumnSpec):
    """The fields an update_column changes: at least one."""

    model_config = _AT_LEAST_ONE


class _NewTable(_TableSpec):
    """The table of an add_table: its kind and columns; a fact also its grain and
    fact_type."""

    kind: Literal["fact", "dimension", "bridge"]
    columns: list[_NewColumn] = Field(max_length=300)  # type: ignore[assignment]


class _TableChange(_TableSpec):
    """The fields an update_table changes: at least one."""

    model_config = _AT_LEAST_ONE


class _Variant(BaseModel):
    target: str = Field(min_length=1, max_length=400, description=_TARGET)
    why: str = Field(
        default="",
        max_length=300,
        description="An explanation only, never a substitute for the fields this action "
        "requires (add_index: why it helps).",
    )


class _AddTable(_Variant):
    action: Literal["add_table"]
    table: _NewTable


class _UpdateTable(_Variant):
    action: Literal["update_table"]
    table: _TableChange


class _AddColumn(_Variant):
    action: Literal["add_column"]
    column: _AddedColumn


class _UpdateColumn(_Variant):
    action: Literal["update_column"]
    column: _ColumnChange


class _Rename(_Variant):
    action: Literal["rename_table", "rename_column"]
    new_name: str = Field(
        min_length=1, max_length=128, description="The new name, without its Layer."
    )


class _Remove(_Variant):
    action: Literal["remove_table", "remove_column"]
    reason: str = Field(min_length=1, max_length=1000, description="Why it goes.")


class _IndexAction(_Variant):
    action: Literal["add_index", "remove_index"]
    columns: list[str] = Field(
        min_length=1, max_length=16, description="The index's columns, in order."
    )


_ActionSpec = Annotated[
    _AddTable | _UpdateTable | _AddColumn | _UpdateColumn | _Rename | _Remove | _IndexAction,
    Field(discriminator="action"),
]


class _JobGenerateSpec(BaseModel):
    actions: list[_ActionSpec] | None = Field(
        default=None,
        max_length=300,
        description="Leave out to read the inputs. Then only the changes, as actions; each "
        "carries its details (`table`, `column`, `columns`, `new_name` or `reason`).",
    )


def _enum_consts(node: Any) -> None:
    """A one-value ``const`` as a one-value ``enum``, a ``oneOf`` as ``anyOf`` and no
    ``discriminator`` (an OpenAPI keyword): every provider, and the limited-mode checker,
    reads that."""
    if isinstance(node, dict):
        node.pop("discriminator", None)
        if "oneOf" in node:
            node["anyOf"] = node.pop("oneOf")
        if "const" in node:
            node["enum"] = [node.pop("const")]
        for sub in node.values():
            _enum_consts(sub)
    elif isinstance(node, list):
        for sub in node:
            _enum_consts(sub)


def _spec() -> ToolSpec:
    schema = _JobGenerateSpec.model_json_schema()
    _drop_titles(schema)
    _enum_consts(schema)
    return ToolSpec(
        GENERATE,
        "Read the inputs of this run (leave out `actions`), then send only its changes in "
        "`actions`: DAWAM keeps the valid ones and lists any it skipped, with the reason. "
        "Nothing is applied: the member reviews each change.",
        schema,
    )


def _actions_of(arguments: dict[str, Any]) -> Any:
    """The answer's actions however the model wrapped them: a list, the list as a JSON
    string, an object holding `actions`, or one action alone (also at the top level).
    ``None`` for a call that reads the inputs."""
    if "actions" in arguments:
        return _as_list(arguments["actions"])
    if "action" in arguments:  # one action sent as the arguments themselves
        return [dict(arguments)]
    return None


def _as_list(value: Any, depth: int = 0) -> Any:
    if depth > 2:
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("```"):
            text = text.strip("`").removeprefix("json").strip()
        try:
            return _as_list(json.loads(text, strict=False), depth + 1)
        except ValueError:
            return value
    if isinstance(value, dict):
        if "actions" in value:
            return _as_list(value["actions"], depth + 1)
        if "action" in value:
            return [value]
    return value


def _preview(value: Any) -> str:
    """What the model sent, short: its kind and its start."""
    kind = {str: "a string", dict: "an object"}.get(type(value), type(value).__name__)
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    text = " ".join(text.split())
    return f"{kind} ({len(text)} characters) starting {text[:150]!r}"


def _format(exc: ValidationError) -> str:
    return (
        "Malformed: "
        + "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'action'}: {e['msg']}" for e in exc.errors()
        )[:300]
    )


def _column(spec: _ColumnSpec, name: str | None) -> GeneratedColumn | str:
    lacks = [
        f
        for f, given in (("name", name), ("data_type", spec.data_type), ("role", spec.role))
        if not given
    ]
    if lacks:
        roles = f" (`role` is one of {', '.join(get_args(_Role))})" if "role" in lacks else ""
        return (
            "A new column gives its name, data_type and role: set "
            + ", ".join(f"`{f}`" for f in lacks)
            + f"{roles}."
        )
    bad = _bad_type(spec.data_type)
    if bad:
        return bad
    return GeneratedColumn(
        name=name,
        data_type=spec.data_type,
        role=spec.role,
        is_nullable=True if spec.is_nullable is None else spec.is_nullable,
        additivity=spec.additivity,
        scd_type_override=spec.scd_type_override,
        references=spec.references,
        role_name=spec.role_name,
        description=spec.description or "",
        semantic_type=spec.semantic_type,
        lookup=spec.lookup.model_dump() if spec.lookup else None,
    )


_NOT_NULL = frozenset(
    {"name", "data_type", "role", "is_nullable", "kind", "is_aggregate", "columns", "indexes"}
    | {"lookup"}
)
"""Fields an action may leave out but not set to null: a null one is left out."""


def _given(spec: BaseModel) -> dict[str, Any]:
    """The fields the model gave, a null where null means nothing left out, and a null
    description as an empty one."""
    out = {
        k: v
        for k, v in spec.model_dump(exclude_unset=True).items()
        if v is not None or k not in _NOT_NULL
    }
    if "description" in out and out["description"] is None:
        out["description"] = ""
    return out


def _bad_type(data_type: Any) -> str | None:
    if data_type is not None and not isinstance(data_type.get("type"), str):
        return 'A data_type gives its `type`, e.g. {"type": "string", "length": 50}.'
    return None


def _design(raw: Any) -> DesignAction | str:
    """The model's action as DAWAM checks it, or why its format is wrong. Nothing in one
    action stops the others: whatever can't be read is a format problem of its own."""
    try:
        return _designed(raw)
    except Exception as exc:  # a field DAWAM could not read
        return f"Malformed: {type(exc).__name__}."


def _designed(raw: Any) -> DesignAction | str:
    try:
        a = _Action.model_validate(raw)
    except ValidationError as exc:
        return _format(exc)
    layer, _, rest = a.target.partition(".")
    if a.action == "add_table":
        t = a.table
        if t is None or t.kind is None:
            return "add_table gives `table` with its kind and columns."
        columns = []
        for c in t.columns or []:
            column = _column(c, c.name)
            if isinstance(column, str):
                return column
            columns.append(column)
        return DesignAction(
            a.action,
            a.target,
            table=GeneratedTable(
                layer=layer.lower(),
                name=rest,
                kind=t.kind,
                description=t.description or "",
                grain=t.grain,
                fact_type=t.fact_type,
                is_aggregate=bool(t.is_aggregate),
                scd_type=t.scd_type,
                columns=columns,
                indexes=[GeneratedIndex(i.columns, i.why) for i in t.indexes or []],
            ),
        )
    if a.action == "add_column":
        if a.column is None:
            return "add_column gives `column`: its data_type and role."
        column = _column(a.column, a.target.rpartition(".")[2])
        if isinstance(column, str):
            return column
        return DesignAction(a.action, a.target, column=column)
    fields: dict[str, Any] = {}
    if a.action == "update_table" and a.table is not None:
        fields = _given(a.table)
        if fields.keys() & {"kind", "columns", "indexes"}:
            return (
                "update_table changes the table's own fields; a table keeps its kind, and its "
                "columns and indexes have their own actions."
            )
    if a.action == "update_column" and a.column is not None:
        fields = _given(a.column)
        bad = _bad_type(fields.get("data_type"))
        if bad:
            return bad
        if "name" in fields:
            return "Rename a column with rename_column."
        if "lookup" in fields:
            return "A lookup is drafted only for a new column; change its mapping instead."
    return DesignAction(
        a.action,
        a.target,
        new_name=a.new_name,
        fields=fields,
        columns=list(a.columns or []),
        why=a.why,
        reason=a.reason,
    )


_EXAMPLES: dict[str, dict[str, Any]] = {
    "add_table": {
        "action": "add_table",
        "target": "core.dim_branch",
        "table": {
            "kind": "dimension",
            "columns": [
                {"name": "branch_key", "data_type": {"type": "integer"}, "role": "sk"},
                {
                    "name": "branch_name",
                    "data_type": {"type": "varchar", "length": 100},
                    "role": "attribute",
                },
            ],
        },
    },
    "update_table": {
        "action": "update_table",
        "target": "core.dim_customer",
        "table": {"grain": "one row per customer"},
    },
    "add_column": {
        "action": "add_column",
        "target": "core.fact_transaction.transaction_id",
        "column": {"data_type": {"type": "varchar", "length": 50}, "role": "degenerate_dimension"},
    },
    "update_column": {
        "action": "update_column",
        "target": "core.dim_customer.city",
        "column": {"is_nullable": False},
    },
    "rename_table": {
        "action": "rename_table",
        "target": "core.dim_cust",
        "new_name": "dim_customer",
    },
    "rename_column": {
        "action": "rename_column",
        "target": "core.dim_customer.cust_nm",
        "new_name": "customer_name",
    },
    "remove_table": {
        "action": "remove_table",
        "target": "core.dim_unused",
        "reason": "no fact or KPI uses it",
    },
    "remove_column": {
        "action": "remove_column",
        "target": "core.dim_customer.fax",
        "reason": "no source or KPI uses it",
    },
    "add_index": {
        "action": "add_index",
        "target": "core.fact_transaction",
        "columns": ["customer_key", "date_key"],
        "why": "joins filter on both",
    },
    "remove_index": {
        "action": "remove_index",
        "target": "core.fact_transaction",
        "columns": ["customer_key", "date_key"],
    },
}


_FACT_EXAMPLE = {
    "action": "add_table",
    "target": "mart.fact_account_monthly",
    "table": {
        "kind": "fact",
        "grain": "one row per account per month",
        "fact_type": "periodic_snapshot",
        "is_aggregate": True,
        "columns": [
            {
                "name": "account_key",
                "data_type": {"type": "bigint"},
                "role": "fk",
                "references": "core.dim_account",
            },
            {
                "name": "month_end_balance",
                "data_type": {"type": "decimal", "precision": 18, "scale": 2},
                "role": "measure",
                "additivity": "semi_additive",
            },
        ],
    },
}


def _example(raw: Any) -> dict[str, Any] | None:
    """A filled-in action like the skipped one: a fact's for a fact."""
    action = _shown(raw)[0]
    table = raw.get("table") if isinstance(raw, Mapping) else None
    if action == "add_table" and isinstance(table, Mapping) and table.get("kind") == "fact":
        return _FACT_EXAMPLE
    return _EXAMPLES.get(action)


def _unknown_keys(raw: Any) -> str:
    """The keys of an action DAWAM does not read, each with where it belongs if that is
    known (``grain`` next to ``table`` is ``table.grain``); nothing when there are none."""
    if not isinstance(raw, Mapping):
        return ""
    places = {
        "": set(_Action.model_fields),
        "table.": set(_TableSpec.model_fields),
        "column.": set(_ColumnSpec.model_fields),
    }
    found: list[str] = []

    def check(where: str, place: str, value: Any) -> None:
        if not isinstance(value, Mapping):
            return
        for key in map(str, value):
            if key in places[place]:
                continue
            fits = [w for w, keys in places.items() if key in keys]
            hint = f"; did you mean `{fits[0]}{key}`?" if fits else "."
            found.append(f"Unknown key `{where}{key}`{hint}")

    check("", "", raw)
    check("table.", "table.", raw.get("table"))
    check("column.", "column.", raw.get("column"))
    table = raw.get("table")
    if isinstance(table, Mapping) and isinstance(table.get("columns"), list):
        for column in table["columns"]:
            check("table.columns[].", "column.", column)
    return " ".join(dict.fromkeys(found))


def _skipped_for_model(raw: Any, why: str) -> dict[str, Any]:
    """A skipped action as the model sees it: with a filled-in example of its kind."""
    out: dict[str, Any] = {"action": raw, "reason": why}
    example = _example(raw)
    if example is not None:
        out["example"] = example
    return out


def _shown(raw: Any) -> tuple[str, str]:
    """An action's ``(action, target)`` as the skipped list shows it, even a malformed one."""
    if isinstance(raw, Mapping):
        return str(raw.get("action") or "unknown")[:64], str(raw.get("target") or "")[:400]
    return "unknown", ""


def _without_indexes(raw: Mapping[str, Any], indexes: Sequence[Any]) -> dict[str, Any]:
    """An ``add_table`` as the model sent it, without these indexes (by their columns)."""
    gone = {tuple(str(c).lower() for c in i["columns"]) for i in indexes}
    table = dict(raw["table"])
    table["indexes"] = [
        i
        for i in table.get("indexes") or []
        if tuple(str(c).lower() for c in i.get("columns") or []) not in gone
    ]
    return {**raw, "table": table}


def _changes_other(raw: Any, fixing: set[str]) -> bool:
    """An update, rename or removal of an object that was not skipped: a fix round's
    action that corrects nothing."""
    action, target = _shown(raw)
    return action.startswith(("update_", "rename_", "remove_")) and target.lower() not in fixing


def uncovered_text(kpis: Sequence[str]) -> str:
    """``N KPIs not covered: …``, or nothing when the design covers every KPI."""
    if not kpis:
        return ""
    noun = "KPI" if len(kpis) == 1 else "KPIs"
    return f"{len(kpis)} {noun} not covered: {', '.join(kpis)}"


def outcome_text(made: int, skipped: int, uncovered: Sequence[str], rounds: int = 0) -> str:
    """The run's status line: what it suggested and skipped (after how many fix
    ``rounds``), ending with the KPIs the design still can't compute: "12 suggestions, 2
    skipped after 2 fix rounds. 1 KPI not covered: …"."""
    if not made and not skipped:
        text = "No changes suggested"
    else:
        text = f"{made} {'suggestion' if made == 1 else 'suggestions'}"
    if skipped:
        text += f", {skipped} skipped"
        if rounds:
            text += f" after {rounds} {'fix round' if rounds == 1 else 'fix rounds'}"
    gaps = uncovered_text(uncovered)
    return f"{text}. {gaps}" if gaps else f"{text}."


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
    whose Layer the job pins. The valid actions of every round are kept, and planned
    together; the skipped ones go back to the model for at most ``MAX_FIX_ROUNDS`` fix
    rounds (each sends only them), fewer when a round skips nothing or the same as the last.
    """

    def __init__(
        self,
        tools: Any,
        *,
        generation: GenerationService,
        kpis: KpiService,
        user: User,
        workspace_id: uuid.UUID,
        layer: str,
        link_suggestions: KpiLinkSuggestionService | None = None,
    ) -> None:
        self._tools = tools
        self._link_suggestions = link_suggestions
        self._generation = generation
        self._kpis = kpis
        self._user = user
        self._workspace_id = workspace_id
        self._layer = layer
        self.plan: GenerationPlan | None = None
        self.skips: list[SkippedAction] = []
        self.uncovered: list[str] = []  # the KPIs the design still can't compute
        self.last_result = ""  # the job log's line for the last answer the model sent
        self._kept: list[Any] = []  # the valid actions so far, as the model sent them
        self._skipped: list[tuple[Any, str]] = []  # the last round's skips and why
        self._trimmed: list[tuple[Any, list[Any]]] = []
        """Kept ``add_table`` actions as the model sent them, with the indexes DAWAM left out
        of them (kept without those): sending one again sends those indexes again."""
        self._rounds = 0
        self.done = False

    @property
    def fix_rounds(self) -> int:
        """The fix rounds the model answered (its first answer is not one)."""
        return max(0, self._rounds - 1)

    def specs(self) -> Sequence[ToolSpec]:
        return [*(s for s in self._tools.specs() if s.name in LOOKUPS), _spec()]

    def is_read(self, name: str, arguments: dict[str, Any]) -> bool:
        if name == GENERATE:
            return _actions_of(arguments) is None
        return name in LOOKUPS

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        if name in LOOKUPS:
            return self._tools.execute(name, arguments)  # as the member, authorised again
        if name != GENERATE:
            return ToolOutcome(f"There is no tool called `{name}`.", "error")
        actions = _actions_of(arguments)
        others = sorted(k for k in arguments if k not in ("actions", "action"))
        if actions is None and others:
            return ToolOutcome(
                f"Invalid arguments for `{name}`: it takes only `actions`, not "
                + ", ".join(f"`{k}`" for k in others)
                + ". Leave all out to read the inputs.",
                "error",
            )
        if actions is not None and not isinstance(actions, list):
            return ToolOutcome(
                f"Invalid arguments for `{name}`: `actions` must be a JSON array of action "
                f'objects, like [{{"action": "add_table", ...}}]; got {_preview(actions)}',
                "error",
            )
        arguments = {"actions": actions}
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
        layer = self._layer
        if args.actions is None:
            inputs = self._generation.inputs(self._user, self._workspace_id, layer=layer)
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
        if self.done:
            return {
                "status": "finished",
                "note": "This run's answer is complete. Finish with one short sentence.",
            }
        return self._write(list(args.actions))

    def _write(self, actions: list[Any]) -> dict[str, Any]:
        """One round: the new actions with the kept ones, checked and planned together."""
        fix = self._rounds  # 0: the first answer
        self._rounds += 1
        new: list[Any] = []
        for a in actions:
            left = next((idx for sent, idx in self._trimmed if sent == a), None)
            if left is not None:  # a kept table sent again: its left-out indexes too
                fixed = {  # unless a corrected index of that table is kept or sent
                    _shown(k)[1].lower()
                    for k in [*self._kept, *actions]
                    if _shown(k)[0] == "add_index"
                }
                new += [i for i in left if i not in new and i["target"].lower() not in fixed]
            elif a not in self._kept:  # a kept action sent again
                new.append(a)
        ignored: list[Any] = []
        if fix > 0:
            # A fix round corrects the skipped actions: it may add what they need, but it
            # changes, renames or removes no object that was not skipped.
            fixing = {_shown(r)[1].lower() for r, _ in self._skipped}
            ignored = [a for a in new if _changes_other(a, fixing)]
            new = [a for a in new if not _changes_other(a, fixing)]
        batch = [*self._kept, *new]
        skipped: list[tuple[Any, str]] = []
        designs: list[DesignAction] = []
        where: list[int] = []
        for n, raw in enumerate(batch):
            design = _design(raw)
            if isinstance(design, str):
                skipped.append((raw, design))
            else:
                designs.append(design)
                where.append(n)
        result = self._generation.plan_actions(
            self._user,
            self._workspace_id,
            designs,
            layer=self._layer,
            kpis=[
                KpiHint(k.name, f"{k.formula_text or ''} {k.definition or ''}")
                for k in self._kpis.list(self._user, self._workspace_id, limit=100).items
            ],
        )
        skipped += [(batch[where[k]], why) for k, why in sorted(result.skipped.items())]
        # An index DAWAM left out of a kept table is a skipped add_index of its own, which a
        # fix round may correct; the table is kept without it.
        left_out: dict[int, list[Any]] = {}
        for k, add, why in result.left_out:
            raw = {"action": add.action, "target": add.target, "columns": list(add.columns)}
            if add.why:
                raw["why"] = add.why
            left_out.setdefault(k, []).append(raw)
            skipped.append((raw, why))
        # A key DAWAM does not read is never dropped without a word: a skipped action's
        # reason names it, a kept one's a note.
        skipped = [(raw, f"{why} {_unknown_keys(raw)}".strip()) for raw, why in skipped]
        unread = [(raw, _unknown_keys(raw)) for raw in new]
        self._kept = []
        for k in range(len(designs)):
            if k in result.skipped or k in result.dropped:
                continue
            raw = batch[where[k]]
            if k in left_out:
                self._trimmed.append((raw, left_out[k]))
                raw = _without_indexes(raw, left_out[k])
            self._kept.append(raw)
        # A skipped action the model does not send again is withdrawn: an empty fix round
        # withdraws them all, and ends the rounds.
        same = {(*_shown(r), w) for r, w in skipped} == {(*_shown(r), w) for r, w in self._skipped}
        self.done = not skipped or (fix > 0 and same) or fix >= MAX_FIX_ROUNDS
        nothing = fix == 0 and not actions and not self._kept
        if nothing:  # "no changes" stands, but a later answer is still the first one
            self._rounds = 0
            self.done = False
        self._skipped = skipped
        plan = result.plan
        self.plan = plan
        self.skips = [SkippedAction(*_shown(raw), why) for raw, why in skipped]
        self.uncovered = [n.object for n in plan.notes if n.code == "kpi_not_covered"]
        self.last_result = (
            f"round {fix + 1}: {len(self._kept)} actions kept, {len(skipped)} skipped"
            + (f", {len(ignored)} ignored" if ignored else "")
        )
        out: dict[str, Any] = {
            "status": "collected",
            "kept": len(self._kept),
            "changes": len(plan.items),
        }
        if skipped:
            out["skipped"] = [_skipped_for_model(raw, why) for raw, why in skipped]
        if ignored:
            out["ignored"] = {
                "actions": [
                    dict(zip(("action", "target"), _shown(a), strict=True)) for a in ignored
                ],
                "reason": "A fix round changes, renames or removes only the skipped objects; "
                "these were left out.",
            }
        notes = [
            {"code": n.code, "object": n.object, "message": n.message}
            for n in plan.notes
            if n.code != "kpi_not_covered"
        ]
        failed = {id(raw) for raw, _ in skipped}
        notes += [
            {"code": "unknown_keys", "object": _shown(raw)[1], "message": keys}
            for raw, keys in unread
            if keys and id(raw) not in failed
        ]
        if notes:
            out["notes"] = notes
        if fix == 0 and self.uncovered:
            out["kpis_not_covered"] = [
                {"kpi": n.object, "message": n.message}
                for n in plan.notes
                if n.code == "kpi_not_covered"
            ]
        if nothing:
            out["note"] = (
                "No changes collected. Finish with one short sentence if none are needed; "
                "otherwise send the actions."
            )
        elif self.done:
            out["note"] = (
                "Done: the kept actions become suggestions the member accepts or rejects"
                + ("; the skipped ones stay skipped" if skipped else "")
                + ". Finish with one short sentence."
            )
        else:
            out["note"] = (
                f"Fix round {fix + 1} of {MAX_FIX_ROUNDS}: send corrected versions of the "
                "skipped actions only (leave out one you can't fix); the kept actions stay "
                "kept. KPIs not covered are information only."
            )
        return out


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
        skips: SkippedActionService | None = None,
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
        self._skips = skips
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
    def finished_notice(job: Job) -> FinishedNotice:
        """The finish notification: how many suggestions wait, linked to the Layer's Model >
        Suggested."""
        layer = str((job.params or {})["layer"])
        made = int((job.result or {}).get("suggestions", 0))
        where = f"{LAYER_LABELS[layer]} layer"
        noun = "suggestion" if made == 1 else "suggestions"
        uncovered = str((job.result or {}).get("uncovered") or "")
        return FinishedNotice(
            f"dw_{layer}_suggestions",
            job.workspace_id,
            message=f"{where}: {made} {noun}. Nothing changes until you accept them."
            + (f" {uncovered}" if uncovered else ""),
        )

    def run(self, params: Mapping[str, Any], ctx: JobContext) -> None:
        """The ``dw_generate`` job handler: the agent loop over the scoped tools, as the
        member who started it; its plan becomes the Layer's suggestions."""
        if self._tools is None:  # pragma: no cover - wiring
            raise RuntimeError("DW generation needs the assistant's tools.")
        workspace_id = uuid.UUID(str(params["workspace_id"]))
        layer = str(params["layer"])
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
        bound = self._tools.bind(
            user, workspace_id, self._ai.policy(workspace_id), job=True, web=True
        )
        tools = ScopedDwTools(
            bound,
            generation=self._generation,
            kpis=self._kpis,
            user=user,
            workspace_id=workspace_id,
            layer=layer,
            link_suggestions=self._link_suggestions,
        )
        task = CORE_TASK if layer == "core" else MART_TASK
        ctx.log(f"Started: {LAYER_LABELS[layer]} layer.")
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
                    ctx.log(call_line(event.call))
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
            ctx.log(f"The AI stopped early ({error}); kept the valid actions it sent.")
        if tools.plan is None:
            raise RuntimeError("The AI ended without an answer that DAWAM could check.")
        ids = self._suggestions.replace(workspace_id, tools.plan, layer=layer, job_id=ctx.job_id)
        for skip in tools.skips:
            ctx.log(f"Skipped {skip.action} {skip.target}: {skip.reason}")
        if self._skips is not None:  # a run that skips nothing clears the list
            self._skips.replace(workspace_id, "dw_generation", layer, tools.skips)  # type: ignore[arg-type]
        outcome = outcome_text(len(ids), len(tools.skips), tools.uncovered, tools.fix_rounds)
        ctx.log(f"Done: {outcome}")
        ctx.set_result(
            {
                "suggestions": len(ids),
                "skipped": len(tools.skips),
                "layer": layer,
                "outcome": outcome,
                "uncovered": uncovered_text(tools.uncovered),
            }
        )
