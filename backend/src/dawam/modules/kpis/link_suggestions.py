"""Auto-link suggestions: what the AI suggests a KPI links to, waiting for a decision (spec
§6.13).

The Auto-link job (the assistant module) asks the AI, per KPI, for the DW columns to link
with the Formula SQL that reads them, for what the model lacks to compute it, or to keep what
the KPI has; ``store`` validates each answer like a save would (``check_links``, the
highest-Layer rule; the SQL must parse, read only Core and Mart columns and read exactly the
linked ones) and keeps what changes something, one suggestion per KPI, replacing the KPI's
earlier one (#706's case table). Nothing about the KPI changes until a user accepts it (the
same save as ``PUT .../links``, links and SQL together, or #695's not-computable mark), edits
it (the Edit links form saves it) or rejects it. An answer it can't keep is skipped with the
reason, for the job's Skipped list; SQL that fails its checks is skipped too, while the links
are kept. Waiting suggestions are re-checked on every read: one whose KPI left the KPIs tab,
whose Formula SQL changed, or whose column was deleted, renamed or no longer links
(``check_links``), is out of date with the reason, and can only be rejected (accepting it is
409 ``suggestion_stale``).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from types import EllipsisType

import sqlalchemy as sa
import sqlglot
from sqlalchemy.orm import Session
from sqlglot import exp
from sqlglot.errors import SqlglotError

from dawam.modules.audit import record_audit
from dawam.modules.auth import User
from dawam.modules.warehouse import (
    SQL_DIALECTS,
    DwSchema,
    SchemaColumn,
    column_layers,
    describe_columns,
    read_schema,
    read_staging_tables,
)
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError
from dawam.platform.pii_validators import redact_text

from .links import check_links, described_many, link_ids, schema_version, validate_formula
from .service import Kpi, KpiLink, KpiService, _clean_sql, _link_view, _view
from .suggestions import formula_columns
from .tables import (
    CATALOG_STATES,
    NOT_COMPUTABLE_NOTE_MAX_LENGTH,
    KpiLinkRecord,
    KpiLinkSuggestionRecord,
    KpiRecord,
)

SCOPES = ("all", "unlinked", "without_sql")
"""Which KPIs a run reads, without a ``kpi_id``: every live or accepted one, those with no
links and no mark, or linked ones with no Formula SQL."""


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
    formula_sql: str | None = None
    """One SELECT that computes the KPI from the ``columns``; ignored without them."""
    keep: bool = False
    """The KPI's current value looks good: its links and SQL, or its mark."""


@dataclass(frozen=True)
class AutoLinkTargets:
    kpis: list[Kpi]
    schema: DwSchema | None
    staging: dict[str, tuple[str, ...]] = field(default_factory=dict)
    """The Staging tables with their column names."""
    links: dict[uuid.UUID, list[str]] = field(default_factory=dict)
    """Each linked KPI's columns now, as ``table.column``."""
    measures: set[uuid.UUID] = field(default_factory=set)
    """The KPIs that link at least one measure now."""


@dataclass(frozen=True)
class StoredSuggestions:
    linked: int
    cannot_compute: int
    skipped: list[tuple[uuid.UUID, str]] = field(default_factory=list)
    """Each answer not kept: its KPI and the reason."""
    unchanged: int = 0
    """Answers that change nothing about the KPI: nothing is stored."""
    outcomes: dict[uuid.UUID, str] = field(default_factory=dict)
    """Each KPI whose answer was kept: ``linked``, ``cannot_compute`` or ``unchanged``."""
    without_sql: set[uuid.UUID] = field(default_factory=set)
    """KPIs answered with links whose SQL was missing or failed (also skipped)."""
    answered: set[uuid.UUID] = field(default_factory=set)
    """KPIs whose answer got past the column checks: their SQL state is this answer's."""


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
    formula_sql: str | None
    """The Formula SQL to save with the links; ``None`` keeps the KPI's own."""
    current_formula_sql: str | None
    """The KPI's Formula SQL now."""
    sql_fix_needed: bool
    """New links without SQL, while the KPI's own Formula SQL doesn't read exactly them: it
    needs updating after accepting, so Accept all leaves it."""
    out_of_date: str | None
    """Why it no longer applies, re-checked on read; ``None`` while it does."""
    created_at: datetime


@dataclass(frozen=True)
class AcceptedAll:
    accepted: int
    skipped: int
    """Out of date ones, and ones whose KPI changed since."""
    needs_sql_fix: int = 0
    """Ones whose KPI's Formula SQL reads other columns (``sql_fix_needed``): they stay."""


def _no_suggestion() -> ApiError:
    return ApiError(404, "not_found", "There is no Auto-link suggestion for this KPI.")


NOT_IN_TAB = "The KPI isn't in the KPIs tab."
NO_SQL = "No Formula SQL drafted."
SQL_CHANGED = "The KPI's Formula SQL changed since this was suggested."
KEPT_WITHOUT_LINKS = "Kept the current value, but the KPI has no links."
KEPT_WITHOUT_SQL = "Kept the current value, but the KPI has no Formula SQL."
DROPS_MEASURES = "The suggestion drops every measure the KPI links."


def same_sql(a: str | None, b: str | None) -> bool:
    """The same SQL text, ignoring spaces and letter case."""

    def plain(sql: str | None) -> str:
        return re.sub(r"\s+", "", sql or "").lower()

    return plain(a) == plain(b)


def _bind_parameter(schema: DwSchema | None, sql: str) -> str | None:
    """The first bind parameter the SQL uses (``:name``, ``?``, ``@p``, ``$1``), or ``None``;
    text inside string literals is not one, nor a system variable (``@@ROWCOUNT``)."""
    dialect = SQL_DIALECTS.get(schema.platform) if schema is not None else None
    try:
        trees = sqlglot.parse(sql, read=dialect)
    except SqlglotError:
        return None  # validate_formula says why
    for tree in trees:
        for found in tree.find_all(exp.Placeholder, exp.Parameter) if tree is not None else ():
            text = found.sql(dialect=dialect)
            inside = found.parent
            if text.startswith("@@") or (
                isinstance(inside, exp.Parameter) and inside.sql(dialect=dialect).startswith("@@")
            ):
                continue  # a system variable
            return text
    return None


def _sql_problem(schema: DwSchema | None, sql: str, columns: Sequence[SchemaColumn]) -> str | None:
    """Why a suggested Formula SQL can't be kept, or ``None``: it must be one SELECT that
    parses in the target platform's dialect, runs as written (no bind parameter), reads only
    Core and Mart columns, and reads exactly the ``columns`` linked with it."""
    left_out = "The Formula SQL was left out"
    try:
        validate_formula(schema, sql)
    except ApiError as exc:
        return f"{left_out}: {exc.message}"
    parameter = _bind_parameter(schema, sql)
    if parameter is not None:
        return (
            f"{left_out}: it uses the bind parameter {parameter}; write SQL that runs as "
            "written, grouping by the date key instead of filtering on a parameter."
        )
    read = formula_columns(schema, sql) if schema is not None else None
    if read is None:
        return f"{left_out}: it reads a table or column that isn't in Core or Mart."
    names = {c.id: _name(c) for t in schema.tables for c in t.columns} if schema else {}
    linked = {c.id for c in columns}
    extra = sorted(names.get(i, str(i)) for i in read - linked)
    missing = sorted(names.get(i, str(i)) for i in linked - read)
    if extra:
        return f"{left_out}: it reads {', '.join(extra)}, which aren't linked."
    if missing:
        return f"{left_out}: it doesn't read the linked {', '.join(missing)}."
    return None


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
    """The Core and Mart columns some suggestions link, read once so every suggestion is
    checked in memory."""

    found: dict[uuid.UUID, SchemaColumn]

    @classmethod
    def read(
        cls, db: Session, workspace_id: uuid.UUID, rows: Sequence[KpiLinkSuggestionRecord]
    ) -> _Columns:
        ids = {uuid.UUID(c) for row in rows for c in row.columns}
        return cls({c.id: c for c in describe_columns(db, workspace_id, ids)})


def _sql_fix_needed(schema: DwSchema | None, row: KpiLinkSuggestionRecord, kpi: KpiRecord) -> bool:
    """Row 15 of #706's case table: new links with no SQL, while the KPI's Formula SQL does
    not read exactly them."""
    if not row.columns or row.formula_sql is not None or not kpi.formula_sql:
        return False
    read = formula_columns(schema, kpi.formula_sql) if schema is not None else None
    return read != {uuid.UUID(c) for c in row.columns}


def _out_of_date(
    row: KpiLinkSuggestionRecord, kpi: KpiRecord | None, columns: _Columns
) -> str | None:
    """Why a waiting suggestion no longer applies, or ``None``: the list and accept share it.
    Its KPI left the KPIs tab, its Formula SQL changed since the run, or a column it links is
    gone from Core and Mart or was renamed."""
    if kpi is None or kpi.review_state not in CATALOG_STATES:
        return NOT_IN_TAB
    if not same_sql(kpi.formula_sql, row.kpi_formula_sql):
        return SQL_CHANGED
    names = row.column_names or {}
    for i in map(uuid.UUID, row.columns):
        was = names.get(str(i))
        column = columns.found.get(i)
        if column is None:
            return f"Column {was or i} was deleted or is no longer in Core or Mart."
        if was is not None and _name(column) != was:
            return f"Column {was} was renamed to {_name(column)}."
    return None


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
        self,
        user: User,
        workspace_id: uuid.UUID,
        scope: str = "all",
        kpi_id: uuid.UUID | None = None,
    ) -> AutoLinkTargets:
        """The KPIs an Auto-link job reads, and the DW Schema. One ``kpi_id``: that KPI, any
        live or accepted one (404 otherwise). Without, by ``scope``: ``all`` every live or
        accepted KPI, ``unlinked`` those with no links and no mark, ``without_sql`` linked ones
        with no Formula SQL. No cap: the job works in batches; a waiting suggestion does not
        exclude."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        query = sa.select(KpiRecord).where(
            KpiRecord.workspace_id == workspace_id, KpiRecord.review_state.in_(CATALOG_STATES)
        )
        linked = KpiRecord.id.in_(sa.select(KpiLinkRecord.kpi_id))
        if kpi_id is not None:
            query = query.where(KpiRecord.id == kpi_id)
        elif scope == "unlinked":
            query = query.where(~linked, KpiRecord.not_computable_at.is_(None))
        elif scope == "without_sql":
            query = query.where(linked, KpiRecord.formula_sql.is_(None))
        elif scope != "all":
            raise ApiError(422, "invalid_scope", f"Unknown Auto-link scope: {scope}.")
        with Session(self._engine) as db:
            schema = read_schema(db, workspace_id)
            records = list(db.scalars(query.order_by(KpiRecord.name, KpiRecord.id)))
            if kpi_id is not None and not records:
                raise ApiError(404, "not_found", "KPI not found.")
            current = described_many(db, workspace_id, [r.id for r in records])
            return AutoLinkTargets(
                [_view(r) for r in records],
                schema,
                read_staging_tables(db, workspace_id),
                {kpi: [_name(c) for c in cols] for kpi, cols in current.items()},
                {kpi for kpi, cols in current.items() if any(c.role == "measure" for c in cols)},
            )

    def store(
        self,
        user: User,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
        answers: list[AutoLinkAnswer],
        kpi_sql: Mapping[uuid.UUID, str | None] | None = None,
        kpi_measures: Collection[uuid.UUID] | None = None,
    ) -> StoredSuggestions:
        """Keep the answers that change something as waiting suggestions, one per KPI,
        replacing earlier ones (#706's case table). An answer is skipped, with the reason, for
        a KPI that is not in the KPIs tab, for columns ``check_links`` refuses (the whole
        answer), for neither columns nor a note, and for a ``keep`` on a KPI that lacks links
        or Formula SQL (and has no mark). SQL that fails ``_sql_problem`` is skipped while the
        links are kept; SQL the same as the KPI's (``same_sql``) is no change. An answer that
        changes nothing stores nothing and removes the KPI's waiting suggestion
        (``unchanged``): a ``keep``, the current links with no new SQL, a can't-compute answer
        for a linked KPI, or the same reason as the KPI's mark. A can't-compute answer keeps
        only real Staging table names; with none left its reason is ``not_in_sources``.
        ``kpi_sql`` is each KPI's Formula SQL when the job started (what the AI saw): it is
        compared and stored, so an edit made meanwhile makes the suggestion out of date;
        without it the KPI's SQL now is used. A KPI that links a measure (``kpi_measures``: the
        KPIs that did when the job started, else the links now) is skipped, with
        ``DROPS_MEASURES``, for links with no measure (#714); a KPI with no measure may get any
        links."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        outcomes: dict[uuid.UUID, str] = {}
        without_sql: set[uuid.UUID] = set()
        answered: set[uuid.UUID] = set()
        skipped: list[tuple[uuid.UUID, str]] = []
        now = self._clock()
        with Session(self._engine) as db, db.begin():
            schema = read_schema(db, workspace_id)
            version = schema_version(schema)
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
                current = set(link_ids(db, record.id))
                marked = record.not_computable_at is not None
                had_sql = (
                    kpi_sql[record.id]
                    if kpi_sql is not None and record.id in kpi_sql
                    else record.formula_sql
                )
                if answer.keep and not answer.columns:
                    if not current and not marked:
                        skipped.append((record.id, KEPT_WITHOUT_LINKS))
                        continue
                    if current and had_sql is None:
                        skipped.append((record.id, KEPT_WITHOUT_SQL))
                        continue
                    self._drop_waiting(db, record.id)
                    answered.add(record.id)
                    outcomes[record.id] = "unchanged"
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
                if (
                    described
                    and not any(c.role == "measure" for c in described)
                    and (
                        record.id in kpi_measures
                        if kpi_measures is not None
                        else any(
                            c.role == "measure" for c in describe_columns(db, workspace_id, current)
                        )
                    )
                ):
                    skipped.append((record.id, DROPS_MEASURES))
                    continue
                columns = [c.id for c in described]
                reason = None
                tables: list[str] = []
                sql: str | None = None
                answered.add(record.id)
                if columns:
                    try:
                        sql = _clean_sql(redact_text(answer.formula_sql or ""))
                    except ApiError as exc:
                        sql = None
                        skipped.append((record.id, f"The Formula SQL was left out: {exc.message}"))
                    else:
                        if sql is None:  # links need their SQL: sent back like failed SQL
                            skipped.append((record.id, NO_SQL))
                    if sql is not None:
                        problem = _sql_problem(schema, sql, described)
                        if problem is not None:
                            skipped.append((record.id, problem))
                            sql = None
                    if skipped and skipped[-1][0] == record.id:
                        without_sql.add(record.id)
                    if sql is not None and same_sql(sql, had_sql):
                        sql = None  # the KPI's own SQL: no change
                else:
                    named = [t for t in dict.fromkeys(answer.staging_tables) if t in staging]
                    redesign = answer.reason == "needs_redesign" and named
                    reason = "needs_redesign" if redesign else "not_in_sources"
                    tables = named if redesign else []
                self._drop_waiting(db, record.id)
                if columns and set(columns) == current and sql is None:
                    if record.id not in without_sql:  # else counted as skipped only
                        outcomes[record.id] = "unchanged"  # the links still fit, no new SQL
                    continue
                if not columns and (current or (marked and reason == record.not_computable_reason)):
                    outcomes[record.id] = "unchanged"  # the links or the mark stay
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
                        formula_sql=sql,
                        kpi_formula_sql=had_sql,
                        job_id=job_id,
                        schema_version=version,
                        created_at=now,
                    )
                )
                outcomes[record.id] = "linked" if columns else "cannot_compute"
        counts = list(outcomes.values())
        return StoredSuggestions(
            counts.count("linked"),
            counts.count("cannot_compute"),
            skipped,
            counts.count("unchanged"),
            outcomes,
            without_sql,
            answered,
        )

    @staticmethod
    def _drop_waiting(db: Session, kpi_id: uuid.UUID) -> None:
        db.execute(
            sa.delete(KpiLinkSuggestionRecord).where(KpiLinkSuggestionRecord.kpi_id == kpi_id)
        )
        db.flush()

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
            schema = read_schema(db, workspace_id) if rows else None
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
                        suggestion.formula_sql,
                        kpi.formula_sql,
                        _sql_fix_needed(schema, suggestion, kpi),
                        _out_of_date(suggestion, kpi, checked),
                        suggestion.created_at,
                    )
                )
            return result

    def accept(
        self, user: User, workspace_id: uuid.UUID, kpi_id: uuid.UUID, *, version: int
    ) -> None:
        """Save the suggestion as ``PUT .../links`` would (links with its Formula SQL, if it
        has one, in the same transaction, or the not-computable mark with its note) and delete
        it. 404 without a suggestion; 409 ``suggestion_stale`` when
        it is out of date (as the list shows it); 409 ``version_conflict`` for a stale KPI
        ``version``."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        with Session(self._engine) as db:
            row = db.get(KpiLinkSuggestionRecord, kpi_id)
            if row is None or row.workspace_id != workspace_id:
                raise _no_suggestion()
            read = (
                list(row.columns),
                row.cannot_compute_note,
                row.cannot_compute_reason,
                row.formula_sql,
            )
            tables = list(row.staging_tables or [])

        def check(db: Session, kpi: KpiRecord) -> None:
            """Out of date, re-checked with the KPI and the suggestion locked in the save's
            transaction, so nothing changes between the check and the write."""
            locked = db.get(KpiLinkSuggestionRecord, kpi_id, with_for_update=True)
            if locked is None:
                raise _no_suggestion()
            now = (
                list(locked.columns),
                locked.cannot_compute_note,
                locked.cannot_compute_reason,
                locked.formula_sql,
            )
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
        sql: str | EllipsisType | None = read[3] if read[3] is not None else ...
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
            formula_sql=sql,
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
        KPIs: out of date ones and ones that no longer save are skipped (and stay), and so are
        ones whose KPI's Formula SQL needs a fix (``sql_fix_needed``), counted apart."""
        accepted = skipped = fix = 0
        for suggestion in self.waiting(user, workspace_id):
            if source_system_id is not None and suggestion.source_system_id != source_system_id:
                continue
            if suggestion.out_of_date is not None:  # checked by the read already
                skipped += 1
                continue
            if suggestion.sql_fix_needed:
                fix += 1
                continue
            try:
                self.accept(user, workspace_id, suggestion.kpi_id, version=suggestion.version)
                accepted += 1
            except ApiError:
                skipped += 1
        return AcceptedAll(accepted, skipped, fix)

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
                "formula_sql": row.formula_sql,
            }
            # Nothing is remembered: the next run may suggest it again.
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
