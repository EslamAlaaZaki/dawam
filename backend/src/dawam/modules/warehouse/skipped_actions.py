"""What a run skipped: the latest skipped actions per workspace, source and Layer (#702).

A DW generation job, a mapping job and KPI Auto-link each hand ``SkippedActionService.replace``
the actions they chose not to do, with the reason. The list is the latest run's only: a new
run replaces it, and a run that skips nothing clears it; a run for some targets only (Auto-link
on one KPI) replaces just theirs with ``replace_targets``. ``dismiss`` hides the list for every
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
        with Session(self._engine) as db, db.begin():
            db.execute(_scope(sa.delete(SkippedActionRecord), workspace_id, source, layer))
            self._add(db, workspace_id, source, layer, skips, 0)

    def replace_targets(
        self,
        workspace_id: uuid.UUID,
        source: SkipSource,
        layer: SkipLayer,
        targets: Sequence[str],
        skips: Sequence[SkippedAction],
    ) -> None:
        """Replace only the rows of ``targets`` (and of the new skips' targets) with ``skips``,
        after the others; the rest of the list stays. Rows already dismissed go."""
        if source not in get_args(SkipSource) or layer not in get_args(SkipLayer):
            raise ValueError(f"Unknown skipped-actions scope {source}/{layer}.")
        named = {*targets, *(s.target for s in skips)}
        with Session(self._engine) as db, db.begin():
            db.execute(
                _scope(sa.delete(SkippedActionRecord), workspace_id, source, layer).where(
                    sa.or_(
                        SkippedActionRecord.target.in_(named),
                        SkippedActionRecord.dismissed_at.is_not(None),
                    )
                )
            )
            last = db.scalar(
                _scope(
                    sa.select(sa.func.max(SkippedActionRecord.position)),
                    workspace_id,
                    source,
                    layer,
                )
            )
            self._add(db, workspace_id, source, layer, skips, 0 if last is None else last + 1)

    def _add(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        source: str,
        layer: str,
        skips: Sequence[SkippedAction],
        first: int,
    ) -> None:
        now = self._clock()
        for position, skip in enumerate(skips, start=first):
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
        (owners and editors; Auto-link's to members who edit KPIs)."""
        _authorize(self._workspaces, user, workspace_id, source)
        with Session(self._engine) as db:
            rows = db.scalars(
                _scope(sa.select(SkippedActionRecord), workspace_id, source, layer)
                .where(SkippedActionRecord.dismissed_at.is_(None))
                .order_by(SkippedActionRecord.position, SkippedActionRecord.id)
            )
            return [SkippedAction(r.action, r.target, r.reason, r.created_at) for r in rows]

    def dismiss(self, user: User, workspace_id: uuid.UUID, source: str, layer: str) -> None:
        """Hide the list for everyone, and keep it hidden after a refresh (owners and
        editors; Auto-link's to members who edit KPIs)."""
        _authorize(self._workspaces, user, workspace_id, source)
        with Session(self._engine) as db, db.begin():
            db.execute(
                _scope(sa.update(SkippedActionRecord), workspace_id, source, layer)
                .where(SkippedActionRecord.dismissed_at.is_(None))
                .values(dismissed_at=self._clock())
            )


def _authorize(
    workspaces: WorkspaceService, user: User, workspace_id: uuid.UUID, source: str
) -> None:
    action = Action.EDIT_KPI if source == "auto_link" else Action.EDIT_DW_SCHEMA
    workspaces.authorize(user, action, workspace_id)


def _scope(stmt, workspace_id: uuid.UUID, source: str, layer: str):
    return stmt.where(
        SkippedActionRecord.workspace_id == workspace_id,
        SkippedActionRecord.source == source,
        SkippedActionRecord.layer == layer,
    )
