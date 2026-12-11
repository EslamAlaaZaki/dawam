"""Disabled checks (spec §6.11, story 119).

An owner switches a score check off for the Data Warehouse with a reason (it leaves the
formula and is listed apart). Every change is audited and rescores.
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from dawam.modules.audit import record_audit
from dawam.modules.auth import User
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError

from .score_service import DisabledCheck, ScoreService
from .tables import (
    DataWarehouseRecord,
    DisabledCheckRecord,
)

REASON_MAX_LENGTH = 500
CHECK_ENTITY = "score_check"
"""Audit entity type; the entity id is the check code."""


class ScoreGateService:
    """Reading and changing the disabled checks. Every method authorizes."""

    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        clock: Clock,
        scores: ScoreService,
    ) -> None:
        self._engine = engine
        self._workspaces = workspaces
        self._clock = clock
        self._scores = scores

    def disabled(self, user: User, workspace_id: uuid.UUID) -> list[DisabledCheck]:
        """The disabled checks with their reasons (any member). 404 ``not_set_up``."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        with Session(self._engine) as db:
            return self._scores.disabled_checks(db, _warehouse_id(db, workspace_id))

    def disable(
        self, user: User, workspace_id: uuid.UUID, check_code: str, reason: str
    ) -> list[DisabledCheck]:
        """Switch a check off with a reason (owners only), or change the reason of one
        already off, and rescore. 404 ``unknown_check``; 422 ``reason_required``."""
        self._workspaces.authorize(user, Action.MANAGE_SCORE_SETTINGS, workspace_id)
        if self._scores.registry.spec(check_code) is None:
            raise ApiError(404, "unknown_check", f"There is no score check {check_code!r}.")
        reason = reason.strip()
        if not reason or len(reason) > REASON_MAX_LENGTH:
            raise ApiError(
                422,
                "reason_required",
                f"Say why the check is disabled, in 1 to {REASON_MAX_LENGTH} characters.",
            )
        now = self._clock()
        with Session(self._engine) as db, db.begin():
            warehouse_id = _warehouse_id(db, workspace_id, lock=True)
            previous = db.get(DisabledCheckRecord, (warehouse_id, check_code))
            old = {"disabled": False} if previous is None else _disabled(previous.reason)
            db.execute(
                pg_insert(DisabledCheckRecord)
                .values(
                    data_warehouse_id=warehouse_id,
                    check_code=check_code,
                    reason=reason,
                    disabled_by=user.id,
                    disabled_at=now,
                )
                .on_conflict_do_update(
                    index_elements=["data_warehouse_id", "check_code"],
                    set_={"reason": reason, "disabled_by": user.id, "disabled_at": now},
                )
            )
            record_audit(
                db,
                workspace_id=workspace_id,
                actor_id=user.id,
                entity_type=CHECK_ENTITY,
                entity_id=check_code,
                action=None,
                object_name=None,
                old=old,
                new=_disabled(reason),
                at=now,
            )
        self._scores.recalculate(warehouse_id)
        return self.disabled(user, workspace_id)

    def enable(self, user: User, workspace_id: uuid.UUID, check_code: str) -> list[DisabledCheck]:
        """Switch a disabled check back on (owners only) and rescore. 404 ``not_disabled``."""
        self._workspaces.authorize(user, Action.MANAGE_SCORE_SETTINGS, workspace_id)
        now = self._clock()
        with Session(self._engine) as db, db.begin():
            warehouse_id = _warehouse_id(db, workspace_id, lock=True)
            row = db.get(DisabledCheckRecord, (warehouse_id, check_code))
            if row is None:
                raise ApiError(404, "not_disabled", f"The check {check_code!r} is not disabled.")
            old = _disabled(row.reason)
            db.delete(row)
            record_audit(
                db,
                workspace_id=workspace_id,
                actor_id=user.id,
                entity_type=CHECK_ENTITY,
                entity_id=check_code,
                action=None,
                object_name=None,
                old=old,
                new={"disabled": False},
                at=now,
            )
        self._scores.recalculate(warehouse_id)
        return self.disabled(user, workspace_id)


def _disabled(reason: str) -> dict[str, object]:
    return {"disabled": True, "reason": reason}


def _warehouse_id(db: Session, workspace_id: uuid.UUID, *, lock: bool = False) -> uuid.UUID:
    query = sa.select(DataWarehouseRecord.id).where(
        DataWarehouseRecord.workspace_id == workspace_id
    )
    if lock:
        query = query.with_for_update()
    found = db.scalars(query).first()
    if found is None:
        raise ApiError(404, "not_set_up", "The Data Warehouse has not been set up yet.")
    return found
