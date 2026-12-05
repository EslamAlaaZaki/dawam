"""Auto-link suggestions: what the AI suggests a KPI links to, waiting for a decision (spec
§6.13).

The Auto-link job (the assistant module) asks the AI, per KPI, for the DW columns to link or
for what the model lacks to compute it; ``store`` validates each answer like a save would
(``check_links``, the highest-Layer rule) and keeps the valid ones, one per KPI, replacing the
KPI's earlier one. Nothing about the KPI changes until a user accepts it (the same save as
``PUT .../links``, or #695's not-computable mark), edits it (the Edit links form saves it) or
rejects it. An answer it can't keep is skipped with the reason, for the job's Skipped list.
Waiting suggestions are re-checked on every read: one whose KPI left the KPIs tab, or whose
column was deleted, renamed or no longer links (``check_links``), is out of date with the
reason, and can only be rejected (accepting it is 409 ``suggestion_stale``).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.audit import record_audit
from dawam.modules.auth import User
from dawam.modules.warehouse import (
    DwSchema,
    SchemaColumn,
    column_layers,
    describe_columns,
    mart_columns_reading,
    read_schema,
    read_staging_tables,
)
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError
from dawam.platform.pii_validators import redact_text

from .links import check_links, described_many, higher_layer_problem, link_ids, schema_version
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


@dataclass(frozen=True)
class AutoLinkAnswer:
    """What the AI answered for one KPI: columns, or what is missing."""

    kpi_id: uuid.UUID
    columns: tuple[uuid.UUID, ...] = ()
    cannot_compute: str | None = None
    reason: str | None = None
    """``needs_redesign`` or ``not_in_sources``, with ``cannot_compute``."""
    staging_tables: tuple[str, ...] = ()
    """The Staging tables the model says hold the data, with ``needs_redesign``."""


@dataclass(frozen=True)
class AutoLinkTargets:
    kpis: list[Kpi]
    schema: DwSchema | None
    staging: dict[str, tuple[str, ...]] = field(default_factory=dict)
    """The Staging tables with their column names."""


@dataclass(frozen=True)
class StoredSuggestions:
    linked: int
    cannot_compute: int
    skipped: list[tuple[uuid.UUID, str]] = field(default_factory=list)
    """Each answer not kept: its KPI and the reason."""
    unchanged: int = 0
    """Answers that match the KPI's current links: nothing is stored."""


@dataclass(frozen=True)
class LinkSuggestion:
    kpi_id: uuid.UUID
    kpi_name: str
    source_system_id: uuid.UUID | None
    version: int
    """The KPI's version, to send back when accepting."""
    columns: list[KpiLink]
    cannot_compute_note: str | None
    cannot_compute_reason: str | None
    staging_tables: list[str]
    current_columns: list[KpiLink]
    """The KPI's links now: a suggestion for a linked KPI changes them."""
    out_of_date: str | None
    """Why it no longer applies, re-checked on read; ``None`` while it does."""
    created_at: datetime


@dataclass(frozen=True)
class AcceptedAll:
    accepted: int
    skipped: int
    """Out of date ones, and ones whose KPI changed since."""


def _no_suggestion() -> ApiError:
    return ApiError(404, "not_found", "There is no Auto-link suggestion for this KPI.")


NOT_IN_TAB = "The KPI isn't in the KPIs tab."


def _column_problem(
    db: Session, workspace_id: uuid.UUID, column_ids: list[uuid.UUID]
) -> tuple[list[SchemaColumn], str | None]:
    """The columns ``check_links`` keeps, or why it refuses them: a column that doesn't exist
    or was deleted, one that isn't in Core or Mart, or its own message."""
    try:
        return check_links(db, workspace_id, column_ids), None
    except ApiError as exc:
        missing = [uuid.UUID(i) for i in (exc.details or {}).get("missing", [])]
        if not missing:
            return [], exc.message
        layers = column_layers(db, workspace_id, missing)
        gone = [i for i in missing if i not in layers]
        if gone:
            return [], f"Column {gone[0]} doesn't exist or was deleted."
        return [], f"Column {missing[0]} isn't in Core or Mart (it's in {layers[missing[0]]})."


def _name(column: SchemaColumn) -> str:
    return f"{column.table_name}.{column.name}"


@dataclass(frozen=True)
class _Columns:
    """The Core and Mart columns some suggestions link, read once (two queries) so every
    suggestion is checked in memory."""

    found: dict[uuid.UUID, SchemaColumn]
    higher: dict[uuid.UUID, str]
    """The Mart column that reads each Core one (``mart_columns_reading``)."""

    @classmethod
    def read(
        cls, db: Session, workspace_id: uuid.UUID, rows: Sequence[KpiLinkSuggestionRecord]
    ) -> _Columns:
        ids = {uuid.UUID(c) for row in rows for c in row.columns}
        found = {c.id: c for c in describe_columns(db, workspace_id, ids)}
        core = [c.id for c in found.values() if c.layer == "core"]
        return cls(found, mart_columns_reading(db, core) if core else {})


def _out_of_date(
    row: KpiLinkSuggestionRecord, kpi: KpiRecord | None, columns: _Columns
) -> str | None:
    """Why a waiting suggestion no longer applies, or ``None``: the list and accept share it.
    Its KPI left the KPIs tab, or a column it links is gone from Core and Mart, was renamed,
    or breaks the highest-Layer rule (as ``check_links`` would refuse it)."""
    if kpi is None or kpi.review_state not in CATALOG_STATES:
        return NOT_IN_TAB
    names = row.column_names or {}
    linked: list[SchemaColumn] = []
    for i in map(uuid.UUID, row.columns):
        was = names.get(str(i))
        column = columns.found.get(i)
        if column is None:
            return f"Column {was or i} was deleted or is no longer in Core or Mart."
        if was is not None and _name(column) != was:
            return f"Column {was} was renamed to {_name(column)}."
        linked.append(column)
    return higher_layer_problem(linked, columns.higher)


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
        live or accepted one (404 otherwise). Without: every live or accepted KPI that has no
        links and no mark, or whose links or mark were saved against an older DW Schema; a
        waiting suggestion does not exclude (at most ``MAX_AUTO_LINK_KPIS``)."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        query = sa.select(KpiRecord).where(
            KpiRecord.workspace_id == workspace_id, KpiRecord.review_state.in_(CATALOG_STATES)
        )
        if kpi_id is not None:
            query = query.where(KpiRecord.id == kpi_id)
        with Session(self._engine) as db:
            schema = read_schema(db, workspace_id)
            if kpi_id is None:
                current = schema_version(schema)
                unlinked = sa.and_(
                    KpiRecord.id.not_in(sa.select(KpiLinkRecord.kpi_id)),
                    KpiRecord.not_computable_at.is_(None),
                )
                # KPIs with no links and no mark first, so re-checks never crowd them out.
                query = (
                    query.where(
                        sa.or_(unlinked, KpiRecord.checked_fingerprint.is_distinct_from(current))
                    )
                    .order_by(sa.case((unlinked, 0), else_=1))
                    .limit(MAX_AUTO_LINK_KPIS)
                )
            records = list(db.scalars(query.order_by(KpiRecord.name, KpiRecord.id)))
            if kpi_id is not None and not records:
                raise ApiError(404, "not_found", "KPI not found.")
            return AutoLinkTargets(
                [_view(r) for r in records],
                schema,
                read_staging_tables(db, workspace_id),
            )

    def store(
        self,
        user: User,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
        answers: list[AutoLinkAnswer],
    ) -> StoredSuggestions:
        """Keep the valid answers as waiting suggestions, one per KPI, replacing earlier
        ones. An answer is skipped, with the reason, for a KPI that is not in the KPIs tab, for
        columns ``check_links`` refuses (the whole answer), and for neither columns nor a
        note. An answer that matches
        the KPI's current links stores nothing (``unchanged``). A can't-compute
        answer keeps only real Staging table names; with none left its reason is
        ``not_in_sources``."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        linked = cannot = unchanged = 0
        skipped: list[tuple[uuid.UUID, str]] = []
        now = self._clock()
        with Session(self._engine) as db, db.begin():
            version = schema_version(read_schema(db, workspace_id))
            staging = read_staging_tables(db, workspace_id)
            for answer in answers:
                record = db.get(KpiRecord, answer.kpi_id)
                if (
                    record is None
                    or record.workspace_id != workspace_id
                    or record.review_state not in CATALOG_STATES
                ):
                    skipped.append((answer.kpi_id, NOT_IN_TAB))
                    continue
                note = redact_text((answer.cannot_compute or "").strip())
                note = note[:NOT_COMPUTABLE_NOTE_MAX_LENGTH].strip()
                described: list[SchemaColumn] = []
                if answer.columns:
                    described, problem = _column_problem(db, workspace_id, list(answer.columns))
                    if problem is not None:
                        skipped.append((record.id, problem))
                        continue
                elif not note:
                    skipped.append((record.id, "The answer has neither columns nor a note."))
                    continue
                columns = [c.id for c in described]
                reason = None
                tables: list[str] = []
                if not columns:
                    named = [t for t in dict.fromkeys(answer.staging_tables) if t in staging]
                    redesign = answer.reason == "needs_redesign" and named
                    reason = "needs_redesign" if redesign else "not_in_sources"
                    tables = named if redesign else []
                db.execute(
                    sa.delete(KpiLinkSuggestionRecord).where(
                        KpiLinkSuggestionRecord.kpi_id == record.id
                    )
                )
                # Checked against this schema: not asked again until it changes.
                record.checked_fingerprint = version
                if columns and set(columns) == set(link_ids(db, record.id)):
                    unchanged += 1  # the links still fit
                    continue
                db.add(
                    KpiLinkSuggestionRecord(
                        kpi_id=record.id,
                        workspace_id=workspace_id,
                        columns=[str(c) for c in columns],
                        column_names={str(c.id): _name(c) for c in described},
                        cannot_compute_note=None if columns else note,
                        cannot_compute_reason=reason,
                        staging_tables=tables,
                        job_id=job_id,
                        schema_version=version,
                        created_at=now,
                    )
                )
                if columns:
                    linked += 1
                else:
                    cannot += 1
        return StoredSuggestions(linked, cannot, skipped, unchanged)

    def waiting(self, user: User, workspace_id: uuid.UUID) -> list[LinkSuggestion]:
        """The waiting suggestions (owners and editors), by KPI name; out of date ones
        included, with the reason (a KPI no longer in the KPIs tab too)."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        with Session(self._engine) as db:
            rows = db.execute(
                sa.select(KpiLinkSuggestionRecord, KpiRecord)
                .join(KpiRecord, KpiRecord.id == KpiLinkSuggestionRecord.kpi_id)
                .where(KpiLinkSuggestionRecord.workspace_id == workspace_id)
                .order_by(sa.func.lower(KpiRecord.name), KpiRecord.id)
            ).all()
            checked = _Columns.read(db, workspace_id, [s for s, _ in rows])
            described = checked.found
            current_links = described_many(db, workspace_id, [k.id for _, k in rows])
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
                        suggestion.cannot_compute_reason,
                        list(suggestion.staging_tables or []),
                        [_link_view(c) for c in current_links.get(kpi.id, [])],
                        _out_of_date(suggestion, kpi, checked),
                        suggestion.created_at,
                    )
                )
            return result

    def accept(
        self, user: User, workspace_id: uuid.UUID, kpi_id: uuid.UUID, *, version: int
    ) -> None:
        """Save the suggestion as ``PUT .../links`` would (links, or the not-computable mark
        with its note) and delete it. 404 without a suggestion; 409 ``suggestion_stale`` when
        it is out of date (as the list shows it); 409 ``version_conflict`` for a stale KPI
        ``version``."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        with Session(self._engine) as db:
            row = db.get(KpiLinkSuggestionRecord, kpi_id)
            if row is None or row.workspace_id != workspace_id:
                raise _no_suggestion()
            read = (list(row.columns), row.cannot_compute_note, row.cannot_compute_reason)
            tables = list(row.staging_tables or [])

        def check(db: Session, kpi: KpiRecord) -> None:
            """Out of date, re-checked with the KPI and the suggestion locked in the save's
            transaction, so nothing changes between the check and the write."""
            locked = db.get(KpiLinkSuggestionRecord, kpi_id, with_for_update=True)
            if locked is None:
                raise _no_suggestion()
            now = (list(locked.columns), locked.cannot_compute_note, locked.cannot_compute_reason)
            stale = (
                "A newer Auto-link run replaced it."
                if now != read
                else _out_of_date(locked, kpi, _Columns.read(db, workspace_id, [locked]))
            )
            if stale is not None:
                raise ApiError(
                    409,
                    "suggestion_stale",
                    f"{stale} Reject this suggestion, or run Auto-link again.",
                )

        columns = [uuid.UUID(c) for c in read[0]]
        self._kpis.set_links(
            user,
            workspace_id,
            kpi_id,
            version=version,
            dw_column_ids=columns,
            not_computable=not columns,
            not_computable_note=read[1],
            not_computable_reason=read[2] or "not_in_sources",
            not_computable_tables=tables,
            check=check,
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
        KPIs: out of date ones and ones that no longer save are skipped (and stay)."""
        accepted = skipped = 0
        for suggestion in self.waiting(user, workspace_id):
            if source_system_id is not None and suggestion.source_system_id != source_system_id:
                continue
            if suggestion.out_of_date is not None:  # checked by the read already
                skipped += 1
                continue
            try:
                self.accept(user, workspace_id, suggestion.kpi_id, version=suggestion.version)
                accepted += 1
            except ApiError:
                skipped += 1
        return AcceptedAll(accepted, skipped)

    def reject(self, user: User, workspace_id: uuid.UUID, kpi_id: uuid.UUID) -> None:
        """Delete the suggestion (audited); an out of date one too. 404 without one."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        with Session(self._engine) as db, db.begin():
            row = db.get(KpiLinkSuggestionRecord, kpi_id)
            if row is None or row.workspace_id != workspace_id:
                raise _no_suggestion()
            old = {
                "columns": row.columns,
                "cannot_compute_note": row.cannot_compute_note,
                "cannot_compute_reason": row.cannot_compute_reason,
            }
            # A linked or marked KPI was re-asked against this schema: rejecting keeps it as it
            # is, and the next Auto-link all asks again only after the schema changes once more.
            kpi = db.get(KpiRecord, kpi_id)
            if kpi is not None:
                kpi.checked_fingerprint = row.schema_version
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
