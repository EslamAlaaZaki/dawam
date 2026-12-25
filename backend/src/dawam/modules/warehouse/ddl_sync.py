"""Keeping the DDL files up to date with the model (spec §6.9, ADR 0016).

One sync point after every DW write: the module watches what a session flushes (tables,
columns, indexes, the Data Warehouse's settings), as the score trigger does, and before the
transaction commits compares each table's last-known state with the model and appends what
changed to its file, in that same transaction. So model edits, accepted suggestions,
propagation, accepted Source changes, Data Warehouse setup changes, unknown-row defaults and
descriptions all update the files, whoever made them. A writer that cannot be seen to flush (a
bulk statement) calls ``score_trigger.touch``, which notes it here too.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from .calendar import date_dimension_of
from .ddl import UNKNOWN_MEMBER_KEY, DdlColumn, DdlIndex, DdlTable
from .ddl_files import advance, build, path_of, render, same_state, table_state
from .tables import (
    DELETED,
    DataWarehouseRecord,
    DdlFileRecord,
    DwColumnRecord,
    DwIndexColumnRecord,
    DwIndexRecord,
    DwTableRecord,
)

_TOUCHED = "dawam.ddl.touched"
"""``Session.info`` key: the design the session's flushes touched, resolved before commit."""


def note(session: Session, kind: str, id: uuid.UUID) -> None:
    """Note that the session changed a Data Warehouse's design (``kind`` ``warehouse``) or a
    table's (``table``)."""
    if kind in ("warehouse", "table", "index"):
        session.info.setdefault(_TOUCHED, set()).add((kind, id))


def _hint_of(obj: Any) -> tuple[str, uuid.UUID] | None:
    if isinstance(obj, DataWarehouseRecord):
        return "warehouse", obj.id
    if isinstance(obj, DwTableRecord):
        return "warehouse", obj.data_warehouse_id
    if isinstance(obj, (DwColumnRecord, DwIndexRecord)):
        return "table", obj.table_id
    if isinstance(obj, DwIndexColumnRecord):
        return "index", obj.index_id
    return None


def _on_flush(session: Session, _context: object) -> None:
    for obj in (*session.new, *session.dirty, *session.deleted):
        hint = _hint_of(obj)
        if hint is not None:
            note(session, *hint)


def _warehouses_of(db: Session, hints: set[tuple[str, uuid.UUID]]) -> set[uuid.UUID]:
    found = {id for kind, id in hints if kind == "warehouse"}
    tables = [id for kind, id in hints if kind == "table"]
    indexes = [id for kind, id in hints if kind == "index"]
    if indexes:
        tables += db.scalars(
            sa.select(DwIndexRecord.table_id).where(DwIndexRecord.id.in_(indexes))
        ).all()
    if tables:
        found.update(
            db.scalars(
                sa.select(DwTableRecord.data_warehouse_id).where(DwTableRecord.id.in_(tables))
            )
        )
    return found


def _before_commit(session: Session) -> None:
    hints = session.info.pop(_TOUCHED, None)
    if not hints:
        return
    session.flush()
    hints |= session.info.pop(_TOUCHED, set())
    for warehouse_id in _warehouses_of(session, hints):
        sync(session, warehouse_id)
    session.flush()
    session.info.pop(_TOUCHED, None)


def _on_rollback(session: Session, previous: Any) -> None:
    """Forget the hints only when the whole transaction rolls back: a savepoint's rollback
    keeps what the session applied before it."""
    if not previous.nested:
        session.info.pop(_TOUCHED, None)


sa.event.listen(Session, "after_flush", _on_flush)
sa.event.listen(Session, "before_commit", _before_commit)
sa.event.listen(Session, "after_soft_rollback", _on_rollback)


# --- the model, as DDL tables ----------------------------------------------------------


def _tables(db: Session, warehouse_id: uuid.UUID) -> list[DdlTable]:
    records = db.scalars(
        sa.select(DwTableRecord).where(
            DwTableRecord.data_warehouse_id == warehouse_id, DwTableRecord.status != DELETED
        )
    ).all()
    ids = [t.id for t in records]
    columns: dict[uuid.UUID, list[DwColumnRecord]] = {}
    for column in db.scalars(
        sa.select(DwColumnRecord)
        .where(DwColumnRecord.table_id.in_(ids))
        .order_by(DwColumnRecord.ordinal, DwColumnRecord.name)
    ):
        columns.setdefault(column.table_id, []).append(column)
    indexes: dict[uuid.UUID, dict[uuid.UUID, list[uuid.UUID]]] = {}
    for table_id, index_id, column_id in db.execute(
        sa.select(DwIndexRecord.table_id, DwIndexRecord.id, DwIndexColumnRecord.column_id)
        .join(DwIndexColumnRecord, DwIndexColumnRecord.index_id == DwIndexRecord.id)
        .where(DwIndexRecord.table_id.in_(ids))
        .order_by(DwIndexRecord.created_at, DwIndexRecord.id, DwIndexColumnRecord.position)
    ):
        indexes.setdefault(table_id, {}).setdefault(index_id, []).append(column_id)
    return [
        DdlTable(
            id=t.id,
            layer=t.layer,
            name=t.name,
            kind=t.kind,
            unknown_member=(
                {"surrogate_key": UNKNOWN_MEMBER_KEY, "defaults": {}}
                if t.kind == "generated"
                else t.unknown_member
            ),
            description=t.description,
            columns=[
                DdlColumn(
                    c.name,
                    c.data_type,
                    c.is_nullable,
                    c.role,
                    c.references_table_id,
                    c.description,
                    c.id,
                )
                for c in columns.get(t.id, [])
            ],
            indexes=[DdlIndex(i, cols) for i, cols in indexes.get(t.id, {}).items()],
        )
        for t in records
    ]


def sync(
    db: Session,
    warehouse_id: uuid.UUID,
    *,
    now: datetime | None = None,
    reset: bool = False,
) -> None:
    """Bring every table's file up to date with the model, in ``db``'s transaction: a new
    table gets a file, a changed one gets its change lines, a deleted one loses its file.
    ``reset`` rebuilds every file from the current design, dropping the change lines."""
    warehouse = db.get(DataWarehouseRecord, warehouse_id)
    if warehouse is None:
        return
    platform = warehouse.target_platform
    schemas = dict(warehouse.layer_physical_schemas)
    dates = date_dimension_of(warehouse.date_dim_settings)
    tables = _tables(db, warehouse_id)
    by_id: Mapping[Any, DdlTable] = {t.id: t for t in tables}
    files = {
        f.table_id: f
        for f in db.scalars(
            sa.select(DdlFileRecord).where(DdlFileRecord.data_warehouse_id == warehouse_id)
        )
    }
    # Read once: an SQL expression per row would insert the files one statement at a time.
    stamp = now if now is not None else db.scalar(sa.select(sa.func.now()))
    for table in tables:
        current = table_state(platform, schemas, table, by_id, dates)  # type: ignore[arg-type]
        record = files.pop(table.id, None)
        if record is None or reset:
            lines, state = build(current)
        elif same_state(record.state, current):
            continue
        else:
            lines, state = advance(record.lines, record.state, current)
        if record is None:
            record = DdlFileRecord(table_id=table.id, data_warehouse_id=warehouse_id)
            db.add(record)
        record.path = path_of(state)
        record.lines = lines
        record.state = state
        record.content = render(lines, state)
        record.updated_at = stamp
    for gone in files.values():
        db.delete(gone)
