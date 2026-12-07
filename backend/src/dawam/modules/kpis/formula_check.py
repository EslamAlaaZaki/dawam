"""Whether a Workspace's KPIs hold formula SQL: the port that locks the Data Warehouse's target
platform (spec §6.9 "Dialect"), since a formula is stored in the platform's dialect."""

from __future__ import annotations

import uuid
from collections.abc import Callable

import sqlalchemy as sa
from sqlalchemy.orm import Session

from .tables import KpiRecord


def kpi_formulas_check(engine: sa.Engine) -> Callable[[uuid.UUID], bool]:
    """The ``warehouse`` port: whether a Workspace has a KPI with formula SQL, which locks
    the target platform."""

    def has_formulas(workspace_id: uuid.UUID) -> bool:
        with Session(engine) as db:
            return (
                db.scalar(
                    sa.select(KpiRecord.id)
                    .where(
                        KpiRecord.workspace_id == workspace_id,
                        sa.func.length(sa.func.trim(KpiRecord.formula_sql)) > 0,
                    )
                    .limit(1)
                )
                is not None
            )

    return has_formulas
