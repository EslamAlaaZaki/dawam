"""Auto-link suggestions: what the AI suggests a KPI links to, waiting for a decision (spec
§6.13).

The Auto-link job (the assistant module) asks the AI, per KPI, for the DW columns to link or
for what the model lacks to compute it; ``store`` validates each answer like a save would
(``check_links``, the highest-Layer rule) and keeps the valid ones, one per KPI, replacing the
KPI's earlier one. Nothing about the KPI changes until a user accepts it (the same save as
``PUT .../links``, or #695's not-computable mark), edits it (the Edit links form saves it) or
rejects it. A suggestion goes stale when the DW Schema changes after it was made: it can then
only be rejected.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.audit import record_audit
from dawam.modules.auth import User
from dawam.modules.warehouse import DwSchema, describe_columns, read_schema
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError
from dawam.platform.pii_validators import redact_text

from .links import check_links
from .service import Kpi, KpiLink, KpiService, _link_view, _view
from .tables import (
    CATALOG_STATES,
    NOT_COMPUTABLE_NOTE_MAX_LENGTH,
    KpiLinkRecord,
    KpiLinkSuggestionRecord,
    KpiRecord,
)

MAX_AUTO_LINK_KPIS = 200
"""KPIs one ``all`` job reads; the rest wait for the next run."""


def schema_version(schema: DwSchema | None) -> str:
    """A fingerprint of the Core and Mart tables and columns a suggestion was made against."""
    digest = hashlib.sha256()
    for table in schema.tables if schema is not None else ():
        digest.update(f"{table.id}|{table.layer}|{table.name}|{table.kind}\n".encode())
        for c in table.columns:
            digest.update(f"{c.id}|{c.name}|{c.role}|{c.additivity}\n".encode())
    return digest.hexdigest()


@dataclass(frozen=True)
class AutoLinkAnswer:
    """What the AI answered for one KPI: columns, or what is missing."""

    kpi_id: uuid.UUID
    columns: tuple[uuid.UUID, ...] = ()
    cannot_compute: str | None = None


@dataclass(frozen=True)
class AutoLinkTargets:
    kpis: list[Kpi]
    schema: DwSchema | None


@dataclass(frozen=True)
class StoredSuggestions:
    linked: int
    cannot_compute: int
    dropped: int


@dataclass(frozen=True)
class LinkSuggestion:
    kpi_id: uuid.UUID
    kpi_name: str
    source_system_id: uuid.UUID | None
    version: int
    """The KPI's version, to send back when accepting."""
    columns: list[KpiLink]
    cannot_compute_note: str | None
    stale: bool
    """The DW Schema changed since it was made."""
    created_at: datetime


@dataclass(frozen=True)
class AcceptedAll:
    accepted: int
    skipped: int
    """Stale ones, and ones whose KPI or columns changed since."""


def _no_suggestion() -> ApiError:
    return ApiError(404, "not_found", "There is no Auto-link suggestion for this KPI.")


class KpiLinkSuggestionService:
    """Reads and decides the waiting suggestions; ``store`` is the job's write. Every method
    that acts for a user authorizes (owners and editors) through the workspaces module."""

    def __init__(
        self, engine: sa.Engine, *, workspaces: WorkspaceService, kpis: KpiService, clock: Clock
    ) -> None:
        self._engine = engine
        self._workspaces = workspaces
        self._kpis = kpis
        self._clock = clock

    def targets(
        self, user: User, workspace_id: uuid.UUID, kpi_id: uuid.UUID | None = None
    ) -> AutoLinkTargets:
        """The KPIs an Auto-link job reads, and the DW Schema. One ``kpi_id``: that KPI, any
        live or accepted one (404 otherwise). Without: every live or accepted KPI with no
        links, no mark and no waiting suggestion (at most ``MAX_AUTO_LINK_KPIS``)."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        query = sa.select(KpiRecord).where(
            KpiRecord.workspace_id == workspace_id, KpiRecord.review_state.in_(CATALOG_STATES)
        )
        if kpi_id is not None:
            query = query.where(KpiRecord.id == kpi_id)
        else:
            query = query.where(
                KpiRecord.id.not_in(sa.select(KpiLinkRecord.kpi_id)),
                KpiRecord.id.not_in(sa.select(KpiLinkSuggestionRecord.kpi_id)),
                KpiRecord.not_computable_at.is_(None),
            ).limit(MAX_AUTO_LINK_KPIS)
        with Session(self._engine) as db:
            records = list(db.scalars(query.order_by(KpiRecord.name, KpiRecord.id)))
            if kpi_id is not None and not records:
                raise ApiError(404, "not_found", "KPI not found.")
            return AutoLinkTargets([_view(r) for r in records], read_schema(db, workspace_id))

    def store(
        self,
        user: User,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
        answers: list[AutoLinkAnswer],
    ) -> StoredSuggestions:
        """Keep the valid answers as waiting suggestions, one per KPI, replacing earlier
        ones. An answer is dropped (and counted) for a KPI that is not in the KPIs tab, for
        columns ``check_links`` refuses, and for neither columns nor a note."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        linked = cannot = dropped = 0
        now = self._clock()
        with Session(self._engine) as db, db.begin():
            version = schema_version(read_schema(db, workspace_id))
            for answer in answers:
                record = db.get(KpiRecord, answer.kpi_id)
                if (
                    record is None
                    or record.workspace_id != workspace_id
                    or record.review_state not in CATALOG_STATES
                ):
                    dropped += 1
                    continue
                note = redact_text((answer.cannot_compute or "").strip())
                note = note[:NOT_COMPUTABLE_NOTE_MAX_LENGTH].strip()
                columns: list[uuid.UUID] = []
                if answer.columns:
                    try:
                        columns = [c.id for c in check_links(db, workspace_id, answer.columns)]
                    except ApiError:
                        dropped += 1
                        continue
                elif not note:
                    dropped += 1
                    continue
                db.execute(
                    sa.delete(KpiLinkSuggestionRecord).where(
                        KpiLinkSuggestionRecord.kpi_id == record.id
                    )
                )
                db.add(
                    KpiLinkSuggestionRecord(
                        kpi_id=record.id,
                        workspace_id=workspace_id,
                        columns=[str(c) for c in columns],
                        cannot_compute_note=None if columns else note,
                        job_id=job_id,
                        schema_version=version,
                        created_at=now,
                    )
                )
                if columns:
                    linked += 1
                else:
                    cannot += 1
        return StoredSuggestions(linked, cannot, dropped)

    def waiting(self, user: User, workspace_id: uuid.UUID) -> list[LinkSuggestion]:
        """The waiting suggestions (owners and editors), by KPI name; stale ones included."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        with Session(self._engine) as db:
            rows = db.execute(
                sa.select(KpiLinkSuggestionRecord, KpiRecord)
                .join(KpiRecord, KpiRecord.id == KpiLinkSuggestionRecord.kpi_id)
                .where(
                    KpiLinkSuggestionRecord.workspace_id == workspace_id,
                    KpiRecord.review_state.in_(CATALOG_STATES),
                )
                .order_by(sa.func.lower(KpiRecord.name), KpiRecord.id)
            ).all()
            current = schema_version(read_schema(db, workspace_id))
            ids = {uuid.UUID(c) for s, _ in rows for c in s.columns}
            described = {c.id: c for c in describe_columns(db, workspace_id, ids)}
            result = []
            for suggestion, kpi in rows:
                columns = [
                    _link_view(described[i])
                    for i in map(uuid.UUID, suggestion.columns)
                    if i in described
                ]
                result.append(
                    LinkSuggestion(
                        kpi.id,
                        kpi.name,
                        kpi.source_system_id,
                        kpi.version,
                        columns,
                        suggestion.cannot_compute_note,
                        suggestion.schema_version != current,
                        suggestion.created_at,
                    )
                )
            return result

    def accept(
        self, user: User, workspace_id: uuid.UUID, kpi_id: uuid.UUID, *, version: int
    ) -> None:
        """Save the suggestion as ``PUT .../links`` would (links, or the not-computable mark
        with its note) and delete it. 404 without a suggestion; 409 ``stale_suggestion`` when
        the DW Schema changed since; 409 ``version_conflict`` for a stale KPI ``version``."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        with Session(self._engine) as db:
            row = db.get(KpiLinkSuggestionRecord, kpi_id)
            if row is None or row.workspace_id != workspace_id:
                raise _no_suggestion()
            if row.schema_version != schema_version(read_schema(db, workspace_id)):
                raise ApiError(
                    409,
                    "stale_suggestion",
                    "The model changed since this was suggested. Run Auto-link again.",
                )
            columns = [uuid.UUID(c) for c in row.columns]
            note = row.cannot_compute_note
        self._kpis.set_links(
            user,
            workspace_id,
            kpi_id,
            version=version,
            dw_column_ids=columns,
            not_computable=not columns,
            not_computable_note=note,
            decision="accepted",
        )

    def accept_all(
        self,
        user: User,
        workspace_id: uuid.UUID,
        *,
        source_system_id: uuid.UUID | None = None,
    ) -> AcceptedAll:
        """Accept every waiting suggestion that can be, or only those for one Source System's
        KPIs: stale ones and ones that no longer save are skipped (and stay)."""
        accepted = skipped = 0
        for suggestion in self.waiting(user, workspace_id):
            if source_system_id is not None and suggestion.source_system_id != source_system_id:
                continue
            try:
                self.accept(user, workspace_id, suggestion.kpi_id, version=suggestion.version)
                accepted += 1
            except ApiError:
                skipped += 1
        return AcceptedAll(accepted, skipped)

    def reject(self, user: User, workspace_id: uuid.UUID, kpi_id: uuid.UUID) -> None:
        """Delete the suggestion (audited); a stale one too. 404 without one."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        with Session(self._engine) as db, db.begin():
            row = db.get(KpiLinkSuggestionRecord, kpi_id)
            if row is None or row.workspace_id != workspace_id:
                raise _no_suggestion()
            old = {"columns": row.columns, "cannot_compute_note": row.cannot_compute_note}
            db.delete(row)
            record_audit(
                db,
                workspace_id=workspace_id,
                actor_id=user.id,
                entity_type="kpi_link_suggestion",
                entity_id=kpi_id,
                old=old,
                new={"decision": "rejected"},
                at=self._clock(),
            )
