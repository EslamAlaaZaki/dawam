"""What the Data Warehouse score reads of the KPIs, and the rescore a KPI change asks for.

The warehouse module cannot import this one (it imports the warehouse), so the composition
root passes ``kpis_for_score`` to the score service, and a flush of a KPI or its links
tells the warehouse's score trigger that the Workspace's KPIs changed.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.warehouse import DesignKpi, read_mapping_state, read_schema, touch_score

from .tables import CATALOG_STATES, KpiLinkRecord, KpiRecord


def kpis_for_score(db: Session, workspace_id: uuid.UUID) -> list[DesignKpi]:
    """The Workspace's KPIs in the KPIs tab (live and accepted) with the DW columns each
    links to, and for one that links any, whether the model can compute it."""
    from .service import _feasibility  # service imports this module (through links)

    kpis = list(
        db.execute(
            sa.select(
                KpiRecord.id,
                KpiRecord.name,
                KpiRecord.definition,
                KpiRecord.not_computable_at.is_not(None),
                KpiRecord.formula_sql,
                KpiRecord.not_computable_reason,
                KpiRecord.owner,
            )
            .where(
                KpiRecord.workspace_id == workspace_id,
                KpiRecord.review_state.in_(CATALOG_STATES),
            )
            .order_by(sa.func.lower(KpiRecord.name), KpiRecord.id)
        )
    )
    links: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for kpi_id, column_id in db.execute(
        sa.select(KpiLinkRecord.kpi_id, KpiLinkRecord.dw_column_id)
        .join(KpiRecord, KpiRecord.id == KpiLinkRecord.kpi_id)
        .where(KpiRecord.workspace_id == workspace_id, KpiRecord.review_state.in_(CATALOG_STATES))
    ):
        links[kpi_id].append(column_id)
    schema = read_schema(db, workspace_id) if links else None
    mapped = read_mapping_state(db, workspace_id).mapped if schema is not None else set()
    designs = []
    for i, name, definition, marked, formula_sql, reason, owner in kpis:
        linked = links.get(i, [])
        state = (
            _feasibility(schema, mapped, set(linked), formula_sql)
            if schema is not None and linked
            else None
        )
        designs.append(
            DesignKpi(
                i,
                name,
                definition,
                tuple(linked),
                marked,
                state.feasibility if state else None,
                tuple(state.unmapped) if state else (),
                reason or "not_in_sources" if marked else None,
                owner,
                formula_sql,
            )
        )
    return designs


def touch_kpi_links(db: Session, kpi_id: uuid.UUID) -> None:
    """Ask for a rescore after the links of ``kpi_id`` changed (they are bulk-written)."""
    workspace_id = db.scalars(
        sa.select(KpiRecord.workspace_id).where(KpiRecord.id == kpi_id)
    ).first()
    if workspace_id is not None:
        touch_score(db, "workspace", workspace_id)


def _on_flush(session: Session, _context: Any) -> None:
    for obj in (*session.new, *session.dirty, *session.deleted):
        if isinstance(obj, KpiRecord):
            touch_score(session, "workspace", obj.workspace_id)


sa.event.listen(Session, "after_flush", _on_flush)
