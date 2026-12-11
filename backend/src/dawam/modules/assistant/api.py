"""``/api/v1/workspaces/{workspace_id}/assistant``: conversations with the assistant and
the Server-Sent Events stream of its answers (spec §6.16, stories 141, 144, 151, 152). An
answer runs in the background: sending returns at once, and the stream replays and follows
it from any page or tab (ADR 0015).

Handlers only translate HTTP to ``AssistantService`` calls; the service authorizes every
call through the workspaces module's policy, so no handler looks at roles.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, StringConstraints

from dawam.modules.auth import CurrentUser

from .assembly import build_assistant_service
from .internal.mentions import MAX_MENTION_IDS, MAX_MENTIONS
from .live import Event
from .service import (
    AssistantService,
    ChatMessage,
    Conversation,
    ConversationDetail,
    FeedbackItem,
    FeedbackView,
    PageContext,
    RunView,
    Started,
)
from .tables import FEEDBACK_COMMENT_MAX_LENGTH, MESSAGE_MAX_LENGTH, TITLE_MAX_LENGTH

router = APIRouter(prefix="/workspaces/{workspace_id}/assistant", tags=["assistant"])


def assistant_service(request: Request) -> AssistantService:
    state = request.app.state
    return build_assistant_service(
        state.engine,
        state.settings,
        state.services.clock,
        jobs=state.services.jobs,
        storage=state.storage,
        document_search=state.document_search,
        llm_adapters=state.services.llm_adapters,
        web_network=getattr(state.services, "web_network", None),
        live=state.assistant_live,
        runner=state.assistant_runner,
    )


AssistantServiceDep = Annotated[AssistantService, Depends(assistant_service)]


class ConversationOut(BaseModel):
    id: uuid.UUID
    title: str
    shared_with_workspace: bool = Field(
        description="Every member of the Workspace may read it; its Owners and Editors may "
        "post to it."
    )
    mine: bool = Field(description="You started it: only you may share or unshare it.")
    can_post: bool = Field(
        description="You may post: you started it, or you are an Owner or Editor and it is "
        "shared. Viewers only read."
    )
    created_at: datetime
    updated_at: datetime
    model_id: uuid.UUID | None = Field(
        description="The model picked for the last message, used again until another is "
        "picked; none until one is."
    )
    effort: Literal["low", "medium", "high"] | None = Field(
        description="The reasoning effort picked for the last message, used again until another "
        "is picked; none is medium. Only a reasoning model uses it."
    )
    activity: Literal["answering", "needs_reply"] | None = Field(
        default=None,
        description="In the list only: `answering` (the assistant is answering in it), "
        "`needs_reply` (one of its assistant jobs waits for an answer) or none.",
    )


class ConversationList(BaseModel):
    items: list[ConversationOut]


class ConversationSearchHit(BaseModel):
    kind: Literal["conversation", "message", "job_summary"] = Field(
        description="A conversation matched by its title, a message of one, or the outcome "
        "an assistant job wrote into one."
    )
    conversation_id: uuid.UUID
    conversation_title: str
    shared_with_workspace: bool
    mine: bool = Field(description="You started the conversation.")
    message_id: uuid.UUID | None = Field(description="The matching message; none for a title.")
    snippet: str = Field(description="A short stretch of text around the match.")
    at: datetime


class ConversationSearchResults(BaseModel):
    items: list[ConversationSearchHit]


class ToolCallOut(BaseModel):
    name: str
    arguments: dict[str, Any]
    status: str = Field(description="`ok`, `refused`, `error` or `skipped` (over the cap).")
    duration_ms: int
    result: dict[str, Any] | None = Field(
        default=None,
        description="What the tool kept of its result. A source query: `columns`, `row_count`, "
        "`duration_ms` and `can_write` (the Connection user could change data: warn), "
        "never a row.",
    )
    flagged: list[str] = Field(
        default_factory=list,
        description="Documents (or the tool) whose result looked like a prompt injection. "
        "The text still reached the model, wrapped with a warning.",
    )


class FeedbackOut(BaseModel):
    rating: Literal["up", "down"]
    comment: str | None
    updated_at: datetime


class RunOut(BaseModel):
    id: uuid.UUID
    status: str = Field(
        description="`running`, `completed`, `tool_limit` (the cap was reached), `cancelled` "
        "(stopped, or its conversation deleted) or `failed` (`error_code` `interrupted`: lost "
        "with its server process)."
    )
    tool_calls: list[ToolCallOut]
    input_tokens: int
    output_tokens: int
    duration_ms: int
    error_code: str | None = Field(description="Why the run failed, e.g. `token_budget_exhausted`.")
    error_message: str | None = Field(description="The reason to show the member.")
    feedback: FeedbackOut | None = Field(
        default=None, description="Your own rating of the run's answer, if you gave one."
    )


class FeedbackRequest(BaseModel):
    rating: Literal["up", "down"]
    comment: Annotated[
        str | None, StringConstraints(strip_whitespace=True, max_length=FEEDBACK_COMMENT_MAX_LENGTH)
    ] = Field(default=None, description="Optional: what was good or wrong about the answer.")


class FeedbackItemOut(BaseModel):
    run_id: uuid.UUID
    conversation_id: uuid.UUID
    member_email: str | None
    rating: Literal["up", "down"]
    comment: str | None
    question: str
    answer: str
    tools: list[str] = Field(description="Names of the tools the run called.")
    created_at: datetime
    updated_at: datetime


class FeedbackList(BaseModel):
    items: list[FeedbackItemOut]


class EvalCaseCandidate(BaseModel):
    id: str = Field(description="`feedback-<run id>`: stable across exports.")
    input: str = Field(description="The question the member asked.")
    observed_answer: str
    expected_tools: list[str] = Field(description="The tools the run called.")
    label: Literal["up", "down"] = Field(
        description="Down: a failure to turn into a regression case; up: a keeper."
    )
    note: str | None = Field(description="The member's comment.")


class EvalCaseCandidates(BaseModel):
    cases: list[EvalCaseCandidate]


class SenderOut(BaseModel):
    id: uuid.UUID
    email: str


class MentionSourceOut(BaseModel):
    kind: Literal["source_system", "data_warehouse"]
    id: uuid.UUID = Field(description="The Source System's or the Data Warehouse's id.")
    label: str = Field(description="The Source System's name, or `Data Warehouse`.")


class MentionedFileOut(BaseModel):
    file_id: uuid.UUID
    name: str = Field(
        description="The file's current path; the path it had when mentioned once deleted."
    )
    source: MentionSourceOut
    deleted: bool = Field(description="The file no longer exists.")


class MessageOut(BaseModel):
    id: uuid.UUID
    role: str
    content: str
    created_at: datetime
    run: RunOut | None = Field(description="On a member's message: the run that answered it.")
    sender: SenderOut | None = Field(
        description="On a member's message: who sent it. None on the assistant's replies."
    )
    model: str | None = Field(
        description="On a reply: the display name of the model that answered."
    )
    fell_back: bool = Field(
        default=False,
        description="On a reply: a fallback model wrote it, because the model picked (or the "
        "Workspace's default) failed. Shown as `<model> (fallback)`.",
    )
    files: list[MentionedFileOut] = Field(
        default_factory=list,
        description="On a member's message: the Workspace files it @mentioned.",
    )


class ConversationDetailOut(BaseModel):
    conversation: ConversationOut
    messages: list[MessageOut]


class CreateConversationRequest(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, max_length=TITLE_MAX_LENGTH)] = (
        Field(default="", description="Optional; the first message names it otherwise.")
    )


class UpdateConversationRequest(BaseModel):
    title: Annotated[
        str | None, StringConstraints(strip_whitespace=True, max_length=TITLE_MAX_LENGTH)
    ] = None
    shared_with_workspace: bool | None = Field(
        default=None, description="Share with, or stop sharing with, the Workspace's members."
    )


class PageContextIn(BaseModel):
    type: Annotated[str, StringConstraints(min_length=1, max_length=40)] = Field(
        description="What the page shows, e.g. `kpi`."
    )
    id: Annotated[str, StringConstraints(max_length=64)] | None = None
    label: Annotated[str, StringConstraints(max_length=200)] | None = Field(
        default=None, description="The object's name, as the page shows it."
    )


class SendMessageRequest(BaseModel):
    content: Annotated[str, StringConstraints(max_length=MESSAGE_MAX_LENGTH * 2)] = Field(
        description=f"The member's message, 1 to {MESSAGE_MAX_LENGTH} characters."
    )
    context: PageContextIn | None = Field(
        default=None, description="The object on the current page; everything else is fetched."
    )
    model_id: uuid.UUID | None = Field(
        default=None,
        description="The model to answer with: one of the Workspace's agent models "
        "(422 `model_not_allowed` otherwise). Omitted: the "
        "conversation's last pick, else the Workspace's agent model.",
    )
    effort: Literal["low", "medium", "high"] | None = Field(
        default=None,
        description="The reasoning effort for this message, kept for the conversation. Omitted: "
        "the conversation's last pick, else medium. Ignored by a model that does not reason.",
    )
    file_ids: list[uuid.UUID] = Field(
        default_factory=list,
        max_length=MAX_MENTION_IDS,
        description=f"Workspace files the member @mentions (at most {MAX_MENTIONS}; duplicates "
        "count once), from `searchWorkspaceFiles`. Their text goes with this message within a "
        "budget, else a reference to them. 404 for a file not in the Workspace, 422 "
        "`file_has_no_text`.",
    )


def _conversation(view: Conversation) -> ConversationOut:
    return ConversationOut(
        id=view.id,
        title=view.title,
        shared_with_workspace=view.shared_with_workspace,
        mine=view.mine,
        can_post=view.can_post,
        created_at=view.created_at,
        updated_at=view.updated_at,
        model_id=view.model_id,
        effort=view.effort,  # type: ignore[arg-type]
        activity=view.activity,
    )


def _run(view: RunView) -> RunOut:
    return RunOut(
        id=view.id,
        status=view.status,
        tool_calls=[
            ToolCallOut(
                name=c.name,
                arguments=c.arguments,
                status=c.status,
                duration_ms=c.duration_ms,
                result=c.result,
                flagged=c.flagged,
            )
            for c in view.tool_calls
        ],
        input_tokens=view.input_tokens,
        output_tokens=view.output_tokens,
        duration_ms=view.duration_ms,
        error_code=view.error_code,
        error_message=view.error_message,
        feedback=_feedback(view.feedback) if view.feedback else None,
    )


def _feedback(view: FeedbackView) -> FeedbackOut:
    return FeedbackOut(rating=view.rating, comment=view.comment, updated_at=view.updated_at)


def _feedback_item(view: FeedbackItem) -> FeedbackItemOut:
    return FeedbackItemOut(**view.__dict__)


def _message(view: ChatMessage) -> MessageOut:
    return MessageOut(
        id=view.id,
        role=view.role,
        content=view.content,
        created_at=view.created_at,
        run=_run(view.run) if view.run else None,
        sender=SenderOut(id=view.sender.id, email=view.sender.email) if view.sender else None,
        model=view.model,
        fell_back=view.fell_back,
        files=[
            MentionedFileOut(
                file_id=f.file_id,
                name=f.name,
                source=MentionSourceOut(
                    kind=f.source_kind,  # type: ignore[arg-type]
                    id=f.source_id,
                    label=f.source_label,
                ),
                deleted=f.deleted,
            )
            for f in view.files
        ],
    )


def _detail(view: ConversationDetail) -> ConversationDetailOut:
    return ConversationDetailOut(
        conversation=_conversation(view.conversation),
        messages=[_message(m) for m in view.messages],
    )


@router.get("/conversations", operation_id="listAssistantConversations")
def list_conversations(
    workspace_id: uuid.UUID, user: CurrentUser, service: AssistantServiceDep
) -> ConversationList:
    """Your conversations in the Workspace and those members shared, newest first (any
    member; read-only once the Workspace is archived)."""
    return ConversationList(
        items=[_conversation(c) for c in service.list_conversations(user, workspace_id)]
    )


@router.get("/conversations/search", operation_id="searchAssistantConversations")
def search_conversations(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    service: AssistantServiceDep,
    q: Annotated[str, Query(max_length=200, description="Text to look for (case-insensitive).")],
) -> ConversationSearchResults:
    """Search the titles and messages of your conversations and those members shared,
    including the outcomes of assistant jobs, newest first. Somebody else's private
    conversation never matches (any member; 404 for non-members)."""
    return ConversationSearchResults(
        items=[
            ConversationSearchHit(
                kind=h.kind,
                conversation_id=h.conversation_id,
                conversation_title=h.conversation_title,
                shared_with_workspace=h.shared_with_workspace,
                mine=h.mine,
                message_id=h.message_id,
                snippet=h.snippet,
                at=h.at,
            )
            for h in service.search_conversations(user, workspace_id, q)
        ]
    )


@router.post("/conversations", status_code=201, operation_id="createAssistantConversation")
def create_conversation(
    workspace_id: uuid.UUID,
    body: CreateConversationRequest,
    user: CurrentUser,
    service: AssistantServiceDep,
) -> ConversationOut:
    """Start a conversation, private to you. 409 `workspace_archived`."""
    return _conversation(service.create_conversation(user, workspace_id, title=body.title))


@router.get("/conversations/{conversation_id}", operation_id="getAssistantConversation")
def get_conversation(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    user: CurrentUser,
    service: AssistantServiceDep,
) -> ConversationDetailOut:
    """A conversation with its messages, and per answer the tools used, tokens and duration.
    404 for somebody else's private conversation."""
    return _detail(service.get_conversation(user, workspace_id, conversation_id))


@router.patch("/conversations/{conversation_id}", operation_id="updateAssistantConversation")
def update_conversation(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    body: UpdateConversationRequest,
    user: CurrentUser,
    service: AssistantServiceDep,
) -> ConversationOut:
    """Rename a conversation or share it with the Workspace's members. 403
    `not_your_conversation` for a shared conversation somebody else started."""
    return _conversation(
        service.update_conversation(
            user,
            workspace_id,
            conversation_id,
            title=body.title,
            shared_with_workspace=body.shared_with_workspace,
        )
    )


@router.delete(
    "/conversations/{conversation_id}",
    status_code=204,
    operation_id="deleteAssistantConversation",
)
def delete_conversation(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    user: CurrentUser,
    service: AssistantServiceDep,
) -> Response:
    """Delete a conversation you started; it is gone for every member (soft delete), and an
    answer it is running is stopped. 403
    `not_your_conversation` for a shared conversation somebody else started, 409
    `workspace_archived`."""
    service.delete_conversation(user, workspace_id, conversation_id)
    return Response(status_code=204)


class SentOut(BaseModel):
    run_id: uuid.UUID = Field(description="The run answering the message.")
    message_id: uuid.UUID = Field(description="The member's message.")


def _sent(started: Started) -> SentOut:
    return SentOut(run_id=started.run_id, message_id=started.message_id)


async def _frames(events: AsyncIterator[Event]) -> AsyncIterator[str]:
    async for name, data in events:
        yield f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post(
    "/conversations/{conversation_id}/messages",
    status_code=202,
    operation_id="sendAssistantMessage",
)
def send_message(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    body: SendMessageRequest,
    user: CurrentUser,
    service: AssistantServiceDep,
) -> SentOut:
    """Ask the assistant. The message is saved and the answer starts in the background, so
    closing the page never stops it; read it with `streamAssistantAnswer`. Refusals: 409
    `workspace_archived`, 409 `run_in_progress`, 403 `read_only_conversation` for a Viewer in
    a shared conversation, 404 for somebody else's private one, 422 `invalid_message`; for
    `file_ids`, 404 for a file not in the Workspace, 422 `file_has_no_text` or
    `too_many_files`. The run uses the sender's permissions."""
    context = (
        PageContext(body.context.type, body.context.id, body.context.label)
        if body.context
        else None
    )
    return _sent(
        service.send_message(
            user,
            workspace_id,
            conversation_id,
            body.content,
            context,
            body.model_id,
            body.effort,
            body.file_ids,
        )
    )


@router.post(
    "/conversations/{conversation_id}/retry",
    status_code=202,
    operation_id="retryAssistantAnswer",
)
def retry_answer(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    user: CurrentUser,
    service: AssistantServiceDep,
) -> SentOut:
    """Ask the last message again, with the same files, page, model and effort, when its
    answer failed or was interrupted; the failed reply is replaced. 409 `nothing_to_retry`
    otherwise (after Stop, or a finished answer), 409 `run_in_progress`."""
    return _sent(service.retry(user, workspace_id, conversation_id))


@router.get(
    "/conversations/{conversation_id}/stream",
    operation_id="streamAssistantAnswer",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "A Server-Sent Events stream of the conversation's current answer: "
            "every event so far, then each as it comes. `started` (run and message ids), "
            "`text` (an answer fragment), `reasoning` (a piece of the model's thinking, only "
            "for a model set to show it; never saved), `step` (a tool call starting: `name`, "
            "`arguments`), `tool` (a finished tool call: name, arguments, status, duration), "
            "then one `done` with the run (status, tools, tokens, duration and, when it could "
            "not finish, `error_code` and `error_message`), the model that answered "
            "(`model`, `model_id`), `fell_back` and `pick_moved` (the conversation's pick is "
            "now that model). Every event carries `run_id`. With nothing running, only the "
            "last run's `done`, from what was saved; with no run, nothing.",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        }
    },
)
def stream_answer(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    user: CurrentUser,
    service: AssistantServiceDep,
) -> StreamingResponse:
    """Follow the conversation's answer live; closing it leaves the answer running (any
    member who can read the conversation; 404 otherwise)."""
    events = service.stream(user, workspace_id, conversation_id)
    return StreamingResponse(
        _frames(events),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post(
    "/conversations/{conversation_id}/stop",
    status_code=204,
    operation_id="stopAssistantResponse",
)
def stop_response(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    user: CurrentUser,
    service: AssistantServiceDep,
) -> Response:
    """Stop the conversation's running answer, from any page or tab; what was written so far
    is kept and the run ends `cancelled`."""
    service.stop(user, workspace_id, conversation_id)
    return Response(status_code=204)


@router.put(
    "/conversations/{conversation_id}/runs/{run_id}/feedback",
    operation_id="rateAssistantAnswer",
)
def rate_answer(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    body: FeedbackRequest,
    user: CurrentUser,
    service: AssistantServiceDep,
) -> FeedbackOut:
    """Rate an answer up or down, with an optional comment. Rating again replaces your
    rating (one per member and answer). Any member who can read the conversation; 404 for
    an unknown run, 409 `workspace_archived`."""
    return _feedback(
        service.rate_answer(user, workspace_id, conversation_id, run_id, body.rating, body.comment)
    )


@router.get("/feedback", operation_id="listAssistantFeedback")
def list_feedback(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    service: AssistantServiceDep,
    rating: Literal["up", "down"] | None = None,
) -> FeedbackList:
    """Members' ratings of answers with the question, answer and tools, newest first
    (Workspace Owners and admins; 403 otherwise)."""
    return FeedbackList(
        items=[_feedback_item(i) for i in service.list_feedback(user, workspace_id, rating=rating)]
    )


@router.get("/feedback/eval-candidates", operation_id="exportAssistantEvalCandidates")
def export_eval_candidates(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    service: AssistantServiceDep,
    rating: Literal["up", "down"] | None = "down",
) -> EvalCaseCandidates:
    """The rated answers as eval-case candidates to review and add to the eval suite
    (Workspace Owners and admins). Only thumbs-down by default; `rating` picks the other."""
    return EvalCaseCandidates(
        cases=[
            EvalCaseCandidate(
                id=f"feedback-{i.run_id}",
                input=i.question,
                observed_answer=i.answer,
                expected_tools=i.tools,
                label=i.rating,
                note=i.comment,
            )
            for i in service.list_feedback(user, workspace_id, rating=rating)
        ]
    )
