"""KPIs in direct-apply downstream changes (spec §6.10, §6.13).

``plan_kpi_downstream`` turns the warehouse's ``DownstreamPlan`` into KPI items:

- **Not linked**: a KPI linked to a column a removal takes away or unmaps (directly, or to
  anything downstream of it), or whose formula SQL names a removed Core or Mart table or
  column, loses its links and its formula.
- **Rewrite**: formula SQL respelled for a renamed Core or Mart table or column.
- **Re-point**: links (and the formula's identifiers) moved from a Core column to the Mart
  column now mapped ``direct`` from it.

Each formula is parsed once per pass, however many changes it holds. ``apply_kpi_downstream``
applies the items in the caller's transaction, audited and recorded in Activity. Both
authorize nothing.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.activity import record_activity
from dawam.modules.audit import record_audit
from dawam.modules.auth import User
from dawam.modules.warehouse import (
    DownstreamItem,
    DownstreamPlan,
    Renames,
    read_schema,
    rename_in_sql,
    sql_reads,
)
from dawam.platform.errors import ApiError

from .links import link_ids, validate_formula, write_links
from .tables import KpiLinkRecord, KpiRecord


def _item(kpi: KpiRecord, action: Any, reason: str, values: dict[str, Any]) -> DownstreamItem:
    return DownstreamItem("kpi", action, "kpi", kpi.id, kpi.name, reason, values)


_IN_CHUNK = 5000
"""Ids per ``IN`` list: any number of KPIs stays under the driver's bind parameter limit."""


@dataclass
class KpiReads:
    """The Workspace's KPIs and their links, read once for several plans (``plan_each``)."""

    kpis: list[KpiRecord]
    """By name."""
    linked: dict[uuid.UUID, set[uuid.UUID]]
    """The KPIs linked to each column."""


def read_kpis(db: Session, workspace_id: uuid.UUID) -> KpiReads:
    kpis = list(
        db.scalars(
            sa.select(KpiRecord)
            .where(KpiRecord.workspace_id == workspace_id)
            .order_by(KpiRecord.name, KpiRecord.id)
        )
    )
    linked: dict[uuid.UUID, set[uuid.UUID]] = {}
    ids = [k.id for k in kpis]
    for start in range(0, len(ids), _IN_CHUNK):
        for kpi_id, column_id in db.execute(
            sa.select(KpiLinkRecord.kpi_id, KpiLinkRecord.dw_column_id).where(
                KpiLinkRecord.kpi_id.in_(ids[start : start + _IN_CHUNK])
            )
        ):
            linked.setdefault(column_id, set()).add(kpi_id)
    return KpiReads(kpis, linked)


def plan_kpi_downstream(
    db: Session, workspace_id: uuid.UUID, plan: DownstreamPlan, reads: KpiReads | None = None
) -> list[DownstreamItem]:
    """The KPI items of ``plan`` (Not linked first, by KPI name); ``reads``, when several
    plans share them."""
    if not plan.platform or not (
        plan.kpi_renames or plan.kpi_removals or plan.unlinked_columns or plan.repoints
    ):
        return []
    unlinked: set[uuid.UUID] = set()
    if reads is not None:
        kpis = reads.kpis
        for column_id in plan.unlinked_columns:
            unlinked.update(reads.linked.get(column_id, ()))
    else:
        kpis = list(
            db.scalars(
                sa.select(KpiRecord)
                .where(KpiRecord.workspace_id == workspace_id)
                .order_by(KpiRecord.name, KpiRecord.id)
            )
        )
        if plan.unlinked_columns:
            unlinked.update(
                db.scalars(
                    sa.select(KpiLinkRecord.kpi_id).where(
                        KpiLinkRecord.dw_column_id.in_(list(plan.unlinked_columns))
                    )
                )
            )
    removals = _merged(plan.kpi_removals)
    for kpi in kpis:
        if kpi.id in unlinked or not kpi.formula_sql:
            continue
        if any(sql_reads(kpi.formula_sql, plan.platform, names) for names in removals):
            unlinked.add(kpi.id)
    items = [
        _item(kpi, "not_linked", "links and formula removed", {"links": [], "formula_sql": None})
        for kpi in kpis
        if kpi.id in unlinked
    ]
    edits: dict[uuid.UUID, tuple[KpiRecord, dict[str, Any], list[str]]] = {}
    for kpi in kpis:
        if kpi.id in unlinked or not kpi.formula_sql:
            continue
        sql = kpi.formula_sql
        for names in plan.kpi_renames:
            sql = rename_in_sql(sql, plan.platform, names)
        if sql != kpi.formula_sql:
            edits[kpi.id] = (kpi, {"formula_sql": sql}, ["formula names it; rewritten"])
    if plan.repoints:
        _repoint(db, workspace_id, plan, [k for k in kpis if k.id not in unlinked], edits)
    for kpi, values, why in edits.values():
        action = "repoint" if "links" in values else "rewrite"
        items.append(_item(kpi, action, "; ".join(why), values))
    return items


def _merged(names: Sequence[Renames]) -> list[Renames]:
    """``names`` as one ``Renames`` per schema, so a formula is read once whatever the
    number of removals (many at once when Source changes are accepted together)."""
    by_schema: dict[str | None, Renames] = {}
    for entry in names:
        merged = by_schema.setdefault(entry.schema, Renames({}, {}, entry.schema))
        merged.tables.update(entry.tables)
        merged.columns.update(entry.columns)
    return list(by_schema.values())


def _repoint(
    db: Session,
    workspace_id: uuid.UUID,
    plan: DownstreamPlan,
    kpis: Sequence[KpiRecord],
    edits: dict[uuid.UUID, tuple[KpiRecord, dict[str, Any], list[str]]],
) -> None:
    """Re-point links from a Core column to the Mart column now mapped from it."""
    to_mart = {core.id: (core, mart) for core, mart in plan.repoints}
    links: dict[uuid.UUID, list[uuid.UUID]] = {}
    for kpi_id, column_id in db.execute(
        sa.select(KpiLinkRecord.kpi_id, KpiLinkRecord.dw_column_id).where(
            KpiLinkRecord.kpi_id.in_([k.id for k in kpis]),
            KpiLinkRecord.dw_column_id.in_(list(to_mart)),
        )
    ):
        links.setdefault(kpi_id, []).append(column_id)
    if not links:
        return
    schema = read_schema(db, workspace_id)
    core_schema = plan.layer_schemas.get("core")
    for kpi in kpis:
        if kpi.id not in links:
            continue
        moving = [to_mart[c] for c in links[kpi.id]]
        _, values, why = edits.setdefault(kpi.id, (kpi, {}, []))
        values["links"] = sorted(
            {str(to_mart[c][1].id) if c in to_mart else str(c) for c in link_ids(db, kpi.id)}
        )
        why.append("re-pointed to the Mart")
        sql = values.get("formula_sql") or kpi.formula_sql
        if not sql:
            continue
        targets: dict[str, set[str]] = {}
        for core, mart in moving:
            targets.setdefault(core.table_name.lower(), set()).add(mart.table_name)
        if any(len(names) > 1 for names in targets.values()):
            continue  # one Core table split across Mart tables: re-point the links only
        renames = Renames(
            tables={core: next(iter(names)) for core, names in targets.items()},
            columns={
                (core.table_name.lower(), core.name.lower()): mart.name for core, mart in moving
            },
            schema=core_schema.lower() if core_schema else None,
        )
        repointed = rename_in_sql(sql, plan.platform, renames)
        if repointed == sql:
            continue
        try:
            validate_formula(schema, repointed)
        except ApiError:
            continue  # the formula reads more of the Core table than the Mart holds
        values["formula_sql"] = repointed


def apply_kpi_downstream(
    db: Session,
    user: User,
    workspace_id: uuid.UUID,
    items: Sequence[DownstreamItem],
    *,
    at: datetime,
) -> None:
    """Apply KPI items in the caller's transaction, each audited and in Activity."""
    for item in items:
        if item.layer != "kpi":
            continue
        kpi = db.get(KpiRecord, item.object_id)
        if kpi is None or kpi.workspace_id != workspace_id:
            continue
        old: dict[str, Any] = {}
        new: dict[str, Any] = {}
        if "formula_sql" in item.values and kpi.formula_sql != item.values["formula_sql"]:
            old["formula_sql"], new["formula_sql"] = kpi.formula_sql, item.values["formula_sql"]
            kpi.formula_sql = item.values["formula_sql"]
        if "links" in item.values:
            before = sorted(str(i) for i in link_ids(db, kpi.id))
            after = sorted(str(i) for i in item.values["links"])
            if before != after:
                old["links"], new["links"] = before, after
                write_links(db, kpi.id, [uuid.UUID(i) for i in after])
        if not new:
            continue
        kpi.version += 1
        kpi.updated_at = at
        db.flush()
        record_audit(
            db,
            workspace_id=workspace_id,
            actor_id=user.id,
            entity_type="kpi",
            entity_id=kpi.id,
            action="edit",
            object_name=kpi.name,
            old=old,
            new=new,
            at=at,
            via="propagation",
        )
        record_activity(
            db,
            workspace_id=workspace_id,
            actor_id=user.id,
            verb="kpi.updated",
            object_type="kpi",
            object_id=kpi.id,
            object_label=kpi.name,
            details={"fields": sorted(new), "downstream": item.reason},
            at=at,
        )
