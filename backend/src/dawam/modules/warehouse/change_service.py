"""Ports ``sources`` reads from the warehouse: whether a Source System has Staging Tables, i.e.
whether its System Code is locked (spec §6.2)."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence

import sqlalchemy as sa
from sqlalchemy.orm import Session

_STAGED = (
    "from dw_tables t"
    " join data_warehouses w on w.id = t.data_warehouse_id"
    " join src_tables s on s.id = t.source_table_id"
    " join src_db_schemas d on d.id = s.db_schema_id"
    " where w.workspace_id = :w and t.layer = 'staging'"
)


def staged_system_check(engine: sa.Engine) -> Callable[[uuid.UUID, uuid.UUID], bool]:
    """The ``sources`` port: whether a Source System has Staging Tables, i.e. whether its
    System Code is locked."""

    def has_staging(workspace_id: uuid.UUID, system_id: uuid.UUID) -> bool:
        with Session(engine) as db:
            return (
                db.scalar(
                    sa.text(f"select 1 {_STAGED} and d.source_system_id = :s limit 1"),
                    {"w": workspace_id, "s": system_id},
                )
                is not None
            )

    return has_staging


def staged_systems_check(
    engine: sa.Engine,
) -> Callable[[uuid.UUID, Sequence[uuid.UUID]], set[uuid.UUID]]:
    """The batch form of ``staged_system_check``: which of ``system_ids`` have Staging Tables,
    in one query (the Source System list)."""

    def staged(workspace_id: uuid.UUID, system_ids: Sequence[uuid.UUID]) -> set[uuid.UUID]:
        if not system_ids:
            return set()
        with Session(engine) as db:
            rows = db.execute(
                sa.text(
                    f"select distinct d.source_system_id {_STAGED} and d.source_system_id in :ids"
                ).bindparams(sa.bindparam("ids", expanding=True)),
                {"w": workspace_id, "ids": list(system_ids)},
            )
            return {r[0] for r in rows}

    return staged
