"""Column mappings and the lineage derived from them (spec §6.14, stories 99, 100, 104).

An Editor maps each column of a Core or Mart table from the Layer directly below
(Core from Staging, Mart from Core) with a plain-language rule and an SQL expression in
the target dialect. The SQL text is the master: on every save it is parsed with sqlglot
and the mapping's ``LineageEdge`` rows are derived from it, replacing the previous
ones; inputs are never edited separately. Text that does not parse is saved with
``validation.unparsed = true`` and an error, and produces no edges. Inputs that do not
exist in the Layer below are refused.

Every method authorizes through the workspaces policy first. Mappings are audited
(``column_mapping`` and ``table_mapping`` entities) and carry a ``version``
(optimistic concurrency, spec §8.3), ``0`` before the first save.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.orm import Session
from sqlglot import exp

from dawam.modules.activity import record_activity
from dawam.modules.audit import record_audit
from dawam.modules.auth import User
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError

from . import audit_names
from .downstream import Downstream, StructuralChange
from .lineage_graph import reachable_edge_ids
from .lineage_sql import (
    DIALECTS,
    BranchParts,
    ColumnRef,
    ParsedExpression,
    Unparsable,
    cast_null,
    is_group_safe,
    parse_branch,
    parse_expression,
)
from .regeneration import note_new_inputs, table_inputs
from .score_trigger import touch
from .tables import (
    BRANCH_NAME_MAX_LENGTH,
    DELETED,
    MAPPING_TEXT_MAX_LENGTH,
    MAPPING_TYPES,
    ColumnMappingRecord,
    DataWarehouseRecord,
    DwColumnRecord,
    DwTableRecord,
    LineageEdgeRecord,
    MappingBranchRecord,
    TableMappingRecord,
)

SOURCE_LAYER = {"core": "staging", "mart": "core"}
"""The Layer a Layer is mapped from."""
SQL_MAX_LENGTH = 20_000
MATCH_KEY_MAX = 20
SYSTEM_ROLES = ("sk", "audit", "scd_valid_from", "scd_valid_to", "scd_current_flag", "row_hash")
"""Columns DAWAM generates: mapped at table level, never per branch (spec §6.14)."""
BRANCH_FIELDS = ("name", "driving_input", "joins", "filters", "group_by", "having")


def is_system_column(column: DwColumnRecord) -> bool:
    return column.is_system or column.role in SYSTEM_ROLES


@dataclass
class DerivedMapping:
    """What a save of one column mapping in a branch derives: the checked fields, the
    validation, the parsed SQL and the inputs it reads."""

    mapping_type: str
    rule_text: str
    sql: str
    lookup: dict[str, Any] | None
    validation: dict[str, Any]
    parsed: ParsedExpression | None
    inputs: dict[ColumnRef, tuple[DwTableRecord, DwColumnRecord]]
    dimension: DwTableRecord | None


@dataclass(frozen=True)
class BranchView:
    id: uuid.UUID
    ordinal: int
    name: str
    driving_input: str
    joins: str
    filters: str
    group_by: str | None
    having: str | None
    version: int
    columns: list[ColumnMappingView]
    errors: list[dict[str, Any]]


@dataclass(frozen=True)
class ColumnCoverage:
    column_id: uuid.UUID
    column_name: str
    system: bool
    covered: bool
    missing_branch_ids: list[uuid.UUID]


@dataclass(frozen=True)
class MappingInput:
    kind: str
    table_id: uuid.UUID
    table_name: str
    column_id: uuid.UUID
    column_name: str


@dataclass(frozen=True)
class ColumnMappingView:
    id: uuid.UUID | None
    column_id: uuid.UUID
    column_name: str
    mapping_type: str
    rule_text: str
    sql_expression: str
    inputs: list[MappingInput]
    uses: list[MappingInput]
    validation: dict[str, Any]
    version: int
    lookup: dict[str, Any] | None
    """A lookup's spec with its ``dimension_id`` and ``dimension_name``; ``sql_expression``
    then shows the SQL that resolves the key (derived, never stored)."""
    edited: bool = False
    """A member changed it by hand since the AI wrote it."""


@dataclass(frozen=True)
class TableMappingView:
    table_id: uuid.UUID
    table_name: str
    layer: str
    source_layer: str
    integration_rule: str | None
    match_keys: list[str]
    notes: str
    version: int
    columns: list[ColumnMappingView]
    is_aggregate: bool
    branches: list[BranchView]
    coverage: list[ColumnCoverage]
    sql: str | None
    kind: str = ""


@dataclass(frozen=True)
class LineageEdgeView:
    id: uuid.UUID
    kind: str
    from_type: str
    from_id: uuid.UUID
    from_label: str
    to_type: str
    to_id: uuid.UUID
    to_label: str


def aggregate_errors(
    is_aggregate: bool,
    platform: str,
    branch: Any,
    outputs: Sequence[tuple[Any, str, str, str]],
) -> list[dict[str, Any]]:
    """For an aggregate table, each plain output the branch's GROUP BY does not cover.
    ``branch`` has the branch's fields (a record, or a draft's values) and ``outputs`` are
    ``(column_id, column_name, mapping_type, sql_expression)``: what validation and a draft
    check alike."""
    if not is_aggregate:
        return []
    try:
        parts: BranchParts = parse_branch(
            branch.driving_input,
            branch.joins,
            branch.filters,
            branch.group_by,
            branch.having,
            platform,
        )
    except Unparsable:
        return []
    return [
        {
            "code": "not_in_group_by",
            "column_id": column_id,
            "column_name": name,
            "message": f"{name} is not aggregated and is not in the GROUP BY of "
            f"branch {branch.name}.",
        }
        for column_id, name, mapping_type, sql in outputs
        if mapping_type in ("direct", "derived") and not is_group_safe(sql, parts, platform)
    ]


def _invalid(field: str, message: str) -> ApiError:
    return ApiError(422, "invalid_mapping", message, {"field": field})


def _not_found(what: str) -> ApiError:
    return ApiError(404, "not_found", f"{what} not found.")


def _conflict(current: int) -> ApiError:
    return ApiError(
        409,
        "version_conflict",
        "Someone else changed this since you loaded it. Reload and try again.",
        {"current_version": current},
    )


def _text(value: Any, field: str, label: str, max_length: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _invalid(field, f"The {label} must be text.")
    cleaned = value.strip()
    if len(cleaned) > max_length:
        raise _invalid(field, f"The {label} must be at most {max_length} characters.")
    return cleaned


def _snapshot(record: ColumnMappingRecord) -> dict[str, Any]:
    return {
        "mapping_type": record.mapping_type,
        "rule_text": record.rule_text,
        "sql_expression": record.sql_expression,
        "lookup": record.lookup,
    }


def mark_edited(
    record: ColumnMappingRecord | MappingBranchRecord | TableMappingRecord, fields: list[str]
) -> None:
    """A hand save changed ``fields``: a later mapping draft suggests a change to one only as
    a conflict (spec §6.9 "AI generation")."""
    if fields:
        record.edited_fields = sorted({*(record.edited_fields or []), *fields})


def purge_edges_reading(db: Session, column_ids: list[uuid.UUID]) -> None:
    """Delete the edges whose source is one of the given DW columns (called when they go;
    a mapping's own edges go with the mapping)."""
    if column_ids:
        db.execute(sa.delete(LineageEdgeRecord).where(LineageEdgeRecord.from_id.in_(column_ids)))


def purge_edges_touching(db: Session, node_ids: list[uuid.UUID]) -> None:
    """Delete every edge into or out of the given nodes (a soft-deleted table and its
    columns: lineage no longer shows them, either way)."""
    if node_ids:
        db.execute(
            sa.delete(LineageEdgeRecord).where(
                sa.or_(
                    LineageEdgeRecord.from_id.in_(node_ids), LineageEdgeRecord.to_id.in_(node_ids)
                )
            )
        )


class MappingService:
    """Column mappings, their derived lineage edges and graph queries over them."""

    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        clock: Clock,
        downstream: Downstream | None = None,
    ) -> None:
        """``downstream`` hears of a Mart column newly mapped ``direct`` from a Core column,
        in the save's transaction, so KPIs linked to that Core column are re-pointed at once
        (spec §6.13)."""
        self._engine = engine
        self._workspaces = workspaces
        self._clock = clock
        self._downstream = downstream

    # --- reading ---------------------------------------------------------------------

    def get_mapping(
        self, user: User, workspace_id: uuid.UUID, table_id: uuid.UUID
    ) -> TableMappingView:
        """A table's mapping: one entry per column, ``unmapped`` until saved (any member).
        422 ``invalid_mapping`` for a Staging Table."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        with Session(self._engine) as db:
            warehouse = self._warehouse(db, workspace_id)
            table = self._table(db, warehouse, table_id)
            return self._view(db, table)

    def table_views(self, workspace_id: uuid.UUID) -> list[TableMappingView]:
        """The mapping of every Core and Mart table, by Layer and name. Authorizes nothing:
        the validation and coverage service has (it reads whole Workspaces). Empty before
        the Data Warehouse is set up."""
        with Session(self._engine) as db:
            warehouse = db.scalars(
                sa.select(DataWarehouseRecord).where(
                    DataWarehouseRecord.workspace_id == workspace_id
                )
            ).first()
            if warehouse is None:
                return []
            tables = db.scalars(
                sa.select(DwTableRecord)
                .where(
                    DwTableRecord.data_warehouse_id == warehouse.id,
                    DwTableRecord.layer.in_(tuple(SOURCE_LAYER)),
                    DwTableRecord.status != DELETED,
                )
                .order_by(DwTableRecord.layer, DwTableRecord.name, DwTableRecord.id)
            )
            return [self._view(db, table) for table in tables]

    def lineage(
        self,
        user: User,
        workspace_id: uuid.UUID,
        column_id: uuid.UUID,
        direction: Literal["upstream", "downstream"],
    ) -> list[LineageEdgeView]:
        """Every edge on a path to (upstream) or from (downstream) a DW column (any
        member). 404 ``not_found`` for a column outside the Data Warehouse."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        with Session(self._engine) as db:
            warehouse = self._warehouse(db, workspace_id)
            owned = db.scalar(
                sa.select(DwColumnRecord.id)
                .join(DwTableRecord, DwTableRecord.id == DwColumnRecord.table_id)
                .where(
                    DwColumnRecord.id == column_id,
                    DwTableRecord.data_warehouse_id == warehouse.id,
                    DwTableRecord.status != DELETED,
                )
            )
            if owned is None:
                raise _not_found("Column")
            ids = reachable_edge_ids(db, column_id, direction)
            records = list(
                db.scalars(sa.select(LineageEdgeRecord).where(LineageEdgeRecord.id.in_(ids)))
            )
            labels = self._labels(db, records)
        views = [
            LineageEdgeView(
                id=e.id,
                kind=e.kind,
                from_type=e.from_type,
                from_id=e.from_id,
                from_label=labels.get(e.from_id, ""),
                to_type=e.to_type,
                to_id=e.to_id,
                to_label=labels.get(e.to_id, ""),
            )
            for e in records
        ]
        return sorted(views, key=lambda v: (v.kind, v.from_label, v.to_label))

    # --- writing ---------------------------------------------------------------------

    def save_column_mapping(
        self,
        user: User,
        workspace_id: uuid.UUID,
        table_id: uuid.UUID,
        column_id: uuid.UUID,
        *,
        version: int,
        fields: Mapping[str, Any],
        branch_id: uuid.UUID | None = None,
    ) -> ColumnMappingView:
        """Create (``version`` 0) or change a column's mapping, in a branch when
        ``branch_id`` is given, else at table level. ``fields``: ``mapping_type`` (direct,
        derived, constant, unmapped; ``not_in_branch`` in a branch, where it means NULL;
        ``lookup`` for a Core fact's FK, with ``lookup`` = ``{nk_inputs, as_of_input?,
        unknown_key?}``; ``system`` for a system column), ``rule_text`` and
        ``sql_expression`` (none for lookup and system). Derives and stores the mapping's lineage
        edges from the SQL. System columns are table-level only. 422 ``invalid_mapping``;
        404 ``not_found`` for a branch of another table; 409 ``version_conflict``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db, db.begin():
            warehouse = self._warehouse(db, workspace_id)
            table = self._table(db, warehouse, table_id, lock=True)
            column = db.scalars(
                sa.select(DwColumnRecord)
                .where(DwColumnRecord.id == column_id, DwColumnRecord.table_id == table.id)
                .with_for_update()
            ).first()
            if column is None:
                raise _not_found("Column")
            now = self._clock()
            table_mapping = self._table_mapping(db, table, now)
            branch = self._branch(db, table_mapping, branch_id) if branch_id else None
            if branch is not None and is_system_column(column):
                raise _invalid(
                    "column", "System columns are mapped at table level, not in a branch."
                )
            record = db.scalars(
                sa.select(ColumnMappingRecord).where(
                    ColumnMappingRecord.dw_column_id == column.id,
                    ColumnMappingRecord.branch_id == branch_id,
                )
            ).first()
            if (record.version if record else 0) != version:
                raise _conflict(record.version if record else 0)
            mapping_type, rule_text, sql = self._fields(
                fields, in_branch=branch is not None, column=column
            )
            dimension: DwTableRecord | None = None
            lookup: dict[str, Any] | None = None
            if mapping_type == "lookup":
                lookup, parsed, dimension = self._lookup(
                    db, warehouse, table, column, fields.get("lookup")
                )
                validation: dict[str, Any] = {"unparsed": False, "errors": []}
            else:
                if fields.get("lookup") is not None:
                    raise _invalid("lookup", "Only a lookup mapping has a lookup.")
                parsed, validation = self._parse(warehouse, mapping_type, sql)
            inputs = self._resolve(db, warehouse, table, parsed) if parsed else {}
            before = _snapshot(record) if record else None
            if record is not None and before == {
                "mapping_type": mapping_type,
                "rule_text": rule_text,
                "sql_expression": sql,
                "lookup": lookup,
            }:
                return self._column_view(db, column, record)
            if record is None:
                record = ColumnMappingRecord(
                    id=uuid.uuid4(),
                    table_mapping_id=table_mapping.id,
                    branch_id=branch_id,
                    dw_column_id=column.id,
                    version=1,
                )
                db.add(record)
            else:
                record.version += 1
            record.mapping_type = mapping_type
            record.rule_text = rule_text
            record.sql_expression = sql
            record.lookup = lookup
            record.validation = validation
            record.updated_by = user.id
            record.updated_at = now
            db.flush()
            read_before = table_inputs(db, table.id)
            self._replace_edges(db, record, table, parsed, inputs, dimension)
            self._note_new_inputs(db, workspace_id, table, read_before)
            after = _snapshot(record)
            changed = [f for f in after if before is None or before[f] != after[f]]
            mark_edited(record, changed)
            if before is None or changed:
                record_audit(
                    db,
                    workspace_id=workspace_id,
                    actor_id=user.id,
                    entity_type="column_mapping",
                    entity_id=record.id,
                    action="edit",
                    object_name=audit_names.column_name(db, column),
                    old=None if before is None else {f: before[f] for f in changed},
                    new={
                        "dw_column_id": str(column.id),
                        "branch_id": str(branch_id) if branch_id else None,
                        **after,
                    }
                    if before is None
                    else {f: after[f] for f in changed},
                    at=now,
                )
                record_activity(
                    db,
                    workspace_id=workspace_id,
                    actor_id=user.id,
                    verb="column_mapping.created" if before is None else "column_mapping.updated",
                    object_type="column_mapping",
                    object_id=record.id,
                    object_label=(
                        f"{table.name}.{column.name}"
                        if branch is None
                        else f"{table.name}.{column.name} ({branch.name})"
                    ),
                    details={"layer": table.layer, "table_id": str(table.id)},
                    at=now,
                )
            if table.layer == "mart" and mapping_type == "direct" and self._downstream:
                mapped = StructuralChange("dw_column", column_id, "mapped")
                self._downstream.apply(db, user, workspace_id, [mapped], at=now)
            view = self._column_view(db, column, record)
        return view

    def update_table_mapping(
        self,
        user: User,
        workspace_id: uuid.UUID,
        table_id: uuid.UUID,
        *,
        version: int,
        changes: Mapping[str, Any],
    ) -> TableMappingView:
        """Change a table's ``integration_rule``, ``match_keys`` or ``notes`` (``version`` 0
        before the first save). 409 ``version_conflict``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db, db.begin():
            warehouse = self._warehouse(db, workspace_id)
            table = self._table(db, warehouse, table_id, lock=True)
            now = self._clock()
            mapping = self._table_mapping(db, table, now)
            if mapping.version != version:
                raise _conflict(mapping.version)
            before = self._table_snapshot(mapping)
            if "integration_rule" in changes:
                rule = _text(
                    changes["integration_rule"],
                    "integration_rule",
                    "integration rule",
                    MAPPING_TEXT_MAX_LENGTH,
                )
                mapping.integration_rule = rule or None
            if "notes" in changes:
                mapping.notes = _text(changes["notes"], "notes", "notes", MAPPING_TEXT_MAX_LENGTH)
            if "match_keys" in changes:
                mapping.match_keys = self._match_keys(db, table, changes["match_keys"])
            after = self._table_snapshot(mapping)
            changed = [f for f in after if before[f] != after[f]]
            if changed:
                mark_edited(mapping, changed)
                mapping.version += 1
                mapping.updated_at = now
                record_audit(
                    db,
                    workspace_id=workspace_id,
                    actor_id=user.id,
                    entity_type="table_mapping",
                    entity_id=mapping.id,
                    action="edit",
                    object_name=audit_names.table_name(db, table),
                    old={f: before[f] for f in changed},
                    new={f: after[f] for f in changed},
                    at=now,
                )
            db.flush()
            return self._view(db, table)

    # --- rules -----------------------------------------------------------------------

    # --- branches --------------------------------------------------------------------

    def create_branch(
        self,
        user: User,
        workspace_id: uuid.UUID,
        table_id: uuid.UUID,
        *,
        fields: Mapping[str, Any],
    ) -> TableMappingView:
        """Add a branch after the table's others. ``fields``: ``name``, ``driving_input``
        (required), ``joins``, ``filters``, ``group_by``, ``having``: SQL parts in the target
        dialect naming tables of the Layer below. 422 ``invalid_mapping``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db, db.begin():
            warehouse = self._warehouse(db, workspace_id)
            table = self._table(db, warehouse, table_id, lock=True)
            now = self._clock()
            mapping = self._table_mapping(db, table, now)
            values, parts = self._branch_values(db, warehouse, table, fields)
            last = db.scalar(
                sa.select(sa.func.max(MappingBranchRecord.ordinal)).where(
                    MappingBranchRecord.table_mapping_id == mapping.id
                )
            )
            branch = MappingBranchRecord(
                id=uuid.uuid4(),
                table_mapping_id=mapping.id,
                ordinal=(last or 0) + 1,
                created_at=now,
                updated_at=now,
                version=1,
                **values,
            )
            db.add(branch)
            db.flush()
            read_before = table_inputs(db, table.id)
            self._replace_branch_edges(db, warehouse, table, branch, parts)
            self._note_new_inputs(db, workspace_id, table, read_before)
            self._record_branch(db, user, workspace_id, table, branch, "created", None, values, now)
            return self._view(db, table)

    def update_branch(
        self,
        user: User,
        workspace_id: uuid.UUID,
        table_id: uuid.UUID,
        branch_id: uuid.UUID,
        *,
        version: int,
        changes: Mapping[str, Any],
    ) -> TableMappingView:
        """Change a branch's fields; those left out stay. 404 ``not_found``;
        422 ``invalid_mapping``; 409 ``version_conflict``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db, db.begin():
            warehouse = self._warehouse(db, workspace_id)
            table = self._table(db, warehouse, table_id, lock=True)
            now = self._clock()
            branch = self._branch(db, self._table_mapping(db, table, now), branch_id)
            if branch.version != version:
                raise _conflict(branch.version)
            before = {f: getattr(branch, f) for f in BRANCH_FIELDS}
            values, parts = self._branch_values(db, warehouse, table, {**before, **changes})
            changed = [f for f in BRANCH_FIELDS if before[f] != values[f]]
            if changed:
                for f in changed:
                    setattr(branch, f, values[f])
                mark_edited(branch, changed)
                read_before = table_inputs(db, table.id)
                self._replace_branch_edges(db, warehouse, table, branch, parts)
                self._note_new_inputs(db, workspace_id, table, read_before)
                branch.version += 1
                branch.updated_at = now
                self._record_branch(
                    db,
                    user,
                    workspace_id,
                    table,
                    branch,
                    "updated",
                    {f: before[f] for f in changed},
                    {f: values[f] for f in changed},
                    now,
                )
            db.flush()
            return self._view(db, table)

    # -- writes for other writers (an AI draft, an accepted mapping suggestion) -------------
    # Checked exactly as a save is, in the caller's transaction; they authorize nothing.

    def derive_mapping(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        table: DwTableRecord,
        column: DwColumnRecord,
        raw: Mapping[str, Any],
    ) -> DerivedMapping:
        """What a save of this mapping in a branch derives (``ApiError`` 422 for what a save
        refuses)."""
        mapping_type, rule_text, sql = self._fields(raw, in_branch=True, column=column)
        lookup: dict[str, Any] | None = None
        dimension: DwTableRecord | None = None
        if mapping_type == "lookup":
            lookup, parsed, dimension = self._lookup(
                db, warehouse, table, column, raw.get("lookup")
            )
            validation: dict[str, Any] = {"unparsed": False, "errors": []}
        else:
            if raw.get("lookup") is not None:
                raise ApiError(422, "invalid_mapping", "Only a lookup mapping has a lookup.")
            parsed, validation = self._parse(warehouse, mapping_type, sql)
        inputs = self._resolve(db, warehouse, table, parsed) if parsed else {}
        return DerivedMapping(
            mapping_type, rule_text, sql, lookup, validation, parsed, inputs, dimension
        )

    def link_mapping(
        self,
        db: Session,
        record: ColumnMappingRecord,
        table: DwTableRecord,
        derived: DerivedMapping,
    ) -> None:
        """Replace a written column mapping's lineage edges with what ``derived`` reads."""
        self._replace_edges(db, record, table, derived.parsed, derived.inputs, derived.dimension)

    def locked_table_mapping(
        self, db: Session, table: DwTableRecord, now: datetime
    ) -> TableMappingRecord:
        """The table's mapping, locked, made on first use."""
        return self._table_mapping(db, table, now)

    def checked_branch(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        table: DwTableRecord,
        fields: Mapping[str, Any],
    ) -> tuple[dict[str, Any], BranchParts]:
        """A branch's values as a save checks them, and its parsed parts."""
        return self._branch_values(db, warehouse, table, fields)

    def link_branch(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        table: DwTableRecord,
        branch: MappingBranchRecord,
        parts: BranchParts,
    ) -> None:
        """Replace a written branch's lineage edges with what ``parts`` read."""
        self._replace_branch_edges(db, warehouse, table, branch, parts)

    def checked_match_keys(self, db: Session, table: DwTableRecord, value: Any) -> list[str]:
        """Match keys as a save checks them."""
        return self._match_keys(db, table, value)

    def delete_branch(
        self, user: User, workspace_id: uuid.UUID, table_id: uuid.UUID, branch_id: uuid.UUID
    ) -> None:
        """Remove a branch with its column mappings and edges; the later branches move up.
        404 ``not_found``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db, db.begin():
            warehouse = self._warehouse(db, workspace_id)
            table = self._table(db, warehouse, table_id, lock=True)
            now = self._clock()
            mapping = self._table_mapping(db, table, now)
            branch = self._branch(db, mapping, branch_id)
            old = {f: getattr(branch, f) for f in BRANCH_FIELDS}
            db.execute(sa.delete(MappingBranchRecord).where(MappingBranchRecord.id == branch.id))
            touch(db, "table", table.id)  # a bulk delete is not seen as a flush
            db.execute(
                sa.update(MappingBranchRecord)
                .where(
                    MappingBranchRecord.table_mapping_id == mapping.id,
                    MappingBranchRecord.ordinal > branch.ordinal,
                )
                .values(ordinal=MappingBranchRecord.ordinal - 1)
            )
            self._record_branch(db, user, workspace_id, table, branch, "deleted", old, None, now)

    @staticmethod
    def _note_new_inputs(
        db: Session, workspace_id: uuid.UUID, table: DwTableRecord, read_before: set[uuid.UUID]
    ) -> None:
        """A manual edit that gave the table an input it did not read before offers a
        regeneration of that table (spec §6.9, story 98a); it never runs one."""
        db.flush()
        if table_inputs(db, table.id) - read_before:
            note_new_inputs(db, workspace_id, table.id)

    def _record_branch(
        self,
        db: Session,
        user: User,
        workspace_id: uuid.UUID,
        table: DwTableRecord,
        branch: MappingBranchRecord,
        verb: str,
        old: dict[str, Any] | None,
        new: dict[str, Any] | None,
        now: datetime,
    ) -> None:
        record_audit(
            db,
            workspace_id=workspace_id,
            actor_id=user.id,
            entity_type="mapping_branch",
            entity_id=branch.id,
            action={"created": "add", "deleted": "delete"}.get(verb, "edit"),
            object_name=f"{audit_names.table_name(db, table)} / {branch.name}",
            old=old,
            new=new,
            at=now,
        )
        record_activity(
            db,
            workspace_id=workspace_id,
            actor_id=user.id,
            verb=f"mapping_branch.{verb}",
            object_type="mapping_branch",
            object_id=branch.id,
            object_label=f"{table.name}: {branch.name}",
            details={"layer": table.layer, "table_id": str(table.id)},
            at=now,
        )

    def _branch_values(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        table: DwTableRecord,
        fields: Mapping[str, Any],
    ) -> tuple[dict[str, Any], BranchParts]:
        """The checked branch fields and how the SQL reads: the text limits, the SQL as one
        query and every table it names found in the Layer directly below."""
        name = _text(fields.get("name"), "name", "name", BRANCH_NAME_MAX_LENGTH)
        if not name:
            raise _invalid("name", "A branch needs a name.")
        driving = _text(fields.get("driving_input"), "driving_input", "driving input", 500)
        if not driving:
            raise _invalid("driving_input", "A branch needs a driving input table.")
        joins = _text(fields.get("joins"), "joins", "joins", SQL_MAX_LENGTH)
        filters = _text(fields.get("filters"), "filters", "filters", SQL_MAX_LENGTH)
        group_by = _text(fields.get("group_by"), "group_by", "GROUP BY", SQL_MAX_LENGTH) or None
        having = _text(fields.get("having"), "having", "HAVING", SQL_MAX_LENGTH) or None
        if having and not group_by:
            raise _invalid("having", "HAVING needs a GROUP BY.")
        try:
            parts = parse_branch(
                driving, joins, filters, group_by, having, warehouse.target_platform
            )
        except Unparsable as exc:
            raise _invalid("driving_input", f"The branch SQL does not parse: {exc}") from None
        layer = SOURCE_LAYER[table.layer]
        known = set(
            db.scalars(
                sa.select(sa.func.lower(DwTableRecord.name)).where(
                    DwTableRecord.data_warehouse_id == warehouse.id,
                    DwTableRecord.layer == layer,
                    DwTableRecord.status != DELETED,
                )
            )
        )
        for name_used in parts.tables:
            if name_used not in known:
                raise _invalid(
                    "driving_input",
                    f"{name_used} is not a {layer} table; {table.layer} tables are mapped "
                    f"from the {layer} Layer.",
                )
        values = {
            "name": name,
            "driving_input": driving,
            "joins": joins,
            "filters": filters,
            "group_by": group_by,
            "having": having,
        }
        return values, parts

    def _replace_branch_edges(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        table: DwTableRecord,
        branch: MappingBranchRecord,
        parts: BranchParts,
    ) -> None:
        """The branch's ``uses`` edges: each column its joins, filters, GROUP BY and HAVING
        read steers the target table. Columns must exist in the Layer below."""
        inputs = self._resolve(
            db, warehouse, table, ParsedExpression(value=(), uses=parts.refs, is_column=False)
        )
        db.execute(sa.delete(LineageEdgeRecord).where(LineageEdgeRecord.branch_id == branch.id))
        for ref in parts.refs:
            db.add(
                LineageEdgeRecord(
                    id=uuid.uuid4(),
                    kind="uses",
                    from_type="dw_column",
                    from_id=inputs[ref][1].id,
                    to_type="dw_table",
                    to_id=table.id,
                    branch_id=branch.id,
                )
            )
        db.flush()

    def _branch(
        self, db: Session, mapping: TableMappingRecord, branch_id: uuid.UUID
    ) -> MappingBranchRecord:
        branch = db.scalars(
            sa.select(MappingBranchRecord)
            .where(
                MappingBranchRecord.id == branch_id,
                MappingBranchRecord.table_mapping_id == mapping.id,
            )
            .with_for_update()
        ).first()
        if branch is None:
            raise _not_found("Branch")
        return branch

    def _fields(
        self, fields: Mapping[str, Any], *, in_branch: bool, column: DwColumnRecord
    ) -> tuple[str, str, str]:
        mapping_type = fields.get("mapping_type")
        if mapping_type == "hashed":
            raise _invalid(
                "mapping_type", "Only an accepted PII column's staging mapping is hashed."
            )
        if mapping_type not in MAPPING_TYPES or (mapping_type == "not_in_branch" and not in_branch):
            allowed = [
                t for t in MAPPING_TYPES if t != "hashed" and (in_branch or t != "not_in_branch")
            ]
            raise _invalid("mapping_type", f"The type must be one of {', '.join(allowed)}.")
        rule_text = _text(fields.get("rule_text"), "rule_text", "rule", MAPPING_TEXT_MAX_LENGTH)
        sql = _text(fields.get("sql_expression"), "sql_expression", "SQL", SQL_MAX_LENGTH)
        sqlless = ("unmapped", "not_in_branch", "lookup", "system")
        if mapping_type in sqlless and sql:
            raise _invalid("sql_expression", f"A {mapping_type} column has no SQL.")
        if mapping_type not in sqlless and not sql:
            raise _invalid("sql_expression", f"A {mapping_type} mapping needs its SQL expression.")
        if mapping_type == "system" and (in_branch or not is_system_column(column)):
            raise _invalid(
                "mapping_type",
                "Only a system column (surrogate key, SCD housekeeping, audit) is mapped as "
                "system, at table level.",
            )
        return mapping_type, rule_text, sql

    def _lookup(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        table: DwTableRecord,
        column: DwColumnRecord,
        raw: Any,
    ) -> tuple[dict[str, Any], ParsedExpression, DwTableRecord]:
        """A lookup's checked spec, the natural-key and as-of columns it reads (as
        ``uses`` inputs: they steer which dimension row is found) and its dimension, the
        column's ``references_table_id``. The dimension is a declared reference, not an
        input, so the layering check does not apply to it."""
        if table.layer != "core" or column.role != "fk" or column.references_table_id is None:
            raise _invalid("mapping_type", "Only a Core fact's foreign key is mapped as a lookup.")
        if not isinstance(raw, Mapping):
            raise _invalid("lookup", "A lookup needs its natural-key inputs.")
        dimension = db.get(DwTableRecord, column.references_table_id)
        if dimension is None:  # pragma: no cover - the foreign key guarantees it
            raise _not_found("Dimension")
        nk_raw = raw.get("nk_inputs")
        if not isinstance(nk_raw, list) or not nk_raw:
            raise _invalid("lookup", "A lookup needs at least one natural-key input.")
        nk_columns = [
            c for c in self._columns(db, dimension.id) if c.role == "nk" and not c.is_system
        ]
        if len(nk_raw) != len(nk_columns):
            raise _invalid(
                "lookup",
                f"{dimension.name} has {len(nk_columns)} natural-key column(s); give one input "
                "for each, in order.",
            )
        nk_inputs = [self._lookup_input(warehouse, item, "nk_inputs") for item in nk_raw]
        as_of = raw.get("as_of_input")
        as_of_input = None
        if as_of not in (None, ""):
            as_of_input = self._lookup_input(warehouse, as_of, "as_of_input")
        if dimension.scd_type == 2 and as_of_input is None:
            raise _invalid(
                "lookup", f"{dimension.name} is SCD2: give the date input to look it up as of."
            )
        unknown = raw.get("unknown_key")
        if unknown is None:
            unknown = (dimension.unknown_member or {}).get("surrogate_key", -1)
        if isinstance(unknown, bool) or not isinstance(unknown, int):
            raise _invalid("lookup", "The unknown-member key is a whole number.")
        refs: list[ColumnRef] = []
        for text in (*nk_inputs, *([as_of_input] if as_of_input else [])):
            ref = self._single_column(warehouse, text)
            if ref not in refs:
                refs.append(ref)
        spec: dict[str, Any] = {"nk_inputs": nk_inputs, "unknown_key": unknown}
        if as_of_input:
            spec["as_of_input"] = as_of_input
        return spec, ParsedExpression(value=(), uses=tuple(refs), is_column=False), dimension

    @staticmethod
    def _lookup_input(warehouse: DataWarehouseRecord, item: Any, field: str) -> str:
        if not isinstance(item, str) or not item.strip():
            raise _invalid("lookup", f"Each {field} entry is a column, as table.column.")
        text = item.strip()
        try:
            parsed = parse_expression(text, warehouse.target_platform)
        except Unparsable as exc:
            raise _invalid("lookup", f"{text} does not parse: {exc}") from None
        if not parsed.is_column or not parsed.value or parsed.value[0].table is None:
            raise _invalid("lookup", f"{text} is not one column written as table.column.")
        return text

    @staticmethod
    def _single_column(warehouse: DataWarehouseRecord, text: str) -> ColumnRef:
        return parse_expression(text, warehouse.target_platform).value[0]

    def _lookup_sql(
        self, db: Session, platform: str, column: DwColumnRecord, lookup: Mapping[str, Any]
    ) -> tuple[DwTableRecord | None, str]:
        """The dimension and the expression that finds its key: the surrogate key of the row
        matching the natural-key inputs (and valid as of the date, for SCD2), else the
        unknown-member key."""
        dimension = (
            db.get(DwTableRecord, column.references_table_id)
            if column.references_table_id
            else None
        )
        if dimension is None:
            return None, ""
        dialect = DIALECTS.get(platform)

        def ident(name: str) -> str:
            return exp.to_identifier(name).sql(dialect=dialect)

        columns = self._columns(db, dimension.id)
        by_role = {c.role: c for c in columns if is_system_column(c)}
        nk_columns = [c for c in columns if c.role == "nk" and not c.is_system]
        sk = by_role.get("sk")
        if sk is None:
            return dimension, ""
        table_name = ident(dimension.name)
        conditions = [
            f"{table_name}.{ident(nk.name)} = {text}"
            for nk, text in zip(nk_columns, lookup["nk_inputs"], strict=False)
        ]
        as_of = lookup.get("as_of_input")
        valid_from, valid_to = by_role.get("scd_valid_from"), by_role.get("scd_valid_to")
        if as_of and valid_from is not None and valid_to is not None:
            conditions.append(
                f"{as_of} BETWEEN {table_name}.{ident(valid_from.name)} "
                f"AND {table_name}.{ident(valid_to.name)}"
            )
        where = " AND ".join(conditions)
        sql = (
            f"COALESCE((SELECT {table_name}.{ident(sk.name)} FROM {table_name} WHERE {where}), "
            f"{lookup['unknown_key']})"
        )
        return dimension, sql

    def _parse(
        self, warehouse: DataWarehouseRecord, mapping_type: str, sql: str
    ) -> tuple[ParsedExpression | None, dict[str, Any]]:
        """The parsed SQL (``None`` when there is none or it does not parse) and the
        mapping's validation."""
        if not sql:
            return None, {"unparsed": False, "errors": []}
        try:
            parsed = parse_expression(sql, warehouse.target_platform)
        except Unparsable as exc:
            error = {"code": "unparsed", "message": f"The SQL does not parse: {exc}"}
            return None, {"unparsed": True, "errors": [error]}
        if mapping_type == "direct" and not parsed.is_column:
            raise _invalid("sql_expression", "A direct mapping is one column, as table.column.")
        if mapping_type == "constant" and (parsed.value or parsed.uses):
            raise _invalid("sql_expression", "A constant mapping reads no columns.")
        return parsed, {"unparsed": False, "errors": []}

    def _resolve(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        target: DwTableRecord,
        parsed: ParsedExpression,
    ) -> dict[ColumnRef, tuple[DwTableRecord, DwColumnRecord]]:
        """Each referenced column, which must exist in the Layer directly below."""
        refs = [*parsed.value, *parsed.uses]
        layer = SOURCE_LAYER[target.layer]
        for ref in refs:
            if ref.table is None:
                raise _invalid(
                    "sql_expression",
                    f"Write {ref.column} as table.column, naming a {layer} table.",
                )
        found: dict[ColumnRef, tuple[DwTableRecord, DwColumnRecord]] = {}
        if refs:
            rows = db.execute(
                sa.select(DwTableRecord, DwColumnRecord)
                .join(DwColumnRecord, DwColumnRecord.table_id == DwTableRecord.id)
                .where(
                    DwTableRecord.data_warehouse_id == warehouse.id,
                    DwTableRecord.layer == layer,
                    DwTableRecord.status != DELETED,
                    sa.func.lower(DwTableRecord.name).in_(
                        {r.table.lower() for r in refs if r.table}
                    ),
                )
            ).all()
            index = {(t.name.lower(), c.name.lower()): (t, c) for t, c in rows}
            for ref in refs:
                hit = index.get((str(ref.table).lower(), ref.column.lower()))
                if hit is None:
                    raise _invalid(
                        "sql_expression",
                        f"{ref.table}.{ref.column} is not a column of a {layer} table; "
                        f"{target.layer} tables are mapped from the {layer} Layer.",
                    )
                found[ref] = hit
        return found

    def _match_keys(self, db: Session, table: DwTableRecord, value: Any) -> list[str]:
        if not isinstance(value, list) or len(value) > MATCH_KEY_MAX:
            raise _invalid(
                "match_keys", f"Match keys are a list of at most {MATCH_KEY_MAX} columns."
            )
        names = {c.name.lower(): c.name for c in self._columns(db, table.id)}
        keys: list[str] = []
        for item in value:
            if not isinstance(item, str) or item.strip().lower() not in names:
                raise _invalid("match_keys", f"{item!r} is not a column of this table.")
            canonical = names[item.strip().lower()]
            if canonical not in keys:
                keys.append(canonical)
        return keys

    # --- storing ---------------------------------------------------------------------

    def _replace_edges(
        self,
        db: Session,
        record: ColumnMappingRecord,
        table: DwTableRecord,
        parsed: ParsedExpression | None,
        inputs: dict[ColumnRef, tuple[DwTableRecord, DwColumnRecord]],
        dimension: DwTableRecord | None = None,
    ) -> None:
        db.execute(sa.delete(LineageEdgeRecord).where(LineageEdgeRecord.mapping_id == record.id))
        if dimension is not None:
            db.add(
                LineageEdgeRecord(
                    id=uuid.uuid4(),
                    kind="lookup",
                    from_type="dw_column",
                    from_id=record.dw_column_id,
                    to_type="dw_table",
                    to_id=dimension.id,
                    mapping_id=record.id,
                )
            )
        if parsed is None:
            return
        for ref in parsed.value:
            db.add(
                LineageEdgeRecord(
                    id=uuid.uuid4(),
                    kind="value",
                    from_type="dw_column",
                    from_id=inputs[ref][1].id,
                    to_type="dw_column",
                    to_id=record.dw_column_id,
                    mapping_id=record.id,
                )
            )
        for ref in parsed.uses:
            db.add(
                LineageEdgeRecord(
                    id=uuid.uuid4(),
                    kind="uses",
                    from_type="dw_column",
                    from_id=inputs[ref][1].id,
                    to_type="dw_table",
                    to_id=table.id,
                    mapping_id=record.id,
                )
            )
        db.flush()

    def _table_mapping(
        self, db: Session, table: DwTableRecord, now: datetime
    ) -> TableMappingRecord:
        """The table's mapping, made on first use (an empty one, ``version`` 0 until the
        table-level fields are saved)."""
        mapping = db.scalars(
            sa.select(TableMappingRecord)
            .where(TableMappingRecord.dw_table_id == table.id)
            .with_for_update()
        ).first()
        if mapping is None:
            mapping = TableMappingRecord(
                id=uuid.uuid4(),
                dw_table_id=table.id,
                integration_rule=None,
                match_keys=[],
                notes="",
                created_at=now,
                updated_at=now,
                version=0,
            )
            db.add(mapping)
            db.flush()
        return mapping

    @staticmethod
    def _table_snapshot(mapping: TableMappingRecord) -> dict[str, Any]:
        return {
            "integration_rule": mapping.integration_rule,
            "match_keys": list(mapping.match_keys),
            "notes": mapping.notes,
        }

    # --- loading ---------------------------------------------------------------------

    def _warehouse(self, db: Session, workspace_id: uuid.UUID) -> DataWarehouseRecord:
        warehouse = db.scalars(
            sa.select(DataWarehouseRecord).where(DataWarehouseRecord.workspace_id == workspace_id)
        ).first()
        if warehouse is None:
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
        if table.layer not in SOURCE_LAYER:
            raise _invalid("table", "Staging Tables mirror the source; they have no mapping here.")
        return table

    def _columns(self, db: Session, table_id: uuid.UUID) -> list[DwColumnRecord]:
        return list(
            db.scalars(
                sa.select(DwColumnRecord)
                .where(DwColumnRecord.table_id == table_id)
                .order_by(DwColumnRecord.ordinal, DwColumnRecord.id)
            )
        )

    def _labels(self, db: Session, edges: list[LineageEdgeRecord]) -> dict[uuid.UUID, str]:
        """``table.column`` for each DW column and the name for each DW table of the edges."""
        ids = {i for e in edges for i in (e.from_id, e.to_id)}
        labels: dict[uuid.UUID, str] = {}
        for column_id, column_name, table_name in db.execute(
            sa.select(DwColumnRecord.id, DwColumnRecord.name, DwTableRecord.name)
            .join(DwTableRecord, DwTableRecord.id == DwColumnRecord.table_id)
            .where(DwColumnRecord.id.in_(ids))
        ):
            labels[column_id] = f"{table_name}.{column_name}"
        for table_id, name in db.execute(
            sa.select(DwTableRecord.id, DwTableRecord.name).where(DwTableRecord.id.in_(ids))
        ):
            labels[table_id] = name
        return labels

    def _inputs(
        self, db: Session, mapping_id: uuid.UUID
    ) -> tuple[list[MappingInput], list[MappingInput]]:
        rows = db.execute(
            sa.select(
                LineageEdgeRecord.kind,
                DwTableRecord.id,
                DwTableRecord.name,
                DwColumnRecord.id,
                DwColumnRecord.name,
            )
            .join(DwColumnRecord, DwColumnRecord.id == LineageEdgeRecord.from_id)
            .join(DwTableRecord, DwTableRecord.id == DwColumnRecord.table_id)
            .where(LineageEdgeRecord.mapping_id == mapping_id)
            .order_by(DwTableRecord.name, DwColumnRecord.ordinal)
        ).all()
        values = [MappingInput(*row) for row in rows if row[0] == "value"]
        uses = [MappingInput(*row) for row in rows if row[0] == "uses"]
        return values, uses

    def _column_view(
        self, db: Session, column: DwColumnRecord, record: ColumnMappingRecord | None
    ) -> ColumnMappingView:
        if record is None:
            return ColumnMappingView(
                id=None,
                column_id=column.id,
                column_name=column.name,
                mapping_type="system" if is_system_column(column) else "unmapped",
                rule_text="",
                sql_expression="",
                inputs=[],
                uses=[],
                validation={"unparsed": False, "errors": []},
                version=0,
                lookup=None,
            )
        values, uses = self._inputs(db, record.id)
        sql, lookup = record.sql_expression, None
        if record.mapping_type == "lookup" and record.lookup:
            platform = db.scalars(
                sa.select(DataWarehouseRecord.target_platform)
                .join(DwTableRecord, DwTableRecord.data_warehouse_id == DataWarehouseRecord.id)
                .where(DwTableRecord.id == column.table_id)
            ).one()
            dimension, sql = self._lookup_sql(db, platform, column, record.lookup)
            lookup = {
                **record.lookup,
                "dimension_id": dimension.id if dimension else None,
                "dimension_name": dimension.name if dimension else None,
            }
        return ColumnMappingView(
            id=record.id,
            column_id=column.id,
            column_name=column.name,
            mapping_type=record.mapping_type,
            rule_text=record.rule_text,
            sql_expression=sql,
            inputs=values,
            uses=uses,
            validation=record.validation,
            version=record.version,
            lookup=lookup,
            edited=bool(record.edited_fields),
        )

    def _view(self, db: Session, table: DwTableRecord) -> TableMappingView:
        mapping = db.scalars(
            sa.select(TableMappingRecord).where(TableMappingRecord.dw_table_id == table.id)
        ).first()
        all_records = list(
            db.scalars(
                sa.select(ColumnMappingRecord)
                .join(DwColumnRecord, DwColumnRecord.id == ColumnMappingRecord.dw_column_id)
                .where(DwColumnRecord.table_id == table.id)
            )
        )
        records = {r.dw_column_id: r for r in all_records if r.branch_id is None}
        columns = self._columns(db, table.id)
        branches = (
            list(
                db.scalars(
                    sa.select(MappingBranchRecord)
                    .where(MappingBranchRecord.table_mapping_id == mapping.id)
                    .order_by(MappingBranchRecord.ordinal)
                )
            )
            if mapping
            else []
        )
        platform = db.scalars(
            sa.select(DataWarehouseRecord.target_platform).where(
                DataWarehouseRecord.id == table.data_warehouse_id
            )
        ).one()
        branch_records = {(r.branch_id, r.dw_column_id): r for r in all_records if r.branch_id}
        branch_views = [
            self._branch_view(db, table, platform, b, columns, branch_records) for b in branches
        ]
        return TableMappingView(
            table_id=table.id,
            table_name=table.name,
            layer=table.layer,
            source_layer=SOURCE_LAYER[table.layer],
            integration_rule=mapping.integration_rule if mapping else None,
            match_keys=list(mapping.match_keys) if mapping else [],
            notes=mapping.notes if mapping else "",
            version=mapping.version if mapping else 0,
            columns=[self._column_view(db, c, records.get(c.id)) for c in columns],
            is_aggregate=table.is_aggregate,
            branches=branch_views,
            coverage=self._coverage(
                columns, records, branches, branch_records, generated=table.kind == "generated"
            ),
            sql=self._compose_sql(platform, columns, branch_views) if branch_views else None,
            kind=table.kind,
        )

    def _branch_view(
        self,
        db: Session,
        table: DwTableRecord,
        platform: str,
        branch: MappingBranchRecord,
        columns: list[DwColumnRecord],
        records: dict[tuple[uuid.UUID | None, uuid.UUID], ColumnMappingRecord],
    ) -> BranchView:
        mapped = [c for c in columns if not is_system_column(c)]
        views = [self._column_view(db, c, records.get((branch.id, c.id))) for c in mapped]
        return BranchView(
            id=branch.id,
            ordinal=branch.ordinal,
            name=branch.name,
            driving_input=branch.driving_input,
            joins=branch.joins,
            filters=branch.filters,
            group_by=branch.group_by,
            having=branch.having,
            version=branch.version,
            columns=views,
            errors=self._aggregate_errors(table, platform, branch, views),
        )

    @staticmethod
    def _aggregate_errors(
        table: DwTableRecord,
        platform: str,
        branch: MappingBranchRecord,
        views: list[ColumnMappingView],
    ) -> list[dict[str, Any]]:
        return aggregate_errors(
            table.is_aggregate,
            platform,
            branch,
            [(v.column_id, v.column_name, v.mapping_type, v.sql_expression) for v in views],
        )

    @staticmethod
    def _coverage(
        columns: list[DwColumnRecord],
        records: dict[uuid.UUID, ColumnMappingRecord],
        branches: list[MappingBranchRecord],
        branch_records: dict[tuple[uuid.UUID | None, uuid.UUID], ColumnMappingRecord],
        *,
        generated: bool = False,
    ) -> list[ColumnCoverage]:
        """A column is covered when every branch maps it or marks it ``not_in_branch``;
        without branches, when its table-level mapping is set. System columns are covered,
        and so are all columns of a generated table, which needs no inputs."""
        result = []
        for column in columns:
            if generated or is_system_column(column):
                result.append(ColumnCoverage(column.id, column.name, True, True, []))
                continue
            if branches:
                missing = [
                    b.id
                    for b in branches
                    if (r := branch_records.get((b.id, column.id))) is None
                    or r.mapping_type == "unmapped"
                ]
            else:
                r = records.get(column.id)
                missing = []
                if r is None or r.mapping_type == "unmapped":
                    result.append(ColumnCoverage(column.id, column.name, False, False, []))
                    continue
            result.append(ColumnCoverage(column.id, column.name, False, not missing, missing))
        return result

    @staticmethod
    def _compose_sql(
        platform: str, columns: list[DwColumnRecord], branches: list[BranchView]
    ) -> str:
        """The table's rows: each branch's query, combined with UNION ALL, so a row that
        only one branch yields is kept. A column a branch does not map is NULL there."""
        dialect = DIALECTS.get(platform)
        outputs = [c for c in columns if not is_system_column(c)]
        queries = []
        for branch in branches:
            select = []
            for column, view in zip(outputs, branch.columns, strict=True):
                value = (
                    view.sql_expression
                    if view.mapping_type
                    in (
                        "direct",
                        "derived",
                        "constant",
                        "lookup",
                    )
                    else cast_null(column.data_type, platform)
                )
                select.append(f"{value} AS {exp.to_identifier(column.name).sql(dialect=dialect)}")
            lines = [f"SELECT {', '.join(select)}", f"FROM {branch.driving_input}"]
            for text, keyword in (
                (branch.joins, ""),
                (branch.filters, "WHERE "),
                (branch.group_by, "GROUP BY "),
                (branch.having, "HAVING "),
            ):
                if text:
                    lines.append(keyword + text)
            queries.append("\n".join(lines))
        return "\nUNION ALL\n".join(queries)
