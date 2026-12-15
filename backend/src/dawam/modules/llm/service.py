"""LLM providers and models: the admin's registry, and the gateway for each model.

Authorization is the caller's job (the router restricts everything to admins); the
service trusts its caller. API keys are sealed with ``SecretBox`` before they are
stored and never read back out through this API: callers get ``has_api_key``. A stored
key is reused only for the base URL it was saved for, so a hijacked admin session
cannot send it to a server of its choosing.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from urllib.parse import parse_qsl, urlsplit

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dawam.platform.clock import Clock
from dawam.platform.crypto import DecryptionError, SecretBox
from dawam.platform.errors import ApiError

from .gateway import (
    REASONING_EFFORTS,
    Capabilities,
    Gateway,
    ListingUnsupported,
    LlmError,
    OllamaContext,
    ProbeResult,
    ReasoningSettings,
    probe,
)
from .internal.adapters import AdapterConfig, AdapterFactory, adapter_for, adapter_kinds
from .tables import (
    MODEL_NAME_MAX_LENGTH,
    NAME_MAX_LENGTH,
    URL_MAX_LENGTH,
    ModelRecord,
    ProviderRecord,
)

API_KEY_CONTEXT = "llm.provider.api_key"
API_KEY_MAX_LENGTH = 1000
ROLES = ("agent", "light", "embedding", "vision", "rerank")
DEFAULT_TIMEOUT_SECONDS = 60
MAX_TIMEOUT_SECONDS = 600
MAX_CONTEXT_WINDOW = 100_000_000
NON_CHAT_ROLES = ("embedding", "rerank")
"""Roles whose model is never asked to chat."""
HNSW_MAX_DIMENSION = 2000
"""pgvector's limit for an HNSW index on ``vector``: documents embedded by a wider model get
no vector index and are searched by scan (the files module's ``ensure_vector_index``)."""
AGENT_MIN_CONTEXT = 32_768
"""The smallest context window (tokens) a model may have to fill the agent role: below
it the tool schemas alone crowd out the prompt."""


@dataclass(frozen=True)
class ReasoningConfig:
    """How a model is asked to think (see ``ReasoningSettings``); ``enabled`` off: not a
    reasoning model, nothing special is sent."""

    enabled: bool = False
    effort: str | None = None
    budget_tokens: int | None = None
    show: bool = False


@dataclass(frozen=True)
class Model:
    id: uuid.UUID
    provider_id: uuid.UUID
    name: str
    roles: list[str]
    context_window: int | None
    tool_calling: bool | None
    streaming: bool | None
    json_schema: bool | None
    embedding_dimension: int | None
    test_ok: bool | None
    test_error_code: str | None
    test_error: str | None
    last_tested_at: datetime | None
    created_at: datetime
    updated_at: datetime
    warnings: tuple[str, ...] = ()
    """Why the model may not suit its roles (not blocking); see ``context_warnings``."""
    reasoning: ReasoningConfig = ReasoningConfig()

    @property
    def limited(self) -> bool:
        """Tested and without native tool calling: shown as "limited" (spec §6.18)."""
        return self.test_ok is True and self.tool_calling is False

    @property
    def dimension_warning(self) -> str | None:
        """For the admin, when the tested embedding dimension is above ``HNSW_MAX_DIMENSION``
        (#638); ``None`` otherwise."""
        if self.embedding_dimension is None or self.embedding_dimension <= HNSW_MAX_DIMENSION:
            return None
        return (
            f"Above {HNSW_MAX_DIMENSION:,} dimensions, documents can't get a vector index: "
            "search still works but scans every passage and slows as documents grow."
        )


@dataclass(frozen=True)
class Provider:
    id: uuid.UUID
    name: str
    adapter: str
    base_url: str
    has_api_key: bool
    is_internal: bool
    timeout_seconds: int
    models: list[Model]
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class ProviderInput:
    """What an admin types. ``api_key``: ``None`` keeps the stored one (allowed only for
    the base URL it was saved for), ``""`` clears it."""

    name: str
    base_url: str
    is_internal: bool
    adapter: str = "openai_compatible"
    api_key: str | None = None
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS


@dataclass(frozen=True)
class ModelInput:
    """What an admin types for a model. ``roles`` is required when adding (at least one)
    and later changes go through the roles table (``ProviderService.set_model_roles``)."""

    name: str
    context_window: int | None = None
    """The admin's own figure; the test fills it from the server's metadata if left out."""
    roles: Sequence[str] = ()
    """On an add: the roles the model fills, at least one; ignored on an update."""
    reasoning: ReasoningConfig | None = None
    """On an update: the new thinking settings; ``None`` keeps the stored ones."""


@dataclass(frozen=True)
class ListedModel:
    name: str
    registered: bool


@dataclass(frozen=True)
class ProviderModelList:
    supported: bool
    models: list[ListedModel] = field(default_factory=list)
    error_code: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class SetupStatus:
    """Whether the installation can run AI (spec §6.18): at least one agent model that
    passed "Test connection"."""

    complete: bool
    has_agent_model: bool
    has_tested_agent_model: bool
    has_internal_agent_model: bool
    """Without one, new Workspaces default to not internal-only."""


def _invalid(message: str, field: str) -> ApiError:
    return ApiError(422, "invalid_llm_config", message, {"field": field})


def _text(value: str, field: str, label: str, max_length: int) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise _invalid(f"The {label} must not be empty.", field)
    if len(cleaned) > max_length:
        raise _invalid(f"The {label} must be at most {max_length} characters.", field)
    return cleaned


def _clean_url(value: str, adapter: str = "") -> str:
    url = _text(value, "base_url", "base URL", URL_MAX_LENGTH).rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise _invalid("The base URL must start with http:// or https://.", "base_url")
    # Azure OpenAI carries its API version as the one allowed query parameter.
    query_ok = not parts.query or (
        adapter == "azure_openai"
        and [key for key, _ in parse_qsl(parts.query, keep_blank_values=True)] == ["api-version"]
    )
    if parts.username or parts.password or not query_ok or parts.fragment:
        raise _invalid("The base URL must not hold credentials, a query or a fragment.", "base_url")
    return url


def _clean_roles(roles: Sequence[str]) -> list[str]:
    unknown = [role for role in roles if role not in ROLES]
    if unknown:
        raise _invalid(f"Unknown role {unknown[0]!r}. Roles: {', '.join(ROLES)}.", "roles")
    return [role for role in ROLES if role in roles]


def _clean_window(value: int | None) -> int | None:
    if value is not None and not 1 <= value <= MAX_CONTEXT_WINDOW:
        raise _invalid("The context window must be a positive number of tokens.", "context_window")
    return value


def _clean_reasoning(value: ReasoningConfig) -> ReasoningConfig:
    if value.effort is not None and value.effort not in REASONING_EFFORTS:
        raise _invalid(f"The effort must be one of: {', '.join(REASONING_EFFORTS)}.", "reasoning")
    if value.budget_tokens is not None and not 1 <= value.budget_tokens <= MAX_CONTEXT_WINDOW:
        raise _invalid("The thinking budget must be a positive number of tokens.", "reasoning")
    return value


def _k(tokens: int) -> str:
    return f"{tokens // 1024}K" if tokens % 1024 == 0 else f"{tokens:,}"


def context_warnings(roles: Sequence[str], window: int | None) -> tuple[str, ...]:
    """Warnings for a model in the agent role whose window is not known."""
    if "agent" in roles and window is None:
        return (
            "The context window is unknown. The agent role needs at least "
            f"{_k(AGENT_MIN_CONTEXT)} tokens: enter the window or run Test connection.",
        )
    return ()


def _window_too_small(window: int, field: str) -> ApiError:
    return ApiError(
        422,
        "context_window_too_small",
        f"This model's context window is {window:,} tokens. The agent role needs at least "
        f"{_k(AGENT_MIN_CONTEXT)} ({AGENT_MIN_CONTEXT:,}) tokens: pick a larger model, "
        "or correct the window if it is wrong.",
        {"field": field, "context_window": window},
    )


def _model_view(record: ModelRecord) -> Model:
    return Model(
        id=record.id,
        provider_id=record.provider_id,
        name=record.name,
        roles=list(record.roles),
        context_window=record.context_window,
        tool_calling=record.supports_tools,
        streaming=record.supports_streaming,
        json_schema=record.supports_json_schema,
        embedding_dimension=record.embedding_dimension,
        test_ok=record.test_ok,
        test_error_code=record.test_error_code,
        test_error=record.test_error,
        last_tested_at=record.last_tested_at,
        created_at=record.created_at,
        updated_at=record.updated_at,
        warnings=context_warnings(record.roles, record.context_window),
        reasoning=ReasoningConfig(
            enabled=record.reasoning_enabled,
            effort=record.reasoning_effort,
            budget_tokens=record.reasoning_budget_tokens,
            show=record.reasoning_show,
        ),
    )


def _agent_test_warnings(model: Model, ollama: OllamaContext | None) -> tuple[str, ...]:
    """What "Test connection" adds for a model in the agent role: a window below the
    minimum, and, on Ollama, the ``num_ctx`` it runs with."""
    minimum = f"{_k(AGENT_MIN_CONTEXT)} ({AGENT_MIN_CONTEXT:,})"
    found: list[str] = []
    if model.context_window is not None and model.context_window < AGENT_MIN_CONTEXT:
        found.append(
            f"The context window is {model.context_window:,} tokens, below the {minimum} the "
            "agent role needs. Remove the agent role, or correct the window if it is wrong."
        )
    if ollama is not None and (ollama.num_ctx is None or ollama.num_ctx < AGENT_MIN_CONTEXT):
        now = (
            f"runs with num_ctx {ollama.num_ctx:,}"
            if ollama.num_ctx is not None
            else "has no num_ctx set, so Ollama's small default applies"
        )
        found.append(
            f"Ollama {now} and silently drops what does not fit. The agent role needs at "
            f"least {minimum}: raise it with `PARAMETER num_ctx {AGENT_MIN_CONTEXT}` in the "
            "model's Modelfile (then `ollama create`), or set OLLAMA_CONTEXT_LENGTH on the "
            "server."
        )
    return tuple(found)


def _provider_view(record: ProviderRecord, models: Sequence[ModelRecord]) -> Provider:
    return Provider(
        id=record.id,
        name=record.name,
        adapter=record.adapter,
        base_url=record.base_url,
        has_api_key=record.secret_encrypted is not None,
        is_internal=record.is_internal,
        timeout_seconds=record.timeout_seconds,
        models=[_model_view(m) for m in models],
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _reset_test(record: ModelRecord) -> None:
    record.test_ok = None
    record.test_error_code = None
    record.test_error = None
    record.last_tested_at = None
    record.supports_tools = None
    record.supports_streaming = None
    record.supports_json_schema = None
    record.embedding_dimension = None


def _probe_embedding(gateway: Gateway) -> int | None:
    """Run the embedding test; 422 ``embedding_test_failed`` carries the provider's error.
    Returns the vector dimension."""
    result = probe(gateway, chat=False, embedding=True)
    if not result.ok:
        raise ApiError(
            422,
            "embedding_test_failed",
            f"The embedding test failed: {result.error}",
            {"field": "roles", "error_code": result.error_code},
        )
    return result.capabilities.embedding_dimension


class ProviderService:
    def __init__(
        self,
        engine: sa.Engine,
        *,
        encryption_key: bytes,
        clock: Clock,
        adapters: AdapterFactory = adapter_for,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._engine = engine
        self._box = SecretBox(encryption_key)
        self._clock = clock
        self._adapters = adapters
        self._sleep = sleep

    # -- providers -------------------------------------------------------------------

    def list_providers(self) -> list[Provider]:
        with Session(self._engine) as db:
            models: dict[uuid.UUID, list[ModelRecord]] = {}
            for model in db.scalars(sa.select(ModelRecord).order_by(ModelRecord.name)):
                models.setdefault(model.provider_id, []).append(model)
            providers = db.scalars(sa.select(ProviderRecord).order_by(ProviderRecord.name))
            return [_provider_view(p, models.get(p.id, [])) for p in providers]

    def get_provider(self, provider_id: uuid.UUID) -> Provider:
        with Session(self._engine) as db:
            return self._provider_view(db, self._load_provider(db, provider_id))

    def create_provider(self, data: ProviderInput) -> Provider:
        data = self._clean(data)
        now = self._clock()
        record = ProviderRecord(
            id=uuid.uuid4(),
            name=data.name,
            adapter=data.adapter,
            base_url=data.base_url,
            secret_encrypted=self._seal(data.api_key),
            is_internal=data.is_internal,
            timeout_seconds=data.timeout_seconds,
            created_at=now,
            updated_at=now,
        )
        with Session(self._engine) as db:
            db.add(record)
            self._commit(db, "provider_name_taken", "A provider with this name already exists.")
            return _provider_view(record, [])

    def update_provider(self, provider_id: uuid.UUID, data: ProviderInput) -> Provider:
        """Replace the provider's settings. Its models keep their test results, capabilities
        and embedding dimension until someone runs "Test connection" again, even when the
        base URL or the key changes (resetting them silently stopped embeddings, #622)."""
        data = self._clean(data)
        with Session(self._engine) as db:
            record = self._load_provider(db, provider_id, lock=True)
            if (
                data.api_key is None
                and record.secret_encrypted is not None
                and record.base_url != data.base_url
            ):
                raise ApiError(
                    422,
                    "api_key_required",
                    "Enter the API key again: the stored one is only used for the base URL "
                    "it was saved for.",
                    {"field": "api_key"},
                )
            if data.api_key is not None:
                record.secret_encrypted = self._seal(data.api_key)
            record.name = data.name
            record.adapter = data.adapter
            record.base_url = data.base_url
            record.is_internal = data.is_internal
            record.timeout_seconds = data.timeout_seconds
            record.updated_at = self._clock()
            self._commit(db, "provider_name_taken", "A provider with this name already exists.")
            return self._provider_view(db, record)

    def delete_provider(self, provider_id: uuid.UUID) -> None:
        with Session(self._engine) as db, db.begin():
            record = self._load_provider(db, provider_id)
            db.delete(record)

    # -- models ----------------------------------------------------------------------

    def add_model(self, provider_id: uuid.UUID, data: ModelInput) -> Model:
        """Register a model with its roles (at least one), under the roles table's rules:
        ``embedding`` runs the embedding test and stores the dimension (422
        ``embedding_test_failed``), ``agent`` needs a context window of at least 32K when it
        is given (422 ``context_window_too_small``). When a check fails nothing is created.
        The probe talks to the provider outside any database transaction."""
        name = self._clean_name(data)
        wanted = _clean_roles(data.roles)
        if not wanted:
            raise _invalid("Pick at least one role for the model.", "roles")
        window = _clean_window(data.context_window)
        if "agent" in wanted and window is not None and window < AGENT_MIN_CONTEXT:
            raise _window_too_small(window, "roles")
        gateway: Gateway | None = None
        tested_provider_state: tuple[str, str | None] = ("", None)
        with Session(self._engine) as db:
            provider = self._load_provider(db, provider_id)
            if "embedding" in wanted:
                gateway = self._gateway(provider, name)
                tested_provider_state = (provider.base_url, provider.secret_encrypted)
        dimension = _probe_embedding(gateway) if gateway is not None else None
        now = self._clock()
        with Session(self._engine) as db:
            provider = self._load_provider(db, provider_id)
            if gateway is not None and (provider.base_url, provider.secret_encrypted) != (
                tested_provider_state
            ):
                raise ApiError(409, "model_changed", "The provider changed meanwhile: try again.")
            record = ModelRecord(
                id=uuid.uuid4(),
                provider_id=provider_id,
                name=name,
                roles=wanted,
                context_window=window,
                created_at=now,
                updated_at=now,
            )
            _reset_test(record)
            record.embedding_dimension = dimension
            db.add(record)
            self._commit(db, "model_exists", "This provider already has a model with that name.")
            return _model_view(record)

    def update_model(self, model_id: uuid.UUID, data: ModelInput) -> Model:
        """Change the model's context window and, when given, its thinking settings; nothing
        else about a registered model changes (its roles have their own call)."""
        window = _clean_window(data.context_window)
        reasoning = _clean_reasoning(data.reasoning) if data.reasoning is not None else None
        with Session(self._engine) as db, db.begin():
            record = self._load_model(db, model_id, lock=True)
            if "agent" in record.roles and window is not None and window < AGENT_MIN_CONTEXT:
                raise _window_too_small(window, "context_window")
            record.context_window = window
            if reasoning is not None:
                record.reasoning_enabled = reasoning.enabled
                record.reasoning_effort = reasoning.effort
                record.reasoning_budget_tokens = reasoning.budget_tokens
                record.reasoning_show = reasoning.show
            record.updated_at = self._clock()
            return _model_view(record)

    def get_model(self, model_id: uuid.UUID) -> Model:
        with Session(self._engine) as db:
            return _model_view(self._load_model(db, model_id))

    def set_model_roles(
        self,
        model_id: uuid.UUID,
        roles: Sequence[str],
        *,
        release_roles: Callable[[Session, tuple[str, ...]], None] | None = None,
    ) -> Model:
        """Replace the roles the model fills: any combination, or none (then it is
        offered nowhere). Ticking ``embedding`` runs an embedding test and stores the
        vector dimension; when the model cannot embed, 422 ``embedding_test_failed``
        carries the provider's error and the roles stay as they were. The chat
        capabilities and ``test_ok`` change only through "Test connection". The probe
        talks to the provider outside any database transaction. When supplied, release
        removed Workspace roles in the transaction that saves the model."""
        wanted = _clean_roles(roles)
        gateway: Gateway | None = None
        tested_provider_state: tuple[str, str | None] = ("", None)
        with Session(self._engine) as db:
            model = self._load_model(db, model_id)
            provider = self._load_provider(db, model.provider_id)
            if "embedding" in wanted and "embedding" not in model.roles:
                gateway = self._gateway(provider, model.name)
                tested_provider_state = (provider.base_url, provider.secret_encrypted)
        dimension = _probe_embedding(gateway) if gateway is not None else None
        with Session(self._engine) as db, db.begin():
            record = self._load_model(db, model_id, lock=True)
            if gateway is not None:
                provider = self._load_provider(db, record.provider_id)
                if (provider.base_url, provider.secret_encrypted) != tested_provider_state:
                    raise ApiError(
                        409, "model_changed", "The provider changed meanwhile: try again."
                    )
                record.embedding_dimension = dimension
            elif "embedding" not in wanted:
                record.embedding_dimension = None
            if (
                "agent" in wanted
                and "agent" not in record.roles
                and record.context_window is not None
                and record.context_window < AGENT_MIN_CONTEXT
            ):
                raise _window_too_small(record.context_window, "roles")
            removed = tuple(role for role in record.roles if role not in wanted)
            if removed and release_roles is not None:
                release_roles(db, removed)
            record.roles = wanted
            record.updated_at = self._clock()
            return _model_view(record)

    def delete_model(self, model_id: uuid.UUID) -> None:
        with Session(self._engine) as db, db.begin():
            db.delete(self._load_model(db, model_id))

    def test_model(self, model_id: uuid.UUID) -> Model:
        """ "Test connection": run the probe against the provider and record the result.
        A failure is recorded (``test_ok = False`` with its code and a safe message), not
        raised. The probe talks to the provider outside any database transaction."""
        with Session(self._engine) as db:
            model = self._load_model(db, model_id)
            provider = self._load_provider(db, model.provider_id)
            name, roles, window = model.name, list(model.roles), model.context_window
            tested_provider_state = (provider.base_url, provider.secret_encrypted)
            gateway = self._gateway(provider, name)
        ollama = gateway.ollama_context() if "agent" in roles else None
        confirmed_only = any(r in ("agent", "light") for r in roles)
        result: ProbeResult = probe(
            gateway,
            chat=not roles or any(r not in NON_CHAT_ROLES for r in roles),
            embedding="embedding" in roles,
            context_window=window,
            vision="vision" in roles,
            rerank="rerank" in roles,
            confirmed_only=confirmed_only,
        )
        with Session(self._engine) as db, db.begin():
            record = self._load_model(db, model_id, lock=True)
            provider = self._load_provider(db, record.provider_id)
            if (
                record.name != name
                or (provider.base_url, provider.secret_encrypted) != tested_provider_state
            ):
                return _model_view(record)  # changed meanwhile: the result is stale
            caps = result.capabilities
            record.test_ok = result.ok
            record.test_error_code = result.error_code
            record.test_error = result.error
            record.last_tested_at = self._clock()
            # An unconfirmed feature (a temporary error) keeps what the model had before.
            if not (confirmed_only and caps.tool_calling is None):
                record.supports_tools = caps.tool_calling
            record.supports_streaming = caps.streaming
            if not (confirmed_only and caps.json_schema is None):
                record.supports_json_schema = caps.json_schema
            if caps.reasoning:  # detected: tick it; not detected: the admin's choice stands
                record.reasoning_enabled = True
            record.embedding_dimension = caps.embedding_dimension
            if record.context_window is None:
                record.context_window = caps.context_window
            view = _model_view(record)
            if result.ok and "agent" in view.roles:
                view = replace(view, warnings=view.warnings + _agent_test_warnings(view, ollama))
            if result.warnings:
                view = replace(view, warnings=view.warnings + result.warnings)
            return view

    # -- the gateway -----------------------------------------------------------------

    def list_provider_models(self, provider_id: uuid.UUID) -> ProviderModelList:
        """The provider's live model list with each name's ``registered`` flag. Listing
        failures are reported (``error_code`` / ``error``), not raised; ``supported`` is
        false when the adapter cannot list. Talks to the provider outside any transaction."""
        with Session(self._engine) as db:
            provider = self._load_provider(db, provider_id)
            registered = {m.name for m in self._models_of(db, provider_id)}
            gateway = self._gateway(provider, "")
        try:
            listed = gateway.list_models()
        except ListingUnsupported:
            return ProviderModelList(supported=False)
        except LlmError as exc:
            return ProviderModelList(supported=True, error_code=exc.code, error=exc.message)
        names = sorted(set(listed), key=str.lower)
        return ProviderModelList(
            supported=True, models=[ListedModel(n, n in registered) for n in names]
        )

    def gateway_for(self, model_id: uuid.UUID) -> Gateway:
        """The gateway for a registered model, carrying what its last test found. Other
        modules reach every model only through this."""
        with Session(self._engine) as db:
            model = self._load_model(db, model_id)
            provider = self._load_provider(db, model.provider_id)
            return self._gateway(provider, model.name, model)

    def setup_status(self) -> SetupStatus:
        with Session(self._engine) as db:
            rows = db.execute(
                sa.select(ModelRecord.test_ok, ProviderRecord.is_internal)
                .join(ProviderRecord, ProviderRecord.id == ModelRecord.provider_id)
                .where(sa.literal("agent") == sa.any_(ModelRecord.roles))
            ).all()
        tested = [internal for ok, internal in rows if ok]
        return SetupStatus(
            complete=bool(tested),
            has_agent_model=bool(rows),
            has_tested_agent_model=bool(tested),
            has_internal_agent_model=any(tested),
        )

    # -- internals -------------------------------------------------------------------

    def _gateway(
        self, provider: ProviderRecord, model_name: str, model: ModelRecord | None = None
    ) -> Gateway:
        config = AdapterConfig(
            base_url=provider.base_url,
            api_key=self._open(provider),
            timeout_seconds=provider.timeout_seconds,
        )
        capabilities = None
        reasoning = None
        if model is not None:
            if model.reasoning_enabled:
                reasoning = ReasoningSettings(
                    effort=None,  # the caller's effort per call; the stored one is not read
                    budget_tokens=model.reasoning_budget_tokens,
                    show=model.reasoning_show,
                )
            capabilities = Capabilities(
                tool_calling=model.supports_tools,
                streaming=model.supports_streaming,
                json_schema=model.supports_json_schema,
                context_window=model.context_window,
                embedding_dimension=model.embedding_dimension,
            )
        return Gateway(
            self._adapters(provider.adapter, config),
            model=model_name,
            capabilities=capabilities,
            sleep=self._sleep,
            reasoning=reasoning,
        )

    def _seal(self, api_key: str | None) -> str | None:
        return self._box.encrypt(api_key, context=API_KEY_CONTEXT) if api_key else None

    def _open(self, provider: ProviderRecord) -> str | None:
        if provider.secret_encrypted is None:
            return None
        try:
            return self._box.decrypt(provider.secret_encrypted, context=API_KEY_CONTEXT)
        except DecryptionError:
            raise ApiError(
                409,
                "llm_secret_unreadable",
                "The stored API key does not decrypt with DAWAM_ENCRYPTION_KEY. "
                "Enter the API key again.",
            ) from None

    @staticmethod
    def _clean(data: ProviderInput) -> ProviderInput:
        kinds = adapter_kinds()
        if data.adapter not in kinds:
            raise _invalid(f"The adapter must be one of: {', '.join(kinds)}.", "adapter")
        if not 1 <= data.timeout_seconds <= MAX_TIMEOUT_SECONDS:
            raise _invalid(
                f"The timeout must be between 1 and {MAX_TIMEOUT_SECONDS} seconds.",
                "timeout_seconds",
            )
        if data.api_key is not None and len(data.api_key) > API_KEY_MAX_LENGTH:
            raise _invalid(
                f"The API key must be at most {API_KEY_MAX_LENGTH} characters.", "api_key"
            )
        return ProviderInput(
            name=_text(data.name, "name", "name", NAME_MAX_LENGTH),
            base_url=_clean_url(data.base_url, data.adapter),
            is_internal=data.is_internal,
            adapter=data.adapter,
            api_key=data.api_key,
            timeout_seconds=data.timeout_seconds,
        )

    @staticmethod
    def _clean_name(data: ModelInput) -> str:
        return _text(data.name, "name", "model name", MODEL_NAME_MAX_LENGTH)

    @staticmethod
    def _commit(db: Session, code: str, message: str) -> None:
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise ApiError(409, code, message) from None

    @staticmethod
    def _models_of(db: Session, provider_id: uuid.UUID) -> list[ModelRecord]:
        return list(
            db.scalars(
                sa.select(ModelRecord)
                .where(ModelRecord.provider_id == provider_id)
                .order_by(ModelRecord.name)
            )
        )

    def _provider_view(self, db: Session, record: ProviderRecord) -> Provider:
        return _provider_view(record, self._models_of(db, record.id))

    @staticmethod
    def _load_provider(
        db: Session, provider_id: uuid.UUID, *, lock: bool = False
    ) -> ProviderRecord:
        query = sa.select(ProviderRecord).where(ProviderRecord.id == provider_id)
        record = db.scalars(query.with_for_update() if lock else query).first()
        if record is None:
            raise ApiError(404, "provider_not_found", "Provider not found.")
        return record

    @staticmethod
    def _load_model(db: Session, model_id: uuid.UUID, *, lock: bool = False) -> ModelRecord:
        query = sa.select(ModelRecord).where(ModelRecord.id == model_id)
        record = db.scalars(query.with_for_update() if lock else query).first()
        if record is None:
            raise ApiError(404, "model_not_found", "Model not found.")
        return record
