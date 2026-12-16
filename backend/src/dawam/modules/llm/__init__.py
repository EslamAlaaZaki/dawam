"""LLM module: the one gateway every AI feature goes through (spec §6.18).

Public interface. Other modules import only what is re-exported here:

- ``ProviderService``: the admin's registry of providers and models (``Provider``,
  ``Model``, ``ProviderInput``, ``ModelInput``, ``SetupStatus``). ``gateway_for(model_id)``
  is how any other module reaches a model: it returns a ``Gateway``. API keys are sealed
  with ``SecretBox`` and never returned.
- ``Gateway``: ``chat(messages, tools, stream) -> events``, ``embed(texts) -> vectors``,
  ``vision(prompt, images) -> events`` (``Image``s such as page images, through the adapter's
  optional ``vision`` method), ``rerank(query, documents) -> scores`` (the optional ``rerank``
  method; the ``rerank`` role) and ``capabilities()``. Messages, tool calls, stream events
  (``TextDelta``, ``ToolCallEvent``, ``Done``), ``Usage`` and errors (``LlmError`` with a
  common code) are normalised into one internal format (``Message``, ``ToolCall``, ``ToolSpec``,
  ``Capabilities``); rate limits and unavailability are retried with backoff.
- ``Adapter``: the protocol a provider family implements; ``adapter_for`` builds the
  ``openai_compatible`` one (vLLM, SGLang, Ollama, OpenAI and any server exposing
  ``/chat/completions`` and ``/embeddings``) or the ``anthropic`` one (Claude through
  the Messages API; chat only, no embeddings). Nothing else imports a vendor SDK.
- ``FakeAdapter`` (with ``Reply``): the scripted fake provider every test can use.
- ``RoleService``: monthly token budgets (installation and per Workspace) and usage.
  ``gateway_for_role(role, workspace_id=, user_id=)`` is how features call a model, resolved
  from the Workspace's Workspace Models (``agent``: its default agent model; ``light``: its
  default light model, else its default agent model; ``embedding``: its embedding model;
  ``vision``: its vision model, which is optional and reads scanned pages): the
  ``MeteredGateway`` checks the budgets before every call (429 ``token_budget_exhausted``) and
  records tokens per call, with what the call was made for (``feature`` and ``job_id``, from
  the ambient ``ai_call_context``: a job handler's, the assistant's or a search's, set with
  ``ai_call_context`` and ``default_ai_feature``), its duration and
  whether it failed.
- ``WorkspaceAiService``: a Workspace's AI settings (its Workspace Models, internal-only,
  data-sharing level; owners only, audited). ``policy(workspace_id)`` is the one
  ``DataSharingPolicy`` other modules ask before sending data to a model:
  ``policy.allows(DataSharingLevel.SAMPLES)`` (metadata is always shared; profiles,
  documents and samples are independent owner opt-ins). An internal-only Workspace takes only
  internal models, and its gateway refuses external providers for every role (409
  ``external_provider_refused``).
  ``on_workspace_created`` is the ``WorkspaceCreatedHook`` the composition root sets
  (``app.state.on_workspace_created``): it stores the creator's embedding, default agent and
  light models, and makes the Workspace internal-only when the installation has a tested
  internal agent model, decided in code. Changing the embedding model of a Workspace with
  indexed documents calls the ``EmbeddingModelChangedHook``
  (``app.state.on_embedding_model_changed``), which embeds them again (ADR 0006).
- ``document_ai_config(engine, workspace_id)``: the Workspace's effective Document AI
  settings (``DocumentAiConfig``: the RAG pipeline's chunking, indexing, retrieval and
  reranking knobs), which indexing and search read. Admins set the installation's values and
  the bounds owners override within; owners override the retrieval and chunking knobs per
  Workspace (``document_ai``: validated, versioned and audited).
- ``router``: ``GET|PUT /workspaces/{workspace_id}/ai-settings`` and
  ``GET|PUT /workspaces/{workspace_id}/document-ai`` (members read, owners
  change), ``GET /ai/new-workspace-models`` (the "New workspace" form's choices), then,
  admins only, ``/admin/llm/document-ai``, ``/admin/llm/budgets[...]``,
  ``/admin/llm/usage``, ``/admin/llm/providers[/{provider_id}[/models]]``,
  ``/admin/llm/models/{model_id}[/test]``, ``/admin/llm/setup`` and
  ``/admin/ai/jobs[/{key}]`` (the background AI explorer: model calls per job and per day of
  searches), admins only.

Owns the ``llm_providers``, ``llm_models``, ``llm_settings``, ``llm_workspace_budgets``,
``llm_usage``, ``llm_workspace_settings``, ``llm_workspace_models``,
``llm_document_ai_settings`` and ``llm_workspace_document_ai`` tables. Imports
``auth``, ``activity``, ``audit``, ``workspaces`` (for the admin policy) and ``jobs`` (the
background AI explorer reads the jobs its calls were made for).
"""

from fastapi import APIRouter

from .ai_jobs_api import router as ai_jobs_router
from .api import router as admin_router
from .call_context import (
    FEATURES,
    UNKNOWN_FEATURE,
    ai_call_context,
    default_ai_feature,
)
from .document_ai import DocumentAiConfig, document_ai_config
from .document_ai_api import admin_router as document_ai_admin_router
from .document_ai_api import router as document_ai_router
from .gateway import (
    CONTEXT_OVERFLOW,
    INVALID_TOOL_CALL,
    REASONING_EFFORTS,
    Adapter,
    Capabilities,
    ChatEvent,
    Done,
    Gateway,
    Image,
    LlmError,
    Message,
    OllamaContext,
    ReasoningDelta,
    ReasoningSettings,
    TextDelta,
    ToolCall,
    ToolCallEvent,
    ToolSpec,
    Usage,
)
from .internal.adapters import AdapterConfig, AdapterFactory, adapter_for, fake_adapter_factory
from .internal.fake import FakeAdapter, Reply
from .role_service import (
    MeteredGateway,
    ModelPrice,
    RoleService,
    UsageReport,
    call_cost,
)
from .service import (
    HNSW_MAX_DIMENSION,
    Model,
    ModelInput,
    Provider,
    ProviderInput,
    ProviderService,
    SetupStatus,
)
from .workspace_ai import (
    ApprovedModel,
    DataSharingLevel,
    DataSharingPolicy,
    EmbeddingModelChangedHook,
    WorkspaceAiService,
    WorkspaceAiSettings,
    WorkspaceAiView,
    lock_model_assignments,
    on_workspace_created,
    require_workspace_agent,
    workspace_document_sharing,
    workspace_embedding_model_id,
    workspace_has_agent,
    workspace_model_id,
)
from .workspace_ai_api import new_workspace_router
from .workspace_ai_api import router as workspace_ai_router

router = APIRouter()
router.include_router(admin_router)
router.include_router(document_ai_admin_router)
router.include_router(workspace_ai_router)
router.include_router(document_ai_router)
router.include_router(new_workspace_router)
router.include_router(ai_jobs_router)

__all__ = [
    "CONTEXT_OVERFLOW",
    "FEATURES",
    "HNSW_MAX_DIMENSION",
    "INVALID_TOOL_CALL",
    "REASONING_EFFORTS",
    "UNKNOWN_FEATURE",
    "Adapter",
    "AdapterConfig",
    "AdapterFactory",
    "ApprovedModel",
    "Capabilities",
    "ChatEvent",
    "DataSharingLevel",
    "DataSharingPolicy",
    "DocumentAiConfig",
    "Done",
    "EmbeddingModelChangedHook",
    "FakeAdapter",
    "Gateway",
    "Image",
    "LlmError",
    "Message",
    "MeteredGateway",
    "Model",
    "ModelInput",
    "ModelPrice",
    "OllamaContext",
    "Provider",
    "ProviderInput",
    "ProviderService",
    "ReasoningDelta",
    "ReasoningSettings",
    "Reply",
    "RoleService",
    "SetupStatus",
    "TextDelta",
    "ToolCall",
    "ToolCallEvent",
    "ToolSpec",
    "Usage",
    "UsageReport",
    "WorkspaceAiService",
    "WorkspaceAiSettings",
    "WorkspaceAiView",
    "adapter_for",
    "ai_call_context",
    "call_cost",
    "default_ai_feature",
    "document_ai_config",
    "fake_adapter_factory",
    "lock_model_assignments",
    "on_workspace_created",
    "require_workspace_agent",
    "router",
    "workspace_document_sharing",
    "workspace_embedding_model_id",
    "workspace_has_agent",
    "workspace_model_id",
]
