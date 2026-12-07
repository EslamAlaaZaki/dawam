"""Owner-only target platform changes (spec §6.9, story 87).

``DwChangeService`` proposes the change as one Change Set (``platform_change`` origin);
nothing changes until an owner accepts it, and accepting it is the change (see
``dw_changes`` for the items). A pending Change Set of the same kind is superseded by a
newer one. Every method authorizes through the workspaces policy first.

``extra_plans`` are planners other modules add to a platform change (the kpis module adds the
KPI formulas, which ``warehouse`` cannot read): each gets the session, the Workspace and the
old and new platforms and returns its items, which depend on the platform item.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.auth import User
from dawam.modules.changesets import ChangeSetDetail, ChangeSetService
from dawam.modules.sources import StagingSourceService
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError

from .dw_changes import (
    ManualNote,
    PlatformPlan,
    plan_platform_change,
)
from .platforms import TARGET_PLATFORMS, TargetPlatform
from .tables import DataWarehouseRecord

ExtraPlan = Callable[[Session, uuid.UUID, TargetPlatform, TargetPlatform], PlatformPlan]


@dataclass(frozen=True)
class ProposedChange:
    change_set: ChangeSetDetail
    manual: list[ManualNote]
    """Stored SQL a platform change could not translate (flagged "manual")."""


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


class DwChangeService:
    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        change_sets: ChangeSetService,
        clock: Clock,
        extra_plans: Sequence[ExtraPlan] = (),
        sources: StagingSourceService | None = None,
    ) -> None:
        self._engine = engine
        self._workspaces = workspaces
        self._change_sets = change_sets
        self._clock = clock
        self._extra_plans = extra_plans
        self._sources = sources or StagingSourceService(engine)

    def propose_platform_change(
        self, user: User, workspace_id: uuid.UUID, target: TargetPlatform
    ) -> ProposedChange:
        """Propose moving the Data Warehouse to ``target`` (owners only) as one
        ``platform_change`` Change Set: the platform, the re-translated Staging column types
        and the transpiled stored SQL; what sqlglot cannot translate is flagged "manual".
        404 ``not_set_up``; 422 ``invalid_data_warehouse``; 409 ``platform_unchanged``."""
        self._workspaces.authorize(user, Action.CHANGE_DW_PLATFORM, workspace_id)
        if target not in TARGET_PLATFORMS:
            raise ApiError(
                422,
                "invalid_data_warehouse",
                f"Unknown target platform {target!r}.",
                {"field": "target_platform"},
            )
        systems = self._sources.read(workspace_id, include_removed=True)
        with Session(self._engine) as db:
            warehouse = db.scalars(
                sa.select(DataWarehouseRecord).where(
                    DataWarehouseRecord.workspace_id == workspace_id
                )
            ).first()
            if warehouse is None:
                raise ApiError(404, "not_set_up", "The Data Warehouse has not been set up yet.")
            current: TargetPlatform = warehouse.target_platform  # type: ignore[assignment]
            if current == target:
                raise ApiError(
                    409, "platform_unchanged", "The Data Warehouse is on that platform already."
                )
            plan = plan_platform_change(db, warehouse=warehouse, systems=systems, target=target)
            for extra in self._extra_plans:
                more = extra(db, workspace_id, current, target)
                plan.items.extend(more.items)
                plan.manual.extend(more.manual)
        detail = self._change_sets.propose(
            user,
            workspace_id,
            origin="platform_change",
            scope={"kind": "platform_change"},
            title=f"Change target platform {current} to {target}",
            items=plan.items,
        )
        return ProposedChange(detail, plan.manual)
