"""What a run skipped: the latest skipped actions per workspace, source and Layer (#702).

A DW generation job, a mapping job and KPI Auto-link each hand ``SkippedActionService.replace``
the actions they chose not to do, with the reason. The list is the latest run's only: a new
run replaces it, and a run that skips nothing clears it. ``dismiss`` hides the list for every
member until a later run skips something again.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, get_args

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.auth import User
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock

from .tables import SkippedActionRecord

SkipSource = Literal["dw_generation", "mapping", "auto_link"]
SkipLayer = Literal["core", "mart", "kpi"]


@dataclass(frozen=True)
class SkippedAction:
    action: str
    target: str
    reason: str
    created_at: datetime | None = None


class SkippedActionService:
    """Stores, lists and dismisses a run's skipped actions. ``list`` and ``dismiss``
    authorize through the workspaces module's policy; ``replace`` is the job's."""

    def __init__(self, engine: sa.Engine, *, workspaces: WorkspaceService, clock: Clock) -> None:
        self._engine = engine
        self._workspaces = workspaces
        self._clock = clock

    def replace(
        self,
        workspace_id: uuid.UUID,
        source: SkipSource,
        layer: SkipLayer,
        skips: Sequence[SkippedAction],
    ) -> None:
        """Make ``skips`` the latest run's list: the previous rows, dismissed or not, go."""
        if source not in get_args(SkipSource) or layer not in get_args(SkipLayer):
            raise ValueError(f"Unknown skipped-actions scope {source}/{layer}.")
        now = self._clock()
        with Session(self._engine) as db, db.begin():
            db.execute(_scope(sa.delete(SkippedActionRecord), workspace_id, source, layer))
            for position, skip in enumerate(skips):
                db.add(
                    SkippedActionRecord(
                        workspace_id=workspace_id,
                        source=source,
                        layer=layer,
                        position=position,
                        action=skip.action,
                        target=skip.target,
                        reason=skip.reason,
                        created_at=now,
                    )
                )

    def list(
        self, user: User, workspace_id: uuid.UUID, source: str, layer: str
    ) -> list[SkippedAction]:
        """The latest run's skips, in the order it skipped them; none once dismissed
        (owners and editors)."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db:
            rows = db.scalars(
                _scope(sa.select(SkippedActionRecord), workspace_id, source, layer)
                .where(SkippedActionRecord.dismissed_at.is_(None))
                .order_by(SkippedActionRecord.position, SkippedActionRecord.id)
            )
            return [SkippedAction(r.action, r.target, r.reason, r.created_at) for r in rows]

    def dismiss(self, user: User, workspace_id: uuid.UUID, source: str, layer: str) -> None:
        """Hide the list for everyone, and keep it hidden after a refresh (owners and
        editors)."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db, db.begin():
            db.execute(
                _scope(sa.update(SkippedActionRecord), workspace_id, source, layer)
                .where(SkippedActionRecord.dismissed_at.is_(None))
                .values(dismissed_at=self._clock())
            )


def _scope(stmt, workspace_id: uuid.UUID, source: str, layer: str):
    return stmt.where(
        SkippedActionRecord.workspace_id == workspace_id,
        SkippedActionRecord.source == source,
        SkippedActionRecord.layer == layer,
    )
