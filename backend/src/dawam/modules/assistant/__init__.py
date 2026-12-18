"""Assistant module: the chat panel's backend and the agent loop (spec §6.16, Epic Q).

Public interface. Other modules import only what is re-exported here:

- ``AssistantService``: a member's conversations in a Workspace (private to them unless
  shared with the Workspace's members; read-only in an archived Workspace) and
  ``send_message`` (and ``retry``), which stores the message and starts the tool-use loop in
  the app's ``AnswerRunner``; ``stream`` replays and follows its events from ``LiveEvents``
  (Redis Streams, ADR 0015), the database staying the record. ``close_lost_runs`` closes a
  run whose process died as ``interrupted`` (at startup and on each read). The loop depends
  only on the
  ``llm`` module's gateway interface: every model call goes through
  ``RoleService.gateway_for_role``, so budgets and the internal-only restriction apply.
- The tool registry (``ToolRegistry``): every tool call is authorized through the
  workspaces module's ``can`` as the requesting user (a viewer's chat can only use read
  tools) and respects the Workspace's data-sharing level. Tool results, page context and
  everything read from the Workspace reach the model as quoted data.
- Long tasks as jobs (story 153): the ``start_job`` tool hands a task to an ``assistant_task``
  background job (``ASSISTANT_JOB``), run by ``AssistantService.run_job`` with a higher tool-call
  cap; it logs progress and reports into the conversation.
  ``build_assistant_service`` assembles the service for both the API and the worker.
- KPI suggestions per Source System (spec §6.13, story 75): ``AssistantService.kpi_suggestions``
  (``KpiSuggestionJobs``) starts a ``kpi_suggest`` job (``KPI_SUGGEST_JOB``, one per system at a
  time, owners and editors) whose scope the server pins: lookup tools for that system only and
  every KPI under it in every review state in the task; suggestions based on tables outside it
  are dropped and counted in the job's result. ``start_dw`` runs it at Data Warehouse scope
  (one per Workspace, only with two or more Source Systems or a DW model): cross-system
  suggestions only, with formula SQL once the DW model exists.
- The AI review of the whole Data Warehouse (spec §6.11): ``AssistantService.ai_review``
  (``AiReviewJobs``) starts an ``ai_review`` job (``AI_REVIEW_JOB``, one per Workspace, owners
  and editors): agent passes over every table, KPI and area, each ending with
  ``submit_ai_review``, then a merge and a classification call; the warehouse module's
  ``EvaluationService`` scores the findings by rule and stores them; ``POST|GET
  /workspaces/{workspace_id}/data-warehouse/evaluations``.
- ``router``: ``GET|POST /workspaces/{workspace_id}/assistant/conversations``,
  ``GET|PATCH .../conversations/{conversation_id}``, ``POST .../conversations/{id}/messages``
  and ``.../retry`` (start an answer), ``GET .../conversations/{id}/stream`` (its events over
  Server-Sent Events), ``POST .../conversations/{id}/stop``,
  ``PUT .../conversations/{id}/runs/{run_id}/feedback`` (a member's up/down rating and
  comment on an answer) and, for Owners and admins, ``GET .../feedback`` and
  ``GET .../feedback/eval-candidates``; ``POST|GET
  /workspaces/{workspace_id}/systems/{system_id}/kpi-suggestions`` and ``POST|GET
  /workspaces/{workspace_id}/data-warehouse/kpi-suggestions`` (start the job, or read the
  latest); for installation admins, the run explorer:
  ``GET /admin/assistant/runs`` and ``GET /admin/assistant/runs/{run_id}`` (steps, redacted
  prompts, tokens, cost, prompt version and feedback).

Owns the ``assistant_conversations``, ``assistant_messages``, ``assistant_message_files``
(files a member @mentioned), ``assistant_runs`` and ``assistant_run_feedback`` tables.
Imports ``auth``, ``workspaces``, ``jobs``, ``llm``, ``files``, ``kpis``,
``notifications``, ``sources``, ``warehouse`` and ``web``.
"""

from fastapi import APIRouter

from .admin_api import router as admin_router
from .ai_review import AI_REVIEW_JOB, AiReviewJobs
from .ai_review_api import router as ai_review_router
from .api import router as chat_router
from .assembly import build_assistant_service
from .dw_generation import DW_GENERATE_JOB, DwGenerationJobs
from .dw_generation_api import router as dw_generation_router
from .internal.agent import DEFAULT_MAX_JOB_TOOL_CALLS, DEFAULT_MAX_TOOL_CALLS
from .internal.injection import configure_injection_check
from .internal.tools import ASSISTANT_JOB, ToolRegistry, ToolServices
from .kpi_auto_link import KPI_AUTO_LINK_JOB, KpiAutoLinkJobs
from .kpi_job_api import auto_link_router
from .kpi_job_api import dw_router as dw_kpi_job_router
from .kpi_job_api import router as kpi_job_router
from .kpi_suggestions import KPI_SUGGEST_JOB, KpiSuggestionJobs
from .live import AnswerRunner, LiveEvents
from .mapping_draft_api import router as mapping_draft_router
from .mapping_drafts import MAPPING_DRAFT_JOB, MappingDraftJobs
from .service import (
    AssistantService,
    ChatMessage,
    Completed,
    Conversation,
    ConversationDetail,
    FeedbackItem,
    FeedbackView,
    PageContext,
    RunView,
    Sender,
    Started,
    ToolCallView,
    close_lost_runs,
    stop_workspace_replies,
)

router = APIRouter()
router.include_router(chat_router)
router.include_router(admin_router)
router.include_router(kpi_job_router)
router.include_router(dw_kpi_job_router)
router.include_router(auto_link_router)
router.include_router(dw_generation_router)
router.include_router(mapping_draft_router)
router.include_router(ai_review_router)

__all__ = [
    "AI_REVIEW_JOB",
    "ASSISTANT_JOB",
    "DEFAULT_MAX_JOB_TOOL_CALLS",
    "DEFAULT_MAX_TOOL_CALLS",
    "DW_GENERATE_JOB",
    "KPI_AUTO_LINK_JOB",
    "KPI_SUGGEST_JOB",
    "MAPPING_DRAFT_JOB",
    "AiReviewJobs",
    "AnswerRunner",
    "AssistantService",
    "ChatMessage",
    "Completed",
    "Conversation",
    "ConversationDetail",
    "DwGenerationJobs",
    "FeedbackItem",
    "FeedbackView",
    "KpiAutoLinkJobs",
    "KpiSuggestionJobs",
    "LiveEvents",
    "MappingDraftJobs",
    "PageContext",
    "RunView",
    "Sender",
    "Started",
    "ToolCallView",
    "ToolRegistry",
    "ToolServices",
    "build_assistant_service",
    "close_lost_runs",
    "configure_injection_check",
    "router",
    "stop_workspace_replies",
]
