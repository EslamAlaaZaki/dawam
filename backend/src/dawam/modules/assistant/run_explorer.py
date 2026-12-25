"""The admin run explorer: every Workspace's assistant runs, step by step (admins only).

A run stores its tool calls, token totals, duration, error and prompt version; the question and
answer are its two messages. Nothing here records more than the run did: the timeline is the
stored steps, the prompt and answer are redacted when shown, and the cost is the run's tokens at
the answering model's price (unknown, not zero, when the model has none).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session, aliased

from dawam.modules.auth import User
from dawam.modules.llm import ModelPrice, RoleService, WorkspaceAiService, call_cost
from dawam.modules.workspaces import INSTALLATION, Action, WorkspaceService, can
from dawam.platform.errors import ApiError
from dawam.platform.pagination import DEFAULT_PAGE_SIZE, decode_cursor, encode_cursor
from dawam.platform.pii_validators import redact_json, redact_text

from .tables import (
    ConversationRecord,
    MessageRecord,
    RunFeedbackRecord,
    RunRecord,
    RunToolResultRecord,
)

RUN_STATUSES = ("running", "completed", "tool_limit", "cancelled", "failed")
INCOMPLETE_STATUSES = ("tool_limit", "cancelled", "failed")


@dataclass(frozen=True)
class RunCost:
    amount: Decimal
    currency: str


@dataclass(frozen=True)
class RunSummary:
    id: uuid.UUID
    workspace_id: uuid.UUID
    workspace_name: str | None
    conversation_id: uuid.UUID
    member_id: uuid.UUID | None
    member_email: str | None
    status: str
    prompt_version: str | None
    model_name: str | None
    input_tokens: int
    output_tokens: int
    duration_ms: int
    cost: RunCost | None
    tool_call_count: int
    thumbs_up: int
    thumbs_down: int
    started_at: datetime


@dataclass(frozen=True)
class RunTotals:
    runs: int
    incomplete: int
    average_duration_ms: int | None
    cost: RunCost | None
    mixed_currencies: bool
    thumbs_up: int
    thumbs_down: int


@dataclass(frozen=True)
class RunPage:
    items: list[RunSummary]
    next_cursor: str | None
    totals: RunTotals | None


RESULT_ROW_LIMIT = 50
"""The most rows of a tabular tool result the explorer returns."""


@dataclass(frozen=True)
class StepResult:
    """What a tool call returned, redacted. ``stored`` is false for a run from before results
    were kept (every other field is then empty). A tabular result has ``columns``, the first
    ``RESULT_ROW_LIMIT`` ``rows`` and the total ``row_count``; any other has ``data`` (the JSON; or
    ``text`` when it is not JSON). ``sent_mode``: ``full`` or ``digest_over_cap``."""

    stored: bool
    columns: list[str] | None = None
    rows: list[list[Any]] | None = None
    row_count: int | None = None
    data: Any = None
    text: str | None = None
    token_size: int | None = None
    sent_mode: str | None = None


def _step_result(row: RunToolResultRecord | None) -> StepResult:
    if row is None:
        return StepResult(stored=False)
    base = {"stored": True, "token_size": row.token_size, "sent_mode": row.sent_mode}
    if row.columns is not None and row.rows is not None:
        return StepResult(
            columns=redact_json(row.columns),
            rows=redact_json(row.rows[:RESULT_ROW_LIMIT]),
            row_count=row.row_count,
            **base,
        )
    try:
        return StepResult(data=redact_json(json.loads(row.content)), **base)
    except ValueError:
        return StepResult(text=redact_text(row.content), **base)


@dataclass(frozen=True)
class RunStep:
    """``kind`` is ``model`` (the run's model calls, summed), ``tool`` or ``error``."""

    kind: str
    name: str
    status: str
    duration_ms: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost: RunCost | None = None
    prompt: str | None = None
    output: str | None = None
    arguments: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    tool_result: StepResult | None = None
    error_code: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class RunFeedbackEntry:
    member_email: str | None
    rating: str
    comment: str | None
    updated_at: datetime


@dataclass(frozen=True)
class RunDetail:
    summary: RunSummary
    finished_at: datetime | None
    timeline: list[RunStep]
    feedback: list[RunFeedbackEntry] = field(default_factory=list)


class RunExplorer:
    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        roles: RoleService,
        ai: WorkspaceAiService,
        users: Callable[[Iterable[uuid.UUID]], Mapping[uuid.UUID, User]],
    ) -> None:
        self._engine = engine
        self._workspaces = workspaces
        self._roles = roles
        self._ai = ai
        self._users = users

    def list_runs(
        self,
        user: User,
        *,
        workspace_id: uuid.UUID | None = None,
        member_id: uuid.UUID | None = None,
        status: str | None = None,
        started_from: datetime | None = None,
        started_to: datetime | None = None,
        cursor: str | None = None,
        limit: int = DEFAULT_PAGE_SIZE,
    ) -> RunPage:
        """An admin's newest matching runs, with totals on the first page."""
        _require_admin(user)
        if status is not None and status not in RUN_STATUSES:
            raise ApiError(422, "invalid_status", "That is not a run status.")
        question = aliased(MessageRecord)
        query = (
            sa.select(RunRecord, ConversationRecord.workspace_id, question.sender_user_id)
            .join(ConversationRecord, ConversationRecord.id == RunRecord.conversation_id)
            .join(question, question.id == RunRecord.user_message_id)
        )
        if workspace_id is not None:
            query = query.where(ConversationRecord.workspace_id == workspace_id)
        if member_id is not None:
            query = query.where(question.sender_user_id == member_id)
        if status is not None:
            query = query.where(RunRecord.status == status)
        if started_from is not None:
            query = query.where(RunRecord.started_at >= started_from)
        if started_to is not None:
            query = query.where(RunRecord.started_at < started_to)
        page_query = query.order_by(RunRecord.started_at.desc(), RunRecord.id).limit(limit + 1)
        if cursor is not None:
            after_at, after_id = decode_cursor(cursor, 2)
            try:
                at = datetime.fromisoformat(after_at)
                run_id = uuid.UUID(after_id)
                if at.tzinfo is None:
                    raise ValueError
            except ValueError:
                raise ApiError(422, "invalid_cursor", "The cursor is not valid.") from None
            page_query = page_query.where(
                (RunRecord.started_at < at)
                | ((RunRecord.started_at == at) & (RunRecord.id > run_id))
            )
        prices = {p.model_name: p for p in self._roles.prices()}
        with Session(self._engine) as db:
            rows = db.execute(page_query).all()
            page = [(run, workspace, sender) for run, workspace, sender in rows[:limit]]
            ids = [run.id for run, _, _ in page]
            votes = _votes(db, ids)
            answers = _answer_models(db, ids)
            totals = None
            if cursor is None:
                matching = query.with_only_columns(
                    RunRecord.id,
                    RunRecord.status,
                    RunRecord.duration_ms,
                    RunRecord.answer_message_id,
                    RunRecord.input_tokens,
                    RunRecord.output_tokens,
                ).cte()
                totals = self._totals(db, matching, prices)
        next_cursor = None
        if len(rows) > limit:
            last = page[-1][0]
            next_cursor = encode_cursor(last.started_at.isoformat(), str(last.id))
        return RunPage(self._summaries(page, votes, answers, prices), next_cursor, totals)

    def _totals(self, db: Session, runs: sa.CTE, prices: Mapping[str, ModelPrice]) -> RunTotals:
        count, incomplete, average = db.execute(
            sa.select(
                sa.func.count(),
                sa.func.count().filter(runs.c.status.in_(INCOMPLETE_STATUSES)),
                sa.func.round(sa.func.avg(runs.c.duration_ms).filter(runs.c.status != "running")),
            ).select_from(runs)
        ).one()
        up, down = db.execute(
            sa.select(
                sa.func.count().filter(RunFeedbackRecord.rating == "up"),
                sa.func.count().filter(RunFeedbackRecord.rating == "down"),
            )
            .select_from(runs)
            .join(RunFeedbackRecord, RunFeedbackRecord.run_id == runs.c.id)
        ).one()
        models = db.execute(
            sa.select(
                MessageRecord.model_id,
                sa.func.sum(runs.c.input_tokens),
                sa.func.sum(runs.c.output_tokens),
            )
            .select_from(runs)
            .join(MessageRecord, MessageRecord.id == runs.c.answer_message_id)
            .where(MessageRecord.model_id.is_not(None))
            .group_by(MessageRecord.model_id)
        ).all()
        names = self._ai.model_names(
            {model_id for model_id, *_ in models if model_id is not None}, db=db
        )
        costs: dict[str, Decimal] = {}
        for model_id, input_tokens, output_tokens in models:
            if model_id is None:
                continue
            if (price := prices.get(names.get(model_id, ""))) is not None:
                amount = call_cost(price, input_tokens, output_tokens, 0)
                costs[price.currency] = costs.get(price.currency, Decimal(0)) + amount
        cost = None
        if len(costs) == 1:
            ((currency, amount),) = costs.items()
            cost = RunCost(amount, currency)
        return RunTotals(
            count,
            incomplete,
            int(average) if average is not None else None,
            cost,
            len(costs) > 1,
            up,
            down,
        )

    def get_run(self, user: User, run_id: uuid.UUID) -> RunDetail:
        """The run with its timeline and every member's feedback; 404 if unknown."""
        _require_admin(user)
        question = aliased(MessageRecord)
        answer = aliased(MessageRecord)
        with Session(self._engine) as db:
            row = db.execute(
                sa.select(
                    RunRecord,
                    ConversationRecord.workspace_id,
                    question.sender_user_id,
                    question.content,
                    answer.content,
                )
                .join(ConversationRecord, ConversationRecord.id == RunRecord.conversation_id)
                .join(question, question.id == RunRecord.user_message_id)
                .outerjoin(answer, answer.id == RunRecord.answer_message_id)
                .where(RunRecord.id == run_id)
            ).first()
            if row is None:
                raise ApiError(404, "not_found", "That run does not exist.")
            run, workspace_id, sender, prompt, answer_text = row
            stored = {
                r.position: r
                for r in db.scalars(
                    sa.select(RunToolResultRecord).where(RunToolResultRecord.run_id == run_id)
                )
            }
            votes = _votes(db, [run.id])
            answers = _answer_models(db, [run.id])
            ratings = list(
                db.scalars(
                    sa.select(RunFeedbackRecord)
                    .where(RunFeedbackRecord.run_id == run_id)
                    .order_by(RunFeedbackRecord.updated_at, RunFeedbackRecord.id)
                )
            )
        summary = self._summaries([(run, workspace_id, sender)], votes, answers)[0]
        timeline = [
            RunStep(
                "model",
                summary.model_name or "model",
                "failed" if run.status == "failed" else "completed",
                duration_ms=run.duration_ms,
                input_tokens=run.input_tokens,
                output_tokens=run.output_tokens,
                cost=summary.cost,
                prompt=redact_text(prompt),
                output=redact_text(answer_text) if answer_text else None,
            )
        ]
        timeline += [
            RunStep(
                "tool",
                str(c["name"]),
                str(c["status"]),
                duration_ms=c.get("duration_ms"),
                arguments=redact_json(c.get("arguments") or {}),
                result=redact_json(c["result"]) if c.get("result") else None,
                # A missing row on a run that stored others is a call with no content (a
                # verify or auto-retrieve step): fall back to ``result`` rather than "older run".
                tool_result=_step_result(stored.get(i)) if not stored or i in stored else None,
            )
            for i, c in enumerate(run.tool_calls)
        ]
        if run.error_code or run.error_message:
            timeline.append(
                RunStep(
                    "error",
                    run.error_code or "error",
                    "failed",
                    error_code=run.error_code,
                    error_message=redact_text(run.error_message or ""),
                )
            )
        members = self._users({r.user_id for r in ratings if r.user_id is not None})
        feedback = []
        for r in ratings:
            member = members.get(r.user_id) if r.user_id is not None else None
            comment = redact_text(r.comment) if r.comment else None
            feedback.append(
                RunFeedbackEntry(member.email if member else None, r.rating, comment, r.updated_at)
            )
        return RunDetail(summary, run.finished_at, timeline, feedback)

    def _summaries(
        self,
        rows: list[tuple[RunRecord, uuid.UUID, uuid.UUID | None]],
        votes: dict[uuid.UUID, tuple[int, int]],
        answers: dict[uuid.UUID, uuid.UUID],
        prices: Mapping[str, ModelPrice] | None = None,
    ) -> list[RunSummary]:
        if not rows:
            return []
        model_names = self._ai.model_names(set(answers.values()))
        if prices is None:
            prices = {p.model_name: p for p in self._roles.prices()}
        workspace_names = self._workspaces.names_by_id({w for _, w, _ in rows})
        members = self._users({s for *_, s in rows if s})
        out = []
        for run, workspace_id, sender in rows:
            model_id = answers.get(run.id)
            model_name = model_names.get(model_id) if model_id else None
            up, down = votes.get(run.id, (0, 0))
            member = members.get(sender) if sender else None
            out.append(
                RunSummary(
                    id=run.id,
                    workspace_id=workspace_id,
                    workspace_name=workspace_names.get(workspace_id),
                    conversation_id=run.conversation_id,
                    member_id=sender,
                    member_email=member.email if member else None,
                    status=run.status,
                    prompt_version=run.prompt_version,
                    model_name=model_name,
                    input_tokens=run.input_tokens,
                    output_tokens=run.output_tokens,
                    duration_ms=run.duration_ms,
                    cost=_cost(prices.get(model_name or ""), run),
                    tool_call_count=len(run.tool_calls),
                    thumbs_up=up,
                    thumbs_down=down,
                    started_at=run.started_at,
                )
            )
        return out


def _require_admin(user: User) -> None:
    if not can(user, Action.VIEW_ASSISTANT_RUNS, INSTALLATION):
        raise ApiError(403, "forbidden", "Only admins can do this.")


def _cost(price: ModelPrice | None, run: RunRecord) -> RunCost | None:
    if price is None:
        return None
    return RunCost(call_cost(price, run.input_tokens, run.output_tokens, 0), price.currency)


def _votes(db: Session, run_ids: list[uuid.UUID]) -> dict[uuid.UUID, tuple[int, int]]:
    up = sa.func.count().filter(RunFeedbackRecord.rating == "up")
    down = sa.func.count().filter(RunFeedbackRecord.rating == "down")
    rows = db.execute(
        sa.select(RunFeedbackRecord.run_id, up, down)
        .where(RunFeedbackRecord.run_id.in_(run_ids))
        .group_by(RunFeedbackRecord.run_id)
    )
    return {run_id: (u, d) for run_id, u, d in rows}


def _answer_models(db: Session, run_ids: list[uuid.UUID]) -> dict[uuid.UUID, uuid.UUID]:
    rows = db.execute(
        sa.select(RunRecord.id, MessageRecord.model_id)
        .join(MessageRecord, MessageRecord.id == RunRecord.answer_message_id)
        .where(RunRecord.id.in_(run_ids), MessageRecord.model_id.is_not(None))
    )
    return {run_id: model_id for run_id, model_id in rows if model_id is not None}
