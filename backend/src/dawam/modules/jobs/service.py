"""Background jobs: a Postgres-backed queue (``SELECT ... FOR UPDATE SKIP LOCKED``).

``JobService.submit`` stores a ``queued`` job; the worker process claims jobs with
``claim_next`` and runs them with ``execute``. In tests the runner is inline, so
``submit`` runs the job before it returns.

A handler is ``handler(params, ctx)``: it reports ``ctx.progress(percent)`` and
``ctx.log(line)`` and should call ``ctx.raise_if_cancelled()`` between steps. Returning
means the job succeeded; raising fails it with the exception's text as the reason. A
handler that stops itself (e.g. superseded by a newer job) raises
``JobCancelledError(reason)``: the job ends ``cancelled`` with that reason.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Protocol

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.audit import ambient_via, record_audit
from dawam.modules.auth import User
from dawam.modules.notifications import NotificationService
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError
from dawam.platform.pagination import DEFAULT_PAGE_SIZE, decode_cursor, encode_cursor
from dawam.platform.pii_validators import redact_text

from .tables import (
    ERROR_MAX_LENGTH,
    LOG_MAX_LENGTH,
    TITLE_MAX_LENGTH,
    TYPE_MAX_LENGTH,
    JobRecord,
)

logger = logging.getLogger("dawam.jobs")

STALE_AFTER = timedelta(seconds=60)
"""A running job whose worker has not reported for this long lost its worker."""
WORKER_LOST = "The worker running this job stopped before it finished."
MAX_ATTEMPTS = 3
"""Runs of a checkpointed job whose worker keeps dying before it is failed."""
RESUMING = "The worker running this job stopped; it will resume from its last checkpoint."

ACTIVE = ("queued", "running", "paused")
"""Not ended yet; a ``paused`` job waits for its creator's answer and can be cancelled."""
ANSWER_MAX_LENGTH = 4000

PRIORITY_LOW = 0
"""Bulk background work (re-indexing): runs when nothing more urgent is waiting."""
PRIORITY_NORMAL = 50
PRIORITY_CHAT = 100
"""Started from a chat: somebody is waiting for it, so it jumps the queue."""


class UnknownJobTypeError(LookupError):
    pass


class JobCancelledError(Exception):
    """Raised by ``JobContext.raise_if_cancelled``; ends the handler quietly. Raised by a
    handler of a job nobody cancelled, it ends the job ``cancelled`` with its text as the
    reason."""


class JobPausedError(Exception):
    """Raised by a handler that needs the member's answer to go on. It has saved a
    checkpoint first; the job becomes ``paused`` showing ``question``, and the answer queues
    it again: the handler then finds the answer under ``"answer"`` in ``ctx.checkpoint``."""

    def __init__(self, question: str) -> None:
        super().__init__(question)
        self.question = question


class JobContext(Protocol):
    @property
    def job_id(self) -> uuid.UUID:
        """The running job (e.g. to record which job produced something)."""
        ...

    def progress(self, percent: int) -> None:
        """Report how far along the job is (0-100); also tells the queue it is alive."""
        ...

    def log(self, message: str) -> None:
        """Append a line to the job's log."""
        ...

    @property
    def cancelled(self) -> bool:
        """Whether somebody cancelled the job (or its Workspace was archived)."""
        ...

    def raise_if_cancelled(self) -> None: ...

    @property
    def checkpoint(self) -> dict[str, Any] | None:
        """The state saved by ``save_checkpoint`` before the worker running the job died;
        ``None`` on a fresh run."""
        ...

    def save_checkpoint(self, state: Mapping[str, Any]) -> None:
        """Save JSON ``state`` to resume from: a job with a checkpoint whose worker dies is
        queued again (up to ``MAX_ATTEMPTS`` runs) instead of failed. A ``plan`` list in the
        state is also shown with the job."""
        ...

    def set_result(self, result: Mapping[str, Any]) -> None:
        """Report the job's outcome as small JSON (e.g. counts), kept after it ends."""
        ...


JobHandler = Callable[[Mapping[str, Any], JobContext], None]


class JobRunner(Protocol):
    """The handlers by job type, and whether ``submit`` runs a job right away."""

    inline: bool

    def register(self, job_type: str, handler: JobHandler) -> None:
        """Make ``handler`` run jobs of ``job_type``. Called once per type at startup."""
        ...

    def handler(self, job_type: str) -> JobHandler:
        """The handler of ``job_type``; ``UnknownJobTypeError`` if none is registered."""
        ...

    def on_queue(self, job_type: str, check: QueueCheck) -> None:
        """Register a check run before a new job is queued or a paused job resumes."""
        ...

    def check_queue(self, db: Session, workspace_id: uuid.UUID, job_type: str) -> str | None:
        """Run the type's queue check and return the reason to skip the job, if any."""
        ...

    def on_abandoned(self, job_type: str, hook: AbandonedHook) -> None:
        """Register what runs when a job of ``job_type`` is cancelled or lost."""
        ...

    def abandoned(self, job_type: str) -> AbandonedHook | None:
        """The hook of ``job_type``, if any."""
        ...

    def on_finished(self, job_type: str, hook: FinishedHook) -> None:
        """Register where a job's end notification links and how success is worded."""
        ...

    def finished(self, job_type: str) -> FinishedHook | None:
        """The hook of ``job_type``, if any."""
        ...


AbandonedHook = Callable[[Session, Mapping[str, Any], str], None]
"""``hook(db, params, reason)``: a job of the type ended without its handler finishing
(cancelled before or while it ran, or its worker was lost), in ``db``'s transaction."""

QueueCheck = Callable[[Session, uuid.UUID], str | None]


@dataclass(frozen=True)
class FinishedNotice:
    """The destination for success or failure, with optional wording for success."""

    ref_type: str
    ref_id: uuid.UUID
    message: str | None = None


FinishedHook = Callable[["Job"], FinishedNotice | None]
"""``hook(job)``: the job's notification (with its submitted params available), or
``None`` for the default."""


class _Handlers:
    inline = False

    def __init__(self) -> None:
        self._handlers: dict[str, JobHandler] = {}
        self._queue_checks: dict[str, QueueCheck] = {}
        self._abandoned: dict[str, AbandonedHook] = {}
        self._finished: dict[str, FinishedHook] = {}

    def on_finished(self, job_type: str, hook: FinishedHook) -> None:
        """Let a module link its jobs' end notifications. The first hook for a type stays."""
        self._finished.setdefault(job_type, hook)

    def finished(self, job_type: str) -> FinishedHook | None:
        return self._finished.get(job_type)

    def on_abandoned(self, job_type: str, hook: AbandonedHook) -> None:
        """Tell a module when its jobs of ``job_type`` are cancelled or lost. The first
        hook for a type stays (tests build several apps on one runner)."""
        self._abandoned.setdefault(job_type, hook)

    def abandoned(self, job_type: str) -> AbandonedHook | None:
        return self._abandoned.get(job_type)

    def on_queue(self, job_type: str, check: QueueCheck) -> None:
        self._queue_checks.setdefault(job_type, check)

    def check_queue(self, db: Session, workspace_id: uuid.UUID, job_type: str) -> str | None:
        check = self._queue_checks.get(job_type)
        return check(db, workspace_id) if check is not None else None

    def register(self, job_type: str, handler: JobHandler) -> None:
        if job_type in self._handlers:
            raise ValueError(f"a handler for job type {job_type!r} is already registered")
        if len(job_type) > TYPE_MAX_LENGTH:
            raise ValueError(f"job type {job_type!r} is longer than {TYPE_MAX_LENGTH} characters")
        self._handlers[job_type] = handler

    def handler(self, job_type: str) -> JobHandler:
        try:
            return self._handlers[job_type]
        except KeyError:
            raise UnknownJobTypeError(job_type) from None


class InlineJobRunner(_Handlers):
    """Runs each job in the submitting thread, before ``submit`` returns (tests)."""

    inline = True


class QueuedJobRunner(_Handlers):
    """Leaves jobs ``queued`` for the worker process to claim."""

    inline = False


@dataclass(frozen=True)
class Job:
    id: uuid.UUID
    workspace_id: uuid.UUID
    type: str
    """What the job does (spec §7), e.g. ``profile`` or ``export``."""
    title: str
    status: str
    """``queued``, ``running``, ``paused`` (waiting for its creator's answer), ``succeeded``,
    ``failed`` or ``cancelled``."""
    priority: int
    """Higher runs first; ties run oldest first."""
    progress: int
    log: str
    error: str | None
    created_by: uuid.UUID | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    plan: list[dict[str, Any]] | None = None
    """The handler's todo list (a ``plan`` list in its checkpoint), if it keeps one."""
    attempts: int = 0
    """How many times a worker has claimed it; a worker's writes count only while the job's
    attempt is still the one it claimed (a resumed job is another worker's now)."""
    question: str | None = None
    """What a ``paused`` job asks its creator."""
    result: dict[str, Any] | None = None
    """The outcome the handler reported (``JobContext.set_result``), if any."""
    params: dict[str, Any] | None = None
    """What it was submitted with, for internal readers and finish hooks."""


@dataclass(frozen=True)
class JobPage:
    items: list[Job]
    next_cursor: str | None


def _view(record: JobRecord) -> Job:
    return Job(
        id=record.id,
        workspace_id=record.workspace_id,
        type=record.type,
        title=record.title,
        status=record.status,
        priority=record.priority,
        progress=record.progress,
        log=record.log,
        error=record.error,
        created_by=record.created_by,
        created_at=record.created_at,
        started_at=record.started_at,
        finished_at=record.finished_at,
        attempts=record.attempts,
        question=_question(record),
        plan=record.plan,
        result=record.result,
    )


def _question(record: JobRecord) -> str | None:
    if record.status != "paused" or not record.checkpoint:
        return None
    question = record.checkpoint.get("question")
    return question if isinstance(question, str) else None


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "Job not found.")


class _Context:
    def __init__(self, service: JobService, job_id: uuid.UUID, attempt: int) -> None:
        self._service = service
        self._job_id = job_id
        self._attempt = attempt

    @property
    def job_id(self) -> uuid.UUID:
        return self._job_id

    def progress(self, percent: int) -> None:
        self._service._update(self._job_id, self._attempt, progress=max(0, min(100, int(percent))))

    def log(self, message: str) -> None:
        self._service._append_log(self._job_id, self._attempt, message)

    @property
    def cancelled(self) -> bool:
        """Also true once another worker took the job over (this one was thought lost)."""
        with Session(self._service._engine) as db:
            row = db.execute(
                sa.select(JobRecord.status, JobRecord.attempts).where(JobRecord.id == self._job_id)
            ).first()
        return row is None or tuple(row) != ("running", self._attempt)

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise JobCancelledError

    @property
    def checkpoint(self) -> dict[str, Any] | None:
        with Session(self._service._engine) as db:
            return db.scalar(sa.select(JobRecord.checkpoint).where(JobRecord.id == self._job_id))

    def save_checkpoint(self, state: Mapping[str, Any]) -> None:
        values: dict[str, Any] = {"checkpoint": dict(state)}
        if isinstance(state.get("plan"), list):
            values["plan"] = state["plan"]
        self._service._update(self._job_id, self._attempt, **values)

    def set_result(self, result: Mapping[str, Any]) -> None:
        self._service._update(self._job_id, self._attempt, result=dict(result))


AUDIT_NAMES = {"assistant_task": "Assistant task"}
"""The name a job type's audit entries use instead of the job's title, for a type whose
title may hold a member's request text."""


def _audit_job(
    db: Session,
    record: JobRecord,
    action: str,
    actor_id: uuid.UUID | None,
    via: str,
    at: datetime,
    *,
    new: dict[str, Any] | None = None,
) -> None:
    """Audit a job started or cancelled: a plain action, named by its title."""
    record_audit(
        db,
        workspace_id=record.workspace_id,
        actor_id=actor_id,
        action=action,
        entity_type="job",
        entity_id=record.id,
        object_name=AUDIT_NAMES.get(record.type, record.title),
        old=None,
        new=new,
        at=at,
        via=via,
    )


class JobService:
    def __init__(
        self,
        engine: sa.Engine,
        *,
        runner: JobRunner,
        clock: Clock,
        stale_after: timedelta = STALE_AFTER,
    ) -> None:
        self._engine = engine
        self._runner = runner
        self._clock = clock
        self._stale_after = stale_after
        self._notifications = NotificationService(engine, clock=clock)

    # -- for other modules ---------------------------------------------------------

    def submit(
        self,
        workspace_id: uuid.UUID,
        job_type: str,
        params: Mapping[str, Any],
        *,
        title: str,
        created_by: uuid.UUID | None,
        priority: int = PRIORITY_NORMAL,
        db: Session | None = None,
    ) -> Job:
        """Queue a job of ``job_type`` in the Workspace and return it. The caller has
        authorized ``created_by`` already. ``params`` is JSON the handler gets back.
        ``UnknownJobTypeError`` if no handler is registered for ``job_type``.

        Given ``db``, the job is queued in the caller's transaction: it exists (and the
        worker can see it) only if that transaction commits. Without ``db`` it is queued
        in its own. With the inline runner (tests) the job runs once it is committed, so
        without ``db`` it has finished when this returns; the returned ``Job`` is as it
        stood then. A queue check may mark it succeeded with a skip reason in the log, so
        the caller gets a terminal job with the usual id without calling its handler."""
        self._runner.handler(job_type)
        record = JobRecord(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            type=job_type,
            title=title.strip()[:TITLE_MAX_LENGTH] or job_type,
            params=dict(params),
            status="queued",
            priority=priority,
            progress=0,
            log="",
            created_by=created_by,
            created_at=self._clock(),
        )
        job_id = record.id
        via = "system" if created_by is None else ambient_via()
        if db is not None:
            self._store_submission(db, record, via)
            if self._runner.inline and record.status == "queued":
                sa.event.listen(db, "after_commit", lambda _: self._run_inline(job_id), once=True)
            return _view(record)
        with Session(self._engine) as own, own.begin():
            self._store_submission(own, record, via)
        self._run_inline(job_id)
        return self._load_view(job_id)

    def _store_submission(self, db: Session, record: JobRecord, via: str) -> None:
        skipped = self._runner.check_queue(db, record.workspace_id, record.type)
        if skipped is not None:
            record.status = "succeeded"
            record.progress = 100
            record.finished_at = record.created_at
            record.log = f"{record.created_at.isoformat()} {skipped}\n"
        db.add(record)
        db.flush()
        _audit_job(db, record, "start", record.created_by, via, record.created_at)

    def by_ids(self, job_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, Job]:
        """The jobs with these ids, with their params (an unknown id is left out). The caller
        has authorized already."""
        if not job_ids:
            return {}
        with Session(self._engine) as db:
            records = db.scalars(sa.select(JobRecord).where(JobRecord.id.in_(list(job_ids))))
            return {r.id: replace(_view(r), params=r.params) for r in records}

    def paused(self, workspace_id: uuid.UUID, job_type: str) -> list[Job]:
        """The Workspace's jobs of ``job_type`` waiting for a member's answer, with their params
        (the caller authorizes)."""
        query = sa.select(JobRecord).where(
            JobRecord.workspace_id == workspace_id,
            JobRecord.type == job_type,
            JobRecord.status == "paused",
        )
        with Session(self._engine) as db:
            return [replace(_view(r), params=r.params) for r in db.scalars(query)]

    def of_types(
        self,
        job_types: Collection[str],
        *,
        workspace_id: uuid.UUID | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        limit: int,
        offset: int = 0,
    ) -> list[tuple[uuid.UUID, datetime]]:
        """The ids and creation times of the jobs of these types, newest first (the caller
        authorizes)."""
        query = (
            sa.select(JobRecord.id, JobRecord.created_at)
            .where(JobRecord.type.in_(list(job_types)))
            .order_by(JobRecord.created_at.desc(), JobRecord.id)
            .limit(limit)
            .offset(offset)
        )
        if workspace_id is not None:
            query = query.where(JobRecord.workspace_id == workspace_id)
        if created_from is not None:
            query = query.where(JobRecord.created_at >= created_from)
        if created_to is not None:
            query = query.where(JobRecord.created_at < created_to)
        with Session(self._engine) as db:
            return [(job_id, created) for job_id, created in db.execute(query)]

    def latest(
        self,
        workspace_id: uuid.UUID,
        job_type: str,
        params: Mapping[str, Any],
        *,
        db: Session | None = None,
        active: bool = False,
    ) -> Job | None:
        """The Workspace's newest job of ``job_type`` whose params contain ``params`` (e.g.
        one Source System's), or ``None``; in ``db``'s transaction when given. With
        ``active``, only a job that has not ended counts. The caller has authorized already."""
        query = (
            sa.select(JobRecord)
            .where(
                JobRecord.workspace_id == workspace_id,
                JobRecord.type == job_type,
                JobRecord.params.contains(dict(params)),
            )
            .order_by(JobRecord.created_at.desc(), JobRecord.id.desc())
            .limit(1)
        )
        if active:
            query = query.where(JobRecord.status.in_(ACTIVE))
        if db is not None:
            record = db.scalars(query).first()
            return _view(record) if record is not None else None
        with Session(self._engine) as own:
            record = own.scalars(query).first()
            return _view(record) if record is not None else None

    @staticmethod
    def count_for_workspace(
        db: Session,
        workspace_id: uuid.UUID,
        *,
        job_types: Collection[str],
        statuses: Collection[str],
    ) -> int:
        """Count jobs of these types and statuses in the caller's transaction."""
        return (
            db.scalar(
                sa.select(sa.func.count())
                .select_from(JobRecord)
                .where(
                    JobRecord.workspace_id == workspace_id,
                    JobRecord.type.in_(job_types),
                    JobRecord.status.in_(statuses),
                )
            )
            or 0
        )

    def cancel_for_workspace(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        at: datetime,
        actor_id: uuid.UUID | None,
        *,
        job_types: Collection[str] | None = None,
        statuses: Collection[str] = ACTIVE,
        cause: str = "workspace_archived",
    ) -> None:
        """Cancel active jobs in the caller's transaction, optionally limited to selected
        types and statuses. Each is audited. A running handler notices at its next
        ``raise_if_cancelled``."""
        query = sa.select(JobRecord).where(
            JobRecord.workspace_id == workspace_id, JobRecord.status.in_(statuses)
        )
        if job_types is not None:
            query = query.where(JobRecord.type.in_(job_types))
        for record in db.scalars(query.with_for_update()).all():
            record.status = "cancelled"
            record.finished_at = at
            record.checkpoint = None
            self._abandon(db, record, "The job was cancelled.")
            _audit_job(db, record, "cancel", actor_id, "user", at, new={"cause": cause})

    # -- for users -----------------------------------------------------------------

    def get(self, user: User, job_id: uuid.UUID) -> Job:
        """Open a job: any member of its Workspace; 404 for everyone else."""
        with Session(self._engine) as db:
            record = self._record(db, job_id)
            self._workspaces().authorize(user, Action.VIEW_WORKSPACE, record.workspace_id)
            return _view(record)

    def list(
        self,
        user: User,
        workspace_id: uuid.UUID,
        *,
        limit: int = DEFAULT_PAGE_SIZE,
        cursor: str | None = None,
        status: str | None = None,
        job_type: str | None = None,
        since: datetime | None = None,
        created_by: uuid.UUID | None = None,
    ) -> JobPage:
        """The Workspace's jobs, newest first, for any member; optionally only those with
        this ``status`` or ``job_type``, created at or after ``since``, or by ``created_by``."""
        self._workspaces().authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        query = (
            sa.select(JobRecord)
            .where(JobRecord.workspace_id == workspace_id)
            .order_by(JobRecord.created_at.desc(), JobRecord.id.desc())
            .limit(limit + 1)
        )
        if cursor is not None:
            after_at, after_id = decode_cursor(cursor, 2)
            try:
                key = (datetime.fromisoformat(after_at), uuid.UUID(after_id))
            except ValueError:
                raise ApiError(422, "invalid_cursor", "The cursor is not valid.") from None
            query = query.where(sa.tuple_(JobRecord.created_at, JobRecord.id) < sa.tuple_(*key))
        if status is not None:
            query = query.where(JobRecord.status == status)
        if job_type is not None:
            query = query.where(JobRecord.type == job_type)
        if since is not None:
            query = query.where(JobRecord.created_at >= since)
        if created_by is not None:
            query = query.where(JobRecord.created_by == created_by)
        with Session(self._engine) as db:
            records = list(db.scalars(query))
        last = records[limit - 1] if len(records) > limit else None
        next_cursor = encode_cursor(last.created_at.isoformat(), str(last.id)) if last else None
        return JobPage(items=[_view(r) for r in records[:limit]], next_cursor=next_cursor)

    def cancel(self, user: User, job_id: uuid.UUID) -> Job:
        """Cancel a queued or running job: its creator may, and so may an owner of its
        Workspace. 409 ``job_finished`` if it has ended already."""
        # Authorize first (who started a job and where never change), then lock the row,
        # so nobody without the right to cancel ever holds the lock.
        with Session(self._engine) as db:
            record = self._record(db, job_id)
            workspace_id, created_by = record.workspace_id, record.created_by
        action = Action.CANCEL_OWN_JOB if created_by == user.id else Action.CANCEL_ANY_JOB
        self._workspaces().authorize(user, action, workspace_id)
        with Session(self._engine) as db, db.begin():
            record = self._record(db, job_id, lock=True)
            if record.status not in ACTIVE:
                raise ApiError(409, "job_finished", f"This job has already {record.status}.", {})
            record.status = "cancelled"
            record.finished_at = self._clock()
            record.checkpoint = None
            self._abandon(db, record, "The job was cancelled.")
            _audit_job(db, record, "cancel", user.id, ambient_via(), record.finished_at)
            db.flush()
            return _view(record)

    def answer(self, user: User, job_id: uuid.UUID, answer: str) -> Job:
        """Answer the question a paused job asked: it is queued again and resumes with the
        answer. Only the member who started the job may (403 ``not_job_creator``).
        409 ``job_not_paused``, 422 ``invalid_answer``."""
        with Session(self._engine) as db:
            record = self._record(db, job_id)
            workspace_id, created_by, job_type = record.workspace_id, record.created_by, record.type
        self._workspaces().authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        if created_by != user.id:
            raise ApiError(
                403, "not_job_creator", "Only the member who started a job can answer it."
            )
        answer = answer.strip()
        if not answer or len(answer) > ANSWER_MAX_LENGTH:
            raise ApiError(
                422,
                "invalid_answer",
                f"An answer must have 1 to {ANSWER_MAX_LENGTH} characters.",
                {"field": "answer"},
            )
        with Session(self._engine) as db, db.begin():
            skipped = self._runner.check_queue(db, workspace_id, job_type)
            if skipped is not None:
                raise ApiError(409, "job_cannot_resume", skipped)
            record = self._record(db, job_id, lock=True)
            if record.status != "paused":
                raise ApiError(409, "job_not_paused", "This job is not waiting for an answer.", {})
            record.checkpoint = {
                **{k: v for k, v in (record.checkpoint or {}).items() if k != "question"},
                "answer": redact_text(answer),
            }
            record.status = "queued"
            record.heartbeat_at = None
            line = f"{self._clock().isoformat()} Answered by the member.\n"
            record.log = (record.log + line)[-LOG_MAX_LENGTH:]
            db.flush()
            view = _view(record)
        self._run_inline(job_id)
        return self._load_view(job_id) if self._runner.inline else view

    # -- for the worker --------------------------------------------------------------

    def claim_next(self) -> Job | None:
        """Take the highest-priority queued job, oldest first among equals
        (``FOR UPDATE SKIP LOCKED``, so workers never take the same one) and mark it running;
        ``None`` if there is none."""
        return self._claim(None)

    def execute(self, job: Job) -> None:
        """Run a claimed job's handler and record how it ended. A job cancelled meanwhile
        keeps its ``cancelled`` status; one whose handler cancelled itself ends ``cancelled``
        with the handler's reason."""
        ctx = _Context(self, job.id, job.attempts)
        with Session(self._engine) as db:
            params = db.scalar(sa.select(JobRecord.params).where(JobRecord.id == job.id)) or {}
        try:
            self._runner.handler(job.type)(params, ctx)
        except JobCancelledError as stopped:
            self._finish(job.id, job.attempts, "cancelled", str(stopped) or None)
        except JobPausedError as paused:
            self._pause(job.id, job.attempts, paused.question)
        except UnknownJobTypeError:
            self._finish(
                job.id, job.attempts, "failed", f"No handler is registered for {job.type!r} jobs."
            )
        except Exception as exc:  # a handler may fail in any way; the job records it
            logger.exception("job failed", extra={"job_id": str(job.id), "job_type": job.type})
            self._finish(job.id, job.attempts, "failed", str(exc) or type(exc).__name__)
        else:
            self._finish(job.id, job.attempts, "succeeded", None)

    def heartbeat(self, job_id: uuid.UUID, attempt: int | None = None) -> None:
        """Tell the queue the worker is still running ``job_id`` (its ``attempt``: ignored
        once the job was resumed by another worker)."""
        self._update(job_id, attempt)

    def fail_lost(self) -> int:
        """Deal with running jobs whose worker stopped reporting (it died or was restarted):
        one with a checkpoint is queued again to resume from it, until it has run
        ``MAX_ATTEMPTS`` times; the others are failed. Returns how many were lost."""
        now = self._clock()
        with Session(self._engine) as db, db.begin():
            lost = list(
                db.scalars(
                    sa.select(JobRecord)
                    .where(
                        JobRecord.status == "running",
                        JobRecord.heartbeat_at < now - self._stale_after,
                    )
                    .with_for_update(skip_locked=True)
                )
            )
            for record in lost:
                if record.checkpoint is not None and record.attempts < MAX_ATTEMPTS:
                    record.status = "queued"
                    record.heartbeat_at = None
                    record.log = (record.log + f"{now.isoformat()} {RESUMING}\n")[-LOG_MAX_LENGTH:]
                    continue
                self._end(db, record, "failed", WORKER_LOST, now)
                self._abandon(db, record, WORKER_LOST)
        return len(lost)

    # -- internals -------------------------------------------------------------------

    def _workspaces(self) -> WorkspaceService:
        return WorkspaceService(self._engine, clock=self._clock)

    def _record(self, db: Session, job_id: uuid.UUID, *, lock: bool = False) -> JobRecord:
        query = sa.select(JobRecord).where(JobRecord.id == job_id)
        if lock:
            query = query.with_for_update()
        record = db.scalars(query).first()
        if record is None:
            raise _not_found()
        return record

    def _run_inline(self, job_id: uuid.UUID) -> None:
        """With the inline runner, run a just-committed job now."""
        if self._runner.inline and (claimed := self._claim(job_id)) is not None:
            self.execute(claimed)

    def _load_view(self, job_id: uuid.UUID) -> Job:
        with Session(self._engine) as db:
            return _view(self._record(db, job_id))

    def _claim(self, job_id: uuid.UUID | None) -> Job | None:
        query = sa.select(JobRecord).where(JobRecord.status == "queued")
        if job_id is not None:
            query = query.where(JobRecord.id == job_id)
        query = query.order_by(JobRecord.priority.desc(), JobRecord.created_at, JobRecord.id).limit(
            1
        )
        with Session(self._engine) as db, db.begin():
            record = db.scalars(query.with_for_update(skip_locked=True)).first()
            if record is None:
                return None
            now = self._clock()
            record.status = "running"
            record.started_at = record.started_at or now
            record.heartbeat_at = now
            record.attempts += 1
            if record.checkpoint is None:  # a fresh run: no plan of an earlier one
                record.plan = None
            db.flush()
            return _view(record)

    @staticmethod
    def _running(job_id: uuid.UUID, attempt: int | None) -> list[sa.ColumnElement[bool]]:
        """The job, while it runs as ``attempt``: a superseded worker's writes match nothing."""
        where = [JobRecord.id == job_id, JobRecord.status == "running"]
        if attempt is not None:
            where.append(JobRecord.attempts == attempt)
        return where

    def _update(self, job_id: uuid.UUID, attempt: int | None, **values: Any) -> None:
        with Session(self._engine) as db, db.begin():
            db.execute(
                sa.update(JobRecord)
                .where(*self._running(job_id, attempt))
                .values(heartbeat_at=self._clock(), **values)
            )

    def _append_log(self, job_id: uuid.UUID, attempt: int | None, message: str) -> None:
        line = f"{self._clock().isoformat()} {message.rstrip()}\n"
        with Session(self._engine) as db, db.begin():
            db.execute(
                sa.update(JobRecord)
                .where(*self._running(job_id, attempt))
                .values(
                    heartbeat_at=self._clock(),
                    log=sa.func.right(JobRecord.log + line, LOG_MAX_LENGTH),
                )
            )

    def _finish(self, job_id: uuid.UUID, attempt: int, status: str, error: str | None) -> None:
        with Session(self._engine) as db, db.begin():
            record = self._record(db, job_id, lock=True)
            if record.status == "running" and record.attempts == attempt:
                self._end(db, record, status, error, self._clock())

    def _pause(self, job_id: uuid.UUID, attempt: int, question: str) -> None:
        """A running job waits for its creator's answer, keeping the checkpoint it saved."""
        with Session(self._engine) as db, db.begin():
            record = self._record(db, job_id, lock=True)
            if record.status != "running" or record.attempts != attempt:
                return
            record.status = "paused"
            record.heartbeat_at = None
            record.checkpoint = {
                **{k: v for k, v in (record.checkpoint or {}).items() if k != "answer"},
                "question": question[:ANSWER_MAX_LENGTH],
            }
            if record.created_by is not None:
                self._notifications.notify(
                    [record.created_by],
                    kind="job",
                    message=f'Job "{record.title}" needs your answer.',
                    workspace_id=record.workspace_id,
                    ref_type="assistant_job",
                    ref_id=record.id,
                    db=db,
                )

    def _abandon(self, db: Session, record: JobRecord, reason: str) -> None:
        hook = self._runner.abandoned(record.type)
        if hook is not None:
            hook(db, record.params, reason)

    def _end(
        self, db: Session, record: JobRecord, status: str, error: str | None, at: datetime
    ) -> None:
        """Mark a running job ``succeeded``, ``failed`` or (stopped by its own handler)
        ``cancelled``, and tell its creator unless it was cancelled."""
        record.status = status
        record.error = error[:ERROR_MAX_LENGTH] if error else None
        record.finished_at = at
        record.checkpoint = None
        if status == "succeeded":
            record.progress = 100
        if record.created_by is not None and status != "cancelled":
            message = (
                f'Job "{record.title}" finished.'
                if status == "succeeded"
                else f'Job "{record.title}" failed: {record.error}'
            )
            ref_type, ref_id = "job", record.id
            hook = self._runner.finished(record.type)
            notice = None
            if hook is not None:
                try:
                    notice = hook(replace(_view(record), params=record.params))
                except Exception:
                    logger.exception("finish notice of %s job %s failed", record.type, record.id)
            if notice is not None:
                ref_type, ref_id = notice.ref_type, notice.ref_id
                if status == "succeeded" and notice.message is not None:
                    message = notice.message
            self._notifications.notify(
                [record.created_by],
                kind="job",
                message=message,
                workspace_id=record.workspace_id,
                ref_type=ref_type,
                ref_id=ref_id,
                db=db,
            )
