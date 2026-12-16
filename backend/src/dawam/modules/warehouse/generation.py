"""AI generation of the Core and Mart Layers (spec §6.9 "AI generation", "Generation
provenance", "Regeneration"; story 88).

A DW generation job (one per Layer) reads what the generator needs with
``GenerationService.inputs`` (the staging tables, the existing Core and Mart objects by name,
the date dimension) and hands the model's change-only answer to ``plan_actions``
(``generation_actions``, #702): each action names an existing object by its current name, and
whatever the answer leaves out stays as it is. ``plan_actions`` turns the valid actions into
the specs ``_Planner`` reads, each existing object behind a short opaque handle the planner
keeps to itself (the model never sees one), so a rename stays a rename; ``dw_suggestions``
stores the planned items as suggestions, one row per object, which an owner or editor accepts
or rejects in Model > Suggested. A new table that has an existing table's name or nearly its
columns is flagged "possible duplicate of X". DAWAM issues a ``generation_key`` to every table
and column the generator creates and stores the last generated value of each field
(``generated``); a field the user overrode (``edited_fields``) is changed only by a conflict
item the user accepts. Nothing remembers a generated object a user deleted: a later run may
propose it again. Every fact can rely on a date dimension: when there is none, the plan
creates the built-in one. A Layer run changes that Layer only; a Mart run reads the Core Layer
as it is. Only an accepted suggestion applies as the generator's (``GENERATOR``).

A plan that is collected always applies (#617): planning checks the rules the handlers
enforce, then dry-runs the items through the handlers in a savepoint it always rolls back.
DAWAM adds what is mechanical: the audit columns of every Core and Mart table, the names of
new foreign keys (after the key they point to) and ``is_conformed`` (two or more tables
reference the dimension); the model never sends them.

Indexes (PostgreSQL, SQL Server and Oracle only; elsewhere any the model sends are dropped
with a note): a new table's create carries its indexes; for an existing table each index it
lacks (the same columns in the same order) is its own ``dw_index`` item, which needs the
new-column items it uses; only a ``remove_index`` action removes one. DAWAM names every
index. An index column names a foreign key by any name of it the model may guess (its role
and the table or key it points to, see ``_loose``). An index is optional: one DAWAM can't
resolve (an unknown or ambiguous column, a column named twice) is left out on its own with an
``index_left_out`` note (``_Planner.indexes_left_out``), never a problem that costs its table.

``DwTableHandler``, ``DwColumnHandler`` and ``DwIndexHandler`` apply ``dw_table``,
``dw_column`` and ``dw_index`` changes (Core and Mart creates and updates; an index is only
created): an accepted suggestion.
"""

from __future__ import annotations

import base64
import hashlib
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dawam.modules.auth import User
from dawam.modules.sources import source_table_indexes
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.errors import ApiError

from .applied import AppliedChange, ProposedItem
from .calendar import DATE_KEY, DATE_KEY_TYPE
from .ddl import has_indexes, index_name
from .indexes import INDEX, add_index, check_columns, table_indexes
from .mapping_service import MappingService
from .model_service import (
    GENERATED_COLUMN_FIELDS,
    GENERATED_TABLE_FIELDS,
    HOUSEKEEPING_NAMES,
    MODEL_KINDS,
    MODEL_LAYERS,
    SURROGATE_KEY_TYPE,
    _column_snapshot,
    _identifier,
    _plain,
    _rules,
    _table_snapshot,
    audit_columns,
    check_column_shape,
    editing_rules,
    generated_table_name,
    key_name,
    mark_edited,
    share_lock,
    warehouse_query,
)
from .naming import check_column_name, check_table_name
from .platforms import max_identifier_length, platform_profile
from .service import NamingRules
from .staging_naming import stable_hash
from .tables import (
    DELETED,
    FACT_TYPES,
    ColumnMappingRecord,
    DataWarehouseRecord,
    DwColumnRecord,
    DwIndexRecord,
    DwTableRecord,
)

if TYPE_CHECKING:
    from .generation_actions import ActionPlan, DesignAction

TABLE = "dw_table"
COLUMN = "dw_column"
AUDIT_COLUMNS = "audit_columns"
"""``payload[AUDIT_COLUMNS]`` of a table create or update: DAWAM adds the audit columns the
naming rules name (a column that already has one of those names is kept)."""
GENERATOR: Mapping[str, Any] = {"kind": "dw_suggestion"}
"""What a handler is told when it applies an accepted suggestion: the change is the
generator's."""
PROVENANCE = "provenance"
GENERATION = "generation"
"""``payload[PROVENANCE]`` of an item the generator proposed: accepting it takes the AI's
value (the field is no longer an override). Any other accepted change to a generated object
counts as a user edit."""
_KEPT_WHEN_LEFT_OUT = frozenset({"description", "semantic_type"})
"""Fields a run never clears: a model that leaves one out keeps what is there, so a rerun
never suggests blanking a description."""
DATE_HANDLE = "date"
"""What the model calls the date dimension when there is none yet."""
SIMILAR_COLUMNS = 0.8
"""Column-set similarity (Jaccard) above which a new table is a possible duplicate."""
MAX_TABLES = 300
_KIND_ORDER = {"generated": 0, "dimension": 1, "bridge": 2, "fact": 3}


@dataclass(frozen=True)
class GeneratedColumn:
    """A column as the model describes it."""

    name: str
    data_type: Mapping[str, Any]
    role: str
    handle: str | None = None
    is_nullable: bool = True
    additivity: str | None = None
    scd_type_override: int | None = None
    references: str | None = None
    """The handle or name of the dimension a foreign key points at (``date`` for the date
    dimension)."""
    role_name: str | None = None
    description: str = ""
    semantic_type: str | None = None
    lookup: Mapping[str, Any] | None = None
    """A Core fact FK's ``{nk_inputs: [staging_table.column], as_of_input?}``."""


@dataclass(frozen=True)
class GeneratedIndex:
    """An index as the model describes it: column names or handles, in order."""

    columns: Sequence[str]
    why: str = ""
    """Why it helps; shown on the suggestion only, never stored on the index."""


@dataclass(frozen=True)
class GeneratedTable:
    """A table as the model describes it."""

    layer: str
    name: str
    kind: str
    handle: str | None = None
    description: str = ""
    grain: str | None = None
    fact_type: str | None = None
    is_aggregate: bool = False
    scd_type: int | None = None
    columns: Sequence[GeneratedColumn] = ()
    """``is_conformed`` is not the model's: DAWAM derives it from the references."""
    indexes: Sequence[GeneratedIndex] = ()


@dataclass(frozen=True)
class KpiHint:
    """A live or accepted KPI the design should be able to compute: its name and the words
    of its formula text and definition."""

    name: str
    text: str = ""


@dataclass(frozen=True)
class GenerationNote:
    code: str
    object: str
    message: str


@dataclass(frozen=True)
class GenerationPlan:
    origin: str
    """``ai`` for a first generation, ``regeneration`` once generated objects exist."""
    items: list[ProposedItem]
    notes: list[GenerationNote] = field(default_factory=list)
    layer: str | None = None
    """Set for a run of one Layer."""

    @property
    def conflicts(self) -> int:
        return sum(1 for i in self.items if i.is_conflict)


def _invalid(message: str, problems: Sequence[str] = ()) -> ApiError:
    return ApiError(422, "invalid_generation", message, {"problems": list(problems)})


def _reserved_message(name: str) -> str:
    return f"DAWAM adds a column named {name} to this table itself; leave it out."


def _fk_collision(name: str) -> str:
    return (
        f"DAWAM names this foreign key {name}, after the key it points to, and another "
        "column of the table has that name: rename that column, or give the foreign key a "
        "role name."
    )


INDEX_LEFT_OUT = "index_left_out"

_FIELDS = {"references_table_id": "references"}
"""A column field by the name the model writes it under, where the two differ."""


def _fact_fields(
    spec: GeneratedTable, flags: list[dict[str, str]], record: DwTableRecord | None = None
) -> dict[str, Any]:
    """Keep existing fact metadata when omitted. A new fact can have unknown grain, but
    needs a fact type to apply. Flag missing metadata and explain any default."""
    grain = (spec.grain or "").strip() or (record.grain if record else None)
    if not (grain or "").strip():
        flags.append(
            {
                "code": "missing_grain",
                "message": 'Set `table.grain`, e.g. "one row per account per month".',
            }
        )
    fact_type = spec.fact_type or (record.fact_type if record else None)
    if not fact_type:
        fact_type = (
            "periodic_snapshot" if spec.layer == "mart" and spec.is_aggregate else "transactional"
        )
        flags.append(
            {
                "code": "default_fact_type",
                "message": f"No `table.fact_type` was given, so DAWAM used `{fact_type}`. "
                f"Review it against {', '.join(FACT_TYPES)}.",
            }
        )
    return {"grain": grain, "fact_type": fact_type, "is_aggregate": spec.is_aggregate}


def _loose(name: str) -> str:
    """A column name as an index may guess it: lower-cased, without ``dim`` words or a word
    said twice in a row, so ``dim_home_dim_branch_key`` and ``home_branch_key`` are one, and
    ``snapshot_date_date_key`` is ``snapshot_date_key``."""
    words: list[str] = []
    for word in name.lower().split("_"):
        if word != "dim" and (not words or words[-1] != word):
            words.append(word)
    return "_".join(words)


def _fk_aliases(name: str, declared: str, role: str | None, target: _Target) -> set[str]:
    """The names (``_loose``) an index may give a foreign key: DAWAM's name, the model's, and
    ``{role}_{key}`` and ``{role}_{table}_key`` after what it points to (the key alone when it
    has no role)."""
    names = {name, declared}
    if target.key:
        prefix = f"{role}_" if role else ""
        table = target.name.rpartition(".")[2]
        names |= {prefix + target.key, f"{prefix}{table}_key" if table else ""}
    return {_loose(n) for n in names if n} - {""}


def _handles(prefix: str, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, str]:
    """A short opaque handle per id, stable for the id and unique among ``ids``."""
    out: dict[uuid.UUID, str] = {}
    taken: set[str] = set()
    for object_id in sorted(ids):
        digest = base64.b32encode(hashlib.sha1(object_id.bytes).digest()).decode().lower()
        for length in range(5, len(digest) + 1):
            handle = f"{prefix}{digest[:length]}"
            if handle not in taken:
                break
        taken.add(handle)
        out[object_id] = handle
    return out


def _type(data_type: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data_type.items() if v is not None}


@dataclass
class _Model:
    """The Core and Mart objects as they are now, with their handles."""

    warehouse: DataWarehouseRecord
    tables: list[DwTableRecord]
    columns: dict[uuid.UUID, list[DwColumnRecord]]
    handle_of: dict[uuid.UUID, str]
    staging: dict[str, set[str]]
    """Staging table name -> its column names (lower case)."""
    indexes: dict[uuid.UUID, list[tuple[DwIndexRecord, list[uuid.UUID]]]] = field(
        default_factory=dict
    )
    """Each table's indexes, with their column ids in order."""

    @property
    def by_handle(self) -> dict[str, DwTableRecord | DwColumnRecord]:
        found: dict[str, DwTableRecord | DwColumnRecord] = {
            self.handle_of[t.id]: t for t in self.tables
        }
        for columns in self.columns.values():
            for c in columns:
                if c.id in self.handle_of:
                    found[self.handle_of[c.id]] = c
        return found

    def date_dimension(self) -> DwTableRecord | None:
        name = generated_table_name(_rules(self.warehouse), "date").lower()
        for t in self.tables:  # a hand-made one of that name serves too
            if (
                t.kind in ("generated", "dimension")
                and t.layer == "core"
                and t.name.lower() == name
            ):
                return t
        return None


def _load(db: Session, warehouse: DataWarehouseRecord) -> _Model:
    tables = list(
        db.scalars(
            sa.select(DwTableRecord)
            .where(
                DwTableRecord.data_warehouse_id == warehouse.id,
                DwTableRecord.layer.in_(MODEL_LAYERS),
                DwTableRecord.status != DELETED,
            )
            .order_by(DwTableRecord.layer, sa.func.lower(DwTableRecord.name))
        )
    )
    columns: dict[uuid.UUID, list[DwColumnRecord]] = {t.id: [] for t in tables}
    for column in db.scalars(
        sa.select(DwColumnRecord)
        .where(DwColumnRecord.table_id.in_(list(columns)))
        .order_by(DwColumnRecord.ordinal, DwColumnRecord.id)
    ):
        columns[column.table_id].append(column)
    handle_of = _handles("t", [t.id for t in tables])
    handle_of.update(
        _handles("c", [c.id for cs in columns.values() for c in cs if not c.is_system])
    )
    staging: dict[str, set[str]] = {}
    for table_name, column_name in db.execute(
        sa.select(DwTableRecord.name, DwColumnRecord.name)
        .join(DwColumnRecord, DwColumnRecord.table_id == DwTableRecord.id)
        .where(
            DwTableRecord.data_warehouse_id == warehouse.id,
            DwTableRecord.layer == "staging",
            DwTableRecord.status != DELETED,
        )
    ):
        staging.setdefault(table_name.lower(), set()).add(column_name.lower())
    return _Model(
        warehouse,
        tables,
        columns,
        handle_of,
        staging,
        table_indexes(db, [t.id for t in tables]),
    )


def _jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


_STOP_WORDS = frozenset(
    [
        "the",
        "and",
        "for",
        "per",
        "with",
        "from",
        "into",
        "over",
        "rate",
        "ratio",
        "total",
        "count",
        "number",
        "amount",
        "average",
        "avg",
        "sum",
        "value",
        "values",
        "new",
        "all",
        "each",
        "any",
        "are",
        "not",
        "that",
        "this",
        "than",
    ]
)


def _words(*texts: str) -> set[str]:
    """The meaningful words of names and sentences, singular and lower case."""
    found: set[str] = set()
    for text in texts:
        for word in re.findall(r"[a-z]{3,}", text.lower()):
            word = word[:-1] if word.endswith("s") and len(word) > 3 else word
            if word not in _STOP_WORDS:
                found.add(word)
    return found


def _free_name(name: str, taken: set[str], limit: int) -> str:
    if name.lower() not in taken:
        return name
    for n in range(2, 1000):
        suffix = f"_{n}"
        candidate = name[: limit - len(suffix)] + suffix
        if candidate.lower() not in taken:
            return candidate
    raise _invalid(f"No free name for {name}.")  # pragma: no cover


def _source_indexes(
    indexes: Sequence[tuple[list[str], bool]], columns: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """A staging table's source indexes, a hint only: each source column by the staging
    column of that name when there is one."""
    names = {str(c["name"]).lower(): str(c["name"]) for c in columns}
    return [
        {"columns": [names.get(c.lower(), c) for c in cols], "unique": unique}
        for cols, unique in indexes
    ]


def _dawam_adds(rules: NamingRules, platform: str) -> dict[str, Any]:
    """What DAWAM adds to the tables the model describes, so the model never adds it."""
    history = list(HOUSEKEEPING_NAMES)
    return {
        "dimension": {
            "key": key_name("<table name>", "dimension", platform),
            "history_columns": history,
            "history_note": "Added to a dimension with scd_type 2 or an attribute with "
            "scd_type_override 2.",
        },
        "bridge": {"key": key_name("<table name>", "bridge", platform)},
        "every_core_and_mart_table": [name for name, _, _ in audit_columns(rules)],
        "foreign_key_names": "DAWAM names every new foreign key after the key it points to "
        "(dim_customer_key), or <role_name>_<key name> with a role name; the name you send is "
        "replaced.",
        "is_conformed": "DAWAM derives it: a dimension is conformed when two or more tables "
        "reference it. Do not send it.",
    }


class GenerationService:
    def __init__(self, engine: sa.Engine, *, workspaces: WorkspaceService) -> None:
        self._engine = engine
        self._workspaces = workspaces

    def _warehouse(self, db: Session, workspace_id: uuid.UUID) -> DataWarehouseRecord:
        warehouse = db.scalars(
            sa.select(DataWarehouseRecord).where(DataWarehouseRecord.workspace_id == workspace_id)
        ).first()
        if warehouse is None:
            raise ApiError(404, "not_set_up", "The Data Warehouse has not been set up yet.")
        return warehouse

    # -- reading --------------------------------------------------------------------

    def inputs(
        self,
        user: User,
        workspace_id: uuid.UUID,
        *,
        layer: str | None = None,
    ) -> dict[str, Any]:
        """What the generator reads (owners and editors): the target platform and naming
        rules, the staging tables, the existing Core and Mart objects behind handles, the
        date dimension and the generated objects users deleted. With ``layer``, a run of that
        Layer: Core sees the Core tables; Mart sees Mart and, to reference, Core as it is.
        404 ``not_set_up``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db:
            warehouse = self._warehouse(db, workspace_id)
            model = _load(db, warehouse)
            staging = db.execute(
                sa.select(DwTableRecord, DwColumnRecord)
                .join(DwColumnRecord, DwColumnRecord.table_id == DwTableRecord.id)
                .where(
                    DwTableRecord.data_warehouse_id == warehouse.id,
                    DwTableRecord.layer == "staging",
                    DwTableRecord.status == "present",
                    DwColumnRecord.status == "present",
                )
                .order_by(DwTableRecord.name, DwColumnRecord.ordinal)
            ).all()
            staged: dict[str, list[dict[str, Any]]] = {}
            sources: dict[str, uuid.UUID] = {}
            for table, column in staging:
                if column.role == "audit":
                    continue
                if table.source_table_id is not None:
                    sources[table.name] = table.source_table_id
                staged.setdefault(table.name, []).append(
                    {
                        "name": column.name,
                        "type": _type(column.data_type),
                        "nullable": column.is_nullable,
                    }
                )
            date = model.date_dimension()
            rules = _rules(warehouse)
            indexed = has_indexes(warehouse.target_platform)
            hints = source_table_indexes(db, sources.values()) if indexed else {}
            return {
                "platform": warehouse.target_platform,
                "naming_rules": {
                    "case_style": rules.case_style,
                    "dimension_prefix": rules.dimension_prefix,
                    "fact_prefix": rules.fact_prefix,
                    "bridge_prefix": rules.bridge_prefix,
                },
                "staging": [
                    {"name": n, "columns": cs}
                    | (
                        {"source_indexes": _source_indexes(hints[sources[n]], cs)}
                        if n in sources and hints.get(sources[n])
                        else {}
                    )
                    for n, cs in staged.items()
                ],
                "dawam_adds": _dawam_adds(rules, warehouse.target_platform),
                **({"layer": layer} if layer is not None else {}),
                "existing": [
                    self._existing(model, t)
                    for t in model.tables
                    if layer != "core" or t.layer == "core"
                ],
                "date_dimension": {
                    "name": f"core.{date.name}" if date else DATE_HANDLE,
                    "exists": date is not None,
                },
            }

    @staticmethod
    def _existing(model: _Model, table: DwTableRecord) -> dict[str, Any]:
        names = {t.id: f"{t.layer}.{t.name}" for t in model.tables}
        out: dict[str, Any] = {
            "layer": table.layer,
            "name": table.name,
            "kind": table.kind,
            "generated": table.generation_key is not None,
        }
        for name in ("description", "grain", "fact_type", "scd_type"):
            if getattr(table, name):
                out[name] = getattr(table, name)
        if table.is_aggregate:
            out["is_aggregate"] = True
        if table.is_conformed:
            out["is_conformed"] = True
        if table.kind == "generated":
            return out  # DAWAM maintains its columns
        out["dawam_columns"] = [
            c.name
            for c in model.columns[table.id]
            if c.is_system or (c.role == "sk" and table.kind in ("dimension", "bridge"))
        ]
        out["columns"] = [
            {
                k: v
                for k, v in {
                    "name": c.name,
                    "type": _type(c.data_type),
                    "role": c.role,
                    "additivity": c.additivity,
                    "references": names.get(c.references_table_id, "date")
                    if c.references_table_id
                    else None,
                    "role_name": c.role_name,
                    # What a rerun keeps unless it means to change it: left out, the model
                    # could not repeat it, and the column would look changed.
                    "description": c.description or None,
                    "semantic_type": c.semantic_type,
                    "is_nullable": False if not c.is_nullable else None,
                    "scd_type_override": c.scd_type_override,
                }.items()
                if v is not None
            }
            for c in model.columns[table.id]
            if not c.is_system
        ]
        if has_indexes(model.warehouse.target_platform):
            refs = {c.id: c.name for c in model.columns[table.id]}
            out["indexes"] = [
                {"columns": [refs[i] for i in ids if i in refs]}
                for _, ids in model.indexes.get(table.id, [])
            ]
        return out

    # -- planning -------------------------------------------------------------------

    def plan(
        self,
        user: User,
        workspace_id: uuid.UUID,
        tables: Sequence[GeneratedTable],
        *,
        layer: str | None = None,
        kpis: Sequence[KpiHint] = (),
    ) -> GenerationPlan:
        """The items that bring the DW Schema to the model's ``tables`` (owners
        and editors). Nothing is changed. 422 ``invalid_generation`` lists every problem the
        model must fix (a foreign key to nothing, for example). Quality issues are review
        flags on kept items, and notes report what DAWAM decided on its own. With ``layer`` the run
        changes that Layer only: ``tables`` holds its tables, and the other Layer is left as
        it is."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        if not tables:
            raise _invalid("Describe at least one table.")
        if len(tables) > MAX_TABLES:
            raise _invalid(f"Generate at most {MAX_TABLES} tables at once.")
        with Session(self._engine) as db:
            warehouse = self._warehouse(db, workspace_id)
            model = _load(db, warehouse)
            if layer is not None:
                wrong = [f"{t.layer}.{t.name}" for t in tables if t.layer != layer]
                if wrong:
                    raise _invalid(
                        f"This run generates the {layer.title()} Layer only: describe only "
                        f"{layer} tables.",
                        [f"{w}: not a {layer} table." for w in wrong],
                    )
            planner = _Planner(db, model, layer=layer)
            plan = planner.plan(tables)
            if layer is not None:
                planner.cover(tables, kpis)  # adds to plan.notes
            return replace(plan, layer=layer)

    def plan_actions(
        self,
        user: User,
        workspace_id: uuid.UUID,
        actions: Sequence[DesignAction],
        *,
        layer: str,
        kpis: Sequence[KpiHint] = (),
    ) -> ActionPlan:
        """A Layer run's change-only answer (owners and editors): the plan of its valid
        actions, and the skipped ones with their reasons (``generation_actions``). Nothing is
        changed."""
        from .generation_actions import plan_actions

        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db:
            warehouse = self._warehouse(db, workspace_id)
            return plan_actions(db, warehouse, actions, layer=layer, kpis=kpis)


def _lookup_hint(target: _Target) -> str:
    """What a Core fact's foreign key to ``target`` gives as its lookup, spelled out: the
    shape, the dimension's natural keys in order, and the as-of date of an SCD2 one."""
    keys = ", ".join(target.nk_names) or "its natural key"
    count = len(target.nk_names) or target.nk_count
    inputs = ", ".join(['"stg_table.column"'] * max(count, 1))
    as_of = ', "as_of_input": "stg_table.date_column"' if target.scd_type == 2 else ""
    text = (
        f"A Core fact's foreign key to {target.name or 'a dimension'} gives a `lookup`, "
        f'`{{"nk_inputs": [{inputs}]{as_of}}}`: for each natural key of the dimension, in '
        f"order ({keys}), the staging column of this fact's source that holds it."
    )
    if as_of:
        text += " The dimension is SCD2: as_of_input is the staging date the row is as of."
    return text + " Leave the foreign key out when the fact's staging has no such column."


@dataclass
class _Target:
    """A table a foreign key may point at: an existing one, or one this plan creates."""

    id: uuid.UUID
    layer: str
    kind: str
    is_conformed: bool
    scd_type: int | None
    nk_count: int
    item_key: str | None
    """The create item it depends on, when the plan creates it."""
    key: str | None = None
    """The name of its key, which a foreign key to it is named after."""
    key_type: Mapping[str, Any] | None = None
    """Its key's data type, which every foreign key to it takes."""
    record: DwTableRecord | None = None
    derived_conformed: bool = False
    """Two or more tables reference it once the plan is applied."""
    name: str = ""
    """Its ``layer.table`` name, for the messages that point at it."""
    nk_names: tuple[str, ...] = ()
    """Its natural-key columns, in order: a lookup gives one staging input for each."""

    @property
    def keeps_conformed(self) -> bool:
        """A member set the flag of this existing table (by hand, or on a table they made):
        it is kept, as other hand-edited fields are."""
        record = self.record
        return record is not None and (
            record.generation_key is None or "is_conformed" in record.edited_fields
        )


class _Planner:
    def __init__(self, db: Session, model: _Model, *, layer: str | None = None) -> None:
        self._db = db
        self._model = model
        self._layer = layer
        """A run of one Layer: the other Layer's tables get only what DAWAM derives
        (``is_conformed``), which is recomputed after an accept, never suggested."""
        self._warehouse = model.warehouse
        self._platform = model.warehouse.target_platform
        self._rules = editing_rules(lambda: datetime.min)
        self._limit = max_identifier_length(self._platform)  # type: ignore[arg-type]
        self._audit = [name for name, _, _ in audit_columns(_rules(model.warehouse))]
        self._problems: list[str] = []
        self._notes: list[GenerationNote] = []
        self.indexes_left_out: list[tuple[str, GeneratedIndex, str]] = []
        self._index_of: dict[str, tuple[str, GeneratedIndex]] = {}  # item key -> its index
        """The indexes left out on their own: (their table, as the plan names it; the index;
        why)."""
        self._renamed: set[tuple[str, str]] = set()  # (layer, name) a rename of the plan takes
        self._by_id: dict[uuid.UUID, _Target] = {}

    def _problem(self, where: str, message: str) -> None:
        self._problems.append(f"{where}: {message}")

    def _note(self, code: str, where: str, message: str) -> None:
        self._notes.append(GenerationNote(code, where, message))

    def plan(self, specs: Sequence[GeneratedTable]) -> GenerationPlan:
        model = self._model
        by_handle = model.by_handle
        matched: list[tuple[GeneratedTable, DwTableRecord | None]] = []
        claimed: set[uuid.UUID] = set()
        for spec in specs:
            where = f"{spec.layer}.{spec.name}"
            record = None
            if spec.handle:
                found = by_handle.get(spec.handle)
                if not isinstance(found, DwTableRecord):
                    self._note(
                        "unknown_handle",
                        where,
                        f"No table has the handle {spec.handle!r}; it is proposed as new.",
                    )
                elif found.id in claimed:
                    self._note(
                        "handle_used_twice",
                        where,
                        f"Another table already used the handle {spec.handle!r}; this one "
                        "is proposed as new.",
                    )
                elif found.layer != spec.layer or found.kind != spec.kind:
                    self._problem(
                        where,
                        f"{spec.handle} is a {found.layer} {found.kind}; a table keeps its "
                        "layer and kind (leave the handle out to propose a new table).",
                    )
                    continue
                else:
                    record = found
                    claimed.add(found.id)
            matched.append((spec, record))

        # A table without a usable handle whose name is an unclaimed table of its Layer is
        # that table.
        for index, (spec, record) in enumerate(matched):
            if record is not None:
                continue
            same = next(
                (
                    t
                    for t in self._model.tables
                    if t.layer == spec.layer
                    and t.kind == spec.kind
                    and t.name.lower() == spec.name.lower()
                    and t.id not in claimed
                ),
                None,
            )
            if same is not None:
                claimed.add(same.id)
                matched[index] = (spec, same)

        creates = self._creates(matched)
        targets = self._targets(matched, creates)
        self._conform(matched, creates, targets)
        date_item = self._date_item(matched, targets)
        items: list[ProposedItem] = []
        if date_item is not None:
            items.append(date_item)
        # Layer by layer, creates before updates: a Mart table may need a Core dimension
        # created, or made conformed, before it.
        planned = {r.id for _, r in matched if r is not None}
        for layer in MODEL_LAYERS:
            # A rename that frees a name a new table takes goes first.
            reused = {
                creates[i][1].lower()
                for i, (s, r) in enumerate(matched)
                if r is None and i in creates and s.layer == layer
            }
            freeing = {
                r.id
                for s, r in matched
                if r is not None and r.layer == layer and r.name.lower() in reused
            }
            # Only the table's own update (the rename) goes first: its columns may reference a
            # table created below, so they follow the creates.
            freed_rest: list[ProposedItem] = []
            for spec, record in matched:
                if record is not None and record.id in freeing:
                    for item in self._update_table(spec, record, targets):
                        if item.object_type == TABLE and item.object_id == record.id:
                            items.append(item)
                        else:
                            freed_rest.append(item)
            new_items: list[tuple[str, int, ProposedItem]] = []
            for index, (spec, record) in enumerate(matched):
                if record is None and index in creates and spec.layer == layer:
                    item = self._create_table(spec, creates[index], targets)
                    if item is not None:
                        new_items.append((spec.kind, index, item))
            new_items.sort(key=lambda t: (_KIND_ORDER[t[0]], t[1]))
            items += [i for *_, i in new_items]
            items += freed_rest
            for spec, record in matched:
                if record is not None and record.layer == layer and record.id not in freeing:
                    items += self._update_table(spec, record, targets)
            for table in model.tables:
                if table.layer == layer and table.id not in planned:
                    items += self._untouched_table(
                        table, derived_only=self._layer not in (None, layer)
                    )
        items = self._unconform_last(self._after_conformed(items))
        if not self._problems:
            left = self._dry_run(items)
            items = [i for i in items if i.key not in left]
        if self._problems:
            raise _invalid(
                f"The model has {len(self._problems)} problem(s); fix them and call again.",
                self._problems,
            )
        origin = "regeneration" if any(t.generation_key for t in model.tables) else "ai"
        return GenerationPlan(origin, items, self._notes)

    def cover(self, specs: Sequence[GeneratedTable], kpis: Sequence[KpiHint]) -> None:
        """Note each KPI no fact of the design seems to measure (a word of its name or
        text in no fact's name or columns), with the Staging tables sharing its words. A
        Mart run counts the Core facts as they stand. Unused Staging tables are never
        flagged."""
        model = self._model
        facts = [_words(t.name, *(c.name for c in t.columns)) for t in specs if t.kind == "fact"]
        if self._layer == "mart":
            facts += [
                _words(t.name, *(c.name for c in model.columns[t.id]))
                for t in model.tables
                if t.layer == "core" and t.kind == "fact"
            ]
        for kpi in kpis:
            wanted = _words(kpi.name, kpi.text)
            if not wanted or any(wanted & fact for fact in facts):
                continue
            staged = sorted(
                name for name, columns in model.staging.items() if wanted & _words(name, *columns)
            )
            hint = (
                f" Staging has {', '.join(staged[:5])}: add the facts the KPI needs from "
                "them, or say in one line why the data isn't there."
                if staged
                else " No Staging table matches its words: say in one line why the data "
                "isn't there."
            )
            self._note(
                "kpi_not_covered",
                kpi.name,
                f"No fact of this design seems to measure the KPI {kpi.name!r}." + hint,
            )

    # -- what DAWAM derives and adds ------------------------------------------------

    def _conform(
        self,
        matched: Sequence[tuple[GeneratedTable, DwTableRecord | None]],
        creates: Mapping[int, tuple[uuid.UUID, str, list[dict[str, str]]]],
        targets: Mapping[str, _Target],
    ) -> None:
        """Derive each dimension's ``is_conformed`` from the model as it will be after the
        plan: conformed when two or more tables reference it. A member's flag is kept."""
        model = self._model
        refs: dict[uuid.UUID, set[uuid.UUID]] = {}

        def add(dimension_id: uuid.UUID | None, table_id: uuid.UUID) -> None:
            if dimension_id is not None and dimension_id != table_id:
                refs.setdefault(dimension_id, set()).add(table_id)

        in_plan: set[uuid.UUID] = set()
        for index, (spec, record) in enumerate(matched):
            if record is not None:
                own = record.id
            elif index in creates:
                own = creates[index][0]
            else:
                continue
            in_plan.add(own)
            for column in spec.columns:
                if column.role != "fk" or not column.references:
                    continue
                target = targets.get(column.references.lower())
                add(target.id if target else None, own)
            if record is not None:
                kept = {c.handle for c in spec.columns if c.handle}
                for existing in model.columns[record.id]:
                    if model.handle_of.get(existing.id) not in kept:
                        add(existing.references_table_id, record.id)
        for table in model.tables:
            if table.id not in in_plan:
                for existing in model.columns[table.id]:
                    add(existing.references_table_id, table.id)
        for target in self._by_id.values():
            if target.kind != "dimension":
                continue
            target.derived_conformed = len(refs.get(target.id, ())) >= 2
            if target.keeps_conformed:
                # A member's flag stands.
                assert target.record is not None
                target.is_conformed = target.record.is_conformed
            else:
                target.is_conformed = target.derived_conformed

    def _reserved(
        self,
        kind: str,
        name: str,
        history: bool,
        existing: Sequence[DwColumnRecord] | None = None,
    ) -> dict[str, str]:
        """The columns DAWAM adds to a table (lower-cased name -> name): its key, the SCD2
        housekeeping columns of a dimension that keeps history and the audit columns; for
        an existing table, also the ones it already added."""
        out: dict[str, str] = {}
        key = key_name(name, kind, self._platform)
        if key is not None and existing is None:
            out[key.lower()] = key
        if kind == "dimension" and history:
            out |= {n.lower(): n for n in HOUSEKEEPING_NAMES}
        out |= {n.lower(): n for n in self._audit}
        for column in existing or ():
            if column.is_system or (column.role == "sk" and kind in ("dimension", "bridge")):
                out[column.name.lower()] = column.name
        return out

    def _audit_item(self, record: DwTableRecord) -> ProposedItem | None:
        """DAWAM's audit columns for an existing table that lacks them. A column that
        already has one of those names is kept, and gets no duplicate."""
        if record.kind == "generated":
            return None
        have = {c.name.lower(): c for c in self._model.columns[record.id]}
        missing: list[str] = []
        for name in self._audit:
            column = have.get(name.lower())
            if column is None:
                missing.append(name)
            elif not column.is_system:
                self._note(
                    "audit_column_kept",
                    f"{record.layer}.{record.name}.{column.name}",
                    "The table already has a column of this name, so DAWAM keeps it and adds "
                    "no audit column of that name.",
                )
        if not missing:
            return None
        return ProposedItem(
            key=f"a:{record.id}",
            object_type=TABLE,
            operation="update",
            object_id=record.id,
            label=f"{record.layer}.{record.name} (audit columns {', '.join(missing)})",
            payload={AUDIT_COLUMNS: True, PROVENANCE: GENERATION},
            base_values={},
        )

    def _untouched_table(
        self, record: DwTableRecord, *, derived_only: bool = False
    ) -> list[ProposedItem]:
        """An existing table the model left out still gets what DAWAM derives and adds
        (``derived_only``: what it derives, for a table of the Layer the run leaves alone)."""
        items: list[ProposedItem] = []
        target = self._by_id.get(record.id)
        if record.kind == "dimension" and target is not None and not target.keeps_conformed:
            plain, conflict = self._split(record, {"is_conformed": target.derived_conformed})
            label = f"{record.layer}.{record.name}"
            items += self._items(TABLE, record, label, plain, conflict, [])
        if derived_only:
            return items
        audit = self._audit_item(record)
        if audit is not None:
            items.append(audit)
        return items

    @staticmethod
    def _after_conformed(items: list[ProposedItem]) -> list[ProposedItem]:
        """A Mart item that references a Core dimension this plan makes conformed depends on
        that item, so it never applies before it."""
        conformed = {
            str(i.object_id): i.key
            for i in items
            if i.object_type == TABLE
            and i.operation == "update"
            and not i.is_conflict
            and i.payload.get("is_conformed") is True
        }
        if not conformed:
            return items
        out: list[ProposedItem] = []
        for item in items:
            if item.label.startswith("mart."):
                refs = [item.payload.get("references_table_id")] + [
                    c.get("references_table_id") for c in item.payload.get("columns") or []
                ]
                extra = [conformed[r] for r in refs if r in conformed]
                extra = [k for k in dict.fromkeys(extra) if k not in item.depends_on]
                if extra:
                    item = replace(item, depends_on=[*item.depends_on, *extra])
            out.append(item)
        return out

    @staticmethod
    def _unconform_last(items: list[ProposedItem]) -> list[ProposedItem]:
        """A dimension stops being conformed only after every other item: a Mart item of
        the plan may first move the reference that kept it conformed elsewhere, and it
        depends on those items: accepting it applies them too, rejecting them rejects it.
        (A plan never deletes a column or a table, so moving a reference is the only way.)"""
        out: list[ProposedItem] = []
        last: list[ProposedItem] = []

        def moving_away(dimension_id: str) -> list[str]:
            return [
                i.key
                for i in items
                if i.object_type == COLUMN
                and i.operation == "update"
                and "references_table_id" in i.payload
                and (i.base_values or {}).get("references_table_id") == dimension_id
                and i.payload["references_table_id"] != dimension_id
            ]

        for item in items:
            if (
                item.object_type == TABLE
                and item.operation == "update"
                and not item.is_conflict
                and item.payload.get("is_conformed") is False
            ):
                rest = {k: v for k, v in item.payload.items() if k != "is_conformed"}
                base = dict(item.base_values or {})
                last.append(
                    replace(
                        item,
                        key=f"{item.key}:unconform",
                        payload={"is_conformed": False, PROVENANCE: GENERATION},
                        base_values={"is_conformed": base.pop("is_conformed", True)},
                        depends_on=moving_away(str(item.object_id)),
                    )
                )
                if set(rest) - {PROVENANCE}:
                    out.append(replace(item, payload=rest, base_values=base))
                continue
            out.append(item)
        return out + last

    def _dry_run(self, items: Sequence[ProposedItem]) -> set[str]:
        """Apply the items with the real handlers, in the order they are accepted, and roll
        everything back: whatever an apply would refuse becomes a problem, except an existing
        table's index, which is left out on its own (the keys of those items are returned).
        Planning leaves no trace and holds no lock once it returns.

        No savepoint is ever released: SQLAlchemy runs a session's commit hooks on a
        RELEASE too, and the score trigger's hook then scores the warehouse from another
        connection, which waits forever on the rows this transaction holds. A savepoint is
        rolled back when its item fails and otherwise stays open under the next one."""
        db = self._db
        workspace_id = self._warehouse.workspace_id
        handlers: dict[str, DwTableHandler | DwColumnHandler | DwIndexHandler] = {
            TABLE: DwTableHandler(),
            COLUMN: DwColumnHandler(),
            INDEX: DwIndexHandler(),
        }
        at = datetime.now(UTC)
        failed: set[str] = set()
        try:
            for item in items:
                if any(d in failed for d in item.depends_on):
                    failed.add(item.key)
                    continue
                handler = handlers[item.object_type]
                where = item.label.split(" (")[0]
                savepoint = db.begin_nested()
                try:
                    handler.validate(db, workspace_id, item.operation, item.object_id, item.payload)
                    handler.apply(
                        db,
                        workspace_id,
                        item.operation,
                        item.object_id,
                        item.payload,
                        at=at,
                        scope=GENERATOR,
                    )
                    db.flush()
                except ApiError as exc:
                    savepoint.rollback()
                    failed.add(item.key)
                    if item.key in self._index_of:  # an index never costs its table
                        self._leave_out_index(*self._index_of[item.key], exc.message)
                        continue
                    column = exc.details.get("column")
                    self._problem(f"{where}.{column}" if column else where, exc.message)
                except IntegrityError:
                    savepoint.rollback()
                    failed.add(item.key)
                    self._problem(where, "A name it uses is already taken.")
        finally:
            db.rollback()  # the whole transaction, with every savepoint: no trace, no lock
        return failed & self._index_of.keys()

    # -- tables to create -----------------------------------------------------------

    def _creates(
        self, matched: Sequence[tuple[GeneratedTable, DwTableRecord | None]]
    ) -> dict[int, tuple[uuid.UUID, str, list[dict[str, str]]]]:
        """For each table to create: its id, its (free) name and its review flags."""
        model = self._model
        # The names the layers hold once the plan is applied: a rename frees its old name
        # and takes its new one.
        taken = {
            layer: {t.name.lower() for t in model.tables if t.layer == layer}
            for layer in MODEL_LAYERS
        }
        for spec, record in matched:
            if record is not None and spec.name.lower() != record.name.lower():
                taken[record.layer].discard(record.name.lower())
        for spec, record in matched:
            if record is not None and spec.name.lower() != record.name.lower():
                taken[spec.layer].add(spec.name.lower())
        unclaimed = [t for t in model.tables if t.id not in {r.id for _, r in matched if r}]
        out: dict[int, tuple[uuid.UUID, str, list[dict[str, str]]]] = {}
        asked: set[str] = set()
        for index, (spec, record) in enumerate(matched):
            if record is not None:
                continue
            where = f"{spec.layer}.{spec.name}"
            try:
                name = _identifier(self._platform, spec.name, "name", "table name")
            except ApiError as exc:
                self._problem(where, exc.message)
                continue
            if where.lower() in asked:
                self._problem(where, "Two new tables have this name.")
                continue
            asked.add(where.lower())
            flags: list[dict[str, str]] = []
            clash = next(
                (
                    t
                    for t in model.tables
                    if t.layer == spec.layer and t.name.lower() == name.lower()
                ),
                None,
            )
            if clash is not None and clash.id not in {r.id for _, r in matched if r}:
                self._problem(
                    where,
                    f"{where} already exists (handle {model.handle_of[clash.id]}). Send it with "
                    "that handle to change it, or choose another name.",
                )
                continue
            duplicate = self._duplicate_of(spec, name, unclaimed)
            if duplicate is not None:
                label = f"{duplicate.layer}.{duplicate.name}"
                flags.append(
                    {"code": "possible_duplicate", "message": f"Possible duplicate of {label}."}
                )
                self._note(
                    "possible_duplicate",
                    where,
                    f"Proposed as new and flagged as a possible duplicate of {label} (give "
                    "its handle to change that table instead).",
                )
            if name.lower() in taken[spec.layer]:
                self._problem(
                    where,
                    f"{where} is the name of another table in this plan; choose another name.",
                )
                continue
            taken[spec.layer].add(name.lower())
            out[index] = (uuid.uuid4(), name, flags)
        return out

    def _duplicate_of(
        self, spec: GeneratedTable, name: str, candidates: Sequence[DwTableRecord]
    ) -> DwTableRecord | None:
        same_layer = [t for t in candidates if t.layer == spec.layer]
        for table in same_layer:
            if table.name.lower() == name.lower():
                return table
        wanted = {c.name.lower() for c in spec.columns if c.role != "sk"}
        best, score = None, 0.0
        for table in same_layer:
            have = {
                c.name.lower()
                for c in self._model.columns[table.id]
                if not c.is_system and c.role != "sk"
            }
            similarity = _jaccard(wanted, have) if min(len(wanted), len(have)) >= 2 else 0.0
            if similarity >= SIMILAR_COLUMNS and similarity > score:
                best, score = table, similarity
        return best

    # -- what a foreign key may point at -------------------------------------------

    def _targets(
        self,
        matched: Sequence[tuple[GeneratedTable, DwTableRecord | None]],
        creates: Mapping[int, tuple[uuid.UUID, str, list[dict[str, str]]]],
    ) -> dict[str, _Target]:
        """Every way the model may name a table (handle, ``layer.name``, plain name),
        lower-cased. Tables of the plan win over existing ones of the same name."""
        model = self._model
        out: dict[str, _Target] = {}

        def add(target: _Target, layer: str, *names: str) -> None:
            for name in names:
                out.setdefault(f"{layer}.{name}".lower(), target)
                out.setdefault(name.lower(), target)

        for index, (spec, record) in enumerate(matched):
            nks = tuple(c.name for c in spec.columns if c.role == "nk")
            nk = len(nks)
            scd = spec.scd_type if spec.kind == "dimension" else None
            if spec.kind == "dimension" and scd is None:
                scd = 1
            if record is not None:
                target = _Target(
                    record.id,
                    record.layer,
                    record.kind,
                    record.is_conformed,
                    scd,
                    nk,
                    None,
                    key=self._key_of(record),
                    key_type=self._key_type_of(record),
                    record=record,
                    name=f"{record.layer}.{record.name}",
                    nk_names=nks,
                )
                out[model.handle_of[record.id]] = target
                add(target, spec.layer, spec.name, record.name)
            elif index in creates:
                table_id, name, _ = creates[index]
                target = _Target(
                    table_id,
                    spec.layer,
                    spec.kind,
                    False,
                    scd,
                    nk,
                    f"t:{table_id}",
                    key=key_name(name, spec.kind, self._platform),
                    key_type=SURROGATE_KEY_TYPE,
                    name=f"{spec.layer}.{name}",
                    nk_names=nks,
                )
                add(target, spec.layer, spec.name, name)
            else:
                continue
            self._by_id[target.id] = target
        for table in model.tables:
            target = self._by_id.get(table.id)
            if target is None:
                nks = tuple(
                    c.name for c in model.columns[table.id] if c.role == "nk" and not c.is_system
                )
                nk = len(nks)
                target = _Target(
                    table.id,
                    table.layer,
                    table.kind,
                    table.is_conformed,
                    table.scd_type,
                    nk,
                    None,
                    key=self._key_of(table),
                    key_type=self._key_type_of(table),
                    record=table,
                    name=f"{table.layer}.{table.name}",
                    nk_names=nks,
                )
                self._by_id[table.id] = target
            out.setdefault(model.handle_of[table.id], target)
            add(target, table.layer, table.name)
        date = model.date_dimension()
        if date is not None:
            out.setdefault(DATE_HANDLE, out[model.handle_of[date.id]])
        else:
            name = generated_table_name(_rules(self._warehouse), "date")
            target = _Target(
                uuid.uuid4(),
                "core",
                "generated",
                True,
                None,
                0,
                "date",
                key=DATE_KEY,
                key_type=DATE_KEY_TYPE,
            )
            out[DATE_HANDLE] = target
            add(target, "core", name)
        return out

    def _check_name(
        self,
        layer: str,
        name: str,
        flags: list[dict[str, str]],
        *,
        kind: str | None = None,
    ) -> None:
        """Flag naming conventions on a new or renamed table (``kind``) or column.
        Identifier validation and collisions are checked separately."""
        rules = _rules(self._warehouse)
        found = (
            check_table_name(rules, layer=layer, kind=kind, name=name)
            if kind is not None
            else check_column_name(rules, layer=layer, name=name)
        )
        if found:
            flags.append(
                {
                    "code": "naming_convention",
                    "message": "The name breaks the naming rules: "
                    + " ".join(v.message for v in found),
                }
            )

    def _key_type_of(self, table: DwTableRecord) -> Mapping[str, Any] | None:
        """The data type of an existing dimension's key."""
        for column in self._model.columns[table.id]:
            if column.role == "sk":
                return {"type": column.data_type.get("type")} | {
                    k: v for k, v in column.data_type.items() if k != "type" and v is not None
                }
        return None

    def _key_of(self, table: DwTableRecord) -> str | None:
        """The name of an existing dimension's key (its surrogate key column)."""
        for column in self._model.columns[table.id]:
            if column.role == "sk":
                return column.name
        return None

    def _date_item(
        self,
        matched: Sequence[tuple[GeneratedTable, DwTableRecord | None]],
        targets: Mapping[str, _Target],
    ) -> ProposedItem | None:
        """The built-in date dimension, when a foreign key needs it and there is none."""
        date = targets[DATE_HANDLE]
        if date.item_key is None:
            return None
        wanted = any(
            c.references and targets.get(c.references.lower()) is date
            for spec, _ in matched
            for c in spec.columns
        )
        if not wanted:
            return None
        self._note(
            "date_dimension_added",
            "core.date",
            "There was no date dimension, so the built-in one is suggested too.",
        )
        return ProposedItem(
            key="date",
            object_type=TABLE,
            operation="create",
            label=f"core.{generated_table_name(_rules(self._warehouse), 'date')}",
            payload={
                "builtin": "date",
                "layer": "core",
                "id": str(date.id),
                "generation_key": uuid.uuid4().hex,
                PROVENANCE: GENERATION,
            },
        )

    def _reference(
        self, where: str, layer: str, own_id: uuid.UUID, column: GeneratedColumn, targets: Mapping
    ) -> _Target | None:
        if column.role != "fk":
            if column.references:
                self._problem(where, "Only a foreign key (role fk) references a table.")
            return None
        if not column.references:
            self._problem(
                where,
                "A foreign key names the dimension it references: set the column's "
                "`references` (a dimension's name, or `date`).",
            )
            return None
        target = targets.get(column.references.lower())
        if target is None:
            self._problem(where, f"References {column.references!r}, which is no table.")
            return None
        if target.id == own_id:
            self._problem(where, "A table cannot reference itself.")
            return None
        if target.kind not in ("dimension", "generated"):
            self._problem(where, f"References {column.references!r}, which is not a dimension.")
            return None
        # A Mart table may reference any Core dimension: the reference itself makes it
        # conformed (two or more tables), as DAWAM derives it on accept.
        if target.layer != layer and not (layer == "mart" and target.layer == "core"):
            self._problem(
                where,
                "A table references dimensions of its own Layer; a Mart table may also "
                "reference Core dimensions.",
            )
            return None
        return target

    def _lookup(
        self,
        where: str,
        layer: str,
        kind: str,
        column: GeneratedColumn,
        target: _Target | None,
    ) -> dict[str, Any] | None:
        if not column.lookup:
            return None
        if layer != "core" or kind != "fact" or target is None:
            # A lookup is optional here: it never costs the column or its table.
            self._note(
                "lookup_not_needed",
                where,
                "Only a Core fact's foreign key has a lookup; this one is left out.",
            )
            return None
        if target.kind == "generated":
            self._note(
                "lookup_not_needed",
                where,
                "The date dimension's key is computed from the date; no lookup is kept.",
            )
            return None
        raw = column.lookup
        nk_inputs = list(raw.get("nk_inputs") or [])
        as_of = raw.get("as_of_input") or None
        for text in [*nk_inputs, *([as_of] if as_of else [])]:
            table, _, name = str(text).partition(".")
            if name.lower() not in self._model.staging.get(table.lower(), set()):
                self._problem(where, f"The lookup input {text!r} is no staging column.")
                return None
        if not nk_inputs or len(nk_inputs) != target.nk_count:
            self._problem(where, _lookup_hint(target))
            return None
        if target.scd_type == 2 and not as_of:
            self._problem(where, _lookup_hint(target))
            return None
        spec: dict[str, Any] = {"nk_inputs": nk_inputs}
        if as_of:
            spec["as_of_input"] = as_of
        return spec

    # -- creates --------------------------------------------------------------------

    def _column_payload(
        self,
        where: str,
        layer: str,
        kind: str,
        own_id: uuid.UUID,
        column: GeneratedColumn,
        targets: Mapping[str, _Target],
        *,
        new: bool,
    ) -> tuple[dict[str, Any], str | None, _Target | None] | None:
        """A checked column, the create item its foreign key needs and the table it points
        at. A ``new`` column (one the model adds) also follows what DAWAM decides: no audit
        columns, foreign keys named by DAWAM, a Core fact's foreign key with a lookup."""
        if new and column.role == "audit":
            self._problem(where, "DAWAM adds the audit columns itself; leave this one out.")
            return None
        target = self._reference(where, layer, own_id, column, targets)
        # A foreign key takes its key's type, whatever the model wrote: an integer key to a
        # bigint key overflows and joins across types are slow.
        data_type = dict(target.key_type) if target and target.key_type else dict(column.data_type)
        try:
            fields = self._rules._column_fields(
                self._warehouse,
                {
                    "name": column.name,
                    "data_type": data_type,
                    "role": column.role,
                    "is_nullable": column.is_nullable,
                    "additivity": column.additivity,
                    "scd_type_override": column.scd_type_override,
                    "role_name": column.role_name,
                    "description": column.description or "",
                    "semantic_type": column.semantic_type,
                },
                partial=False,
            )
            check_column_shape(kind, {**fields, "references_table_id": None})
        except ApiError as exc:
            name = str(exc.details.get("field") or "")
            name = _FIELDS.get(name, name)
            self._problem(where, f"{exc.message} (the column's `{name}`)" if name else exc.message)
            return None
        fields["references_table_id"] = str(target.id) if target else None
        if new and target is not None and not self._name_foreign_key(where, target, fields):
            return None
        flags = fields.setdefault("review_flags", [])
        if new and column.role != "fk":
            self._check_name(layer, fields["name"], flags)
        if not fields["description"]:
            flags.append({"code": "missing_description", "message": "Add a business description."})
        if column.role == "measure" and not fields["additivity"]:
            flags.append(
                {
                    "code": "missing_additivity",
                    "message": "Set the measure's `additivity` (additive, semi_additive or "
                    "non_additive).",
                }
            )
        lookup = self._lookup(where, layer, kind, column, target)
        if lookup is not None:
            fields["lookup"] = lookup
        elif (
            new
            and not column.lookup
            and layer == "core"
            and kind == "fact"
            and target is not None
            and target.kind != "generated"
            and target is not targets.get(DATE_HANDLE)
        ):
            self._problem(where, _lookup_hint(target))
        return fields, target.item_key if target else None, target

    def _name_foreign_key(self, where: str, target: _Target, fields: dict[str, Any]) -> bool:
        """DAWAM names a new foreign key after the key it points to, prefixed with its role
        name; over the platform's limit it is shortened with a stable hash and flagged."""
        key = target.key or fields["name"]
        wanted = f"{fields['role_name']}_{key}" if fields["role_name"] else key
        name = wanted
        if len(wanted.encode()) > self._limit:
            suffix = "_" + stable_hash(wanted)
            name = wanted[: self._limit - len(suffix)].rstrip("_") + suffix
            fields["review_flags"] = [
                {
                    "code": "truncated",
                    "message": f"The name {wanted} is over the platform's {self._limit}-byte "
                    "limit.",
                }
            ]
        try:
            name = _identifier(self._platform, name, "name", "column name")
        except ApiError as exc:
            self._problem(where, exc.message)
            return False
        if name != fields["name"]:
            self._note(
                "foreign_key_named",
                where,
                f"DAWAM names this foreign key {name}, after the key it points to.",
            )
        fields["name"] = name
        return True

    def _create_table(
        self,
        spec: GeneratedTable,
        create: tuple[uuid.UUID, str, list[dict[str, str]]],
        targets: Mapping[str, _Target],
    ) -> ProposedItem | None:
        table_id, name, flags = create
        where = f"{spec.layer}.{spec.name}"
        self._check_name(spec.layer, name, flags, kind=spec.kind)
        if not spec.description.strip():
            flags.append({"code": "missing_description", "message": "Add a business description."})
        if spec.layer == "mart" and spec.kind == "dimension":
            copied = next(
                (
                    t
                    for t in self._model.tables
                    if t.layer == "core" and t.name.lower() == name.lower()
                ),
                None,
            )
            if copied is not None:
                flags.append(
                    {
                        "code": "possible_mart_copy",
                        "message": f"Core already has core.{copied.name}. Check whether the Mart "
                        "can use that dimension.",
                    }
                )
        history = spec.scd_type == 2 or any(c.scd_type_override == 2 for c in spec.columns)
        reserved = self._reserved(spec.kind, name, history)
        columns: list[dict[str, Any]] = []
        depends: list[str] = []
        names: dict[str, str] = {}  # lower-cased name -> role
        finals: dict[str, str] = dict(reserved)  # what an index may name -> the column's name
        aliases: dict[str, set[str]] = {}  # a guessed name (``_loose``) -> the columns it may be
        roles: set[tuple[uuid.UUID, str]] = set()  # (dimension, role name) of each FK
        for column in spec.columns:
            if column.role == "sk" and spec.kind in ("dimension", "bridge"):
                continue  # DAWAM adds the surrogate (or group) key
            col_where = f"{where}.{column.name}"
            if column.name.lower() in reserved:
                self._problem(col_where, _reserved_message(column.name))
                continue
            checked = self._column_payload(
                col_where, spec.layer, spec.kind, table_id, column, targets, new=True
            )
            if checked is None:
                continue
            fields, needs, target = checked
            if target is not None:
                role = (fields["role_name"] or "").lower()
                if (target.id, role) in roles:
                    self._problem(
                        col_where,
                        "This table already has a foreign key to that dimension"
                        + (
                            f" in the role {fields['role_name']!r}."
                            if role
                            else "; give each a role name."
                        ),
                    )
                    continue
                roles.add((target.id, role))
            final = fields["name"].lower()
            if final in reserved or final in names:
                if column.role == "fk" or names.get(final) == "fk":
                    self._problem(col_where, _fk_collision(fields["name"]))
                else:
                    self._problem(col_where, "Two columns have this name.")
                continue
            names[final] = column.role
            if target is None:
                finals.setdefault(column.name.lower(), fields["name"])
            else:  # two foreign keys may be declared under one name: never guessed between
                for alias in _fk_aliases(final, column.name, fields["role_name"], target):
                    aliases.setdefault(alias, set()).add(fields["name"])
            finals[final] = fields["name"]
            fields["generation_key"] = uuid.uuid4().hex
            columns.append(fields)
            if needs and needs not in depends:
                depends.append(needs)
        payload: dict[str, Any] = {
            "id": str(table_id),
            "generation_key": uuid.uuid4().hex,
            "layer": spec.layer,
            "kind": spec.kind,
            "name": name,
            "description": spec.description or "",
            "review_flags": flags,
            "columns": columns,
            AUDIT_COLUMNS: True,
            PROVENANCE: GENERATION,
        }
        for final_name in finals.values():  # a plain column may be the one a guess means too
            aliases.setdefault(_loose(final_name), set()).add(final_name)
        aliases.pop("", None)
        indexes = self._new_indexes(where, spec, finals, aliases)
        if indexes:
            payload["indexes"] = indexes
        if spec.kind == "fact":
            payload |= _fact_fields(spec, flags)
        if spec.kind == "dimension":
            payload |= {
                "scd_type": 1 if spec.scd_type is None else spec.scd_type,
                "is_conformed": self._by_id[table_id].is_conformed,
            }
        label = f"{spec.layer}.{name}"
        duplicate = next((f["message"] for f in flags if f["code"] == "possible_duplicate"), None)
        if duplicate:
            label += f" ({duplicate.rstrip('.').lower()})"
        return ProposedItem(
            key=f"t:{table_id}",
            object_type=TABLE,
            operation="create",
            label=label,
            payload=payload,
            depends_on=depends,
        )

    # -- indexes --------------------------------------------------------------------

    def _wanted_indexes(self, where: str, spec: GeneratedTable) -> Sequence[GeneratedIndex]:
        if spec.indexes and not has_indexes(self._platform):
            label = platform_profile(self._platform).label  # type: ignore[arg-type]
            self._note(
                "indexes_unsupported",
                where,
                f"{label} has no indexes, so DAWAM suggests none; leave `indexes` out.",
            )
            return ()
        return spec.indexes

    def _leave_out_index(self, where: str, index: GeneratedIndex, message: str) -> None:
        """An index is optional: one DAWAM can't resolve is left out on its own, with a note,
        and never costs its table."""
        self._note(INDEX_LEFT_OUT, f"{where} index ({', '.join(index.columns)})", message)
        self.indexes_left_out.append((where, index, message))

    def _index_columns[T](
        self,
        where: str,
        index: GeneratedIndex,
        find: Callable[[str], T | None],
        aliases: Mapping[str, set[str]],
        columns: Sequence[str],
    ) -> list[T] | None:
        """An index's columns, each by a name ``find`` knows or, for a foreign key, by a
        guess at its name (``aliases``, by ``_loose`` name; one that could be two columns is
        never guessed). None when one can't be resolved: the index is left out, its reason
        listing the table's ``columns``."""
        out: list[T] = []
        missing: list[str] = []
        unsure: list[str] = []
        for ref in index.columns:
            if not ref.strip():
                unsure.append("An index column is blank; name each column.")
                continue
            found = find(ref)
            if found is None:
                hits = sorted(n for n in aliases.get(_loose(ref), set()) if find(n) is not None)
                if len(hits) > 1:
                    unsure.append(f"{ref} could be {' or '.join(hits)}; name one.")
                    continue
                found = find(hits[0]) if hits else None
            if found is None:
                missing.append(ref)
                continue
            out.append(found)
        problems = unsure
        if missing or not index.columns:
            problems = [
                f"{', '.join(missing) or 'Nothing'}: no column of this table; its columns are "
                f"{', '.join(dict.fromkeys(columns))}.",
                *unsure,
            ]
        if problems:
            self._leave_out_index(where, index, " ".join(problems))
            return None
        return out

    def _new_indexes(
        self,
        where: str,
        spec: GeneratedTable,
        names: Mapping[str, str],
        aliases: Mapping[str, set[str]],
    ) -> list[dict[str, Any]]:
        """A new table's indexes: each column by its final name (DAWAM may rename a foreign
        key; its key, history and audit columns may be indexed too)."""
        out: list[dict[str, Any]] = []
        seen: set[tuple[str, ...]] = set()
        for index in self._wanted_indexes(where, spec):
            columns = self._index_columns(
                where, index, lambda ref: names.get(ref.lower()), aliases, list(names.values())
            )
            if columns is None:
                continue
            key = tuple(c.lower() for c in columns)
            if len(set(key)) != len(key):
                self._leave_out_index(where, index, "An index names each column once.")
                continue
            if key in seen:
                continue
            seen.add(key)
            out.append({"columns": columns, "why": index.why, "generation_key": uuid.uuid4().hex})
        return out

    def _index_items(
        self,
        where: str,
        spec: GeneratedTable,
        record: DwTableRecord,
        by_handle: Mapping[str, DwColumnRecord],
        matched: Mapping[str, DwColumnRecord],
        added: Mapping[str, tuple[str, str]],
        aliases: Mapping[str, set[str]],
    ) -> list[ProposedItem]:
        """An existing table's indexes the model wants and it lacks, one item each. A column
        is named by handle, by the name the model gives it, or by its name (a foreign key
        also by a guess at it, ``aliases``); a column this plan adds is needed first. An
        index the table has (now or as last generated), or one a user deleted, is no item: a
        run never removes or changes an index."""
        have: set[tuple[uuid.UUID, ...]] = set()
        for index_record, ids in self._model.indexes.get(record.id, []):
            have.add(tuple(ids))
            generated = (index_record.generated or {}).get("columns")
            if generated:
                have.add(tuple(uuid.UUID(str(g)) for g in generated))
        current = {c.name.lower(): c for c in self._model.columns[record.id]}
        items: list[ProposedItem] = []
        seen: set[tuple[str, ...]] = set()
        columns = [c.name for c in self._model.columns[record.id]]
        columns += [name for name, _ in added.values()]
        aliases = {k: set(v) for k, v in aliases.items()}
        for name in columns:  # a plain column may be the one a guess means too
            aliases.setdefault(_loose(name), set()).add(name)
        aliases.pop("", None)

        def find(ref: str) -> DwColumnRecord | tuple[str, str] | None:
            column = by_handle.get(ref) or matched.get(ref.lower())
            if column is None and ref.lower() in added:
                return added[ref.lower()]
            return column or current.get(ref.lower())

        for index in self._wanted_indexes(where, spec):
            found = self._index_columns(where, index, find, aliases, columns)
            if found is None:
                continue
            refs: list[dict[str, str]] = []
            names: list[str] = []
            depends: list[str] = []
            for column in found:
                if isinstance(column, tuple):  # a column this plan adds
                    name, needs = column
                    refs.append({"name": name})
                    names.append(name)
                    depends.append(needs)
                else:
                    refs.append({"id": str(column.id)})
                    names.append(column.name)
            key = tuple(r.get("id") or f"name:{r['name'].lower()}" for r in refs)
            if len(set(key)) != len(key):
                self._leave_out_index(where, index, "An index names each column once.")
                continue
            if key in seen:
                continue
            seen.add(key)
            if not depends and tuple(uuid.UUID(r["id"]) for r in refs) in have:
                continue
            name = index_name(self._platform, record.name, names)  # type: ignore[arg-type]
            self._index_of[f"i:{record.id}:{','.join(key)}"] = (where, index)
            items.append(
                ProposedItem(
                    key=f"i:{record.id}:{','.join(key)}",
                    object_type=INDEX,
                    operation="create",
                    label=f"{record.layer}.{record.name} (index {name})",
                    payload={
                        "table_id": str(record.id),
                        "columns": refs,
                        "why": index.why,
                        "generation_key": uuid.uuid4().hex,
                        PROVENANCE: GENERATION,
                    },
                    depends_on=list(dict.fromkeys(depends)),
                )
            )
        return items

    # -- updates --------------------------------------------------------------------

    def _split(
        self,
        record: DwTableRecord | DwColumnRecord,
        wanted: Mapping[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """The changed fields: those it may change, and the user's overrides (conflicts).
        Every field of an object a user made by hand is theirs."""
        plain: dict[str, Any] = {}
        conflict: dict[str, Any] = {}
        generated = record.generated or {}
        for name, value in wanted.items():
            current = _plain(getattr(record, name))
            if value == current:
                continue
            if name in _KEPT_WHEN_LEFT_OUT and not value and current:
                continue  # the model left it out; it never clears what is there
            if record.generation_key is None:
                conflict[name] = value
            elif name in record.edited_fields:
                if name in generated and generated[name] == value:
                    continue  # the AI still says what it said; the user's value stands
                conflict[name] = value
            else:
                plain[name] = value
        return plain, conflict

    def _items(
        self,
        object_type: str,
        record: DwTableRecord | DwColumnRecord,
        label: str,
        plain: Mapping[str, Any],
        conflict: Mapping[str, Any],
        depends: Sequence[str],
        *,
        flags: Sequence[dict[str, str]] = (),
    ) -> list[ProposedItem]:
        out = []
        for fields, is_conflict in ((plain, False), (conflict, True)):
            if not fields:
                continue
            payload = {**fields, PROVENANCE: GENERATION}
            if flags and fields.keys() - {"is_conformed"}:
                # Derived changes have no Suggested row. The two groups of real changes
                # are merged into one row, so carry the flags only once.
                payload["review_flags"] = list(flags)
                flags = ()
            out.append(
                ProposedItem(
                    key=f"u:{record.id}{':conflict' if is_conflict else ''}",
                    object_type=object_type,
                    operation="update",
                    object_id=record.id,
                    label=label,
                    payload=payload,
                    base_values={f: _plain(getattr(record, f)) for f in fields},
                    depends_on=list(depends) if "references_table_id" in fields else [],
                    is_conflict=is_conflict,
                )
            )
        return out

    def _update_table(
        self, spec: GeneratedTable, record: DwTableRecord, targets: Mapping[str, _Target]
    ) -> list[ProposedItem]:
        where = f"{spec.layer}.{spec.name}"
        wanted: dict[str, Any] = {"description": spec.description or ""}
        flags: list[dict[str, str]] = []
        if not (spec.description.strip() or (record.description or "").strip()):
            flags.append({"code": "missing_description", "message": "Add a business description."})
        try:
            wanted["name"] = _identifier(self._platform, spec.name, "name", "table name")
        except ApiError as exc:
            self._problem(where, exc.message)
            return []
        renamed = (record.layer, wanted["name"].lower())
        if wanted["name"].lower() != record.name.lower():
            if renamed in self._renamed or any(
                t.layer == record.layer and t.name.lower() == wanted["name"].lower()
                for t in self._model.tables
            ):
                self._problem(where, "Another table of this Layer has that name.")
            self._renamed.add(renamed)
        if wanted["name"] != record.name:
            self._check_name(record.layer, wanted["name"], flags, kind=record.kind)
        if spec.kind == "fact":
            wanted |= _fact_fields(spec, flags, record)
        if spec.kind == "dimension":
            wanted["scd_type"] = 1 if spec.scd_type is None else spec.scd_type
            target = self._by_id[record.id]
            if not target.keeps_conformed:
                wanted["is_conformed"] = target.derived_conformed
        label = f"{record.layer}.{record.name}"
        plain, conflict = self._split(record, wanted)
        items = self._items(TABLE, record, label, plain, conflict, [], flags=flags)
        existing_columns = self._model.columns[record.id]
        own = {self._model.handle_of[c.id]: c for c in existing_columns if not c.is_system}
        names = {c.name.lower() for c in existing_columns}
        proposed: set[str] = set()  # names of the new columns of this proposal
        history = (
            wanted.get("scd_type") == 2
            or any(c.scd_type_override == 2 for c in spec.columns)
            or any(c.scd_type_override == 2 for c in existing_columns)
        )
        reserved = self._reserved(record.kind, record.name, history, existing_columns)
        seen: set[uuid.UUID] = set()
        matched: dict[str, DwColumnRecord] = {}  # the model's name -> the column it keeps
        added: dict[str, tuple[str, str]] = {}  # name -> (the new column's name, its item)
        aliases: dict[str, set[str]] = {}  # a guessed name (``_loose``) -> the columns it may be
        for c in existing_columns:
            to = self._by_id.get(c.references_table_id) if c.references_table_id else None
            if to is not None:
                for alias in _fk_aliases(c.name, c.name, c.role_name, to):
                    aliases.setdefault(alias, set()).add(c.name)
        # Handle matches first, so a name match never takes a column a handle names.
        by_handle_hit: dict[int, DwColumnRecord] = {}
        for index, column in enumerate(spec.columns):
            hit = own.get(column.handle or "")
            if hit is not None and hit.id not in seen:
                seen.add(hit.id)
                by_handle_hit[index] = hit
        by_name = {c.name.lower(): c for c in own.values()}
        # A column renamed by handle frees its old name and takes its new one.
        renames = {
            hit.name.lower(): spec.columns[i].name.lower()
            for i, hit in by_handle_hit.items()
            if spec.columns[i].name.lower() != hit.name.lower()
        }
        names = (names - set(renames)) | set(renames.values())
        for index, column in enumerate(spec.columns):
            col_where = f"{where}.{column.name}"
            existing = by_handle_hit.get(index)
            if existing is None:
                # No usable handle: the exact name of an unmatched column is that column.
                named = by_name.get(column.name.lower())
                if named is not None and named.id not in seen:
                    seen.add(named.id)
                    existing = named
            if existing is not None:
                matched[column.name.lower()] = existing
                items += self._update_column(col_where, spec, record, existing, column, targets)
                continue
            if column.handle:
                self._note(
                    "unknown_handle",
                    col_where,
                    f"{record.name} has no column with the handle {column.handle!r}; it is "
                    "proposed as new.",
                )
            if column.role == "sk" and record.kind in ("dimension", "bridge"):
                continue
            if column.name.lower() in reserved:
                self._problem(col_where, _reserved_message(column.name))
                continue
            checked = self._column_payload(
                col_where, record.layer, record.kind, record.id, column, targets, new=True
            )
            if checked is None:
                continue
            fields, needs, to = checked
            flags: list[dict[str, str]] = list(fields.pop("review_flags", []))
            if column.role == "fk" and fields["name"].lower() in names | set(reserved):
                self._problem(col_where, _fk_collision(fields["name"]))
                continue
            if fields["name"].lower() in set(renames.values()):
                self._problem(col_where, f"Another column of {record.name} is renamed to it.")
                continue
            clash = next(
                (
                    c
                    for c in existing_columns
                    if c.name.lower() == fields["name"].lower() and c.name.lower() not in renames
                ),
                None,
            )
            if clash is not None:
                handle = self._model.handle_of.get(clash.id)
                self._problem(
                    col_where,
                    f"Column {fields['name']} exists on {record.name}"
                    + (f" (handle {handle})" if handle else "")
                    + "; send it with that handle to change it, or choose another name.",
                )
                continue
            dimension = fields.get("references_table_id")
            role = (fields.get("role_name") or "").lower()
            twin = next(
                (
                    c
                    for c in existing_columns
                    if dimension
                    and str(c.references_table_id) == str(dimension)
                    and (c.role_name or "").lower() in ("", role)
                ),
                None,
            )
            if twin is not None:
                dim_name = next(
                    (t.name for t in self._model.tables if t.id == twin.references_table_id), "it"
                )
                self._problem(
                    col_where,
                    f"{record.name} already references {dim_name} through {twin.name} "
                    f"(handle {self._model.handle_of.get(twin.id)}); send that column with its "
                    "handle, or give each its own role.",
                )
                continue
            if fields["name"].lower() in proposed:
                self._problem(
                    col_where,
                    f"Two new columns are named {fields['name']}; give each its own name.",
                )
                continue
            if fields["name"].lower() in names:
                flags.append(
                    {
                        "code": "possible_duplicate",
                        "message": f"Possible duplicate of {record.name}.{fields['name']}.",
                    }
                )
                self._note(
                    "possible_duplicate",
                    col_where,
                    "Proposed as new and flagged as a possible duplicate of the column of that "
                    "name (give its handle to change it instead).",
                )
                fields["name"] = _free_name(fields["name"], names, self._limit)
            names_taken = any(f["code"] == "possible_duplicate" for f in flags)
            names.add(fields["name"].lower())
            proposed.add(fields["name"].lower())
            new_key = f"c:{record.id}:{fields['name'].lower()}"
            added.setdefault(column.name.lower(), (fields["name"], new_key))
            added.setdefault(fields["name"].lower(), (fields["name"], new_key))
            if to is not None:
                for alias in _fk_aliases(fields["name"], column.name, fields["role_name"], to):
                    aliases.setdefault(alias, set()).add(fields["name"])
            items.append(
                ProposedItem(
                    key=new_key,
                    object_type=COLUMN,
                    operation="create",
                    label=f"{label}.{fields['name']}"
                    + (" (possible duplicate)" if names_taken else ""),
                    payload={
                        "table_id": str(record.id),
                        **fields,
                        "generation_key": uuid.uuid4().hex,
                        "review_flags": flags,
                        PROVENANCE: GENERATION,
                    },
                    depends_on=[needs] if needs else [],
                )
            )
        items += self._index_items(where, spec, record, own, matched, added, aliases)
        audit = self._audit_item(record)
        if audit is not None:
            items.append(audit)
        return items

    def _update_column(
        self,
        where: str,
        spec: GeneratedTable,
        table: DwTableRecord,
        record: DwColumnRecord,
        column: GeneratedColumn,
        targets: Mapping[str, _Target],
    ) -> list[ProposedItem]:
        checked = self._column_payload(
            where, table.layer, table.kind, table.id, column, targets, new=False
        )
        if checked is None:
            return []
        fields, needs, _ = checked
        flags = fields.pop("review_flags")
        if record.description and not fields["description"]:
            flags = [flag for flag in flags if flag["code"] != "missing_description"]
        lookup = fields.pop("lookup", None)
        if lookup is not None:
            self._note(
                "lookup_not_changed",
                where,
                "Lookups are drafted only for new columns; change this one's mapping instead.",
            )
        if any(
            c.id != record.id and c.name.lower() == fields["name"].lower()
            for c in self._model.columns[table.id]
        ):
            self._problem(where, "Another column of this table has that name.")
            return []
        if fields["name"] != record.name:
            self._check_name(table.layer, fields["name"], flags)
        wanted = {f: fields[f] for f in GENERATED_COLUMN_FIELDS}
        plain, conflict = self._split(record, wanted)
        label = f"{table.layer}.{table.name}.{record.name}"
        return self._items(
            COLUMN, record, label, plain, conflict, [needs] if needs else [], flags=flags
        )


# -- handlers ---------------------------------------------------------------------------


def _invalid_item(message: str) -> ApiError:
    return ApiError(422, "invalid_suggestion", message)


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _warehouse_of(
    db: Session, workspace_id: uuid.UUID, *, share: bool = False
) -> DataWarehouseRecord:
    """With ``share``, locked FOR SHARE and read afresh: a table item names audit columns
    by the naming rules, which must not change under it (see ``ModelService._warehouse``)."""
    warehouse = db.scalars(share_lock(warehouse_query(workspace_id), share)).first()
    if warehouse is None:
        raise _invalid_item("The Data Warehouse is not set up.")
    return warehouse


def _model_table(
    db: Session, workspace_id: uuid.UUID, object_id: uuid.UUID | None, *, lock: bool = False
) -> DwTableRecord | None:
    if object_id is None:
        return None
    query = (
        sa.select(DwTableRecord)
        .join(DataWarehouseRecord, DataWarehouseRecord.id == DwTableRecord.data_warehouse_id)
        .where(
            DataWarehouseRecord.workspace_id == workspace_id,
            DwTableRecord.layer.in_(MODEL_LAYERS),
            DwTableRecord.status != DELETED,
            DwTableRecord.id == object_id,
        )
    )
    if lock:
        query = query.with_for_update(of=DwTableRecord)
    return db.scalars(query).first()


def _model_column(
    db: Session, workspace_id: uuid.UUID, object_id: uuid.UUID | None, *, lock: bool = False
) -> tuple[DwColumnRecord, DwTableRecord] | None:
    if object_id is None:
        return None
    query = (
        sa.select(DwColumnRecord, DwTableRecord)
        .join(DwTableRecord, DwTableRecord.id == DwColumnRecord.table_id)
        .join(DataWarehouseRecord, DataWarehouseRecord.id == DwTableRecord.data_warehouse_id)
        .where(
            DataWarehouseRecord.workspace_id == workspace_id,
            DwTableRecord.layer.in_(MODEL_LAYERS),
            DwTableRecord.status != DELETED,
            DwColumnRecord.id == object_id,
        )
    )
    if lock:
        query = query.with_for_update(of=DwColumnRecord)
    row = db.execute(query).first()
    return None if row is None else (row[0], row[1])


_COLUMN_SPEC_KEYS = {*GENERATED_COLUMN_FIELDS, "generation_key", "lookup", "review_flags"}


def _generated_values(column: DwColumnRecord) -> dict[str, Any]:
    snapshot = _column_snapshot(column)
    return {f: snapshot[f] for f in GENERATED_COLUMN_FIELDS}


def _given_fields(spec: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in spec.items() if k in GENERATED_COLUMN_FIELDS}


def _apply_lookup(
    db: Session,
    warehouse: DataWarehouseRecord,
    table: DwTableRecord,
    column: DwColumnRecord,
    lookup: Mapping[str, Any],
    at: datetime,
) -> None:
    """Map a new Core fact FK as a lookup (table level), with its lineage edges. A lookup
    that no longer fits (a staging column gone) is left out and flagged on the column."""
    mappings = MappingService(None, workspaces=None, clock=lambda: at)  # type: ignore[arg-type]
    try:
        spec, parsed, dimension = mappings._lookup(db, warehouse, table, column, lookup)
        inputs = mappings._resolve(db, warehouse, table, parsed)
    except ApiError as exc:
        column.review_flags = [
            *column.review_flags,
            {"code": "lookup_not_applied", "message": exc.message},
        ]
        return
    table_mapping = mappings._table_mapping(db, table, at)
    record = ColumnMappingRecord(
        id=uuid.uuid4(),
        table_mapping_id=table_mapping.id,
        branch_id=None,
        dw_column_id=column.id,
        mapping_type="lookup",
        rule_text="",
        sql_expression="",
        lookup=spec,
        validation={"unparsed": False, "errors": []},
        updated_by=None,
        updated_at=at,
        version=1,
        edited_fields=[],
        # The AI wrote it, so a mapping draft may suggest a change to it.
        generated={"mapping_type": "lookup", "rule_text": "", "sql_expression": "", "lookup": spec},
    )
    db.add(record)
    db.flush()
    mappings._replace_edges(db, record, table, parsed, inputs, dimension)


def _take_generated(
    record: DwTableRecord | DwColumnRecord,
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    changed: Sequence[str],
    fields: tuple[str, ...],
    payload: Mapping[str, Any],
    scope: Mapping[str, Any] | None,
) -> None:
    """Provenance after an accepted update: the generator's value is the last generated one
    and no longer an override; anyone else's change to a generated object is a user edit,
    whatever its payload claims."""
    generating = (scope or {}).get("kind") == GENERATOR["kind"]
    if payload.get(PROVENANCE) != GENERATION or not generating:
        mark_edited(record, before, after, fields)
        return
    if record.generation_key is None:
        return
    record.generated = {**(record.generated or {}), **{f: after[f] for f in changed}}
    record.edited_fields = [f for f in record.edited_fields if f not in changed]


def _check_provenance(payload: Mapping[str, Any]) -> None:
    """What a create carries besides its fields must fit: any item may come from a model."""
    key = payload.get("generation_key")
    if key is not None and (not isinstance(key, str) or not 0 < len(key) <= 64):
        raise _invalid_item("A generation key is a short text.")
    flags = payload.get("review_flags", [])
    if not isinstance(flags, list) or not all(
        isinstance(f, Mapping)
        and set(f) == {"code", "message"}
        and all(isinstance(v, str) and len(v) <= 500 for v in f.values())
        for f in flags
    ):
        raise _invalid_item("Review flags are a list of {code, message}.")


def _create_indexes(
    db: Session,
    warehouse: DataWarehouseRecord,
    table: DwTableRecord,
    specs: Sequence[Mapping[str, Any]],
    at: datetime,
) -> None:
    """A new table's generated indexes, each column by its name."""
    if not specs:
        return
    columns = editing_rules(lambda: at)._columns(db, table.id)
    by_name = {c.name.lower(): c.id for c in columns}
    made: list[list[uuid.UUID]] = []
    for spec in specs:
        missing = [n for n in spec["columns"] if n.lower() not in by_name]
        if missing:
            raise _invalid_item(f"An index names {', '.join(missing)}, no column of the table.")
        ids = check_columns(
            warehouse.target_platform,
            table,
            columns,
            [by_name[n.lower()] for n in spec["columns"]],
            made,
        )
        add_index(db, table, ids, at, generation_key=spec.get("generation_key"))
        made.append(ids)


class _Handler:
    object_type: str
    wants_scope = True
    """Only an accepted suggestion (``GENERATOR``) applies as the generator's."""

    def required_action(self, operation: str) -> Action:
        if operation in ("create", "update"):
            return Action.EDIT_DW_SCHEMA
        raise ValueError(f"A {self.object_type} item cannot {operation}.")


class DwTableHandler(_Handler):
    """Creates (with nested columns, or the built-in date dimension) and updates of Core
    and Mart tables."""

    object_type = TABLE
    _UPDATABLE = (*GENERATED_TABLE_FIELDS, AUDIT_COLUMNS, PROVENANCE, "review_flags")

    def validate(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        operation: str,
        object_id: uuid.UUID | None,
        payload: Mapping[str, Any],
    ) -> None:
        if operation == "create":
            if _uuid(payload.get("id")) is None or payload.get("layer") not in MODEL_LAYERS:
                raise _invalid_item("A table create carries its id and a Core or Mart layer.")
            _check_provenance(payload)
            for column in payload.get("columns") or []:
                if isinstance(column, Mapping):
                    _check_provenance(column)
            if payload.get("builtin") is not None:
                if payload["builtin"] != "date":
                    raise _invalid_item("The built-in table is the date dimension.")
                return
            columns = payload.get("columns")
            if (
                payload.get("kind") not in MODEL_KINDS
                or not isinstance(payload.get("name"), str)
                or not isinstance(columns, list)
                or not all(
                    isinstance(c, Mapping)
                    and {"name", "data_type", "role"} <= set(c)
                    and set(c) <= _COLUMN_SPEC_KEYS
                    for c in columns
                )
            ):
                raise _invalid_item("A table create names its kind, name and columns.")
            indexes = payload.get("indexes", [])
            if not isinstance(indexes, list) or not all(
                isinstance(i, Mapping)
                and isinstance(i.get("columns"), list)
                and all(isinstance(c, str) for c in i["columns"])
                for i in indexes
            ):
                raise _invalid_item("A table's indexes name their columns, in order.")
            return

        _check_provenance(payload)
        if not payload or any(f not in self._UPDATABLE for f in payload):
            raise _invalid_item(
                f"A table item changes some of {', '.join(GENERATED_TABLE_FIELDS)}."
            )
        if _model_table(db, workspace_id, object_id) is None:
            raise _invalid_item("The table does not exist.")

    def current_values(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        object_id: uuid.UUID,
        fields: Sequence[str],
    ) -> dict[str, Any] | None:
        table = _model_table(db, workspace_id, object_id, lock=True)
        if table is None:
            return None
        return {f: _plain(getattr(table, f, None)) for f in fields}

    def apply(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        operation: str,
        object_id: uuid.UUID | None,
        payload: Mapping[str, Any],
        *,
        at: datetime,
        scope: Mapping[str, Any] | None = None,
    ) -> AppliedChange:
        warehouse = _warehouse_of(db, workspace_id, share=True)
        rules = editing_rules(lambda: at)
        if operation == "create":
            return self._create(db, workspace_id, warehouse, payload, at)
        table = _model_table(db, workspace_id, object_id, lock=True)
        if table is None:  # pragma: no cover - the engine checked staleness under the lock
            raise ApiError(409, "version_conflict", "The table no longer exists.")
        columns = rules._columns(db, table.id)
        before = _table_snapshot(table)
        changes = {f: v for f, v in payload.items() if f in GENERATED_TABLE_FIELDS}
        rules._apply_table(db, warehouse, table, columns, changes)
        db.flush()
        after = _table_snapshot(table)
        changed = [f for f in GENERATED_TABLE_FIELDS if before[f] != after[f]]
        _take_generated(table, before, after, changed, GENERATED_TABLE_FIELDS, payload, scope)
        rules._sync_scd2(db, None, workspace_id, table, at)
        added = (
            rules._sync_audit(db, None, workspace_id, warehouse, table, at)
            if payload.get(AUDIT_COLUMNS)
            else []
        )
        if changed or added:
            table.version += 1
            table.updated_at = at
        db.flush()
        old: dict[str, Any] = {f: before[f] for f in changed}
        new: dict[str, Any] = {f: after[f] for f in changed}
        if added:
            old[AUDIT_COLUMNS], new[AUDIT_COLUMNS] = [], added
        return AppliedChange(TABLE, table.id, old, new, f"{table.layer}.{table.name}")

    def _create(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        warehouse: DataWarehouseRecord,
        payload: Mapping[str, Any],
        at: datetime,
    ) -> AppliedChange:
        rules = editing_rules(lambda: at)
        table_id = uuid.UUID(payload["id"])
        if payload.get("builtin"):
            table = rules._build_generated(
                db, None, workspace_id, warehouse, "date", payload["layer"], at, table_id=table_id
            )
            table.generation_key = payload.get("generation_key")
            table.generated = {}
            db.flush()
            return AppliedChange(
                TABLE, table.id, None, {"name": table.name, "kind": "generated"}, table.name
            )
        table = rules._build_table(
            db,
            warehouse,
            None,
            {
                f: payload.get(f)
                for f in (
                    "layer",
                    "name",
                    "kind",
                    "grain",
                    "fact_type",
                    "is_aggregate",
                    "scd_type",
                    "is_conformed",
                    "description",
                )
                if payload.get(f) is not None
            },
            at,
            allow_missing_grain=payload.get(PROVENANCE) == GENERATION,
        )
        table.id = table_id
        table.review_flags = list(payload.get("review_flags") or [])
        table.generation_key = payload.get("generation_key")
        db.add(table)
        db.flush()
        rules._scaffold_key(db, None, workspace_id, warehouse, table, at)
        lookups: list[tuple[DwColumnRecord, Mapping[str, Any]]] = []
        for spec in payload["columns"]:
            try:
                column = rules._add_column(
                    db, None, workspace_id, table, _given_fields(spec), at, scaffold=True
                )
            except ApiError as exc:  # name the column the table's create failed on
                raise ApiError(
                    exc.status_code,
                    exc.code,
                    exc.message,
                    {**exc.details, "column": spec.get("name")},
                ) from None
            column.generation_key = spec.get("generation_key")
            column.generated = _generated_values(column)
            column.review_flags = list(spec.get("review_flags") or [])
            if spec.get("lookup"):
                lookups.append((column, spec["lookup"]))
        rules._sync_scd2(db, None, workspace_id, table, at)
        rules._sync_audit(db, None, workspace_id, warehouse, table, at)  # every table has them
        table.generated = {f: _plain(getattr(table, f)) for f in GENERATED_TABLE_FIELDS}
        db.flush()
        for column, lookup in lookups:
            _apply_lookup(db, warehouse, table, column, lookup, at)
        _create_indexes(db, warehouse, table, payload.get("indexes") or [], at)
        return AppliedChange(
            TABLE,
            table.id,
            None,
            {
                "layer": table.layer,
                "name": table.name,
                "kind": table.kind,
                "columns": len(payload["columns"]),
                **({"indexes": len(payload["indexes"])} if payload.get("indexes") else {}),
            },
            f"{table.layer}.{table.name}",
        )


class DwColumnHandler(_Handler):
    """Creates and updates of columns of existing Core and Mart tables."""

    object_type = COLUMN
    _UPDATABLE = (*GENERATED_COLUMN_FIELDS, PROVENANCE, "review_flags")

    def validate(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        operation: str,
        object_id: uuid.UUID | None,
        payload: Mapping[str, Any],
    ) -> None:
        if operation == "create":
            _check_provenance(payload)
            table = _model_table(db, workspace_id, _uuid(payload.get("table_id")))
            if table is None or not {"name", "data_type", "role"} <= set(payload):
                raise _invalid_item("A column create names its table, name, type and role.")
            return
        _check_provenance(payload)
        if not payload or any(f not in self._UPDATABLE for f in payload):
            raise _invalid_item(
                f"A column item changes some of {', '.join(GENERATED_COLUMN_FIELDS)}."
            )
        found = _model_column(db, workspace_id, object_id)
        if found is None or found[0].is_system:
            raise _invalid_item("The column does not exist or DAWAM maintains it.")

    def current_values(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        object_id: uuid.UUID,
        fields: Sequence[str],
    ) -> dict[str, Any] | None:
        found = _model_column(db, workspace_id, object_id, lock=True)
        if found is None:
            return None
        return {f: _plain(getattr(found[0], f, None)) for f in fields}

    def apply(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        operation: str,
        object_id: uuid.UUID | None,
        payload: Mapping[str, Any],
        *,
        at: datetime,
        scope: Mapping[str, Any] | None = None,
    ) -> AppliedChange:
        warehouse = _warehouse_of(db, workspace_id)
        rules = editing_rules(lambda: at)
        if operation == "create":
            table = _model_table(db, workspace_id, _uuid(payload["table_id"]), lock=True)
            if table is None:
                raise ApiError(409, "version_conflict", "The table no longer exists.")
            column = rules._add_column(
                db, None, workspace_id, table, _given_fields(payload), at, scaffold=True
            )
            column.generation_key = payload.get("generation_key")
            column.generated = _generated_values(column)
            column.review_flags = list(payload.get("review_flags") or [])
            rules._sync_scd2(db, None, workspace_id, table, at)
            table.version += 1
            table.updated_at = at
            db.flush()
            if payload.get("lookup"):
                _apply_lookup(db, warehouse, table, column, payload["lookup"], at)
            return AppliedChange(
                COLUMN,
                column.id,
                None,
                {"name": column.name, "role": column.role},
                f"{table.layer}.{table.name}.{column.name}",
            )
        found = _model_column(db, workspace_id, object_id, lock=True)
        if found is None or found[0].is_system:  # pragma: no cover - checked under the lock
            raise ApiError(409, "version_conflict", "The column no longer exists.")
        column, table = found
        before = _column_snapshot(column)
        siblings = [c for c in rules._columns(db, table.id) if c.id != column.id]
        changes = {f: v for f, v in payload.items() if f in GENERATED_COLUMN_FIELDS}
        final = {**before, **rules._column_fields(warehouse, changes, partial=True)}
        final["references_table_id"] = _uuid(final["references_table_id"])
        rules._check_column(db, warehouse, table, siblings, final)
        for name in GENERATED_COLUMN_FIELDS:
            setattr(column, name, final[name])
        after = _column_snapshot(column)
        changed = [f for f in GENERATED_COLUMN_FIELDS if before[f] != after[f]]
        if "name" in changed:
            rules._rename_default(table, before["name"], column.name)
        _take_generated(column, before, after, changed, GENERATED_COLUMN_FIELDS, payload, scope)
        if changed:
            column.version += 1
            column.updated_at = at
        rules._sync_scd2(db, None, workspace_id, table, at)
        db.flush()
        return AppliedChange(
            COLUMN,
            column.id,
            {f: before[f] for f in changed},
            {f: after[f] for f in changed},
            f"{table.layer}.{table.name}.{column.name}",
        )


class DwIndexHandler(_Handler):
    """Creates of indexes of existing Core and Mart tables (a run never changes or removes
    one). Each column is named by id, or by name when the same accept order added it."""

    object_type = INDEX

    def required_action(self, operation: str) -> Action:
        if operation == "create":
            return Action.EDIT_DW_SCHEMA
        raise ValueError(f"A {self.object_type} item cannot {operation}.")

    def validate(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        operation: str,
        object_id: uuid.UUID | None,
        payload: Mapping[str, Any],
    ) -> None:
        if operation != "create":
            raise _invalid_item("An index item only creates an index.")
        _check_provenance(payload)
        columns = payload.get("columns")
        table = _model_table(db, workspace_id, _uuid(payload.get("table_id")))
        if (
            table is None
            or not isinstance(columns, list)
            or not columns
            or not all(
                isinstance(c, Mapping)
                and (isinstance(c.get("id"), str) or isinstance(c.get("name"), str))
                for c in columns
            )
        ):
            raise _invalid_item("An index create names its table and its columns, in order.")

    def current_values(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        object_id: uuid.UUID,
        fields: Sequence[str],
    ) -> dict[str, Any] | None:  # pragma: no cover - a create has no base values
        return None

    def apply(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        operation: str,
        object_id: uuid.UUID | None,
        payload: Mapping[str, Any],
        *,
        at: datetime,
        scope: Mapping[str, Any] | None = None,
    ) -> AppliedChange:
        warehouse = _warehouse_of(db, workspace_id)
        table = _model_table(db, workspace_id, _uuid(payload["table_id"]), lock=True)
        if table is None:
            raise ApiError(409, "version_conflict", "The table no longer exists.")
        columns = editing_rules(lambda: at)._columns(db, table.id)
        by_id = {str(c.id): c for c in columns}
        by_name = {c.name.lower(): c for c in columns}
        chosen: list[DwColumnRecord] = []
        for ref in payload["columns"]:
            column = (
                by_id.get(str(ref["id"]))
                if ref.get("id")
                else by_name.get(str(ref["name"]).lower())
            )
            if column is None:
                raise ApiError(
                    409, "version_conflict", "A column the index needs is no longer there."
                )
            chosen.append(column)
        existing = table_indexes(db, [table.id])[table.id]
        ids = check_columns(
            warehouse.target_platform,
            table,
            columns,
            [c.id for c in chosen],
            [c for _, c in existing],
        )
        generating = (scope or {}).get("kind") == GENERATOR["kind"]
        key = payload.get("generation_key") if generating else None
        index = add_index(db, table, ids, at, generation_key=key)
        table.updated_at = at
        names = [c.name for c in chosen]
        name = index_name(warehouse.target_platform, table.name, names)  # type: ignore[arg-type]
        return AppliedChange(
            INDEX,
            index.id,
            None,
            {"name": name, "columns": names},
            f"{table.layer}.{name}",
        )
