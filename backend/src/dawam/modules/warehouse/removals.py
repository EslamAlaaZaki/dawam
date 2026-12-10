"""What accepting an AI removal removes with it (#702, spec §6.9 "AI generation").

A ``remove_table`` suggestion takes its table to the Deleted list (its columns and indexes go
with it), deletes the foreign keys other Core and Mart tables have to it (with the indexes
that use them), its mapping, the mappings that read its columns (Mart ones included) and the
KPI links on all of those columns. A ``remove_column`` suggestion deletes the column, the
indexes that use it, its mapping, the mappings that read it and its KPI links. A
``remove_index`` deletes the index.

``cascade`` reads it all from the model as it is now: once when the run suggests the removal
(its "Also removes" list) and again on accept, so a target changed or deleted by hand since is
simply not there any more, and nothing else is touched.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.auth import User

from .ddl import index_name
from .downstream import Downstream
from .indexes import INDEX, table_indexes
from .model_service import MODEL_LAYERS, ModelService, column_removed, table_removed
from .tables import (
    DELETED,
    ColumnMappingRecord,
    DataWarehouseRecord,
    DwColumnRecord,
    DwIndexRecord,
    DwTableRecord,
    LineageEdgeRecord,
    TableMappingRecord,
)

TABLE = "dw_table"
COLUMN = "dw_column"

# The kpis module builds on this one: its link table is read by name, never imported.
_KPI_LINKS = sa.table("kpi_links", sa.column("kpi_id", sa.Uuid), sa.column("dw_column_id", sa.Uuid))
_KPIS = sa.table("kpis", sa.column("id", sa.Uuid), sa.column("name", sa.String))


@dataclass
class Cascade:
    """A removal and everything accepting it removes with it."""

    table: DwTableRecord
    column: DwColumnRecord | None = None
    index: DwIndexRecord | None = None
    foreign_keys: list[tuple[DwTableRecord, DwColumnRecord]] = field(default_factory=list)
    mappings: list[tuple[str, ColumnMappingRecord]] = field(default_factory=list)
    """Column mappings that read a removed column, with the column they fill."""
    table_mapping: TableMappingRecord | None = None
    kpi_links: list[tuple[str, str, uuid.UUID]] = field(default_factory=list)
    """(KPI name, column, column id) of each KPI link on a removed column."""
    indexes: list[str] = field(default_factory=list)
    """The indexes that go: the table's, and those using a removed column."""
    columns: list[str] = field(default_factory=list)
    """A removed table's columns."""

    def also_removes(self) -> list[str]:
        """The "Also removes" lines, in the order a member reads them."""
        return [
            *(f"Column {c}" for c in self.columns),
            *(f"Index {i}" for i in self.indexes),
            *(f"Foreign key {t.layer}.{t.name}.{c.name}" for t, c in self.foreign_keys),
            *(["Mapping of the table"] if self.table_mapping is not None else []),
            *(f"Mapping of {target}" for target, _ in self.mappings),
            *(f"KPI link {kpi} → {column}" for kpi, column, _ in self.kpi_links),
        ]


def _live_table(db: Session, warehouse: DataWarehouseRecord, table_id: uuid.UUID):
    return db.scalars(
        sa.select(DwTableRecord).where(
            DwTableRecord.id == table_id,
            DwTableRecord.data_warehouse_id == warehouse.id,
            DwTableRecord.layer.in_(MODEL_LAYERS),
            DwTableRecord.status != DELETED,
        )
    ).first()


def cascade(
    db: Session,
    warehouse: DataWarehouseRecord,
    object_type: str,
    object_id: uuid.UUID,
    table_id: uuid.UUID,
) -> Cascade | None:
    """What removing the object removes now; None when it is gone (or never was one of this
    Data Warehouse's Core and Mart objects)."""
    platform = warehouse.target_platform
    table = _live_table(db, warehouse, table_id)
    if table is None:
        return None
    own = list(
        db.scalars(
            sa.select(DwColumnRecord)
            .where(DwColumnRecord.table_id == table.id)
            .order_by(DwColumnRecord.ordinal, DwColumnRecord.id)
        )
    )
    names = {c.id: c.name for c in own}
    found = Cascade(table)
    label = f"{table.layer}.{table.name}"
    if object_type == INDEX:
        index = next(
            (i for i, _ in table_indexes(db, [table.id])[table.id] if i.id == object_id), None
        )
        if index is None:
            return None
        found.index = index
        return found
    if object_type == COLUMN:
        column = next((c for c in own if c.id == object_id), None)
        if column is None or column.is_system:
            return None
        found.column = column
        removed = [column]
        gone_indexes = [
            (table, ids) for _, ids in table_indexes(db, [table.id])[table.id] if column.id in ids
        ]
    else:
        if object_id != table.id:
            return None
        found.columns = [c.name for c in own]
        found.table_mapping = db.scalars(
            sa.select(TableMappingRecord).where(TableMappingRecord.dw_table_id == table.id)
        ).first()
        found.foreign_keys = [
            (t, c)
            for t, c in db.execute(
                sa.select(DwTableRecord, DwColumnRecord)
                .join(DwColumnRecord, DwColumnRecord.table_id == DwTableRecord.id)
                .where(
                    DwColumnRecord.references_table_id == table.id,
                    DwTableRecord.id != table.id,
                    DwTableRecord.data_warehouse_id == warehouse.id,
                    DwTableRecord.layer.in_(MODEL_LAYERS),
                    DwTableRecord.status != DELETED,
                )
                .order_by(DwTableRecord.layer, DwTableRecord.name, DwColumnRecord.name)
            )
        ]
        removed = [*own, *(c for _, c in found.foreign_keys)]
        others = {t.id: t for t, _ in found.foreign_keys}
        fk_ids = {c.id for _, c in found.foreign_keys}
        by_table = table_indexes(db, [table.id, *others])
        gone_indexes = [(table, ids) for _, ids in by_table[table.id]] + [
            (others[t], ids) for t in others for _, ids in by_table[t] if fk_ids & set(ids)
        ]
    every = {c.id: c for c in removed}
    column_names = names | {c.id: c.name for _, c in found.foreign_keys}
    for owner, ids in gone_indexes:
        found.indexes.append(
            index_name(platform, owner.name, [column_names.get(i, "?") for i in ids])  # type: ignore[arg-type]
        )
    # Mappings that read a removed column, in other tables (a removed table's own mapping
    # goes as a whole).
    readers = db.execute(
        sa.select(ColumnMappingRecord, DwTableRecord, DwColumnRecord)
        .join(LineageEdgeRecord, LineageEdgeRecord.mapping_id == ColumnMappingRecord.id)
        .join(DwColumnRecord, DwColumnRecord.id == ColumnMappingRecord.dw_column_id)
        .join(DwTableRecord, DwTableRecord.id == DwColumnRecord.table_id)
        .where(
            LineageEdgeRecord.from_id.in_(list(every)),
            DwTableRecord.status != DELETED,
            DwColumnRecord.id.not_in(list(every)),
        )
        .order_by(DwTableRecord.layer, DwTableRecord.name, DwColumnRecord.name)
    )
    seen: set[uuid.UUID] = set()
    for mapping, owner, target in readers:
        if mapping.id in seen or (object_type == TABLE and owner.id == table.id):
            continue
        seen.add(mapping.id)
        found.mappings.append((f"{owner.layer}.{owner.name}.{target.name}", mapping))
    if object_type == COLUMN:
        own_mapping = db.scalars(
            sa.select(ColumnMappingRecord).where(ColumnMappingRecord.dw_column_id == object_id)
        ).all()
        found.mappings = [(f"{label}.{every[object_id].name}", m) for m in own_mapping] + [
            m for m in found.mappings if m[1].id not in {o.id for o in own_mapping}
        ]
    labels = {c.id: f"{label}.{c.name}" for c in own} | {
        c.id: f"{t.layer}.{t.name}.{c.name}" for t, c in found.foreign_keys
    }
    found.kpi_links = [
        (name, labels[column_id], column_id)
        for name, column_id in db.execute(
            sa.select(_KPIS.c.name, _KPI_LINKS.c.dw_column_id)
            .join(_KPI_LINKS, _KPI_LINKS.c.kpi_id == _KPIS.c.id)
            .where(_KPI_LINKS.c.dw_column_id.in_(list(every)))
            .order_by(_KPIS.c.name)
        )
    ]
    return found


def apply(
    db: Session,
    rules: ModelService,
    user: User,
    workspace_id: uuid.UUID,
    removal: Cascade,
    now: datetime,
    downstream: Downstream | None = None,
) -> None:
    """Remove the object and its cascade, through the model's own delete rules; what is
    left reading it downstream (a branch, a KPI formula) is applied by ``downstream`` as
    after a manual delete."""
    if removal.index is not None:
        db.delete(removal.index)
        db.flush()
        return
    for _, mapping in removal.mappings:
        db.delete(mapping)
    if removal.table_mapping is not None:
        db.delete(removal.table_mapping)
    if removal.kpi_links:
        db.execute(
            sa.delete(_KPI_LINKS).where(
                _KPI_LINKS.c.dw_column_id.in_([c for *_, c in removal.kpi_links])
            )
        )
    db.flush()
    if removal.column is not None:
        gone = [column_removed(removal.table, removal.column)]
    else:
        gone = [column_removed(owner, column) for owner, column in removal.foreign_keys]
        gone.append(table_removed(removal.table))
    if downstream is not None:
        downstream.apply(db, user, workspace_id, gone, at=now)
    if removal.column is not None:
        rules._delete_column(db, user, workspace_id, removal.table, removal.column, now)
        return
    for owner, column in removal.foreign_keys:
        rules._delete_column(db, user, workspace_id, owner, column, now)
    rules._soft_delete_table(db, user, workspace_id, removal.table, now)
    db.flush()
