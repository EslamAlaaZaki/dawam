"""Direct-apply downstream changes (spec §6.10, stories 53, 113, 113a).

An edit is saved and what it reaches downstream is applied with it, in the same
transaction: Staging, Core and Mart by the warehouse's ``plan_downstream`` /
``apply_downstream``, the KPIs by the kpis module's ``plan_kpi_downstream`` /
``apply_kpi_downstream``. This service puts the two together as the warehouse's
``Downstream`` port; an applied Change Set is followed the same way, in a transaction of its
own.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.auth import User
from dawam.modules.changesets import AppliedChange, AppliedChangeSet
from dawam.modules.kpis import apply_kpi_downstream, plan_kpi_downstream, read_kpis
from dawam.modules.warehouse import (
    DownstreamPlan,
    StructuralChange,
    apply_downstream,
    plan_downstream,
    plan_each_downstream,
)
from dawam.platform.clock import Clock


def structural_changes(changes: Sequence[AppliedChange]) -> list[StructuralChange]:
    """What applied Change Set items changed structurally in the DW Schema: renames, type and
    nullability changes. Creates (new inputs) never reach anything, and a delete is of
    something nothing reads."""
    found: list[StructuralChange] = []
    for change in changes:
        if change.entity_type == "mapping_branch" and change.new:
            # An accepted mapping suggestion newly mapped these columns (a Mart ``direct`` one
            # re-points KPIs).
            found.extend(
                StructuralChange("dw_column", uuid.UUID(str(i)), "mapped")
                for i in change.new.get("mapped_column_ids") or ()
            )
            continue
        kind = {"dw_table": "dw_table", "dw_column": "dw_column"}.get(change.entity_type)
        if kind is None or change.old is None or change.new is None:
            continue
        object_id = uuid.UUID(str(change.entity_id))
        old, new = change.old, change.new
        if "name" in new and old.get("name") != new["name"]:
            found.append(StructuralChange(kind, object_id, "rename", old.get("name"), new["name"]))  # type: ignore[arg-type]
        if "data_type" in new and old.get("data_type") != new["data_type"]:
            found.append(
                StructuralChange(kind, object_id, "retype", old.get("data_type"), new["data_type"])  # type: ignore[arg-type]
            )
        if "is_nullable" in new and old.get("is_nullable") != new["is_nullable"]:
            found.append(
                StructuralChange(
                    kind,  # type: ignore[arg-type]
                    object_id,
                    "nullability",
                    old.get("is_nullable"),
                    new["is_nullable"],
                )
            )
    return found


class DownstreamService:
    """The ``Downstream`` port: plan or apply what changes do in every Layer above them and
    in the KPIs, in one pass."""

    def __init__(self, engine: sa.Engine, *, clock: Clock) -> None:
        self._engine = engine
        self._clock = clock

    def plan(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        changes: Sequence[StructuralChange],
        *,
        delete_direct_copies: bool = False,
    ) -> DownstreamPlan:
        """What ``changes`` do downstream, KPIs included, in the caller's session (a removal
        is planned before the removed object goes)."""
        plan = plan_downstream(db, workspace_id, changes, delete_direct_copies=delete_direct_copies)
        plan.items.extend(plan_kpi_downstream(db, workspace_id, plan))
        return plan

    def plan_each(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        changes: Sequence[Sequence[StructuralChange]],
        *,
        delete_direct_copies: bool = False,
    ) -> list[DownstreamPlan]:
        """One plan per entry of ``changes``, each as ``plan`` makes it alone, with the
        model and the KPIs read once for all of them."""
        plans = plan_each_downstream(
            db, workspace_id, changes, delete_direct_copies=delete_direct_copies
        )
        kpis = read_kpis(db, workspace_id) if plans else None
        for plan in plans:
            plan.items.extend(plan_kpi_downstream(db, workspace_id, plan, kpis))
        return plans

    def apply(
        self,
        db: Session,
        user: User,
        workspace_id: uuid.UUID,
        changes: Sequence[StructuralChange],
        *,
        at: datetime,
        delete_direct_copies: bool = False,
    ) -> DownstreamPlan:
        """Plan and apply in the caller's transaction, as ``user``; the plan applied."""
        plan = self.plan(db, workspace_id, changes, delete_direct_copies=delete_direct_copies)
        apply_downstream(db, user, workspace_id, plan, at=at)
        apply_kpi_downstream(db, user, workspace_id, plan.items, at=at)
        return plan

    def after_change_set(self, user: User, applied: AppliedChangeSet) -> None:
        """A Change Set was applied (committed): apply what it reaches downstream, in a
        transaction of its own."""
        changes = structural_changes(applied.changes)
        if not changes:
            return
        with Session(self._engine) as db, db.begin():
            self.apply(db, user, applied.workspace_id, changes, at=self._clock())
