"""Model roles, monthly token budgets and AI usage (spec §6.18, stories 157, 159, 162).

Authorization is the caller's job (the router restricts the admin endpoints to admins);
the service trusts its caller. Every model call made for a feature goes through
``gateway_for_role``, which resolves the model from the Workspace's Workspace Models: the
returned ``MeteredGateway`` checks the installation's and the Workspace's monthly budgets
before each call and records the tokens the call used.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError
from dawam.platform.tracing import ModelSpan, tracing

from .call_context import UNKNOWN_FEATURE, CallContext, current_call_context
from .gateway import (
    Capabilities,
    ChatEvent,
    Done,
    Gateway,
    Image,
    LlmError,
    Message,
    ReasoningDelta,
    TextDelta,
    ToolCallEvent,
    ToolSpec,
    Usage,
    _message_text,
    estimate_prompt_tokens,
    estimate_tokens,
)
from .internal.local_tokens import local_counter
from .service import ProviderService
from .tables import (
    MODEL_NAME_MAX_LENGTH,
    ModelPriceRecord,
    ModelRecord,
    RoleFallbackRecord,
    SettingsRecord,
    UsageRecord,
    WorkspaceBudgetRecord,
    WorkspaceCostBudgetRecord,
)
from .workspace_ai import (
    default_model_id,
    enabled_models,
    load_settings,
    model_is_internal,
    require_workspace_agent,
    workspace_has_agent,
    workspace_model_ids,
)

logger = logging.getLogger(__name__)

FALLBACK_ROLES = ("agent", "light")
MAX_BUDGET = 10**15
MAX_COST_BUDGET = Decimal(10**9)
MEMBER_REQUESTS_PER_MINUTE = 20
WORKSPACE_REQUESTS_PER_MINUTE = 100
"""Rate limits on member-made model calls. Code constants until Document AI settings
(24.1) make them admin settings."""


@dataclass(frozen=True)
class WorkspaceBudget:
    workspace_id: uuid.UUID
    monthly_token_budget: int


@dataclass(frozen=True)
class CostBudget:
    """A monthly budget in currency; only calls priced in ``currency`` count against it."""

    currency: str
    amount: Decimal


@dataclass(frozen=True)
class WorkspaceCostBudget:
    workspace_id: uuid.UUID
    budget: CostBudget


@dataclass(frozen=True)
class Budgets:
    installation: int | None
    workspaces: list[WorkspaceBudget]
    installation_cost: CostBudget | None = None
    workspace_costs: list[WorkspaceCostBudget] = field(default_factory=list)


@dataclass(frozen=True)
class ModelPrice:
    """Per million tokens; ``cached_input`` prices the part of the prompt served from cache."""

    model_name: str
    currency: str
    input: Decimal
    output: Decimal
    cached_input: Decimal


@dataclass(frozen=True)
class Cost:
    """What calls cost, per currency, from the calls whose model has a price. Calls on a
    model without one are counted in ``unpriced_calls``: their cost is unknown, not zero."""

    amounts: dict[str, Decimal] = field(default_factory=dict)
    unpriced_calls: int = 0


def call_cost(price: ModelPrice, prompt: int, completion: int, cache_read: int) -> Decimal:
    """Cached tokens are part of the prompt; they cost the cached price, not the input price."""
    cached = min(cache_read, prompt)
    return (
        (prompt - cached) * price.input + cached * price.cached_input + completion * price.output
    ) / 1_000_000


@dataclass(frozen=True)
class UsageTotals:
    prompt_tokens: int
    completion_tokens: int
    calls: int
    estimated_calls: int
    cost: Cost = field(default_factory=Cost)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True)
class WorkspaceUsage:
    workspace_id: uuid.UUID | None
    """Null: calls made for no Workspace, or for one since deleted."""
    totals: UsageTotals
    by_role: dict[str, int]
    """Total tokens per model role."""


@dataclass(frozen=True)
class UserUsage:
    user_id: uuid.UUID | None
    totals: UsageTotals
    by_role: dict[str, int]


@dataclass(frozen=True)
class UsageReport:
    month: str
    """``YYYY-MM`` (UTC)."""
    totals: UsageTotals
    installation_budget: int | None
    workspaces: list[WorkspaceUsage]
    users: list[UserUsage]


def parse_month(value: str) -> tuple[datetime, datetime]:
    """The ``[start, end)`` of a ``YYYY-MM`` month in UTC."""
    try:
        parsed = datetime.strptime(value, "%Y-%m")
    except ValueError:
        raise ApiError(
            422, "invalid_month", "The month must look like 2026-10.", {"field": "month"}
        ) from None
    start = datetime(parsed.year, parsed.month, 1, tzinfo=UTC)
    end = (
        datetime(parsed.year + 1, 1, 1, tzinfo=UTC)
        if parsed.month == 12
        else datetime(parsed.year, parsed.month + 1, 1, tzinfo=UTC)
    )
    return start, end


def _budget_exhausted(scope: str, budget: int, used: int) -> ApiError:
    what = "installation's" if scope == "installation" else "Workspace's"
    return ApiError(
        429,
        "token_budget_exhausted",
        f"The {what} monthly AI token budget is used up. Everything else keeps working; "
        "ask an admin to raise the budget or wait for next month.",
        {"scope": scope, "budget": budget, "used": used},
    )


def _cost_budget_exhausted(scope: str, budget: CostBudget, used: Decimal) -> ApiError:
    what = "installation's" if scope == "installation" else "Workspace's"
    return ApiError(
        429,
        "cost_budget_exhausted",
        f"The {what} monthly AI budget of {budget.amount:f} {budget.currency} is used up. "
        "Everything else keeps working; ask an admin to raise the budget or wait for next month.",
        {
            "scope": scope,
            "currency": budget.currency,
            "budget": f"{budget.amount:f}",
            "used": f"{used:f}",
        },
    )


_rate_lock = threading.Lock()
_rate_window = [0]
_rate_counts: dict[tuple[str, uuid.UUID], int] = {}
"""The minute's request counts, shared by every ``RoleService`` (the API builds one per
request) in this process."""


def _rate_limited(scope: str, limit: int, retry_after: int) -> ApiError:
    who = "You have" if scope == "member" else "This Workspace has"
    return ApiError(
        429,
        "ai_rate_limited",
        f"{who} reached the limit of {limit} AI requests per minute. "
        f"Try again in {retry_after} seconds.",
        {"scope": scope, "limit": limit, "retry_after_seconds": retry_after},
        {"Retry-After": str(retry_after)},
    )


def _invalid(message: str, field: str, code: str = "invalid_model_role") -> ApiError:
    return ApiError(422, code, message, {"field": field})


def _check_budget(value: int | None) -> int | None:
    if value is not None and not 0 <= value <= MAX_BUDGET:
        raise _invalid(
            "The budget must be zero or a positive number of tokens.",
            "monthly_token_budget",
            "invalid_budget",
        )
    return value


def _installation_cost_budget(settings: SettingsRecord) -> CostBudget | None:
    if settings.monthly_cost_budget is None or settings.cost_budget_currency is None:
        return None
    return CostBudget(settings.cost_budget_currency, settings.monthly_cost_budget)


def _check_cost_budget(budget: CostBudget) -> None:
    if not Decimal(0) <= budget.amount <= MAX_COST_BUDGET:
        raise _invalid(
            "The budget must be zero or a positive amount.",
            "amount",
            "invalid_budget",
        )


def _error_code(error: BaseException) -> str:
    """The code a failed call is recorded with: the gateway's (or the refusal's) error code,
    else the error's type."""
    code = getattr(error, "code", None)
    return (code if isinstance(code, str) and code else type(error).__name__)[:64]


FallBackListener = Callable[[str, LlmError, str], None]
"""Told ``(failed model, its error, the model taking over)`` each time a model hands over."""


class MeteredGateway:
    """A ``Gateway`` for one role that stops when a monthly budget is used up and
    records the tokens of each call (reported, or estimated by the gateway).

    With fallbacks it serves one run (a chat answer or a job): a model that fails before it
    produced anything hands over to the next fallback, and the one that answered serves the
    rest of the run. ``model_id``, ``model_name`` and ``fell_back`` say which model that is."""

    def __init__(
        self,
        gateway: Gateway,
        service: RoleService,
        *,
        role: str,
        model_name: str,
        workspace_id: uuid.UUID | None,
        user_id: uuid.UUID | None,
        refuse_external: bool = False,
        fallbacks: Sequence[MeteredGateway] = (),
        model_id: uuid.UUID | None = None,
        effort: str | None = None,
    ) -> None:
        self._gateway = gateway
        self._chain: tuple[MeteredGateway, ...] = (self, *fallbacks)
        self._current: MeteredGateway = self
        self._failed: list[tuple[MeteredGateway, LlmError]] = []
        self._refuse_external = refuse_external
        self._service = service
        self._role = role
        self._model_name = model_name
        self._model_id = model_id
        self._workspace_id = workspace_id
        self._user_id = user_id
        self.on_fall_back: FallBackListener | None = None
        self.effort: str | None = effort
        """The reasoning effort (``low``, ``medium``, ``high``) of every call of this run, the
        fallback models' too; ignored by a model that does not reason."""

    @property
    def role(self) -> str:
        """The role the call is metered under (``agent`` when ``light`` fell back)."""
        return self._role

    @property
    def model_id(self) -> uuid.UUID | None:
        """The model that answered last (before any call: the one that will be asked)."""
        return self._current._model_id

    @property
    def model_name(self) -> str:
        return self._current._model_name

    @property
    def fell_back(self) -> bool:
        """A fallback took over from the model this gateway was made for."""
        return self._current is not self

    def capabilities(self) -> Capabilities:
        """The current model's: they change when a fallback takes over."""
        return self._current._gateway.capabilities()

    def count_tokens(self, text: str) -> int:
        """Use the local estimate when AI is off or an external provider is refused."""
        model = self._current
        if model._refuse_external:
            return estimate_tokens(text)
        if (
            model._workspace_id is not None
            and model._role != "embedding"
            and not self._service._has_agent_model(model._workspace_id)
        ):
            return estimate_tokens(text)
        return model._gateway.count_tokens(text)

    def local_token_counter(self) -> Callable[[str], int] | None:
        """Counts this model's tokens on this machine (a local tokenizer), or ``None`` when
        none is known. Never a network call, never metered."""
        return local_counter(self._current._model_name)

    def chat(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        stream: bool = False,
        *,
        json_schema: dict[str, Any] | None = None,
        fall_back: bool = True,
    ) -> Iterator[ChatEvent]:
        """Like ``Gateway.chat``, but raises 429 ``token_budget_exhausted`` before the
        call when a budget is used up, and records the usage when the reply is done.

        Any ``LlmError`` before the model produced anything hands over to the next
        candidate (``fall_back_from``) and the call is made again there; ``fall_back=False``
        raises it instead, so the caller can fit the request to the next model first. Only a
        model that never had a fallback gets the gateway's retries with backoff; once there
        are candidates, each model is asked once, with no retry and no wait. A budget or
        policy refusal (``ApiError``) is never a reason to fall back, and a reply already
        begun is never restarted."""
        while True:
            model = self._current
            model._ensure_allowed()
            retries = 0 if self._failed or self._candidates() else None
            events = model._metered(
                lambda model=model, retries=retries: model._gateway.chat(
                    messages,
                    tools,
                    stream,
                    json_schema=json_schema,
                    max_retries=retries,
                    effort=self.effort,
                ),
                messages,
            )
            try:
                first = next(events)
            except StopIteration:
                return
            except LlmError as exc:
                if not fall_back:
                    raise
                self.fall_back_from(exc)
                continue
            yield first
            yield from events
            return

    def fall_back_from(self, error: LlmError) -> None:
        """The current model failed with ``error`` before answering: it is out for the rest of
        the run and the next candidate takes over. With none left, raises ``error`` itself
        when it was the only model tried, else one error naming each model and its failure."""
        failed = self._current
        self._failed.append((failed, error))
        left = self._candidates()
        if not left:
            if len(self._failed) == 1:
                raise error
            tried = "; ".join(f"{m._model_name}: {e.message}" for m, e in self._failed)
            raise LlmError(
                error.code, f"No model could answer. {tried}", retry_after=error.retry_after
            ) from error
        self._current = left[0]
        if self.on_fall_back is not None:
            self.on_fall_back(failed._model_name, error, left[0]._model_name)

    def run_state(self) -> dict[str, Any]:
        """Which model serves the run and which failed (with their errors), JSON-safe: a job
        keeps it in its checkpoint, so a resumed job carries on with the same model."""
        return {
            "serving": str(self._current._model_id) if self._current._model_id else None,
            "failed": [
                {"model_id": str(m._model_id), "code": e.code, "message": e.message}
                for m, e in self._failed
                if m._model_id
            ],
        }

    def resume_run(self, state: Mapping[str, Any] | None) -> None:
        """Carry on a run saved with ``run_state``: the models that failed stay out, and the
        one that took over serves again while it is still a candidate (a Workspace model,
        enabled and tested), else the first model left. No state, or one that leaves no
        model, changes nothing: the run starts from the primary."""
        if not state:
            return
        by_id = {str(m._model_id): m for m in self._chain if m._model_id}
        failed: list[tuple[MeteredGateway, LlmError]] = []
        for entry in state.get("failed") or []:
            model = by_id.get(str(entry.get("model_id")))
            if model is not None and all(model is not f for f, _ in failed):
                error = LlmError(str(entry.get("code") or ""), str(entry.get("message") or ""))
                failed.append((model, error))
        left = [m for m in self._chain if all(m is not f for f, _ in failed)]
        if not left:
            return
        serving = by_id.get(str(state.get("serving")))
        self._failed = failed
        self._current = serving if serving is not None and serving in left else left[0]

    def _candidates(self) -> list[MeteredGateway]:
        """The models still able to take over from the current one, in the admin's order."""
        out = {id(m) for m, _ in self._failed} | {id(self._current)}
        return [m for m in self._chain if id(m) not in out]

    def vision(self, prompt: str, images: Sequence[Image]) -> Iterator[ChatEvent]:
        """Like ``Gateway.vision``, checked and metered like ``chat``: the images count
        against the budgets (as the provider reports them, or estimated)."""
        self._ensure_allowed()
        yield from self._metered(
            lambda: self._gateway.vision(prompt, images, effort=self.effort),
            [Message("user", prompt, images=tuple(images))],
        )

    def rerank(self, query: str, documents: Sequence[str]) -> list[float]:
        """Like ``Gateway.rerank``, checked and metered like ``embed``: rerank reports no
        usage, so the tokens of the query and every document are estimated."""
        self._ensure_allowed()
        tokens = sum(estimate_tokens(d) + estimate_tokens(query) for d in documents)
        with self._call("rerank", Usage(tokens, 0, estimated=True)):
            return self._gateway.rerank(query, documents)

    def _metered(
        self, start: Callable[[], Iterator[ChatEvent]], messages: Sequence[Message]
    ) -> Iterator[ChatEvent]:
        produced: list[str] = []
        thought: list[str] = []
        reported: Usage | None = None
        call = current_call_context()
        began = time.perf_counter()
        error: BaseException | None = None
        with self._span("chat", call) as span:
            try:
                for event in start():
                    if isinstance(event, TextDelta):
                        produced.append(event.text)
                    elif isinstance(event, ReasoningDelta):
                        thought.append(event.text)
                    elif isinstance(event, ToolCallEvent):
                        produced.append(f"{event.call.name}{json.dumps(event.call.arguments)}")
                    elif isinstance(event, Done):
                        reported = event.usage
                    yield event
            except GeneratorExit:
                raise  # an abandoned stream did not fail
            except BaseException as exc:
                error = exc
                raise
            finally:
                # Errors and abandoned streams count too: estimate what was sent and received.
                if reported is None:
                    prompt = estimate_prompt_tokens(messages)
                    reasoning = estimate_tokens("".join(thought))
                    completion = estimate_tokens("".join(produced)) + reasoning
                    reported = Usage(prompt, completion, estimated=True, reasoning_tokens=reasoning)
                self._record(reported, call, began, error)
                span.usage(reported.prompt_tokens, reported.completion_tokens)
                if tracing().capture_content:
                    span.content("\n".join(_message_text(m) for m in messages), "".join(produced))

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Like ``Gateway.embed``; embeddings report no usage, so the tokens are estimated."""
        self._ensure_allowed()
        tokens = sum(estimate_tokens(t) for t in texts)
        with self._call("embeddings", Usage(tokens, 0, estimated=True)):
            return self._gateway.embed(texts)

    def _ensure_allowed(self) -> None:
        """Refuse an external provider for an internal-only Workspace, whatever the role,
        then check the budgets. (Rate limits count member requests, not model calls.)"""
        if self._refuse_external:
            raise ApiError(
                409,
                "external_provider_refused",
                "This Workspace is internal-only, and the model for this task runs on an "
                "external provider. An owner can change the Workspace's AI settings.",
                {"role": self._role, "model": self._model_name},
            )
        self._service.ensure_within_budget(
            self._workspace_id, requires_agent=self._role != "embedding"
        )

    @contextmanager
    def _span(self, operation: str, call: CallContext) -> Iterator[ModelSpan]:
        job_id = str(call.job_id) if call.job_id else None
        with tracing().model_call(
            self._model_name, self._role, operation=operation, feature=call.feature, job_id=job_id
        ) as span:
            yield span

    @contextmanager
    def _call(self, operation: str, usage: Usage) -> Iterator[None]:
        """One call that reports no usage (embed, rerank): traced, and recorded with
        ``usage`` (estimated) whether it succeeds or fails."""
        call = current_call_context()
        began = time.perf_counter()
        error: BaseException | None = None
        with self._span(operation, call) as span:
            try:
                yield
            except BaseException as exc:
                error = exc
                raise
            finally:
                self._record(usage, call, began, error)
                span.usage(usage.prompt_tokens, usage.completion_tokens)

    def _record(
        self, usage: Usage, call: CallContext, began: float, error: BaseException | None
    ) -> None:
        """Called from ``finally``: a failure to record is logged, never raised over the
        call's own result or error."""
        try:
            self._record_usage(usage, call, began, error)
        except Exception:
            logger.exception("could not record a model call", extra={"model": self._model_name})

    def _record_usage(
        self, usage: Usage, call: CallContext, began: float, error: BaseException | None
    ) -> None:
        self._service.record_usage(
            usage,
            role=self._role,
            model_name=self._model_name,
            workspace_id=self._workspace_id,
            user_id=self._user_id,
            feature=call.feature,
            job_id=call.job_id,
            duration_ms=round((time.perf_counter() - began) * 1000),
            error_code=None if error is None else _error_code(error),
        )


class RoleService:
    def __init__(self, engine: sa.Engine, *, providers: ProviderService, clock: Clock) -> None:
        self._engine = engine
        self._providers = providers
        self._clock = clock

    # -- using a role ----------------------------------------------------------------

    def gateway_for_role(
        self,
        role: str,
        *,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID | None = None,
        effort: str | None = None,
    ) -> MeteredGateway:
        """The gateway a feature calls for ``role``, resolved from the Workspace's
        Workspace Models: ``agent`` its default agent model, ``light`` its default light
        model (else, metered as ``agent``, its default agent model) and ``embedding`` its
        embedding model. Every call is made for a Workspace; nothing falls back to an
        installation-wide model. 409 ``model_role_unassigned`` when the Workspace has none.
        Whatever the role, an external model is refused for an internal-only Workspace when
        the call is made."""
        with Session(self._engine) as db:
            model_id = default_model_id(db, workspace_id, role)
            if role == "light" and model_id is None:
                role, model_id = "agent", default_model_id(db, workspace_id, "agent")
        if model_id is None:
            raise ApiError(
                409,
                "model_role_unassigned",
                f"This Workspace has no {role} model. An owner chooses it in the "
                "Workspace's AI settings.",
                {"role": role},
            )
        return self.metered_gateway(
            model_id,
            role,
            workspace_id=workspace_id,
            user_id=user_id,
            with_fallbacks=True,
            effort=effort,
        )

    def light_gateway(
        self, *, workspace_id: uuid.UUID, user_id: uuid.UUID | None = None
    ) -> MeteredGateway | None:
        """The gateway of a light-role feature, or ``None`` when the Workspace has no light
        model: such a feature is then off. Unlike ``gateway_for_role("light")`` it never
        falls back to the agent model."""
        with Session(self._engine) as db:
            model_id = default_model_id(db, workspace_id, "light")
        if model_id is None:
            return None
        return self.metered_gateway(
            model_id,
            "light",
            workspace_id=workspace_id,
            user_id=user_id,
            with_fallbacks=True,
            effort="low",  # a light-role feature never needs deep thinking
        )

    def metered_gateway(
        self,
        model_id: uuid.UUID,
        role: str,
        *,
        workspace_id: uuid.UUID | None = None,
        user_id: uuid.UUID | None = None,
        with_fallbacks: bool = False,
        effort: str | None = None,
    ) -> MeteredGateway:
        """A metered gateway for a specific registered model, used under ``role``. For an
        internal-only Workspace its calls are refused when the model's provider is external.
        With ``with_fallbacks`` it carries the role's fallback models that the Workspace uses
        for the role (``_permitted_fallbacks``); make one per run, as the model that took
        over keeps serving it."""
        fallbacks = (
            [
                self.metered_gateway(m, role, workspace_id=workspace_id, user_id=user_id)
                for m in self._permitted_fallbacks(role, workspace_id, exclude=model_id)
            ]
            if with_fallbacks
            else []
        )
        with Session(self._engine) as db:
            name = db.scalar(sa.select(ModelRecord.name).where(ModelRecord.id == model_id))
            refuse = (
                workspace_id is not None
                and load_settings(db, workspace_id).internal_only
                and not model_is_internal(db, model_id)
            )
        return MeteredGateway(
            self._providers.gateway_for(model_id),
            self,
            role=role,
            model_name=name or "",
            workspace_id=workspace_id,
            user_id=user_id,
            refuse_external=refuse,
            fallbacks=fallbacks,
            model_id=model_id,
            effort=effort,
        )

    # -- fallbacks -------------------------------------------------------------------

    def fallbacks(self, role: str) -> list[uuid.UUID]:
        """The ordered fallback models of ``role`` (``agent`` or ``light``)."""
        with Session(self._engine) as db:
            return list(
                db.scalars(
                    sa.select(RoleFallbackRecord.model_id)
                    .where(RoleFallbackRecord.role == role)
                    .order_by(RoleFallbackRecord.position)
                )
            )

    def set_fallbacks(self, role: str, model_ids: Sequence[uuid.UUID]) -> None:
        """Replace the ordered fallback list of ``role``. 422 ``invalid_fallback_model``
        for a model not enabled (and tested) for the role; 422 ``invalid_model_role`` for a
        role without fallbacks."""
        if role not in FALLBACK_ROLES:
            raise _invalid("Only the agent and light roles have fallback models.", "role")
        ids = list(dict.fromkeys(model_ids))
        with Session(self._engine) as db, db.begin():
            enabled = {m.id for m in enabled_models(db, role)}
            if any(m not in enabled for m in ids):
                raise _invalid(
                    f"Every fallback model must be enabled and tested for the {role} role.",
                    "model_ids",
                    "invalid_fallback_model",
                )
            db.execute(sa.delete(RoleFallbackRecord).where(RoleFallbackRecord.role == role))
            db.flush()
            db.add_all(
                RoleFallbackRecord(role=role, model_id=m, position=i) for i, m in enumerate(ids)
            )

    def _permitted_fallbacks(
        self, role: str, workspace_id: uuid.UUID | None, *, exclude: uuid.UUID
    ) -> list[uuid.UUID]:
        """The role's fallback models, in the admin's order, that this Workspace may use: the
        primary is left out, and a model is skipped when the Workspace does not use it for the
        role, when it is no longer enabled and tested for the role or, for an internal-only
        Workspace, when it runs on an external provider. The data-sharing level is the
        Workspace's, not the model's, so every fallback sees exactly what the primary would."""
        if role not in FALLBACK_ROLES or workspace_id is None:
            return []
        with Session(self._engine) as db:
            enabled = {m.id for m in enabled_models(db, role)} & workspace_model_ids(
                db, workspace_id, role
            )
            internal_only = (
                workspace_id is not None and load_settings(db, workspace_id).internal_only
            )
            return [
                m
                for m in self.fallbacks(role)
                if m != exclude and m in enabled and (not internal_only or model_is_internal(db, m))
            ]

    # -- budgets ---------------------------------------------------------------------

    def budgets(self) -> Budgets:
        with Session(self._engine) as db:
            rows = db.scalars(
                sa.select(WorkspaceBudgetRecord).order_by(WorkspaceBudgetRecord.workspace_id)
            )
            settings = self._settings(db)
            costs = db.scalars(
                sa.select(WorkspaceCostBudgetRecord).order_by(
                    WorkspaceCostBudgetRecord.workspace_id
                )
            )
            return Budgets(
                installation=settings.monthly_token_budget,
                workspaces=[WorkspaceBudget(r.workspace_id, r.monthly_token_budget) for r in rows],
                installation_cost=_installation_cost_budget(settings),
                workspace_costs=[
                    WorkspaceCostBudget(
                        r.workspace_id, CostBudget(r.currency, r.monthly_cost_budget)
                    )
                    for r in costs
                ],
            )

    def set_installation_budget(self, tokens: int | None) -> None:
        """Monthly tokens for the whole installation; ``None`` removes the limit."""
        tokens = _check_budget(tokens)
        with Session(self._engine) as db, db.begin():
            settings = self._settings(db, lock=True)
            settings.monthly_token_budget = tokens
            settings.updated_at = self._clock()

    def set_workspace_budget(self, workspace_id: uuid.UUID, tokens: int) -> None:
        checked = _check_budget(tokens)
        assert checked is not None
        with Session(self._engine) as db, db.begin():
            record = db.get(WorkspaceBudgetRecord, workspace_id)
            if record is None:
                db.add(
                    WorkspaceBudgetRecord(
                        workspace_id=workspace_id,
                        monthly_token_budget=checked,
                        updated_at=self._clock(),
                    )
                )
            else:
                record.monthly_token_budget = checked
                record.updated_at = self._clock()

    def clear_workspace_budget(self, workspace_id: uuid.UUID) -> None:
        with Session(self._engine) as db, db.begin():
            db.execute(
                sa.delete(WorkspaceBudgetRecord).where(
                    WorkspaceBudgetRecord.workspace_id == workspace_id
                )
            )

    def set_installation_cost_budget(self, budget: CostBudget | None) -> None:
        """Monthly currency budget for the whole installation; ``None`` removes it."""
        if budget is not None:
            _check_cost_budget(budget)
        with Session(self._engine) as db, db.begin():
            settings = self._settings(db, lock=True)
            settings.monthly_cost_budget = budget.amount if budget else None
            settings.cost_budget_currency = budget.currency if budget else None
            settings.updated_at = self._clock()

    def set_workspace_cost_budget(self, workspace_id: uuid.UUID, budget: CostBudget) -> None:
        _check_cost_budget(budget)
        with Session(self._engine) as db, db.begin():
            record = db.get(WorkspaceCostBudgetRecord, workspace_id)
            if record is None:
                record = WorkspaceCostBudgetRecord(workspace_id=workspace_id)
                db.add(record)
            record.monthly_cost_budget = budget.amount
            record.currency = budget.currency
            record.updated_at = self._clock()

    def clear_workspace_cost_budget(self, workspace_id: uuid.UUID) -> None:
        with Session(self._engine) as db, db.begin():
            db.execute(
                sa.delete(WorkspaceCostBudgetRecord).where(
                    WorkspaceCostBudgetRecord.workspace_id == workspace_id
                )
            )

    def ensure_within_rate_limit(
        self, workspace_id: uuid.UUID | None, user_id: uuid.UUID | None
    ) -> None:
        """Count one member assistant message and raise 429 ``ai_rate_limited`` when it is
        over the member's or the Workspace's requests per minute. Only
        ``AssistantService.send_message`` calls it: background jobs, internal model calls and
        other gateway uses are not counted. Counts reset every minute (per process)."""
        if user_id is None:
            return
        now = self._clock()
        minute = int(now.timestamp()) // 60
        retry_after = 60 - int(now.timestamp()) % 60
        with _rate_lock:
            if minute != _rate_window[0]:
                _rate_window[0] = minute
                _rate_counts.clear()
            keys = [("member", user_id)]
            limits = {"member": MEMBER_REQUESTS_PER_MINUTE}
            if workspace_id is not None:
                keys.append(("workspace", workspace_id))
                limits["workspace"] = WORKSPACE_REQUESTS_PER_MINUTE
            for scope, ident in keys:
                if _rate_counts.get((scope, ident), 0) >= limits[scope]:
                    raise _rate_limited(scope, limits[scope], retry_after)
            for key in keys:
                _rate_counts[key] = _rate_counts.get(key, 0) + 1

    def _has_agent_model(self, workspace_id: uuid.UUID) -> bool:
        with Session(self._engine) as db:
            return workspace_has_agent(db, workspace_id)

    def ensure_within_budget(
        self, workspace_id: uuid.UUID | None, *, requires_agent: bool = False
    ) -> None:
        """Raise 429 ``token_budget_exhausted`` (or ``cost_budget_exhausted`` for a budget
        in currency) when this month's usage has reached the installation's budget or the
        Workspace's: whichever is reached first stops AI use. Checked before every model
        call. Soft by design (no locking): in-flight calls may overshoot a budget. A gateway
        for a role requiring an agent also checks that AI is still on before each call."""
        start, end = parse_month(self._clock().strftime("%Y-%m"))
        with Session(self._engine) as db:
            if requires_agent and workspace_id is not None:
                require_workspace_agent(db, workspace_id, lock=False)
            settings = self._settings(db)
            installation = settings.monthly_token_budget
            if installation is not None:
                used = self._used(db, start, end, None)
                if used >= installation:
                    raise _budget_exhausted("installation", installation, used)
            if workspace_id is not None:
                budget = db.scalar(
                    sa.select(WorkspaceBudgetRecord.monthly_token_budget).where(
                        WorkspaceBudgetRecord.workspace_id == workspace_id
                    )
                )
                if budget is not None:
                    used = self._used(db, start, end, workspace_id)
                    if used >= budget:
                        raise _budget_exhausted("workspace", budget, used)
            self._ensure_within_cost_budgets(db, settings, workspace_id, start, end)

    def _ensure_within_cost_budgets(
        self,
        db: Session,
        settings: SettingsRecord,
        workspace_id: uuid.UUID | None,
        start: datetime,
        end: datetime,
    ) -> None:
        in_month = (UsageRecord.created_at >= start) & (UsageRecord.created_at < end)
        installation = _installation_cost_budget(settings)
        if installation is not None:
            used = self._spent(db, in_month, installation.currency)
            if used >= installation.amount:
                raise _cost_budget_exhausted("installation", installation, used)
        if workspace_id is not None:
            record = db.get(WorkspaceCostBudgetRecord, workspace_id)
            if record is not None:
                budget = CostBudget(record.currency, record.monthly_cost_budget)
                used = self._spent(
                    db, in_month & (UsageRecord.workspace_id == workspace_id), budget.currency
                )
                if used >= budget.amount:
                    raise _cost_budget_exhausted("workspace", budget, used)

    @classmethod
    def _spent(cls, db: Session, where: sa.ColumnElement[bool], currency: str) -> Decimal:
        """What the matching calls cost in ``currency`` (calls priced otherwise, or not at
        all, don't count)."""
        return cls._costs(db, where, None).get(0, Cost()).amounts.get(currency, Decimal(0))

    # -- usage -----------------------------------------------------------------------

    def record_usage(
        self,
        usage: Usage,
        *,
        role: str,
        model_name: str,
        workspace_id: uuid.UUID | None,
        user_id: uuid.UUID | None,
        feature: str = UNKNOWN_FEATURE,
        job_id: uuid.UUID | None = None,
        duration_ms: int | None = None,
        error_code: str | None = None,
    ) -> None:
        """One call's row; ``error_code`` marks it ``failed``."""
        with Session(self._engine) as db, db.begin():
            db.add(
                UsageRecord(
                    id=uuid.uuid4(),
                    created_at=self._clock(),
                    role=role,
                    model_name=model_name[:MODEL_NAME_MAX_LENGTH],
                    workspace_id=workspace_id,
                    user_id=user_id,
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    estimated=usage.estimated,
                    cache_read_tokens=usage.cache_read_tokens,
                    cache_write_tokens=usage.cache_write_tokens,
                    reasoning_tokens=usage.reasoning_tokens,
                    feature=feature,
                    job_id=job_id,
                    duration_ms=duration_ms,
                    status="ok" if error_code is None else "failed",
                    error_code=error_code,
                )
            )

    def usage_report(self, month: str | None = None) -> UsageReport:
        """Tokens used in a month (default: this one), in total, per Workspace and per user."""
        month = month or self._clock().strftime("%Y-%m")
        start, end = parse_month(month)
        in_month = (UsageRecord.created_at >= start) & (UsageRecord.created_at < end)
        with Session(self._engine) as db:
            budget = self._settings(db).monthly_token_budget
            return UsageReport(
                month=month,
                totals=self._totals(db, in_month),
                installation_budget=budget,
                workspaces=[
                    WorkspaceUsage(key, totals, roles)
                    for key, totals, roles in self._grouped(db, in_month, UsageRecord.workspace_id)
                ],
                users=[
                    UserUsage(key, totals, roles)
                    for key, totals, roles in self._grouped(db, in_month, UsageRecord.user_id)
                ],
            )

    # -- model prices ----------------------------------------------------------------

    def prices(self) -> list[ModelPrice]:
        with Session(self._engine) as db:
            return list(self._price_map(db).values())

    def set_price(self, price: ModelPrice) -> None:
        with Session(self._engine) as db, db.begin():
            record = db.get(ModelPriceRecord, price.model_name)
            if record is None:
                record = ModelPriceRecord(model_name=price.model_name)
                db.add(record)
            record.currency = price.currency
            record.input_per_million = price.input
            record.output_per_million = price.output
            record.cached_input_per_million = price.cached_input
            record.updated_at = self._clock()

    def clear_price(self, model_name: str) -> None:
        with Session(self._engine) as db, db.begin():
            db.execute(sa.delete(ModelPriceRecord).where(ModelPriceRecord.model_name == model_name))

    # -- internals -------------------------------------------------------------------

    def _settings(self, db: Session, *, lock: bool = False) -> SettingsRecord:
        query = sa.select(SettingsRecord).where(SettingsRecord.id == 1)
        record = db.scalars(query.with_for_update() if lock else query).first()
        if record is None:
            db.execute(
                sa.text(
                    "INSERT INTO llm_settings (id, updated_at) "
                    "VALUES (1, :now) ON CONFLICT (id) DO NOTHING"
                ),
                {"now": self._clock()},
            )
            record = db.scalars(query.with_for_update() if lock else query).one()
        return record

    @staticmethod
    def _used(db: Session, start: datetime, end: datetime, workspace_id: uuid.UUID | None) -> int:
        query = sa.select(
            sa.func.coalesce(
                sa.func.sum(UsageRecord.prompt_tokens + UsageRecord.completion_tokens), 0
            )
        ).where(UsageRecord.created_at >= start, UsageRecord.created_at < end)
        if workspace_id is not None:
            query = query.where(UsageRecord.workspace_id == workspace_id)
        return int(db.scalar(query) or 0)

    @staticmethod
    def _price_map(db: Session) -> dict[str, ModelPrice]:
        rows = db.scalars(sa.select(ModelPriceRecord).order_by(ModelPriceRecord.model_name))
        return {
            r.model_name: ModelPrice(
                r.model_name,
                r.currency,
                r.input_per_million,
                r.output_per_million,
                r.cached_input_per_million,
            )
            for r in rows
        }

    @classmethod
    def _costs(
        cls, db: Session, where: sa.ColumnElement[bool], key: sa.ColumnElement[Any] | None
    ) -> dict[Any, Cost]:
        """The cost of the calls matching ``where``, per ``key`` (None: one entry, key 0)."""
        prices = cls._price_map(db)
        key_column = (key if key is not None else sa.literal(0)).label("key")
        rows = db.execute(
            sa.select(
                key_column,
                UsageRecord.model_name,
                sa.func.sum(UsageRecord.prompt_tokens).label("prompt"),
                sa.func.sum(UsageRecord.completion_tokens).label("completion"),
                sa.func.sum(UsageRecord.cache_read_tokens).label("cache_read"),
                sa.func.count(UsageRecord.id).label("calls"),
            )
            .where(where)
            .group_by(key_column, UsageRecord.model_name)
        ).all()
        amounts: dict[Any, dict[str, Decimal]] = {}
        unpriced: dict[Any, int] = {}
        for row in rows:
            amounts.setdefault(row.key, {})
            unpriced.setdefault(row.key, 0)
            price = prices.get(row.model_name)
            if price is None:
                unpriced[row.key] += row.calls
                continue
            cost = call_cost(price, row.prompt, row.completion, row.cache_read)
            amounts[row.key][price.currency] = amounts[row.key].get(price.currency, 0) + cost
        return {k: Cost(amounts[k], unpriced[k]) for k in amounts}

    @classmethod
    def _totals(cls, db: Session, where: sa.ColumnElement[bool]) -> UsageTotals:
        row = db.execute(_totals_query().where(where)).one()
        cost = cls._costs(db, where, None).get(0, Cost())
        return UsageTotals(row.prompt, row.completion, row.calls, row.estimated, cost)

    @classmethod
    def _grouped(
        cls, db: Session, where: sa.ColumnElement[bool], key: sa.Column[Any]
    ) -> list[tuple[uuid.UUID | None, UsageTotals, dict[str, int]]]:
        rows = db.execute(
            _totals_query()
            .add_columns(key.label("key"), UsageRecord.role)
            .where(where)
            .group_by(key, UsageRecord.role)
        ).all()
        costs = cls._costs(db, where, key)
        grouped: dict[uuid.UUID | None, list[Any]] = {}
        for row in rows:
            grouped.setdefault(row.key, []).append(row)
        result = []
        for group_key, group in grouped.items():
            totals = UsageTotals(
                sum(r.prompt for r in group),
                sum(r.completion for r in group),
                sum(r.calls for r in group),
                sum(r.estimated for r in group),
                costs.get(group_key, Cost()),
            )
            roles = {r.role: r.prompt + r.completion for r in group}
            result.append((group_key, totals, roles))
        result.sort(key=lambda item: -item[1].total_tokens)
        return result


def _totals_query() -> sa.Select[Any]:
    return sa.select(
        sa.func.coalesce(sa.func.sum(UsageRecord.prompt_tokens), 0).label("prompt"),
        sa.func.coalesce(sa.func.sum(UsageRecord.completion_tokens), 0).label("completion"),
        sa.func.count(UsageRecord.id).label("calls"),
        sa.func.count(UsageRecord.id).filter(UsageRecord.estimated).label("estimated"),
    )
