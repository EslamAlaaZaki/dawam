"""The names audit entries keep for source objects (``schema.table`` and
``schema.table.column``), read in the caller's transaction."""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ..tables import SrcColumnRecord, SrcDbSchemaRecord, SrcTableRecord


def table_name(db: Session, table_id: uuid.UUID) -> str | None:
    """``schema.table``; ``None`` if the table is gone."""
    row = db.execute(
        sa.select(SrcDbSchemaRecord.name, SrcTableRecord.name)
        .join(SrcTableRecord, SrcTableRecord.db_schema_id == SrcDbSchemaRecord.id)
        .where(SrcTableRecord.id == table_id)
    ).first()
    return None if row is None else f"{row[0]}.{row[1]}"


def column_name(db: Session, column_id: uuid.UUID) -> str | None:
    """``schema.table.column``; ``None`` if the column is gone."""
    column = db.get(SrcColumnRecord, column_id)
    if column is None:
        return None
    table = table_name(db, column.table_id)
    return None if table is None else f"{table}.{column.name}"


def object_name(db: Session, record: SrcTableRecord | SrcColumnRecord) -> str | None:
    """The name of a source table or column."""
    if isinstance(record, SrcColumnRecord):
        table = table_name(db, record.table_id)
        return None if table is None else f"{table}.{record.name}"
    return table_name(db, record.id)
