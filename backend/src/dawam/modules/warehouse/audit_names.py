"""The names audit entries keep for Data Warehouse objects (``schema.table`` and
``schema.table.column``, the schema being the table's Layer's physical schema), read in
the caller's transaction."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from .tables import (
    ColumnMappingRecord,
    DataWarehouseRecord,
    DwColumnRecord,
    DwTableRecord,
    MappingBranchRecord,
    TableMappingRecord,
)


def table_name(db: Session, table: DwTableRecord | uuid.UUID | None) -> str | None:
    """``schema.table``; ``None`` if the table is gone."""
    if isinstance(table, uuid.UUID):
        table = db.get(DwTableRecord, table)
    if table is None:
        return None
    warehouse = db.get(DataWarehouseRecord, table.data_warehouse_id)
    schemas = warehouse.layer_physical_schemas if warehouse is not None else {}
    return f"{schemas.get(table.layer) or table.layer}.{table.name}"


def column_name(db: Session, column: DwColumnRecord | uuid.UUID | None) -> str | None:
    """``schema.table.column``; ``None`` if the column is gone."""
    if isinstance(column, uuid.UUID):
        column = db.get(DwColumnRecord, column)
    if column is None:
        return None
    table = table_name(db, column.table_id)
    return None if table is None else f"{table}.{column.name}"


def table_mapping_name(db: Session, mapping_id: uuid.UUID) -> str | None:
    """The mapped DW table's name."""
    mapping = db.get(TableMappingRecord, mapping_id)
    return None if mapping is None else table_name(db, mapping.dw_table_id)


def branch_name(db: Session, branch: MappingBranchRecord | uuid.UUID | None) -> str | None:
    """``schema.table / branch``."""
    if isinstance(branch, uuid.UUID):
        branch = db.get(MappingBranchRecord, branch)
    if branch is None:
        return None
    return f"{table_mapping_name(db, branch.table_mapping_id)} / {branch.name}"


def column_mapping_name(db: Session, mapping_id: uuid.UUID) -> str | None:
    """The mapped DW column's name."""
    mapping = db.get(ColumnMappingRecord, mapping_id)
    return None if mapping is None else column_name(db, mapping.dw_column_id)


def object_name(db: Session, entity_type: str, entity_id: str | uuid.UUID) -> str | None:
    """The name of a Data Warehouse object by its audit entity type."""
    try:
        object_id = uuid.UUID(str(entity_id))
    except ValueError:
        return None
    match entity_type:
        case "dw_table":
            return table_name(db, object_id)
        case "dw_column":
            return column_name(db, object_id)
        case "table_mapping":
            return table_mapping_name(db, object_id)
        case "column_mapping":
            return column_mapping_name(db, object_id)
        case "mapping_branch":
            return branch_name(db, object_id)
    return None


def index_name(db: Session, table: DwTableRecord | uuid.UUID, columns: list[str]) -> str:
    """``schema.table (col, ...)``."""
    return f"{table_name(db, table)} ({', '.join(columns)})"


def suggested_name(
    warehouse: DataWarehouseRecord,
    layer: str,
    table: str,
    column: str | None = None,
    branch: str | None = None,
) -> str:
    """The name of what an AI suggestion is about, whether or not it exists yet."""
    name = f"{warehouse.layer_physical_schemas.get(layer) or layer}.{table}"
    if column is not None:
        return f"{name}.{column}"
    return name if branch is None else f"{name} / {branch}"


def plain_values(values: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The scalar fields of a suggestion's payload, for a rejected suggestion's entry."""
    if values is None:
        return None
    return {k: v for k, v in values.items() if v is None or isinstance(v, str | int | float)}
