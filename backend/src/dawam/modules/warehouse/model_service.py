"""The Core and Mart model editor (spec §6.9, stories 89-93a): the DW Schema's tables and
columns, edited by hand.

Every method authorizes through the workspaces policy first. Every change is audited
(``dw_table`` and ``dw_column`` entities) and, when a user asked for it, recorded in the
activity feed, in the transaction that makes it. Tables and columns carry a ``version``
(optimistic concurrency, spec §8.3): a stale one is 409 ``version_conflict``.

DAWAM maintains some structure itself: a dimension gets its surrogate key and an
unknown member (key ``-1``, configurable default values), a bridge gets its group key,
and a dimension that is, or has an attribute that is, SCD2 gets the housekeeping columns
(``is_system``: not edited or deleted by hand). Every Core and Mart table also gets the
audit columns the naming rules name (``is_system``, role ``audit``).
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dawam.modules.activity import record_activity
from dawam.modules.audit import record_audit
from dawam.modules.auth import User
from dawam.modules.sources import accepted_pii_column_ids
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError

from . import audit_names
from .calendar import date_columns, date_dimension_of, time_columns
from .ddl import has_indexes
from .downstream import Downstream, DownstreamPlan, StructuralChange
from .indexes import (
    INDEX,
    ModelIndex,
    add_index,
    check_columns,
    delete_indexes_using,
    index_views,
    set_columns,
    table_indexes,
)
from .mapping_service import purge_edges_reading, purge_edges_touching
from .naming import NamingViolation, check_column_name, check_table_name
from .pii_propagation import propagate_pii
from .platforms import SAFE_IDENTIFIER, is_reserved_word, max_identifier_length
from .regeneration import table_inputs
from .service import NamingRules
from .staging_naming import mark_reviewed
from .tables import (
    ADDITIVITIES,
    COLUMN_NAME_UNIQUE,
    DELETED,
    DESCRIPTION_MAX_LENGTH,
    FACT_TYPES,
    GRAIN_MAX_LENGTH,
    NAME_MAX_LENGTH,
    PII_NOTE_MAX_LENGTH,
    TABLE_NAME_UNIQUE,
    ColumnMappingRecord,
    DataWarehouseRecord,
    DwColumnRecord,
    DwIndexRecord,
    DwTableRecord,
    TableMappingRecord,
)

MODEL_LAYERS = ("core", "mart")
"""The Layers edited by hand; Staging Tables come from the Source Schema."""
MODEL_KINDS = ("fact", "dimension", "bridge")
GENERATED_TABLES = ("date", "time")
"""The built-in generated dimensions (story 90b)."""
SCD_TYPES = (0, 1, 2)
UNKNOWN_MEMBER_KEY = -1

USER_ROLES = ("sk", "nk", "fk", "measure", "attribute", "degenerate_dimension", "audit")
"""The column roles a user sets; the SCD housekeeping roles belong to DAWAM."""
REFERENCEABLE_KINDS = ("dimension", "generated")
SEMANTIC_TYPE_MAX_LENGTH = 64
DEFAULT_VALUE_MAX_LENGTH = 200

NEUTRAL_TYPES = (
    "smallint",
    "integer",
    "bigint",
    "decimal",
    "float",
    "double",
    "boolean",
    "char",
    "string",
    "text",
    "binary",
    "date",
    "time",
    "timestamp",
    "timestamptz",
    "uuid",
    "json",
)
_LENGTH_TYPES = ("char", "string", "binary")
MAX_LENGTH = 1_000_000
MAX_PRECISION = 38

TABLE_FIELDS = (
    "layer",
    "name",
    "kind",
    "fact_type",
    "grain",
    "is_aggregate",
    "scd_type",
    "is_conformed",
    "unknown_member",
    "description",
)
COLUMN_FIELDS = (
    "name",
    "data_type",
    "is_nullable",
    "role",
    "additivity",
    "scd_type_override",
    "references_table_id",
    "role_name",
    "description",
    "semantic_type",
    "pii_note",
)

SYNCED_FIELDS = ("data_type", "is_nullable")
"""The fields of a staging column an accepted Source change can set, so a user edit of one
is an override."""
OVERRIDABLE = (*SYNCED_FIELDS, "name")
"""The fields of a staging object whose user edit is recorded; a name or type edit also
resolves what generation flagged for review about it (the score's review-flags check)."""

GENERATED_TABLE_FIELDS = (
    "name",
    "description",
    "grain",
    "fact_type",
    "is_aggregate",
    "scd_type",
    "is_conformed",
)
"""The fields of a Core or Mart table the AI generator sets, so a user edit of one on a
generated table is an override that regeneration never overwrites unasked (spec §6.9)."""
SURROGATE_KEY_TYPE: Mapping[str, Any] = {"type": "bigint"}
"""A dimension's surrogate key or a bridge's group key, as DAWAM adds it; a foreign key to
it takes this type."""

GENERATED_COLUMN_FIELDS = tuple(f for f in COLUMN_FIELDS if f != "pii_note")
"""The PII handling note is the user's alone."""

_HOUSEKEEPING: tuple[tuple[str, dict[str, Any], bool], ...] = (
    ("scd_valid_from", {"type": "timestamp"}, False),
    ("scd_valid_to", {"type": "timestamp"}, True),
    ("scd_current_flag", {"type": "boolean"}, False),
    ("row_hash", {"type": "string", "length": 64}, False),
)
"""Role (= column name), neutral type and nullability of each SCD2 housekeeping column."""
HOUSEKEEPING_NAMES = tuple(name for name, _, _ in _HOUSEKEEPING)
SOURCE_SYSTEM_LENGTH = 24
"""The length of a source-system audit column: a System Code."""


def key_name(table_name: str, kind: str, platform: str) -> str | None:
    """The name of the key DAWAM adds to a dimension (its surrogate key) or a bridge (its
    group key), shortened so it fits the platform's identifier limit; ``None`` for a fact."""
    if kind not in ("dimension", "bridge"):
        return None
    suffix = "_group_key" if kind == "bridge" else "_key"
    room = max_identifier_length(platform) - len(suffix)  # type: ignore[arg-type]
    return f"{table_name[:room]}{suffix}"


def audit_columns(rules: NamingRules) -> tuple[tuple[str, dict[str, Any], bool], ...]:
    """Name, neutral type and nullability of the audit columns DAWAM adds to every Core and
    Mart table: when the row was created and last updated, and its source system."""
    return (
        (rules.created_ts_column, {"type": "timestamp"}, False),
        (rules.updated_ts_column, {"type": "timestamp"}, False),
        (rules.source_system_column, {"type": "string", "length": SOURCE_SYSTEM_LENGTH}, False),
    )


def check_column_shape(table_kind: str, column: Mapping[str, Any]) -> None:
    """The rules that need only the column and its table's kind (422 ``invalid_model``):
    shared by the model editor, the DW handlers and generation planning."""
    role = column["role"]
    if role in ("measure", "degenerate_dimension") and table_kind != "fact":
        raise _invalid("role", f"Only a fact has a {role.replace('_', ' ')} column.")
    if column.get("additivity") is not None and role != "measure":
        raise _invalid("additivity", "Only a measure has an additivity.")
    if column.get("scd_type_override") is not None and not (
        table_kind == "dimension" and role == "attribute"
    ):
        raise _invalid(
            "scd_type_override", "Only a dimension's attributes have an SCD type override."
        )
    if role != "fk":
        if column.get("references_table_id") is not None:
            raise _invalid("references_table_id", "Only a foreign key references a table.")
        if column.get("role_name") is not None:
            raise _invalid("role_name", "Only a foreign key has a role name.")


@dataclass(frozen=True)
class ModelColumn:
    id: uuid.UUID
    table_id: uuid.UUID
    name: str
    ordinal: int
    data_type: dict[str, Any]
    is_nullable: bool
    role: str
    additivity: str | None
    scd_type_override: int | None
    references_table_id: uuid.UUID | None
    role_name: str | None
    description: str
    semantic_type: str | None
    is_system: bool
    version: int
    naming_violations: list[NamingViolation]
    review_flags: list[dict[str, str]]
    pii_note: str | None = None
    edited_fields: list[str] = dataclasses.field(default_factory=list)
    lookup: dict[str, Any] | None = None
    """A Core fact foreign key's lookup (``{nk_inputs, as_of_input?}``), as its table-level
    mapping holds it; edited in Core > Mappings."""


@dataclass(frozen=True)
class ModelTableSummary:
    id: uuid.UUID
    layer: str
    name: str
    kind: str
    fact_type: str | None
    grain: str | None
    is_aggregate: bool
    scd_type: int | None
    is_conformed: bool
    description: str
    column_count: int
    version: int
    naming_violation_count: int
    measure_count: int = 0
    fk_count: int = 0
    references: list[uuid.UUID] = dataclasses.field(default_factory=list)
    """The tables its foreign keys point to."""
    edited: bool = False
    """A member edited a field of it, or of one of its columns."""
    index_count: int = 0


@dataclass(frozen=True)
class ModelTable:
    id: uuid.UUID
    layer: str
    name: str
    kind: str
    fact_type: str | None
    grain: str | None
    is_aggregate: bool
    scd_type: int | None
    is_conformed: bool
    unknown_member: dict[str, Any] | None
    description: str
    columns: list[ModelColumn]
    created_at: datetime
    updated_at: datetime
    version: int
    naming_violations: list[NamingViolation]
    review_flags: list[dict[str, str]]
    edited_fields: list[str] = dataclasses.field(default_factory=list)
    source_tables: list[str] = dataclasses.field(default_factory=list)
    """The tables of the Layer below its mapping reads."""
    indexes: list[ModelIndex] = dataclasses.field(default_factory=list)


def _invalid(field: str, message: str) -> ApiError:
    return ApiError(422, "invalid_model", message, {"field": field})


def _not_found(what: str) -> ApiError:
    return ApiError(404, "not_found", f"{what} not found.")


def _name_taken(what: str) -> ApiError:
    return ApiError(409, "name_taken", f"Another {what} already has this name.")


def _conflict(current: int) -> ApiError:
    return ApiError(
        409,
        "version_conflict",
        "Someone else changed this since you loaded it. Reload and try again.",
        {"current_version": current},
    )


def _text(value: Any, field: str, label: str, max_length: int) -> str:
    if not isinstance(value, str):
        raise _invalid(field, f"The {label} must be text.")
    cleaned = value.strip()
    if len(cleaned) > max_length:
        raise _invalid(field, f"The {label} must be at most {max_length} characters.")
    return cleaned


def _identifier(platform: str, value: Any, field: str, label: str) -> str:
    name = _text(value, field, label, NAME_MAX_LENGTH)
    if not SAFE_IDENTIFIER.fullmatch(name):
        raise _invalid(
            field,
            f"A {label} may use letters, digits and underscores only, "
            "and must not start with a digit.",
        )
    limit = max_identifier_length(platform)  # type: ignore[arg-type]
    if len(name.encode()) > limit:
        raise _invalid(field, f"A {label} is at most {limit} bytes on {platform}.")
    if is_reserved_word(platform, name):  # type: ignore[arg-type]
        raise _invalid(field, f"{name!r} is a reserved word on {platform}.")
    return name


def neutral_type(value: Any) -> dict[str, Any]:
    """Validate a neutral data type and return it in its stored form."""
    if not isinstance(value, Mapping):
        raise _invalid("data_type", "The data type must have a type.")
    kind = value.get("type")
    if kind not in NEUTRAL_TYPES:
        raise _invalid("data_type", f"The type must be one of {', '.join(NEUTRAL_TYPES)}.")
    length, precision, scale = (value.get(k) for k in ("length", "precision", "scale"))
    if length is not None and kind not in _LENGTH_TYPES:
        raise _invalid("data_type", f"A {kind} has no length.")
    if (precision is not None or scale is not None) and kind != "decimal":
        raise _invalid("data_type", f"A {kind} has no precision or scale.")
    if length is not None and not 1 <= length <= MAX_LENGTH:
        raise _invalid("data_type", f"The length is 1 to {MAX_LENGTH}.")
    if kind == "decimal":
        if precision is not None and not 1 <= precision <= MAX_PRECISION:
            raise _invalid("data_type", f"The precision is 1 to {MAX_PRECISION}.")
        if scale is not None and not 0 <= scale <= (precision or MAX_PRECISION):
            raise _invalid("data_type", "The scale is 0 up to the precision.")
        if scale is not None and precision is None:
            raise _invalid("data_type", "A scale needs a precision.")
    return {"type": kind, "length": length, "precision": precision, "scale": scale}


def _table_snapshot(record: DwTableRecord) -> dict[str, Any]:
    return {f: _plain(getattr(record, f)) for f in TABLE_FIELDS}


def _column_snapshot(record: DwColumnRecord) -> dict[str, Any]:
    return {f: _plain(getattr(record, f)) for f in COLUMN_FIELDS}


def _plain(value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return value


def _rules(warehouse: DataWarehouseRecord) -> NamingRules:
    return NamingRules(**warehouse.naming_rules)


def _column_view(
    record: DwColumnRecord,
    layer: str,
    rules: NamingRules,
    lookup: Mapping[str, Any] | None = None,
) -> ModelColumn:
    return ModelColumn(
        id=record.id,
        table_id=record.table_id,
        name=record.name,
        ordinal=record.ordinal,
        data_type=dict(record.data_type),
        is_nullable=record.is_nullable,
        role=record.role,
        additivity=record.additivity,
        scd_type_override=record.scd_type_override,
        references_table_id=record.references_table_id,
        role_name=record.role_name,
        description=record.description,
        semantic_type=record.semantic_type,
        is_system=record.is_system,
        version=record.version,
        naming_violations=check_column_name(
            rules, layer=layer, name=record.name, is_system=record.is_system
        ),
        review_flags=list(record.review_flags or []),
        pii_note=record.pii_note,
        edited_fields=list(record.edited_fields or []),
        lookup=(
            {
                "nk_inputs": list(lookup.get("nk_inputs") or []),
                "as_of_input": lookup.get("as_of_input"),
            }
            if lookup
            else None
        ),
    )


def _table_view(
    record: DwTableRecord,
    columns: list[DwColumnRecord],
    rules: NamingRules,
    source_tables: list[str] | None = None,
    indexes: list[ModelIndex] | None = None,
    lookups: Mapping[uuid.UUID, Mapping[str, Any]] | None = None,
) -> ModelTable:
    return ModelTable(
        id=record.id,
        layer=record.layer,
        name=record.name,
        kind=record.kind,
        fact_type=record.fact_type,
        grain=record.grain,
        is_aggregate=record.is_aggregate,
        scd_type=record.scd_type,
        is_conformed=record.is_conformed,
        unknown_member=_plain(record.unknown_member) if record.unknown_member else None,
        description=record.description,
        columns=[
            _column_view(c, record.layer, rules, (lookups or {}).get(c.id))
            for c in sorted(columns, key=lambda c: c.ordinal)
        ],
        created_at=record.created_at,
        updated_at=record.updated_at,
        version=record.version,
        naming_violations=check_table_name(
            rules, layer=record.layer, kind=record.kind, name=record.name
        ),
        review_flags=list(record.review_flags or []),
        edited_fields=list(record.edited_fields or []),
        source_tables=source_tables or [],
        indexes=indexes or [],
    )


def _lookups(db: Session, table: DwTableRecord) -> dict[uuid.UUID, Mapping[str, Any]]:
    """A Core fact's foreign-key lookups, by column: its table-level lookup mappings."""
    if table.layer != "core" or table.kind != "fact":
        return {}
    return {
        column_id: lookup
        for column_id, lookup in db.execute(
            sa.select(ColumnMappingRecord.dw_column_id, ColumnMappingRecord.lookup)
            .join(
                TableMappingRecord,
                TableMappingRecord.id == ColumnMappingRecord.table_mapping_id,
            )
            .where(
                TableMappingRecord.dw_table_id == table.id,
                ColumnMappingRecord.branch_id.is_(None),
                ColumnMappingRecord.mapping_type == "lookup",
            )
        )
        if lookup
    }


def _source_tables(db: Session, table: DwTableRecord) -> list[str]:
    """The names of the tables a Core or Mart table's mapping reads."""
    if table.layer == "staging":
        return []
    ids = table_inputs(db, table.id)
    if not ids:
        return []
    return sorted(
        db.scalars(sa.select(DwTableRecord.name).where(DwTableRecord.id.in_(ids)).distinct())
    )


def _constraint(exc: IntegrityError) -> str | None:
    return getattr(getattr(exc.orig, "diag", None), "constraint_name", None)


class ModelService:
    """The DW Schema's Core and Mart tables and columns."""

    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        clock: Clock,
        downstream: Downstream | None = None,
    ) -> None:
        """``downstream`` applies what every rename, retype, nullability change and delete
        does in the Layers above and the KPIs, in the edit's own transaction (spec §6.10)."""
        self._engine = engine
        self._workspaces = workspaces
        self._clock = clock
        self._downstream = downstream

    # --- reading ---------------------------------------------------------------------

    def list_tables(
        self, user: User, workspace_id: uuid.UUID, *, layer: str | None = None
    ) -> list[ModelTableSummary]:
        """The model's tables, by Layer then name (any member); none before setup."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        with Session(self._engine) as db:
            warehouse = self._warehouse(db, workspace_id, required=False)
            if warehouse is None:
                return []
            count = (
                sa.select(sa.func.count())
                .where(DwColumnRecord.table_id == DwTableRecord.id)
                .scalar_subquery()
            )
            query = (
                sa.select(DwTableRecord, count)
                .where(
                    DwTableRecord.data_warehouse_id == warehouse.id,
                    DwTableRecord.status != DELETED,
                )
                .order_by(sa.func.lower(DwTableRecord.name), DwTableRecord.id)
            )
            if layer is not None:
                query = query.where(DwTableRecord.layer == layer)
            rows = db.execute(query).all()
            stats: dict[uuid.UUID, dict[str, Any]] = {}
            for table_id, role, ref, edited in db.execute(
                sa.select(
                    DwColumnRecord.table_id,
                    DwColumnRecord.role,
                    DwColumnRecord.references_table_id,
                    DwColumnRecord.edited_fields,
                ).where(DwColumnRecord.table_id.in_([t.id for t, _ in rows]))
            ):
                entry = stats.setdefault(
                    table_id, {"measure": 0, "fk": 0, "refs": [], "edited": False}
                )
                entry["measure"] += role == "measure"
                entry["fk"] += role == "fk"
                if ref is not None and ref not in entry["refs"]:
                    entry["refs"].append(ref)
                entry["edited"] = entry["edited"] or bool(edited)
            # On a platform without indexes (switched since), they are dormant: not counted.
            indexes: dict[uuid.UUID, int] = (
                {
                    table_id: count
                    for table_id, count in db.execute(
                        sa.select(DwIndexRecord.table_id, sa.func.count())
                        .where(DwIndexRecord.table_id.in_([t.id for t, _ in rows]))
                        .group_by(DwIndexRecord.table_id)
                    )
                }
                if has_indexes(warehouse.target_platform)
                else {}
            )
        rules = _rules(warehouse)
        empty: dict[str, Any] = {"measure": 0, "fk": 0, "refs": [], "edited": False}
        summaries = [
            ModelTableSummary(
                id=t.id,
                layer=t.layer,
                name=t.name,
                kind=t.kind,
                fact_type=t.fact_type,
                grain=t.grain,
                is_aggregate=t.is_aggregate,
                scd_type=t.scd_type,
                is_conformed=t.is_conformed,
                description=t.description,
                column_count=n,
                version=t.version,
                naming_violation_count=len(
                    check_table_name(rules, layer=t.layer, kind=t.kind, name=t.name)
                ),
                measure_count=stats.get(t.id, empty)["measure"],
                fk_count=stats.get(t.id, empty)["fk"],
                references=stats.get(t.id, empty)["refs"],
                edited=bool(t.edited_fields) or stats.get(t.id, empty)["edited"],
                index_count=indexes.get(t.id, 0),
            )
            for t, n in rows
        ]
        order = {"staging": 0, "core": 1, "mart": 2}
        return sorted(summaries, key=lambda s: order[s.layer])

    def get_table(self, user: User, workspace_id: uuid.UUID, table_id: uuid.UUID) -> ModelTable:
        """A table with its columns (any member). 404 ``not_found``."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        with Session(self._engine) as db:
            warehouse = self._warehouse(db, workspace_id, required=False)
            if warehouse is None:
                raise _not_found("Table")
            table = self._table(db, warehouse, table_id)
            columns = self._columns(db, table.id)
            return _table_view(
                table,
                columns,
                _rules(warehouse),
                _source_tables(db, table),
                index_views(db, warehouse.target_platform, table, columns),
                _lookups(db, table),
            )

    def find_table(
        self, user: User, workspace_id: uuid.UUID, object_id: uuid.UUID
    ) -> ModelTable | None:
        """The table whose id, or one of whose columns' ids, is ``object_id``, with its
        columns (any member); ``None`` when no table of any Layer has it."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        with Session(self._engine) as db:
            warehouse = self._warehouse(db, workspace_id, required=False)
            if warehouse is None:
                return None
            owner = sa.select(DwColumnRecord.table_id).where(DwColumnRecord.id == object_id)
            table = db.scalars(
                sa.select(DwTableRecord).where(
                    DwTableRecord.data_warehouse_id == warehouse.id,
                    DwTableRecord.status != DELETED,
                    sa.or_(DwTableRecord.id == object_id, DwTableRecord.id.in_(owner)),
                )
            ).first()
            if table is None:
                return None
            return _table_view(table, self._columns(db, table.id), _rules(warehouse))

    # --- tables ----------------------------------------------------------------------

    def create_table(
        self, user: User, workspace_id: uuid.UUID, *, fields: Mapping[str, Any]
    ) -> ModelTable:
        """Create a Core or Mart fact, dimension or bridge. ``fields``: ``layer``,
        ``name``, ``kind`` and what the kind needs (a fact: ``grain`` and ``fact_type``).
        422 ``invalid_model``; 409 ``name_taken``; 404 ``not_set_up``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        try:
            with Session(self._engine) as db, db.begin():
                warehouse = self._warehouse(db, workspace_id, share=True)
                assert warehouse is not None
                now = self._clock()
                table = self._build_table(db, warehouse, user, fields, now)
                db.add(table)
                db.flush()
                record_audit(
                    db,
                    workspace_id=workspace_id,
                    actor_id=user.id,
                    entity_type="dw_table",
                    entity_id=table.id,
                    action="add",
                    object_name=audit_names.table_name(db, table),
                    old=None,
                    new=_table_snapshot(table),
                    at=now,
                )
                self._activity(db, user, workspace_id, "dw_table.created", table)
                self._scaffold_key(db, user, workspace_id, warehouse, table, now)
                self._sync_scd2(db, user, workspace_id, table, now)
                self._sync_audit(db, user, workspace_id, warehouse, table, now)
                return _table_view(table, self._columns(db, table.id), _rules(warehouse))
        except IntegrityError as exc:
            raise self._integrity(exc) from None

    def create_generated_table(
        self, user: User, workspace_id: uuid.UUID, *, which: str, layer: str = "core"
    ) -> ModelTable:
        """Add the built-in ``date`` or ``time`` dimension (spec story 90b): a ``generated``
        table, conformed, whose columns follow the Data Warehouse's date-dimension settings
        (optional Hijri and fiscal columns). It needs no mapping. 422 ``invalid_model``;
        409 ``name_taken``; 404 ``not_set_up``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        if which not in GENERATED_TABLES:
            raise _invalid("kind", f"The generated table is one of {', '.join(GENERATED_TABLES)}.")
        if layer not in MODEL_LAYERS:
            raise _invalid("layer", "Core and Mart tables are modelled here; pick core or mart.")
        try:
            with Session(self._engine) as db, db.begin():
                warehouse = self._warehouse(db, workspace_id)
                assert warehouse is not None
                table = self._build_generated(
                    db, user, workspace_id, warehouse, which, layer, self._clock()
                )
                return _table_view(table, self._columns(db, table.id), _rules(warehouse))
        except IntegrityError as exc:
            raise self._integrity(exc) from None

    def _build_generated(
        self,
        db: Session,
        user: User | None,
        workspace_id: uuid.UUID,
        warehouse: DataWarehouseRecord,
        which: str,
        layer: str,
        now: datetime,
        *,
        table_id: uuid.UUID | None = None,
    ) -> DwTableRecord:
        settings = date_dimension_of(warehouse.date_dim_settings)
        columns = date_columns(settings) if which == "date" else time_columns()
        name = generated_table_name(_rules(warehouse), which)
        self._ensure_table_name_free(db, warehouse, layer, name, None)
        table = DwTableRecord(
            id=table_id or uuid.uuid4(),
            data_warehouse_id=warehouse.id,
            layer=layer,
            name=name,
            kind="generated",
            fact_type=None,
            grain=None,
            is_aggregate=False,
            scd_type=None,
            is_conformed=True,
            unknown_member=None,
            description=f"Generated {which} dimension; needs no mapping.",
            created_by=user.id if user else None,
            created_at=now,
            updated_at=now,
            version=1,
        )
        db.add(table)
        db.flush()
        if user is not None:
            record_audit(
                db,
                workspace_id=workspace_id,
                actor_id=user.id,
                entity_type="dw_table",
                entity_id=table.id,
                action="add",
                object_name=audit_names.table_name(db, table),
                old=None,
                new=_table_snapshot(table),
                at=now,
            )
            self._activity(db, user, workspace_id, "dw_table.created", table)
        for column in columns:
            self._add_column(
                db,
                user,
                workspace_id,
                table,
                {
                    "name": column.name,
                    "data_type": dict(column.data_type),
                    "is_nullable": column.is_nullable,
                    "role": column.role,
                },
                now,
                scaffold=True,
            )
        return table

    def update_table(
        self,
        user: User,
        workspace_id: uuid.UUID,
        table_id: uuid.UUID,
        *,
        version: int,
        changes: Mapping[str, Any],
        keep_flags: Sequence[str] = (),
    ) -> ModelTable:
        """Change a table; ``changes`` holds only the fields to change (``name``,
        ``description``, ``grain``, ``fact_type``, ``is_aggregate``, ``scd_type``,
        ``is_conformed``, ``unknown_member_defaults``). ``keep_flags``: the codes of review
        flags on a Staging Table to mark reviewed (keep the generated value). A stale
        ``version`` is 409 ``version_conflict``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        try:
            with Session(self._engine) as db, db.begin():
                warehouse = self._warehouse(db, workspace_id)
                assert warehouse is not None
                table = self._table(db, warehouse, table_id, lock=True)
                _check_keep_flags(table, keep_flags)
                if table.version != version:
                    raise _conflict(table.version)
                before = _table_snapshot(table)
                now = self._clock()
                columns = self._columns(db, table.id)
                self._apply_table(db, warehouse, table, columns, changes)
                db.flush()
                mark_edited(table, before, _table_snapshot(table), GENERATED_TABLE_FIELDS)
                self._sync_scd2(db, user, workspace_id, table, now)
                self._finish_table_edit(db, user, workspace_id, table, before, now)
                self._keep_flags(
                    db, user, workspace_id, table, keep_flags, version, "dw_table", now
                )
                if before["name"] != table.name:
                    renamed = StructuralChange(
                        "dw_table", table_id, "rename", before["name"], table.name
                    )
                    self._apply_downstream(db, user, workspace_id, [renamed], now)
                view = _table_view(table, self._columns(db, table.id), _rules(warehouse))
        except IntegrityError as exc:
            raise self._integrity(exc) from None
        return view

    def delete_table(self, user: User, workspace_id: uuid.UUID, table_id: uuid.UUID) -> None:
        """Soft-delete a table (owners and editors; spec §7 "Soft deletes"): only the table is
        marked ``deleted``, hidden from the model and the score, and listed as deleted until
        an owner confirms the permanent delete. Its columns stay with it; what read it shows
        validation errors. Nothing remembers it: once it is gone, sync, generation and the
        AI's runs may bring it back.
        409 ``table_referenced`` while another table's foreign key points at it."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db, db.begin():
            warehouse = self._warehouse(db, workspace_id)
            assert warehouse is not None
            table = self._table(db, warehouse, table_id, lock=True)
            referencing = db.scalar(
                sa.select(sa.func.count())
                .select_from(DwColumnRecord)
                .join(DwTableRecord, DwTableRecord.id == DwColumnRecord.table_id)
                .where(
                    DwColumnRecord.references_table_id == table.id,
                    DwColumnRecord.table_id != table.id,
                    DwTableRecord.status != DELETED,
                )
            )
            if referencing:
                raise ApiError(
                    409,
                    "table_referenced",
                    "Other tables have foreign keys to this one. Remove those first.",
                    {"referencing_columns": referencing},
                )
            now = self._clock()
            self._apply_downstream(db, user, workspace_id, [table_removed(table)], now)
            self._soft_delete_table(db, user, workspace_id, table, now)

    def delete_impact(
        self,
        user: User,
        workspace_id: uuid.UUID,
        table_id: uuid.UUID,
        column_id: uuid.UUID | None = None,
    ) -> DownstreamPlan:
        """What deleting a table, or one of its columns, would do in the Layers above and the
        KPIs (any member; nothing changes). Direct copies are kept, only their mapping
        removed."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        with Session(self._engine) as db:
            warehouse = self._warehouse(db, workspace_id)
            assert warehouse is not None
            table = self._table(db, warehouse, table_id)
            if column_id is None:
                removed = table_removed(table)
            else:
                removed = column_removed(table, self._column(db, table, column_id))
            if self._downstream is None:
                return DownstreamPlan()
            return self._downstream.plan(db, workspace_id, [removed])

    def edit_impact(
        self,
        user: User,
        workspace_id: uuid.UUID,
        table_id: uuid.UUID,
        column_id: uuid.UUID | None,
        changes: Mapping[str, Any],
    ) -> DownstreamPlan:
        """What saving a proposed edit of a table (its ``name``) or a column (``name``,
        ``data_type``, ``is_nullable``) would do at once in the Layers above and the KPIs
        (editors and owners; nothing changes, nothing is validated beyond the values'
        shape). Empty when the edit is not structural."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db:
            warehouse = self._warehouse(db, workspace_id)
            assert warehouse is not None
            table = self._table(db, warehouse, table_id)
            structural: list[StructuralChange] = []
            if column_id is None:
                if "name" in changes:
                    name = _identifier(
                        warehouse.target_platform, changes["name"], "name", "table name"
                    )
                    if name != table.name:
                        structural.append(
                            StructuralChange("dw_table", table.id, "rename", table.name, name)
                        )
            else:
                column = self._column(db, table, column_id)
                if column.is_system:
                    raise _system_column()
                before = _column_snapshot(column)
                after = {**before, **self._column_fields(warehouse, changes, partial=True)}
                structural = _structural(column.id, before, after)
            if self._downstream is None or not structural:
                return DownstreamPlan()
            return self._downstream.plan(db, workspace_id, structural)

    def _apply_downstream(
        self,
        db: Session,
        user: User,
        workspace_id: uuid.UUID,
        changes: Sequence[StructuralChange],
        now: datetime,
    ) -> None:
        """Apply what ``changes`` do downstream in this transaction (a removal before the
        removed object goes, while its lineage edges still say what reads it)."""
        if self._downstream is not None and changes:
            self._downstream.apply(db, user, workspace_id, changes, at=now)

    def _soft_delete_table(
        self,
        db: Session,
        user: User,
        workspace_id: uuid.UUID,
        table: DwTableRecord,
        now: datetime,
    ) -> None:
        """Mark a table ``deleted`` (the caller checked nothing references it): it goes to
        the Deleted list with its columns."""
        # Lineage no longer shows it: edges into and out of its columns go.
        purge_edges_touching(db, [table.id, *(c.id for c in self._columns(db, table.id))])
        record_audit(
            db,
            workspace_id=workspace_id,
            actor_id=user.id,
            entity_type="dw_table",
            entity_id=table.id,
            action="delete",
            object_name=audit_names.table_name(db, table),
            old={"status": table.status},
            new={"status": DELETED},
            at=now,
        )
        self._activity(db, user, workspace_id, "dw_table.deleted", table)
        table.status = DELETED
        table.version += 1
        table.updated_at = now

    # --- columns ---------------------------------------------------------------------

    def add_column(
        self,
        user: User,
        workspace_id: uuid.UUID,
        table_id: uuid.UUID,
        *,
        fields: Mapping[str, Any],
    ) -> ModelColumn:
        """Add a column to a table. ``fields``: ``name``, ``data_type`` and ``role`` and,
        as the role needs, ``additivity``, ``references_table_id``, ``role_name``,
        ``scd_type_override``; also ``is_nullable``, ``description``, ``semantic_type``.
        A new column is never PII-derived, so it has no ``pii_note``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        try:
            with Session(self._engine) as db, db.begin():
                warehouse = self._warehouse(db, workspace_id)
                assert warehouse is not None
                table = self._table(db, warehouse, table_id, lock=True)
                now = self._clock()
                column = self._add_column(db, user, workspace_id, table, fields, now)
                self._sync_scd2(db, user, workspace_id, table, now)
                return _column_view(column, table.layer, _rules(warehouse))
        except IntegrityError as exc:
            raise self._integrity(exc) from None

    def update_column(
        self,
        user: User,
        workspace_id: uuid.UUID,
        table_id: uuid.UUID,
        column_id: uuid.UUID,
        *,
        version: int,
        changes: Mapping[str, Any],
        keep_flags: Sequence[str] = (),
    ) -> ModelColumn:
        """Change a column; ``changes`` holds only the fields to change. ``keep_flags``: the
        codes of review flags on a Staging column to mark reviewed (keep the generated
        value), also on a hashed column. A ``pii_note`` (the
        handling note) is set only on a PII-derived column, else 422; null clears it. A stale
        ``version`` is 409 ``version_conflict``; a housekeeping column is 422
        ``system_column``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        try:
            with Session(self._engine) as db, db.begin():
                warehouse = self._warehouse(db, workspace_id)
                assert warehouse is not None
                table = self._table(db, warehouse, table_id, lock=True)
                column = self._column(db, table, column_id)
                if column.is_system:
                    raise _system_column()
                if column.version != version:
                    raise _conflict(column.version)
                _check_keep_flags(column, keep_flags, layer=table.layer)
                if (
                    table.layer == "staging"
                    and "data_type" in changes
                    and self._is_hashed(db, column)
                ):
                    raise ApiError(
                        422,
                        "hashed_column_type",
                        "A hashed column stays char(64): switch it to direct to change its type.",
                        {"field": "data_type"},
                    )
                before_table = _table_snapshot(table)
                before = _column_snapshot(column)
                now = self._clock()
                siblings = [c for c in self._columns(db, table.id) if c.id != column.id]
                final = {**before, **self._column_fields(warehouse, changes, partial=True)}
                final["references_table_id"] = (
                    _uuid(final["references_table_id"]) if final["references_table_id"] else None
                )
                self._check_column(db, warehouse, table, siblings, final)
                structural: list[StructuralChange] = []
                if final["pii_note"] and final["pii_note"] != before["pii_note"]:
                    self._ensure_pii_derived(db, workspace_id, column)
                for field in COLUMN_FIELDS:
                    setattr(column, field, final[field])
                after = _column_snapshot(column)
                changed = [f for f in COLUMN_FIELDS if before[f] != after[f]]
                if changed:
                    if table.layer == "staging":
                        column.edited_fields = sorted(
                            {*column.edited_fields, *(f for f in changed if f in OVERRIDABLE)}
                        )
                    mark_edited(column, before, after, GENERATED_COLUMN_FIELDS)
                    if "name" in changed:
                        self._rename_default(table, before["name"], column.name)
                    column.version += 1
                    column.updated_at = now
                    db.flush()
                    record_audit(
                        db,
                        workspace_id=workspace_id,
                        actor_id=user.id,
                        entity_type="dw_column",
                        entity_id=column.id,
                        action="rename" if "name" in changed else "edit",
                        object_name=audit_names.column_name(db, column),
                        old={f: before[f] for f in changed},
                        new={f: after[f] for f in changed},
                        at=now,
                    )
                    self._activity(
                        db,
                        user,
                        workspace_id,
                        "dw_column.updated",
                        column,
                        table=table,
                        details={"fields": changed},
                    )
                    self._sync_scd2(db, user, workspace_id, table, now)
                    self._finish_table_edit(db, user, workspace_id, table, before_table, now)
                    structural = _structural(column.id, before, after)
                    self._apply_downstream(db, user, workspace_id, structural, now)
                self._keep_flags(
                    db, user, workspace_id, column, keep_flags, version, "dw_column", now, table
                )
                view = _column_view(column, table.layer, _rules(warehouse))
        except IntegrityError as exc:
            raise self._integrity(exc) from None
        return view

    def delete_column(
        self,
        user: User,
        workspace_id: uuid.UUID,
        table_id: uuid.UUID,
        column_id: uuid.UUID,
    ) -> None:
        """Delete a column (not a housekeeping one: 422 ``system_column``)."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db, db.begin():
            warehouse = self._warehouse(db, workspace_id)
            assert warehouse is not None
            table = self._table(db, warehouse, table_id, lock=True)
            column = self._column(db, table, column_id)
            if column.is_system:
                raise _system_column()
            now = self._clock()
            self._apply_downstream(db, user, workspace_id, [column_removed(table, column)], now)
            self._delete_column(db, user, workspace_id, table, column, now)

    def _delete_column(
        self,
        db: Session,
        user: User,
        workspace_id: uuid.UUID,
        table: DwTableRecord,
        column: DwColumnRecord,
        now: datetime,
    ) -> None:
        """Delete a column (not a housekeeping one: the caller checked), with every index
        that uses it; its mapping and KPI links go with it."""
        before_table = _table_snapshot(table)
        record_audit(
            db,
            workspace_id=workspace_id,
            actor_id=user.id,
            entity_type="dw_column",
            entity_id=column.id,
            action="delete",
            object_name=audit_names.column_name(db, column),
            old=_column_snapshot(column),
            new=None,
            at=now,
        )
        self._activity(db, user, workspace_id, "dw_column.deleted", column, table=table)
        name = column.name
        purge_edges_reading(db, [column.id])
        delete_indexes_using(db, [column.id])  # every index that uses it goes with it
        db.delete(column)
        db.flush()
        self._rename_default(table, name, None)
        for ordinal, remaining in enumerate(self._columns(db, table.id), start=1):
            remaining.ordinal = ordinal
        self._sync_scd2(db, user, workspace_id, table, now)
        self._finish_table_edit(db, user, workspace_id, table, before_table, now)

    # --- indexes ---------------------------------------------------------------------

    def create_index(
        self,
        user: User,
        workspace_id: uuid.UUID,
        table_id: uuid.UUID,
        *,
        columns: Sequence[uuid.UUID],
    ) -> ModelIndex:
        """Add an index on ``columns`` of a Core or Mart table, in order (editors and
        owners); it is the user's. 409 ``indexes_unsupported`` on Snowflake and BigQuery;
        409 ``index_exists`` when the table has an index on these columns in this order;
        422 ``invalid_model``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db, db.begin():
            warehouse, table, own = self._index_table(db, workspace_id, table_id)
            existing = table_indexes(db, [table.id])[table.id]
            ids = check_columns(
                warehouse.target_platform, table, own, columns, [c for _, c in existing]
            )
            now = self._clock()
            index = add_index(db, table, ids, now)
            view = self._index_view(db, warehouse, table, own, index.id)
            self._audit_index(db, user, workspace_id, table, index.id, None, view, now)
            return view

    def update_index(
        self,
        user: User,
        workspace_id: uuid.UUID,
        table_id: uuid.UUID,
        index_id: uuid.UUID,
        *,
        version: int,
        columns: Sequence[uuid.UUID],
    ) -> ModelIndex:
        """Change an index's columns or their order (editors and owners); the change is the
        user's. 409 ``version_conflict`` if ``version`` is stale; as ``create_index``
        otherwise."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db, db.begin():
            warehouse, table, own = self._index_table(db, workspace_id, table_id)
            existing = table_indexes(db, [table.id])[table.id]
            found = next(((i, c) for i, c in existing if i.id == index_id), None)
            if found is None:
                raise _not_found("Index")
            index, before_ids = found
            if index.version != version:
                raise _conflict(index.version)
            ids = check_columns(
                warehouse.target_platform,
                table,
                own,
                columns,
                [c for i, c in existing if i.id != index.id],
            )
            before = self._index_view(db, warehouse, table, own, index.id)
            if ids == before_ids:
                return before
            now = self._clock()
            set_columns(db, index, ids)
            index.edited_fields = sorted({*index.edited_fields, "columns"})
            index.version += 1
            index.updated_at = now
            db.flush()
            view = self._index_view(db, warehouse, table, own, index.id)
            self._audit_index(db, user, workspace_id, table, index.id, before, view, now)
            return view

    def delete_index(
        self, user: User, workspace_id: uuid.UUID, table_id: uuid.UUID, index_id: uuid.UUID
    ) -> None:
        """Delete an index (editors and owners). Nothing remembers it: a later run may
        suggest it again. 404 ``not_found``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db, db.begin():
            warehouse, table, own = self._index_table(db, workspace_id, table_id)
            index = db.scalars(
                sa.select(DwIndexRecord).where(
                    DwIndexRecord.id == index_id, DwIndexRecord.table_id == table.id
                )
            ).first()
            if index is None:
                raise _not_found("Index")
            now = self._clock()
            view = self._index_view(db, warehouse, table, own, index.id)
            db.delete(index)
            db.flush()
            self._audit_index(db, user, workspace_id, table, index_id, view, None, now)

    def _index_table(
        self, db: Session, workspace_id: uuid.UUID, table_id: uuid.UUID
    ) -> tuple[DataWarehouseRecord, DwTableRecord, list[DwColumnRecord]]:
        """The Core or Mart table whose indexes change, locked, with its columns."""
        warehouse = self._warehouse(db, workspace_id)
        assert warehouse is not None
        table = self._table(db, warehouse, table_id, lock=True)
        if table.layer not in MODEL_LAYERS:
            raise _invalid("layer", "Only Core and Mart tables have indexes.")
        return warehouse, table, self._columns(db, table.id)

    @staticmethod
    def _index_view(
        db: Session,
        warehouse: DataWarehouseRecord,
        table: DwTableRecord,
        columns: list[DwColumnRecord],
        index_id: uuid.UUID,
    ) -> ModelIndex:
        views = index_views(db, warehouse.target_platform, table, columns)
        return next(v for v in views if v.id == index_id)

    @staticmethod
    def _audit_index(
        db: Session,
        user: User,
        workspace_id: uuid.UUID,
        table: DwTableRecord,
        index_id: uuid.UUID,
        before: ModelIndex | None,
        after: ModelIndex | None,
        now: datetime,
    ) -> None:
        def state(view: ModelIndex | None) -> dict[str, Any] | None:
            if view is None:
                return None
            return {"name": view.name, "columns": [c.name for c in view.columns]}

        shown = after or before
        assert shown is not None
        record_audit(
            db,
            workspace_id=workspace_id,
            actor_id=user.id,
            entity_type=INDEX,
            entity_id=index_id,
            action="add" if before is None else "delete" if after is None else "edit",
            object_name=audit_names.index_name(db, table, [c.name for c in shown.columns]),
            old=state(before),
            new=state(after),
            at=now,
        )

    # --- loading ---------------------------------------------------------------------

    def _warehouse(
        self, db: Session, workspace_id: uuid.UUID, *, required: bool = True, share: bool = False
    ) -> DataWarehouseRecord | None:
        """With ``share``, the row is locked FOR SHARE, as it is read when audit columns are
        named: a change of the naming rules (FOR UPDATE) waits for the new table, or the
        table for the change, so no table gets audit columns under names the rules lost."""
        warehouse = db.scalars(share_lock(warehouse_query(workspace_id), share)).first()
        if warehouse is None and required:
            raise ApiError(404, "not_set_up", "The Data Warehouse has not been set up yet.")
        return warehouse

    def _table(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        table_id: uuid.UUID,
        *,
        lock: bool = False,
    ) -> DwTableRecord:
        query = sa.select(DwTableRecord).where(
            DwTableRecord.id == table_id,
            DwTableRecord.data_warehouse_id == warehouse.id,
            DwTableRecord.status != DELETED,
        )
        if lock:
            query = query.with_for_update()
        table = db.scalars(query).first()
        if table is None:
            raise _not_found("Table")
        return table

    def _columns(self, db: Session, table_id: uuid.UUID) -> list[DwColumnRecord]:
        return list(
            db.scalars(
                sa.select(DwColumnRecord)
                .where(DwColumnRecord.table_id == table_id)
                .order_by(DwColumnRecord.ordinal, DwColumnRecord.id)
            )
        )

    def _column(self, db: Session, table: DwTableRecord, column_id: uuid.UUID) -> DwColumnRecord:
        column = db.scalars(
            sa.select(DwColumnRecord)
            .where(DwColumnRecord.id == column_id, DwColumnRecord.table_id == table.id)
            .with_for_update()
        ).first()
        if column is None:
            raise _not_found("Column")
        return column

    # --- tables: rules ---------------------------------------------------------------

    def _build_table(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        user: User | None,
        fields: Mapping[str, Any],
        now: datetime,
        *,
        allow_missing_grain: bool = False,
    ) -> DwTableRecord:
        layer, kind = fields.get("layer"), fields.get("kind")
        if layer not in MODEL_LAYERS:
            raise _invalid("layer", "Core and Mart tables are modelled here; pick core or mart.")
        if kind not in MODEL_KINDS:
            raise _invalid("kind", f"The kind must be one of {', '.join(MODEL_KINDS)}.")
        name = _identifier(warehouse.target_platform, fields.get("name"), "name", "table name")
        self._ensure_table_name_free(db, warehouse, layer, name, None)
        table = DwTableRecord(
            id=uuid.uuid4(),
            data_warehouse_id=warehouse.id,
            layer=layer,
            name=name,
            kind=kind,
            fact_type=None,
            grain=None,
            is_aggregate=False,
            scd_type=None,
            is_conformed=False,
            unknown_member=None,
            description="",
            created_by=user.id if user else None,
            created_at=now,
            updated_at=now,
            version=1,
        )
        if kind == "fact":
            # Generated suggestions can leave grain unknown so Checks can flag it.
            if fields.get("grain") is not None or not allow_missing_grain:
                table.grain = _grain(fields.get("grain"))
            table.fact_type = _fact_type(fields.get("fact_type"))
        else:
            for field in ("grain", "fact_type", "is_aggregate"):
                if fields.get(field) not in (None, False):
                    raise _invalid(field, f"Only a fact has a {field.replace('_', ' ')}.")
        if kind == "dimension":
            table.scd_type = _scd_type(fields.get("scd_type", 1), "scd_type")
            table.unknown_member = {"surrogate_key": UNKNOWN_MEMBER_KEY, "defaults": {}}
            table.is_conformed = bool(fields.get("is_conformed", False))
        else:
            if fields.get("scd_type") is not None:
                raise _invalid("scd_type", "Only a dimension has an SCD type.")
            if fields.get("is_conformed"):
                raise _invalid("is_conformed", "Only a dimension can be conformed.")
        if kind == "fact":
            table.is_aggregate = bool(fields.get("is_aggregate", False))
        if fields.get("description") is not None:
            table.description = _text(
                fields["description"], "description", "description", DESCRIPTION_MAX_LENGTH
            )
        if fields.get("unknown_member_defaults"):
            raise _invalid(
                "unknown_member_defaults", "Add the columns first, then set their defaults."
            )
        return table

    def _apply_table(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        table: DwTableRecord,
        columns: list[DwColumnRecord],
        changes: Mapping[str, Any],
    ) -> None:
        for field, value in changes.items():
            if field == "name":
                name = _identifier(warehouse.target_platform, value, "name", "table name")
                self._ensure_table_name_free(db, warehouse, table.layer, name, table.id)
                table.name = name
            elif field == "description":
                table.description = _text(value, field, "description", DESCRIPTION_MAX_LENGTH)
            elif field in ("grain", "fact_type", "is_aggregate"):
                if table.kind != "fact":
                    raise _invalid(field, f"Only a fact has a {field.replace('_', ' ')}.")
                if field == "grain":
                    table.grain = _grain(value)
                elif field == "fact_type":
                    table.fact_type = _fact_type(value)
                else:
                    table.is_aggregate = bool(value)
            elif field in ("scd_type", "is_conformed", "unknown_member_defaults"):
                if table.kind != "dimension":
                    raise _invalid(field, "Only a dimension has this.")
                if field == "scd_type":
                    table.scd_type = _scd_type(value, field)
                elif field == "is_conformed":
                    if not value:
                        self._ensure_not_used_from_mart(db, table)
                    table.is_conformed = bool(value)
                else:
                    table.unknown_member = {
                        "surrogate_key": UNKNOWN_MEMBER_KEY,
                        "defaults": self._defaults(columns, value),
                    }
            else:  # pragma: no cover - a programming error
                raise ValueError(f"cannot change table field {field!r}")

    def _scaffold_key(
        self,
        db: Session,
        user: User | None,
        workspace_id: uuid.UUID,
        warehouse: DataWarehouseRecord,
        table: DwTableRecord,
        now: datetime,
    ) -> DwColumnRecord | None:
        """A dimension's surrogate key or a bridge's group key, which DAWAM adds."""
        name = key_name(table.name, table.kind, warehouse.target_platform)
        if name is None:
            return None
        return self._add_column(
            db,
            user,
            workspace_id,
            table,
            {
                "name": name,
                "data_type": dict(SURROGATE_KEY_TYPE),
                "is_nullable": False,
                "role": "sk",
            },
            now,
            scaffold=True,
        )

    def _ensure_table_name_free(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        layer: str,
        name: str,
        own_id: uuid.UUID | None,
    ) -> None:
        taken = db.scalars(
            sa.select(DwTableRecord.status).where(
                DwTableRecord.data_warehouse_id == warehouse.id,
                DwTableRecord.layer == layer,
                sa.func.lower(DwTableRecord.name) == name.lower(),
                DwTableRecord.id != (own_id or uuid.UUID(int=0)),
            )
        ).first()
        if taken == DELETED:
            raise ApiError(
                409,
                "name_taken",
                "A deleted table in this Layer holds this name until it is deleted permanently.",
            )
        if taken is not None:
            raise _name_taken("table in this Layer")

    def _ensure_not_used_from_mart(self, db: Session, table: DwTableRecord) -> None:
        used = db.scalar(
            sa.select(sa.func.count())
            .select_from(DwColumnRecord)
            .join(DwTableRecord, DwTableRecord.id == DwColumnRecord.table_id)
            .where(
                DwColumnRecord.references_table_id == table.id,
                DwTableRecord.layer != table.layer,
                DwTableRecord.status != DELETED,
            )
        )
        if used:
            raise ApiError(
                409,
                "table_referenced",
                "Tables in another Layer reference this dimension as a conformed one.",
                {"referencing_columns": used},
            )

    def _defaults(self, columns: list[DwColumnRecord], value: Any) -> dict[str, Any]:
        if not isinstance(value, Mapping):
            raise _invalid("unknown_member_defaults", "The defaults map a column to its value.")
        by_name = {c.name.lower(): c for c in columns}
        defaults: dict[str, Any] = {}
        for key, default in value.items():
            column = by_name.get(str(key).lower())
            if column is None or column.is_system or column.role == "sk":
                raise _invalid(
                    "unknown_member_defaults",
                    f"{key!r} is not a column whose unknown-member value can be set.",
                )
            if default is not None and not isinstance(default, str | int | float | bool):
                raise _invalid("unknown_member_defaults", "A default is a single value.")
            if isinstance(default, str) and len(default) > DEFAULT_VALUE_MAX_LENGTH:
                raise _invalid(
                    "unknown_member_defaults",
                    f"A default is at most {DEFAULT_VALUE_MAX_LENGTH} characters.",
                )
            defaults[column.name] = default
        return defaults

    @staticmethod
    def _is_hashed(db: Session, column: DwColumnRecord) -> bool:
        return (
            db.scalar(
                sa.select(ColumnMappingRecord.mapping_type).where(
                    ColumnMappingRecord.dw_column_id == column.id,
                    ColumnMappingRecord.branch_id.is_(None),
                )
            )
            == "hashed"
        )

    def _rename_default(self, table: DwTableRecord, old: str, new: str | None) -> None:
        """Keep the unknown member's defaults pointing at existing columns."""
        member = table.unknown_member
        if not member or old not in member.get("defaults", {}):
            return
        defaults = dict(member["defaults"])
        value = defaults.pop(old)
        if new is not None:
            defaults[new] = value
        table.unknown_member = {**member, "defaults": defaults}

    def _keep_flags(
        self,
        db: Session,
        user: User,
        workspace_id: uuid.UUID,
        record: DwTableRecord | DwColumnRecord,
        codes: Sequence[str],
        version: int,
        entity_type: str,
        now: datetime,
        table: DwTableRecord | None = None,
    ) -> None:
        """Mark the flags with these ``codes`` reviewed and audit the decision; the object's
        version goes up once, whether or not a field changed with it."""
        if not codes:
            return
        record.review_flags = mark_reviewed(
            record.review_flags, codes, str(user.id), now.isoformat()
        )
        if record.version == version:
            record.version += 1
            record.updated_at = now
        db.flush()
        record_audit(
            db,
            workspace_id=workspace_id,
            actor_id=user.id,
            entity_type=entity_type,
            entity_id=record.id,
            action=None,
            object_name=None,
            old={"kept_flags": []},
            new={"kept_flags": sorted(set(codes))},
            at=now,
        )
        self._activity(
            db,
            user,
            workspace_id,
            f"{entity_type}.updated",
            record,
            table=table,
            details={"fields": ["review_flags"]},
        )

    def _finish_table_edit(
        self,
        db: Session,
        user: User,
        workspace_id: uuid.UUID,
        table: DwTableRecord,
        before: dict[str, Any],
        now: datetime,
    ) -> None:
        after = _table_snapshot(table)
        changed = [f for f in TABLE_FIELDS if before[f] != after[f]]
        if not changed:
            return
        if table.layer == "staging" and "name" in changed:
            table.edited_fields = sorted({*table.edited_fields, "name"})
        table.version += 1
        table.updated_at = now
        db.flush()
        record_audit(
            db,
            workspace_id=workspace_id,
            actor_id=user.id,
            entity_type="dw_table",
            entity_id=table.id,
            action="rename" if "name" in changed else "edit",
            object_name=audit_names.table_name(db, table),
            old={f: before[f] for f in changed},
            new={f: after[f] for f in changed},
            at=now,
        )
        self._activity(
            db, user, workspace_id, "dw_table.updated", table, details={"fields": changed}
        )

    # --- columns: rules --------------------------------------------------------------

    def _column_fields(
        self, warehouse: DataWarehouseRecord, fields: Mapping[str, Any], *, partial: bool
    ) -> dict[str, Any]:
        """The given column fields, each checked on its own."""
        out: dict[str, Any] = {}
        platform = warehouse.target_platform
        for field, value in fields.items():
            if field == "name":
                out[field] = _identifier(platform, value, field, "column name")
            elif field == "data_type":
                out[field] = neutral_type(value)
            elif field == "is_nullable":
                out[field] = bool(value)
            elif field == "role":
                if value not in USER_ROLES:
                    raise _invalid(field, f"The role must be one of {', '.join(USER_ROLES)}.")
                out[field] = value
            elif field == "additivity":
                if value is not None and value not in ADDITIVITIES:
                    raise _invalid(
                        field, f"The additivity must be one of {', '.join(ADDITIVITIES)}."
                    )
                out[field] = value
            elif field == "scd_type_override":
                out[field] = None if value is None else _scd_type(value, field)
            elif field == "references_table_id":
                out[field] = value
            elif field == "role_name":
                out[field] = (
                    None if value is None else _identifier(platform, value, field, "role name")
                )
            elif field == "description":
                out[field] = _text(value, field, "description", DESCRIPTION_MAX_LENGTH)
            elif field == "semantic_type":
                out[field] = (
                    None
                    if value is None
                    else _text(value, field, "semantic type", SEMANTIC_TYPE_MAX_LENGTH) or None
                )
            elif field == "pii_note":
                out[field] = (
                    None
                    if value is None
                    else _text(value, field, "handling note", PII_NOTE_MAX_LENGTH) or None
                )
            else:  # pragma: no cover - a programming error
                raise ValueError(f"cannot change column field {field!r}")
        if not partial:
            for required in ("name", "data_type", "role"):
                if required not in out:
                    raise _invalid(required, f"The {required.replace('_', ' ')} is required.")
        return out

    @staticmethod
    def _ensure_pii_derived(db: Session, workspace_id: uuid.UUID, column: DwColumnRecord) -> None:
        """A handling note goes only on a PII-derived column (spec §6.12, story 138)."""
        derived = propagate_pii(db, accepted_pii_column_ids(db, workspace_id)).derived_columns
        if column.id not in derived:
            raise _not_pii_derived()

    def _check_column(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        table: DwTableRecord,
        siblings: list[DwColumnRecord],
        final: dict[str, Any],
    ) -> None:
        """Rules that look at the whole column and its table."""
        if any(s.name.lower() == final["name"].lower() for s in siblings):
            raise _name_taken("column in this table")
        check_column_shape(table.kind, final)
        if final["role"] != "fk":
            return
        if final["references_table_id"] is None:
            raise _invalid("references_table_id", "A foreign key must reference a dimension.")
        target = db.scalars(
            sa.select(DwTableRecord).where(
                DwTableRecord.id == final["references_table_id"],
                DwTableRecord.data_warehouse_id == warehouse.id,
                DwTableRecord.status != DELETED,
            )
        ).first()
        if target is None:
            raise _invalid("references_table_id", "The referenced table does not exist.")
        if target.id == table.id:
            raise _invalid("references_table_id", "A table cannot reference itself.")
        if target.kind not in REFERENCEABLE_KINDS:
            raise _invalid("references_table_id", "A foreign key references a dimension.")
        # A Mart table may reference any Core dimension; two or more references make it
        # conformed (derived), the Mart's among them.
        if target.layer != table.layer and not (table.layer == "mart" and target.layer == "core"):
            raise _invalid(
                "references_table_id",
                "A table references dimensions of its own Layer; a Mart table may also "
                "reference Core dimensions.",
            )
        same_role = [
            s
            for s in siblings
            if s.role == "fk"
            and s.references_table_id == target.id
            and s.role_name == final["role_name"]
        ]
        if same_role:
            raise _invalid(
                "role_name",
                "This table already has a foreign key to that dimension"
                + (
                    f" in the role {final['role_name']!r}."
                    if final["role_name"]
                    else "; give each a role name."
                ),
            )

    def _add_column(
        self,
        db: Session,
        user: User | None,
        workspace_id: uuid.UUID,
        table: DwTableRecord,
        fields: Mapping[str, Any],
        now: datetime,
        *,
        scaffold: bool = False,
    ) -> DwColumnRecord:
        warehouse = db.get(DataWarehouseRecord, table.data_warehouse_id)
        assert warehouse is not None
        given = self._column_fields(warehouse, fields, partial=False)
        final: dict[str, Any] = {
            "additivity": None,
            "scd_type_override": None,
            "references_table_id": None,
            "role_name": None,
            "description": "",
            "semantic_type": None,
            "pii_note": None,
            "is_nullable": True,
            **given,
        }
        if final["pii_note"]:
            raise _not_pii_derived()
        if final["references_table_id"] is not None:
            final["references_table_id"] = _uuid(final["references_table_id"])
        existing = self._columns(db, table.id)
        self._check_column(db, warehouse, table, existing, final)
        column = DwColumnRecord(
            id=uuid.uuid4(),
            table_id=table.id,
            ordinal=len(existing) + 1,
            is_system=False,
            created_at=now,
            updated_at=now,
            version=1,
            **final,
        )
        db.add(column)
        db.flush()
        self._audit_column_created(db, user, workspace_id, column, now)
        if not scaffold and user is not None:
            self._activity(db, user, workspace_id, "dw_column.created", column, table=table)
        return column

    def _audit_column_created(
        self,
        db: Session,
        user: User | None,
        workspace_id: uuid.UUID,
        column: DwColumnRecord,
        now: datetime,
    ) -> None:
        """Not for an accepted suggestion's apply (``user`` ``None``): it audits the change."""
        if user is None:
            return
        record_audit(
            db,
            workspace_id=workspace_id,
            actor_id=user.id,
            entity_type="dw_column",
            entity_id=column.id,
            action="add",
            object_name=audit_names.column_name(db, column),
            old=None,
            new=_column_snapshot(column),
            at=now,
        )

    # --- SCD2 housekeeping -----------------------------------------------------------

    def _sync_scd2(
        self,
        db: Session,
        user: User | None,
        workspace_id: uuid.UUID,
        table: DwTableRecord,
        now: datetime,
    ) -> None:
        """A dimension that is SCD2, or has an SCD2 attribute, carries the housekeeping
        columns; any other table carries none of them."""
        columns = self._columns(db, table.id)
        needed = table.kind == "dimension" and (
            table.scd_type == 2 or any(c.scd_type_override == 2 for c in columns)
        )
        present = {c.role: c for c in columns if c.is_system and c.role in HOUSEKEEPING_NAMES}
        if needed:
            taken = {c.name.lower() for c in columns}
            for name, data_type, nullable in _HOUSEKEEPING:
                if name in present:
                    continue
                if name in taken:
                    raise _invalid(
                        "scd_type",
                        f"A column named {name!r} already exists; rename it before "
                        "making this dimension SCD2.",
                    )
                column = DwColumnRecord(
                    id=uuid.uuid4(),
                    table_id=table.id,
                    name=name,
                    ordinal=len(columns) + 1,
                    data_type={"length": None, "precision": None, "scale": None, **data_type},
                    is_nullable=nullable,
                    role=name,
                    additivity=None,
                    scd_type_override=None,
                    references_table_id=None,
                    role_name=None,
                    description="",
                    semantic_type=None,
                    is_system=True,
                    created_at=now,
                    updated_at=now,
                    version=1,
                )
                db.add(column)
                columns.append(column)
                db.flush()
                self._audit_column_created(db, user, workspace_id, column, now)
        else:
            # An index on a history column goes with it, as with any deleted column.
            delete_indexes_using(db, [c.id for c in present.values()])
            for column in present.values():
                if user is not None:
                    record_audit(
                        db,
                        workspace_id=workspace_id,
                        actor_id=user.id,
                        entity_type="dw_column",
                        entity_id=column.id,
                        action="delete",
                        object_name=audit_names.column_name(db, column),
                        old=_column_snapshot(column),
                        new=None,
                        at=now,
                    )
                db.delete(column)
            if present:
                db.flush()
                for ordinal, remaining in enumerate(self._columns(db, table.id), start=1):
                    remaining.ordinal = ordinal

    def _sync_audit(
        self,
        db: Session,
        user: User | None,
        workspace_id: uuid.UUID,
        warehouse: DataWarehouseRecord,
        table: DwTableRecord,
        now: datetime,
    ) -> list[str]:
        """Add the audit columns a Core or Mart table lacks (system columns, role ``audit``,
        named by the naming rules); a column that already has one of those names is kept
        and gets no duplicate. The names added."""
        columns = self._columns(db, table.id)
        taken = {c.name.lower() for c in columns}
        added: list[str] = []
        for name, data_type, nullable in audit_columns(_rules(warehouse)):
            if name.lower() in taken:
                continue
            column = DwColumnRecord(
                id=uuid.uuid4(),
                table_id=table.id,
                name=name,
                ordinal=len(columns) + len(added) + 1,
                data_type={"length": None, "precision": None, "scale": None, **data_type},
                is_nullable=nullable,
                role="audit",
                additivity=None,
                scd_type_override=None,
                references_table_id=None,
                role_name=None,
                description="",
                semantic_type=None,
                is_system=True,
                created_at=now,
                updated_at=now,
                version=1,
            )
            db.add(column)
            db.flush()
            self._audit_column_created(db, user, workspace_id, column, now)
            added.append(name)
        return added

    # --- bookkeeping -----------------------------------------------------------------

    def _activity(
        self,
        db: Session,
        user: User,
        workspace_id: uuid.UUID,
        verb: str,
        record: DwTableRecord | DwColumnRecord,
        *,
        table: DwTableRecord | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        owner = table or record
        assert isinstance(owner, DwTableRecord)
        record_activity(
            db,
            workspace_id=workspace_id,
            actor_id=user.id,
            verb=verb,
            object_type=verb.split(".")[0],
            object_id=record.id,
            object_label=record.name,
            details={"layer": owner.layer, "table_id": str(owner.id), **(details or {})},
            at=self._clock(),
        )

    def _integrity(self, exc: IntegrityError) -> Exception:
        constraint = _constraint(exc)
        if constraint == TABLE_NAME_UNIQUE:
            return _name_taken("table in this Layer")
        if constraint == COLUMN_NAME_UNIQUE:
            return _name_taken("column in this table")
        return exc


def table_removed(table: DwTableRecord) -> StructuralChange:
    return StructuralChange(
        "dw_table", table.id, "removed", layer=table.layer, table_name=table.name
    )


def column_removed(table: DwTableRecord, column: DwColumnRecord) -> StructuralChange:
    return StructuralChange(
        "dw_column",
        column.id,
        "removed",
        layer=table.layer,
        table_name=table.name,
        column_name=column.name,
    )


def _structural(
    column_id: uuid.UUID, before: Mapping[str, Any], after: Mapping[str, Any]
) -> list[StructuralChange]:
    """The structural part of a column edit: what propagation follows (descriptions and the
    like never raise an alert)."""
    found: list[StructuralChange] = []
    if before["name"] != after["name"]:
        found.append(
            StructuralChange("dw_column", column_id, "rename", before["name"], after["name"])
        )
    if before["data_type"] != after["data_type"]:
        found.append(
            StructuralChange(
                "dw_column", column_id, "retype", before["data_type"], after["data_type"]
            )
        )
    if before["is_nullable"] != after["is_nullable"]:
        found.append(
            StructuralChange(
                "dw_column", column_id, "nullability", before["is_nullable"], after["is_nullable"]
            )
        )
    return found


def _not_pii_derived() -> ApiError:
    return _invalid("pii_note", "Only a PII-derived column has a handling note.")


def warehouse_query(workspace_id: uuid.UUID) -> sa.Select[tuple[DataWarehouseRecord]]:
    return sa.select(DataWarehouseRecord).where(DataWarehouseRecord.workspace_id == workspace_id)


def share_lock(
    query: sa.Select[tuple[DataWarehouseRecord]], share: bool
) -> sa.Select[tuple[DataWarehouseRecord]]:
    """The warehouse row locked FOR SHARE and read afresh (the naming rules as committed
    now), when ``share``."""
    if not share:
        return query
    return query.with_for_update(read=True).execution_options(populate_existing=True)


def generated_table_name(rules: NamingRules, which: str) -> str:
    """The name of the built-in ``date`` or ``time`` dimension under the naming rules."""
    name = f"{rules.dimension_prefix}{which}" if rules.dimension_prefix else f"{which}_dim"
    return name.upper() if rules.case_style == "upper" else name


def editing_rules(clock: Clock) -> ModelService:
    """The model's editing rules for code that already holds a session in a transaction (a
    DW handler): only the private helpers that take ``db`` may be called on it."""
    return ModelService(None, workspaces=None, clock=clock)  # type: ignore[arg-type]


def mark_edited(
    record: DwTableRecord | DwColumnRecord,
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    fields: tuple[str, ...],
) -> None:
    """A user changed ``record``: on a generated object, the changed generated fields become
    overrides (``edited_fields``)."""
    if record.generation_key is None:
        return
    changed = [f for f in fields if before[f] != after[f]]
    if changed:
        record.edited_fields = sorted({*record.edited_fields, *changed})


def _check_keep_flags(
    record: DwTableRecord | DwColumnRecord, codes: Sequence[str], *, layer: str | None = None
) -> None:
    """Only a Staging object's flags can be kept, and only ones it has and nobody reviewed."""
    if not codes:
        return
    if (layer or getattr(record, "layer", None)) != "staging":
        raise _invalid("keep_flags", "Only a Staging object's review flags can be kept.")
    open_codes = {f.get("code") for f in record.review_flags or () if not f.get("reviewed_at")}
    missing = sorted(set(codes) - open_codes)
    if missing:
        raise _invalid("keep_flags", f"Nothing to keep: no open {', '.join(missing)} flag.")


def _system_column() -> ApiError:
    return ApiError(
        422,
        "system_column",
        "DAWAM maintains this column (SCD2 housekeeping or audit); for housekeeping, change the "
        "dimension's SCD type instead.",
        {"field": "id"},
    )


def _uuid(value: Any) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise _invalid("references_table_id", "The referenced table does not exist.") from None


def _grain(value: Any) -> str:
    grain = _text(value, "grain", "grain", GRAIN_MAX_LENGTH) if value is not None else ""
    if not grain:
        raise _invalid("grain", "A fact needs a grain: what one row stands for.")
    return grain


def _fact_type(value: Any) -> str:
    if value not in FACT_TYPES:
        raise _invalid("fact_type", f"A fact needs a fact type: {', '.join(FACT_TYPES)}.")
    return value


def _scd_type(value: Any, field: str) -> int:
    if isinstance(value, bool) or value not in SCD_TYPES:
        raise _invalid(field, "The SCD type is 0, 1 or 2.")
    return value
