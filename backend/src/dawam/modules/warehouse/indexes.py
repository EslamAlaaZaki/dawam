"""The indexes of Core and Mart tables (spec §6.9 ``DwIndex``): the rules the model editor,
the generator's handler and the planner share.

An index is one or more of its table's columns, in order; always non-unique. Only
PostgreSQL, SQL Server and Oracle have indexes: on Snowflake and BigQuery DAWAM suggests
and creates none. DAWAM names every index (``ix_<table>_<col>...``, ``ddl.index_name``), so
the name is derived, never stored, and follows a rename. Columns are referenced by id;
deleting a column deletes every index that uses it. A table never has two indexes on the
same columns in the same order. A user's create or change marks the index edited
(``edited_fields``); a later run never changes or removes an index, and a generated one a
user deleted (a Tombstone, by its qualified name) is never suggested again.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.platform.errors import ApiError

from .ddl import has_indexes, index_name
from .platforms import platform_profile
from .tables import DwColumnRecord, DwIndexColumnRecord, DwIndexRecord, DwTableRecord

INDEX = "dw_index"
"""The object type of an index: a Tombstone's, an audit entry's and a suggestion's."""
MAX_INDEX_COLUMNS = 16
DUPLICATE_MESSAGE = "This table already has an index on these columns, in this order."


@dataclass(frozen=True)
class ModelIndexColumn:
    id: uuid.UUID
    name: str


@dataclass(frozen=True)
class ModelIndex:
    id: uuid.UUID
    name: str
    """DAWAM's name for it, derived from the table and its columns."""
    columns: list[ModelIndexColumn]
    version: int
    generated: bool
    """The AI generator created it."""
    edited_fields: list[str] = field(default_factory=list)


def unsupported(platform: str) -> ApiError:
    label = platform_profile(platform).label  # type: ignore[arg-type]
    return ApiError(
        409,
        "indexes_unsupported",
        f"{label} has no indexes, so DAWAM suggests and creates none for this Data Warehouse.",
    )


def duplicate() -> ApiError:
    return ApiError(409, "index_exists", DUPLICATE_MESSAGE, {"field": "columns"})


TOMBSTONE_NAME_LENGTH = 300
"""``TombstoneRecord.name``'s length."""


def tombstone_name(layer: str, table: str, columns: Sequence[str]) -> str:
    """How a deleted generated index is remembered: ``core.fact_x(col_a,col_b)``; a name
    past the Tombstone's length ends in a stable hash of the whole."""
    name = f"{layer}.{table}({','.join(columns)})".lower()
    if len(name) <= TOMBSTONE_NAME_LENGTH:
        return name
    digest = hashlib.sha1(name.encode()).hexdigest()[:16]
    return f"{name[: TOMBSTONE_NAME_LENGTH - 18]}#{digest}"


def table_indexes(
    db: Session, table_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, list[tuple[DwIndexRecord, list[uuid.UUID]]]]:
    """Each table's indexes, oldest first, with their column ids in order."""
    ids = list(table_ids)
    out: dict[uuid.UUID, list[tuple[DwIndexRecord, list[uuid.UUID]]]] = {i: [] for i in ids}
    if not ids:
        return out
    indexes = list(
        db.scalars(
            sa.select(DwIndexRecord)
            .where(DwIndexRecord.table_id.in_(ids))
            .order_by(DwIndexRecord.created_at, DwIndexRecord.id)
        )
    )
    columns: dict[uuid.UUID, list[uuid.UUID]] = {i.id: [] for i in indexes}
    if indexes:
        for index_id, column_id in db.execute(
            sa.select(DwIndexColumnRecord.index_id, DwIndexColumnRecord.column_id)
            .where(DwIndexColumnRecord.index_id.in_(list(columns)))
            .order_by(DwIndexColumnRecord.index_id, DwIndexColumnRecord.position)
        ):
            columns[index_id].append(column_id)
    for index in indexes:
        out[index.table_id].append((index, columns[index.id]))
    return out


def index_views(
    db: Session, platform: str, table: DwTableRecord, columns: Sequence[DwColumnRecord]
) -> list[ModelIndex]:
    """The table's indexes as the editor shows them. On a platform without indexes (one the
    Data Warehouse switched to) they are dormant: kept, shown and emitted again only if it
    switches back."""
    if not has_indexes(platform):
        return []
    names = {c.id: c.name for c in columns}
    return [
        _view(platform, table, index, ids, names)
        for index, ids in table_indexes(db, [table.id])[table.id]
    ]


def _view(
    platform: str,
    table: DwTableRecord,
    index: DwIndexRecord,
    ids: Sequence[uuid.UUID],
    names: dict[uuid.UUID, str],
) -> ModelIndex:
    cols = [ModelIndexColumn(i, names[i]) for i in ids if i in names]
    return ModelIndex(
        id=index.id,
        name=index_name(platform, table.name, [c.name for c in cols]),  # type: ignore[arg-type]
        columns=cols,
        version=index.version,
        generated=index.generation_key is not None,
        edited_fields=list(index.edited_fields or []),
    )


def check_columns(
    platform: str,
    table: DwTableRecord,
    columns: Sequence[DwColumnRecord],
    wanted: Sequence[uuid.UUID],
    others: Iterable[Sequence[uuid.UUID]],
) -> list[uuid.UUID]:
    """``wanted`` checked: the platform has indexes, every id is a column of the table, none
    twice, and no other index of the table (``others``) has them in this order. 409
    ``indexes_unsupported`` / ``index_exists``; 422 ``invalid_model``."""
    if not has_indexes(platform):
        raise unsupported(platform)
    ids = list(wanted)
    if not ids:
        raise ApiError(
            422, "invalid_model", "An index has at least one column.", {"field": "columns"}
        )
    if len(ids) > MAX_INDEX_COLUMNS:
        raise ApiError(
            422,
            "invalid_model",
            f"An index has at most {MAX_INDEX_COLUMNS} columns.",
            {"field": "columns"},
        )
    if len(set(ids)) != len(ids):
        raise ApiError(
            422, "invalid_model", "An index names each column once.", {"field": "columns"}
        )
    own = {c.id for c in columns}
    if any(i not in own for i in ids):
        raise ApiError(
            422, "invalid_model", f"Every column is a column of {table.name}.", {"field": "columns"}
        )
    if any(list(o) == ids for o in others):
        raise duplicate()
    return ids


def add_index(
    db: Session,
    table: DwTableRecord,
    column_ids: Sequence[uuid.UUID],
    at: datetime,
    *,
    generation_key: str | None = None,
) -> DwIndexRecord:
    """A new index (checked by the caller). A generated one keeps its columns as the last
    generated value; any other is the user's edit."""
    index = DwIndexRecord(
        id=uuid.uuid4(),
        table_id=table.id,
        edited_fields=[] if generation_key else ["columns"],
        generation_key=generation_key,
        generated={"columns": [str(i) for i in column_ids]} if generation_key else None,
        created_at=at,
        updated_at=at,
        version=1,
    )
    db.add(index)
    db.flush()
    set_columns(db, index, column_ids)
    return index


def set_columns(db: Session, index: DwIndexRecord, column_ids: Sequence[uuid.UUID]) -> None:
    db.execute(sa.delete(DwIndexColumnRecord).where(DwIndexColumnRecord.index_id == index.id))
    db.add_all(
        DwIndexColumnRecord(index_id=index.id, position=n, column_id=c)
        for n, c in enumerate(column_ids, start=1)
    )
    db.flush()


def indexes_using(db: Session, column_ids: Iterable[uuid.UUID]) -> list[uuid.UUID]:
    ids = list(column_ids)
    if not ids:
        return []
    return list(
        db.scalars(
            sa.select(DwIndexColumnRecord.index_id)
            .where(DwIndexColumnRecord.column_id.in_(ids))
            .distinct()
        )
    )


def delete_indexes_using(db: Session, column_ids: Iterable[uuid.UUID]) -> None:
    """Deleting a column deletes every index that uses it (not only the column's place)."""
    gone = indexes_using(db, column_ids)
    if gone:
        db.execute(sa.delete(DwIndexRecord).where(DwIndexRecord.id.in_(gone)))
