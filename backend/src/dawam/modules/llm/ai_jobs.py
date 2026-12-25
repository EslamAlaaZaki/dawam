"""The admin explorer of background AI (#631): the model calls DAWAM made outside the assistant,
one row per background job and, since a search has no job, one per Workspace per day of
document searches (admins only).

Everything comes from the ``llm_usage`` rows the calls left (their feature, job, model, tokens,
duration and outcome) and from the job they were made for; no prompt or output is stored, so
none is shown. A background AI job is listed from the moment it is queued (#713), with no
calls until its first one ends, and stays listed if it ends without any.
A cost is the calls' tokens at their models' prices,
unknown (not zero) when a model has no price, the same rule as the assistant's run explorer.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from itertools import groupby
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.auth import User
from dawam.modules.jobs import Job
from dawam.modules.workspaces import INSTALLATION, Action, WorkspaceService, can
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError
from dawam.platform.pagination import DEFAULT_PAGE_SIZE, decode_cursor, encode_cursor

from .call_context import FEATURES, UNKNOWN_FEATURE
from .role_service import ModelPrice, RoleService, call_cost
from .tables import UsageRecord

FAILED_CALLS_LIMIT = 100
LISTED_FEATURES = (*(f for f in FEATURES if f != "assistant"), UNKNOWN_FEATURE)
"""The assistant's own calls are its runs, in the run explorer."""
JOB_STATUSES = ("completed", "partial", "failed", "running")
ACTIVE_JOB_STATUSES = ("queued", "running", "paused")
FAILED_JOB_STATUSES = ("failed", "cancelled")
SEARCH = "search"

JobLookup = Callable[[Collection[uuid.UUID]], Mapping[uuid.UUID, Job]]
UserLookup = Callable[[Iterable[uuid.UUID]], Mapping[uuid.UUID, User]]


@dataclass(frozen=True)
class AiCost:
    amount: Decimal
    currency: str


@dataclass(frozen=True)
class AiJobSummary:
    key: str
    """The job's id, or ``search:<workspace id>:<UTC day>`` for a day of searches."""
    feature: str
    target: str | None
    """What the job worked on (its title, with the number of tables when it names them)."""
    job_id: uuid.UUID | None
    workspace_id: uuid.UUID | None
    workspace_name: str | None
    started_by: str
    """The member's email, ``Scheduled`` for a job nobody started, or for searches the
    number of members who searched."""
    member_count: int | None
    started_at: datetime
    status: str
    """``running``, ``completed``, ``partial`` (some calls failed) or ``failed``."""
    error: str | None
    """Why the job failed, from the job itself; null for searches and jobs that did not fail."""
    calls: int
    failed_calls: int
    duration_ms: int
    input_tokens: int
    output_tokens: int
    cost: AiCost | None
    models: list[str]


@dataclass(frozen=True)
class AiJobTotals:
    jobs: int
    calls: int
    failed_calls: int
    input_tokens: int
    output_tokens: int
    cost: AiCost | None
    mixed_currencies: bool
    priced_jobs: int


@dataclass(frozen=True)
class AiJobPage:
    items: list[AiJobSummary]
    next_cursor: str | None
    totals: AiJobTotals | None


@dataclass(frozen=True)
class ModelCalls:
    role: str
    model_name: str
    calls: int
    failed_calls: int
    avg_latency_ms: int | None
    input_tokens: int
    output_tokens: int
    cost: AiCost | None


@dataclass(frozen=True)
class FailedCall:
    at: datetime
    error_code: str | None
    role: str
    model_name: str


@dataclass(frozen=True)
class AiJobDetail:
    summary: AiJobSummary
    models: list[ModelCalls]
    failed_calls: list[FailedCall]


@dataclass(frozen=True)
class _Key:
    job_id: uuid.UUID | None
    workspace_id: uuid.UUID | None
    day: date | None

    @classmethod
    def of(cls, job_id: uuid.UUID | None, workspace_id: uuid.UUID | None, day: date | None) -> _Key:
        """A job is its id alone; a day of searches is its Workspace and day."""
        return cls(job_id, None, None) if job_id is not None else cls(None, workspace_id, day)

    def text(self) -> str:
        if self.job_id is not None:
            return str(self.job_id)
        return f"{SEARCH}:{self.workspace_id or 'none'}:{self.day}"

    @classmethod
    def parse(cls, key: str) -> _Key | None:
        try:
            if not key.startswith(f"{SEARCH}:"):
                return cls(uuid.UUID(key), None, None)
            _, workspace, day = key.split(":")
            workspace_id = None if workspace == "none" else uuid.UUID(workspace)
            return cls(None, workspace_id, date.fromisoformat(day))
        except ValueError:
            return None


class AiJobExplorer:
    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        roles: RoleService,
        jobs: JobLookup,
        users: UserLookup,
        clock: Clock,
        job_features: Mapping[str, str],
        job_listing: Callable[[], sa.Subquery],
    ) -> None:
        self._engine = engine
        self._workspaces = workspaces
        self._roles = roles
        self._jobs = jobs
        self._users = users
        self._clock = clock
        self._job_listing = job_listing
        # the job types listed before (or without) a model call, and each one's feature
        self._job_features = {t: f for t, f in job_features.items() if f != "assistant"}

    def list_jobs(
        self,
        user: User,
        *,
        workspace_id: uuid.UUID | None = None,
        feature: str | None = None,
        status: str | None = None,
        started_from: datetime | None = None,
        started_to: datetime | None = None,
        cursor: str | None = None,
        limit: int = DEFAULT_PAGE_SIZE,
    ) -> AiJobPage:
        """Newest jobs and search days, with totals over all matches on the first page."""
        _require_admin(user)
        if feature is not None and feature not in LISTED_FEATURES:
            raise ApiError(422, "invalid_feature", "That is not a feature of background AI.")
        if status is not None and status not in JOB_STATUSES:
            raise ApiError(422, "invalid_status", "That is not a job status.")

        calls = _calls()
        listed = self._listing(calls, workspace_id, feature)
        query = sa.select(listed)
        if started_from is not None:
            query = query.where(listed.c.started >= started_from)
        if started_to is not None:
            query = query.where(listed.c.started < started_to)
        if status is not None:
            query = query.where(
                _job_status(listed.c.job_status, listed.c.calls, listed.c.failed) == status
            )
        matching = query.cte()
        key = matching.c.key.collate("C")
        page = (
            sa.select(matching.c.started, matching.c.key)
            .order_by(matching.c.started.desc(), key)
            .limit(limit + 1)
        )
        if cursor is not None:
            after_at, after_key = decode_cursor(cursor, 2)
            try:
                at = datetime.fromisoformat(after_at)
                parsed = _Key.parse(after_key)
                if at.tzinfo is None or parsed is None or parsed.text() != after_key:
                    raise ValueError
            except ValueError:
                raise ApiError(422, "invalid_cursor", "The cursor is not valid.") from None
            page = page.where(
                (matching.c.started < at) | ((matching.c.started == at) & (key > after_key))
            )
        prices = {p.model_name: p for p in self._roles.prices()}
        with Session(self._engine) as db:
            rows = db.execute(page).all()
            keys = []
            for _, k in rows[:limit]:
                parsed_key = _Key.parse(k)
                assert parsed_key is not None
                keys.append(parsed_key)
            items = [summary for summary, _ in self._read(db, keys, prices=prices)]
            totals = self._totals(db, matching, calls, prices) if cursor is None else None
        next_cursor = None
        if len(rows) > limit:
            last_at, last_key = rows[limit - 1]
            next_cursor = encode_cursor(last_at.isoformat(), last_key)
        return AiJobPage(items, next_cursor, totals)

    def _listing(
        self, calls: sa.Subquery, workspace_id: uuid.UUID | None, feature: str | None
    ) -> sa.Subquery:
        """Merge job IDs and search days with calls, and background jobs with none.

        Workspace/feature filters select the first matching call for ordering and date
        filters. Status and summary figures still use every call of the selected job.
        A callless job uses its own Workspace, type and creation time.
        """
        jobs = self._job_listing()
        first_call = sa.func.min(calls.c.created_at)
        call_filters = []
        if workspace_id is not None:
            call_filters.append(calls.c.workspace_id == workspace_id)
        if feature is not None:
            call_filters.append(calls.c.feature == feature)
        started = first_call.filter(*call_filters) if call_filters else first_call
        key = _group_key(calls)
        called = (
            sa.select(
                key.label("key"),
                started.label("started"),
                jobs.c.status.label("job_status"),
                sa.func.count().label("calls"),
                sa.func.count().filter(calls.c.status == "failed").label("failed"),
                sa.func.sum(calls.c.prompt_tokens).label("input_tokens"),
                sa.func.sum(calls.c.completion_tokens).label("output_tokens"),
            )
            .select_from(calls)
            .outerjoin(jobs, jobs.c.id == calls.c.job_id)
            .group_by(key, jobs.c.status)
            .having(started.is_not(None))
        )
        types = [t for t, f in self._job_features.items() if feature is None or f == feature]
        callless = sa.select(
            sa.cast(jobs.c.id, sa.Text),
            jobs.c.created_at,
            jobs.c.status,
            sa.literal(0),
            sa.literal(0),
            sa.literal(0),
            sa.literal(0),
        ).where(
            jobs.c.type.in_(types),
            ~sa.select(UsageRecord.job_id).where(UsageRecord.job_id == jobs.c.id).exists(),
        )
        if workspace_id is not None:
            callless = callless.where(jobs.c.workspace_id == workspace_id)
        return called.union_all(callless).subquery()

    @staticmethod
    def _totals(
        db: Session, matching: sa.CTE, calls: sa.Subquery, prices: Mapping[str, ModelPrice]
    ) -> AiJobTotals:
        jobs, call_count, failed, prompt, completion = db.execute(
            sa.select(
                sa.func.count(),
                sa.func.coalesce(sa.func.sum(matching.c.calls), 0),
                sa.func.coalesce(sa.func.sum(matching.c.failed), 0),
                sa.func.coalesce(sa.func.sum(matching.c.input_tokens), 0),
                sa.func.coalesce(sa.func.sum(matching.c.output_tokens), 0),
            ).select_from(matching)
        ).one()
        amounts: dict[str, Decimal] = {}
        priced_jobs = 0
        if prices and call_count:
            # Match the detail's grouping before pricing cached tokens. A row is priced
            # only when all of its model groups are priced in the same currency.
            key = _group_key(calls)
            groups = db.execute(
                sa.select(
                    matching.c.key,
                    calls.c.model_name,
                    sa.func.sum(calls.c.prompt_tokens).label("prompt"),
                    sa.func.sum(calls.c.completion_tokens).label("completion"),
                    sa.func.sum(calls.c.cache_read_tokens).label("cache_read"),
                )
                .select_from(calls)
                .join(matching, matching.c.key == key)
                .group_by(matching.c.key, calls.c.feature, calls.c.role, calls.c.model_name)
                .order_by(matching.c.key)
                .execution_options(yield_per=500)
            )
            for _, rows in groupby(groups, key=lambda r: r.key):
                cost = _total([_usage_cost(r, prices.get(r.model_name)) for r in rows])
                if cost is not None:
                    priced_jobs += 1
                    amounts[cost.currency] = amounts.get(cost.currency, Decimal(0)) + cost.amount
        cost = None
        if len(amounts) == 1:
            ((currency, amount),) = amounts.items()
            cost = AiCost(amount, currency)
        return AiJobTotals(
            jobs,
            int(call_count),
            int(failed),
            int(prompt),
            int(completion),
            cost,
            len(amounts) > 1,
            priced_jobs,
        )

    def get_job(self, user: User, key: str) -> AiJobDetail:
        """The job (or day of searches) with its calls per role and model and its failed
        calls; a background AI job without calls has none; 404 for anything else that made
        no model call."""
        _require_admin(user)
        parsed = _Key.parse(key)
        if parsed is None:
            raise ApiError(404, "not_found", "No model call was made for that job.")
        with Session(self._engine) as db:
            found = self._read(db, [parsed])
            if not found:
                raise ApiError(404, "not_found", "No model call was made for that job.")
            [(summary, models)] = found
            calls = _calls()
            failed = db.execute(
                sa.select(calls)
                .where(_matching([parsed], calls), calls.c.status == "failed")
                .order_by(calls.c.created_at, calls.c.id)
                .limit(FAILED_CALLS_LIMIT)
            ).all()
        return AiJobDetail(
            summary,
            models,
            [FailedCall(r.created_at, r.error_code, r.role, r.model_name) for r in failed],
        )

    def _read(
        self, db: Session, keys: list[_Key], *, prices: Mapping[str, ModelPrice] | None = None
    ) -> list[tuple[AiJobSummary, list[ModelCalls]]]:
        """Each key's summary and calls per role and model, in the order of ``keys``; a key
        without calls is left out unless it is a background AI job."""
        if not keys:
            return []
        calls = _calls()
        group = (calls.c.job_id, calls.c.group_workspace_id, calls.c.day)
        rows = db.execute(
            sa.select(
                *group,
                calls.c.feature,
                calls.c.role,
                calls.c.model_name,
                sa.func.count().label("calls"),
                sa.func.count().filter(calls.c.status == "failed").label("failed"),
                sa.func.sum(calls.c.prompt_tokens).label("prompt"),
                sa.func.sum(calls.c.completion_tokens).label("completion"),
                sa.func.sum(calls.c.cache_read_tokens).label("cache_read"),
                sa.func.avg(calls.c.duration_ms).label("latency"),
                sa.func.coalesce(sa.func.sum(calls.c.duration_ms), 0).label("duration"),
                sa.func.min(calls.c.created_at).label("started"),
            )
            .where(_matching(keys, calls))
            .group_by(*group, calls.c.feature, calls.c.role, calls.c.model_name)
        ).all()
        members = {
            _Key.of(r.job_id, r.group_workspace_id, r.day): r.members
            for r in db.execute(
                sa.select(*group, sa.func.count(sa.distinct(calls.c.user_id)).label("members"))
                .where(_matching(keys, calls))
                .group_by(*group)
            )
        }
        by_key: dict[_Key, list[Any]] = {}
        for row in rows:
            by_key.setdefault(_Key.of(row.job_id, row.group_workspace_id, row.day), []).append(row)
        jobs = self._jobs({k.job_id for k in keys if k.job_id is not None})
        if prices is None:
            prices = {p.model_name: p for p in self._roles.prices()}
        starters = {job.id: _starter_ids(job) for job in jobs.values()}
        users = self._users({user_id for ids in starters.values() for user_id in ids})
        started_by = {
            job_id: next((users[i].email for i in ids if i in users), "Scheduled")
            for job_id, ids in starters.items()
        }
        workspace_ids = {k.workspace_id for k in by_key} | {j.workspace_id for j in jobs.values()}
        names = self._workspaces.names_by_id(w for w in workspace_ids if w is not None)
        out = []
        for key in keys:
            job = jobs.get(key.job_id) if key.job_id is not None else None
            if key not in by_key and (job is None or job.type not in self._job_features):
                continue
            models = [_model_calls(r, prices.get(r.model_name)) for r in by_key.get(key, [])]
            models.sort(key=lambda m: (-m.calls, m.role, m.model_name))
            summary = self._summary(
                key, job, by_key.get(key, []), models, members.get(key, 0), names, started_by
            )
            out.append((summary, models))
        return out

    def _summary(
        self,
        key: _Key,
        job: Job | None,
        rows: list[Any],
        models: list[ModelCalls],
        members: int,
        names: Mapping[uuid.UUID, str],
        starters: Mapping[uuid.UUID, str],
    ) -> AiJobSummary:
        calls = sum(r.calls for r in rows)
        failed = sum(r.failed for r in rows)
        first_call = min((r.started for r in rows), default=None)
        workspace_id = job.workspace_id if job is not None else key.workspace_id
        if job is not None and job.started_at is not None:
            ended = job.finished_at or self._clock()
            duration = round((ended - job.started_at) / timedelta(milliseconds=1))
        else:
            duration = int(sum(r.duration for r in rows))
        if first_call is None and job is not None:
            first_call = job.created_at
        started_at = (job.started_at if job is not None else None) or first_call
        assert started_at is not None  # _read includes a row only when it has calls or a job.
        if key.job_id is None:
            started_by = f"{members} member" + ("" if members == 1 else "s")
        else:
            started_by = starters.get(key.job_id, "Scheduled")
        return AiJobSummary(
            key=key.text(),
            feature=(
                max(rows, key=lambda r: r.calls).feature
                if rows
                else self._job_features.get(job.type if job else "", UNKNOWN_FEATURE)
            ),
            target=_target(job),
            job_id=key.job_id,
            workspace_id=workspace_id,
            workspace_name=names.get(workspace_id) if workspace_id else None,
            started_by=started_by,
            member_count=members if key.job_id is None else None,
            started_at=started_at,
            status=_status(job, calls, failed),
            error=job.error if job is not None else None,
            calls=calls,
            failed_calls=failed,
            duration_ms=max(duration, 0),
            input_tokens=int(sum(r.prompt for r in rows)),
            output_tokens=int(sum(r.completion for r in rows)),
            cost=_total([m.cost for m in models]),
            models=list(dict.fromkeys(m.model_name for m in models)),
        )


def _require_admin(user: User) -> None:
    if not can(user, Action.VIEW_ASSISTANT_RUNS, INSTALLATION):
        raise ApiError(403, "forbidden", "Only admins can do this.")


def _calls() -> sa.Subquery:
    """The calls the explorer lists: a background job's (not the assistant's, which are its
    runs) and searches', each with its UTC ``day`` when it has no job."""
    day = sa.cast(sa.func.timezone(sa.literal_column("'UTC'"), UsageRecord.created_at), sa.Date)
    return (
        sa.select(
            *UsageRecord.__table__.c,
            sa.case((UsageRecord.job_id.is_(None), day), else_=sa.null()).label("day"),
            # a job is one row whatever Workspace its calls name; searches are one per Workspace
            sa.case(
                (UsageRecord.job_id.is_(None), UsageRecord.workspace_id), else_=sa.null()
            ).label("group_workspace_id"),
        )
        .where(
            sa.or_(
                UsageRecord.job_id.is_not(None) & (UsageRecord.feature != "assistant"),
                UsageRecord.job_id.is_(None) & (UsageRecord.feature == SEARCH),
            )
        )
        .subquery()
    )


def _group_key(calls: sa.Subquery) -> sa.ColumnElement[str]:
    """The same key as ``_Key.text()``; ascending sorts jobs before searches at a tie."""
    return sa.func.coalesce(
        sa.cast(calls.c.job_id, sa.Text),
        sa.func.concat(
            "search:",
            sa.func.coalesce(sa.cast(calls.c.group_workspace_id, sa.Text), "none"),
            ":",
            sa.func.to_char(calls.c.day, "YYYY-MM-DD"),
        ),
    )


def _matching(keys: Iterable[_Key], calls: sa.Subquery) -> sa.ColumnElement[bool]:
    """The calls of ``keys``."""
    keys = list(keys)
    conditions: list[sa.ColumnElement[bool]] = []
    job_ids = [k.job_id for k in keys if k.job_id is not None]
    if job_ids:
        conditions.append(calls.c.job_id.in_(job_ids))
    for k in keys:
        if k.job_id is not None or k.day is None:
            continue
        start = datetime.combine(k.day, time(), tzinfo=UTC)
        workspace = (
            calls.c.workspace_id.is_(None)
            if k.workspace_id is None
            else calls.c.workspace_id == k.workspace_id
        )
        conditions.append(
            sa.and_(
                calls.c.job_id.is_(None),
                workspace,
                calls.c.created_at >= start,
                calls.c.created_at < start + timedelta(days=1),
            )
        )
    return sa.or_(*conditions) if conditions else sa.false()


def _usage_cost(row: Any, price: ModelPrice | None) -> AiCost | None:
    return (
        AiCost(call_cost(price, row.prompt, row.completion, row.cache_read), price.currency)
        if price is not None
        else None
    )


def _model_calls(row: Any, price: ModelPrice | None) -> ModelCalls:
    return ModelCalls(
        role=row.role,
        model_name=row.model_name,
        calls=row.calls,
        failed_calls=row.failed,
        avg_latency_ms=round(row.latency) if row.latency is not None else None,
        input_tokens=int(row.prompt),
        output_tokens=int(row.completion),
        cost=_usage_cost(row, price),
    )


def _total(costs: list[AiCost | None]) -> AiCost | None:
    """The sum, unknown when a model has no price (or the prices are in different currencies)."""
    if not costs or any(c is None for c in costs):
        return None
    currencies = {c.currency for c in costs if c is not None}
    if len(currencies) != 1:
        return None
    return AiCost(sum((c.amount for c in costs if c is not None), Decimal(0)), currencies.pop())


def _status(job: Job | None, calls: int, failed: int) -> str:
    if job is not None and job.status in ACTIVE_JOB_STATUSES:
        return "running"
    if job is not None and job.status in FAILED_JOB_STATUSES:
        return "failed"
    if failed == 0:
        return "completed"
    return "failed" if failed == calls else "partial"


def _job_status(
    status: sa.ColumnElement[str], calls: sa.ColumnElement[int], failed: sa.ColumnElement[int]
) -> sa.ColumnElement[str]:
    """The listing form of ``_status``, applied before the cursor and page limit."""
    return sa.case(
        (status.in_(ACTIVE_JOB_STATUSES), "running"),
        (status.in_(FAILED_JOB_STATUSES), "failed"),
        (failed == 0, "completed"),
        (failed == calls, "failed"),
        else_="partial",
    )


def _target(job: Job | None) -> str | None:
    if job is None:
        return None
    tables = (job.params or {}).get("table_ids")
    if isinstance(tables, list) and tables:
        return f"{job.title} · {len(tables)} table" + ("" if len(tables) == 1 else "s")
    return job.title


def _param_id(job: Job, name: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(str((job.params or {})[name]))
    except (KeyError, ValueError):
        return None


def _starter_ids(job: Job) -> list[uuid.UUID]:
    """The creator first, then the members the job names in its params."""
    candidates = [job.created_by, _param_id(job, "user_id"), _param_id(job, "requested_by")]
    return [user_id for user_id in candidates if user_id is not None]
