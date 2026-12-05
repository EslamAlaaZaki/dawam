"""What a run skipped: the latest skipped actions per workspace, source and Layer (#702).

A DW generation job, a mapping job and KPI Auto-link each hand ``SkippedActionService.replace``
the actions they chose not to do, with the reason. The list is the latest run's only: a new
run replaces it, and a run that skips nothing clears it; a run for some objects only (Auto-link
on one KPI) replaces just theirs, by id, with ``replace_objects``, and a mapping run of some
tables keeps the other tables' with ``replace_tables``. ``dismiss`` hides the list
for every member until a later run skips something again. Writes to one scope take a
transaction-scoped advisory lock, so two runs or a run and a dismiss never interleave.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.auth import User
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError

from .tables import SkippedActionRecord

SkipSource = Literal["dw_generation", "mapping", "auto_link"]
SkipLayer = Literal["core", "mart", "kpi"]
LAYERS_OF: dict[str, tuple[str, ...]] = {
    "dw_generation": ("core", "mart"),
    "mapping": ("core", "mart"),
    "auto_link": ("kpi",),
}
"""The Layers each source's runs skip in."""

# The kpis module builds on this one: its table is read by name, never imported.
_KPIS = sa.table("kpis", sa.column("id", sa.Uuid), sa.column("name", sa.String))


@dataclass(frozen=True)
class SkippedAction:
    action: str
    target: str
    """As the person reads it; for an Auto-link row, the KPI's current name."""
    reason: str
    created_at: datetime | None = None
    object_id: uuid.UUID | None = None
    """The object it is about (Auto-link: the KPI), for ``replace_objects``."""


class SkippedActionService:
    """Stores, lists and dismisses a run's skipped actions. ``list`` and ``dismiss``
    authorize through the workspaces module's policy; ``replace`` and ``replace_objects`` are
    the job's."""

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
        _check_scope(source, layer, ValueError)
        with Session(self._engine) as db, db.begin():
            _lock(db, workspace_id, source, layer)
            db.execute(_scope(sa.delete(SkippedActionRecord), workspace_id, source, layer))
            self._add(db, workspace_id, source, layer, skips, 0)

    def replace_objects(
        self,
        workspace_id: uuid.UUID,
        source: SkipSource,
        layer: SkipLayer,
        object_ids: Sequence[uuid.UUID],
        skips: Sequence[SkippedAction],
    ) -> None:
        """Replace only the rows of ``object_ids`` with ``skips``, after the rows that stay.
        A skip about no object replaces a row about no object with the same target. Rows
        already dismissed go: the others stay as they were."""
        _check_scope(source, layer, ValueError)
        ids = {*object_ids, *(s.object_id for s in skips if s.object_id is not None)}
        loose = {s.target for s in skips if s.object_id is None}
        record = SkippedActionRecord
        with Session(self._engine) as db, db.begin():
            _lock(db, workspace_id, source, layer)
            db.execute(
                _scope(sa.delete(record), workspace_id, source, layer).where(
                    sa.or_(
                        record.object_id.in_(ids),
                        sa.and_(record.object_id.is_(None), record.target.in_(loose)),
                        record.dismissed_at.is_not(None),
                    )
                )
            )
            last = db.scalar(
                _scope(sa.select(sa.func.max(record.position)), workspace_id, source, layer)
            )
            self._add(db, workspace_id, source, layer, skips, 0 if last is None else last + 1)

    def replace_tables(
        self,
        workspace_id: uuid.UUID,
        source: SkipSource,
        layer: SkipLayer,
        keep: Collection[str],
        skips: Sequence[SkippedAction],
    ) -> None:
        """A run of some tables: keep the rows about the tables in ``keep`` (a target's
        table is what comes before its ``:``), replace every other row with ``skips``.
        A row about no table of ``keep``, such as one about a name the model made up, goes.
        Rows already dismissed go: the others stay as they were."""
        _check_scope(source, layer, ValueError)
        record = SkippedActionRecord
        table = sa.func.lower(sa.func.btrim(sa.func.split_part(record.target, ":", 1)))
        kept = sorted({t.strip().lower() for t in keep})
        with Session(self._engine) as db, db.begin():
            _lock(db, workspace_id, source, layer)
            db.execute(
                _scope(sa.delete(record), workspace_id, source, layer).where(
                    sa.or_(table.not_in(kept), record.dismissed_at.is_not(None))
                )
            )
            last = db.scalar(
                _scope(sa.select(sa.func.max(record.position)), workspace_id, source, layer)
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
                    object_id=skip.object_id,
                    reason=skip.reason,
                    created_at=now,
                )
            )

    def list(
        self, user: User, workspace_id: uuid.UUID, source: str, layer: str
    ) -> list[SkippedAction]:
        """The latest run's skips, in the order it skipped them; none once dismissed
        (owners and editors; Auto-link's to members who edit KPIs). 422
        ``invalid_skipped_scope`` for a Layer the source's runs don't skip in."""
        _authorize(self._workspaces, user, workspace_id, source)
        _check_scope(source, layer)
        record = SkippedActionRecord
        # An Auto-link row reads its KPI's current name; a KPI gone keeps the name it had.
        name = sa.func.coalesce(_KPIS.c.name, record.target) if source == "auto_link" else None
        query = sa.select(record, name if name is not None else record.target)
        if name is not None:
            query = query.outerjoin(_KPIS, _KPIS.c.id == record.object_id)
        with Session(self._engine) as db:
            rows = db.execute(
                _scope(query, workspace_id, source, layer)
                .where(record.dismissed_at.is_(None))
                .order_by(record.position, record.id)
            ).all()
            return [
                SkippedAction(r.action, target, r.reason, r.created_at, r.object_id)
                for r, target in rows
            ]

    def dismiss(self, user: User, workspace_id: uuid.UUID, source: str, layer: str) -> None:
        """Hide the list for everyone, and keep it hidden after a refresh (owners and
        editors; Auto-link's to members who edit KPIs). 422 ``invalid_skipped_scope`` as
        ``list``."""
        _authorize(self._workspaces, user, workspace_id, source)
        _check_scope(source, layer)
        with Session(self._engine) as db, db.begin():
            _lock(db, workspace_id, source, layer)
            db.execute(
                _scope(sa.update(SkippedActionRecord), workspace_id, source, layer)
                .where(SkippedActionRecord.dismissed_at.is_(None))
                .values(dismissed_at=self._clock())
            )


def _check_scope(source: str, layer: str, error: type[Exception] | None = None) -> None:
    """A job's unknown scope, or an unknown source, is a bug (``ValueError``); a request's
    Layer the source doesn't skip in is 422."""
    if layer in LAYERS_OF.get(source, ()):
        return
    if error is not None or source not in LAYERS_OF:
        raise (error or ValueError)(f"Unknown skipped-actions scope {source}/{layer}.")
    raise ApiError(
        422,
        "invalid_skipped_scope",
        f"Runs of {source} skip in {' or '.join(LAYERS_OF[source])}, not {layer}.",
    )


def _lock(db: Session, workspace_id: uuid.UUID, source: str, layer: str) -> None:
    key = f"skipped_actions:{workspace_id}:{source}:{layer}"
    db.execute(sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtextextended(key, 0))))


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
