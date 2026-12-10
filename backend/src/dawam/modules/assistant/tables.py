"""The assistant module's tables. Private: only this module reads or writes them."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from dawam.platform.db import Base

TITLE_MAX_LENGTH = 200
MESSAGE_MAX_LENGTH = 8000
ERROR_MAX_LENGTH = 1000
FEEDBACK_COMMENT_MAX_LENGTH = 1000
FILE_NAME_MAX_LENGTH = 255
SOURCE_NAME_MAX_LENGTH = 200


class ConversationRecord(Base):
    """A member's conversation with the assistant in one Workspace: private to its owner
    unless shared with the Workspace's members (spec story 151)."""

    __tablename__ = "assistant_conversations"
    __table_args__ = (
        sa.Index("ix_assistant_conversations_workspace_user", "workspace_id", "user_id"),
        sa.CheckConstraint("last_effort IN ('low', 'medium', 'high')", name="last_effort"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(sa.String(TITLE_MAX_LENGTH))
    shared_with_workspace: Mapped[bool]
    last_model_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("llm_models.id", ondelete="SET NULL")
    )
    """The model picked for the last message; used again until another is picked."""
    last_effort: Mapped[str | None] = mapped_column(sa.String)
    """The reasoning effort (``low``, ``medium`` or ``high``) picked for the last message; none
    is medium. Used for the conversation's later messages and background jobs."""
    summary: Mapped[str | None] = mapped_column(sa.Text)
    """Compaction: a summary of the turns up to ``summary_through``, which are no longer sent."""
    summary_through: Mapped[int | None]
    """The position of the last message the summary covers."""
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    """Set when its starter deleted it: kept (its runs stay in the logs) but gone for everyone."""


class MessageRecord(Base):
    """One turn of a conversation: what the member asked, or what the assistant answered."""

    __tablename__ = "assistant_messages"
    __table_args__ = (
        sa.CheckConstraint("role IN ('user', 'assistant')", name="role"),
        sa.UniqueConstraint("conversation_id", "position"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("assistant_conversations.id", ondelete="CASCADE")
    )
    position: Mapped[int]
    """1, 2, 3, ... within the conversation: the order of the turns."""
    role: Mapped[str] = mapped_column(sa.String(16))
    sender_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("users.id", ondelete="SET NULL")
    )
    """The member who sent a ``user`` message; none on the assistant's replies."""
    model_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("llm_models.id", ondelete="SET NULL")
    )
    """On an answer: the model that wrote it."""
    fell_back: Mapped[bool] = mapped_column(default=False, server_default=sa.false())
    """On an answer: ``model_id`` is a fallback model that took over because the model the run
    was given failed."""
    content: Mapped[str] = mapped_column(sa.Text)
    page_context: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    """On a member's message: the page it was sent from (``type``, ``id``, ``label``), so a
    retry asks again from the same page."""
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class MessageFileRecord(Base):
    """A Workspace file a member @mentioned in a message: that message was answered with the
    file's text, or a reference to it when over the budget or withheld (#659). Kept when the
    file is deleted, so the message still names it."""

    __tablename__ = "assistant_message_files"
    __table_args__ = (
        sa.CheckConstraint(
            "source_kind IN ('source_system', 'data_warehouse')", name="source_kind"
        ),
    )

    message_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("assistant_messages.id", ondelete="CASCADE"), primary_key=True
    )
    file_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    """The mentioned file (no foreign key: the mention outlives a deleted file)."""
    file_name: Mapped[str] = mapped_column(sa.String(FILE_NAME_MAX_LENGTH))
    """The file's path, folders included, when it was mentioned; shown once it is deleted."""
    source_kind: Mapped[str] = mapped_column(sa.String(16))
    """``source_system`` or ``data_warehouse``: whose file area the file was in."""
    source_id: Mapped[uuid.UUID]
    """The Source System or Data Warehouse (no foreign key: it depends on ``source_kind``)."""
    source_name: Mapped[str] = mapped_column(sa.String(SOURCE_NAME_MAX_LENGTH))
    """The Source System's name, or ``Data Warehouse``, when the file was mentioned."""


class RunRecord(Base):
    """One run of the agent loop answering a message: its tools, tokens and duration
    (spec §6.16 "Every run is logged")."""

    __tablename__ = "assistant_runs"
    __table_args__ = (
        sa.CheckConstraint(
            "status IN ('running', 'completed', 'tool_limit', 'cancelled', 'failed')",
            name="status",
        ),
        sa.Index("ix_assistant_runs_conversation_started", "conversation_id", "started_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("assistant_conversations.id", ondelete="CASCADE")
    )
    user_message_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("assistant_messages.id", ondelete="CASCADE")
    )
    answer_message_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("assistant_messages.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(sa.String(16))
    cancel_requested: Mapped[bool]
    tool_calls: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    """``name``, ``arguments``, ``status`` and ``duration_ms`` of each tool call."""
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    duration_ms: Mapped[int]
    prompt_version: Mapped[str | None] = mapped_column(sa.String(32))
    """Id of the system prompt and tool prompts the run was given (``prompt_version``)."""
    error_code: Mapped[str | None] = mapped_column(sa.String(64))
    error_message: Mapped[str | None] = mapped_column(sa.String(ERROR_MAX_LENGTH))
    started_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class RunToolResultRecord(Base):
    """The full result of one tool call of a run, as the model received it, so a follow-up
    question can send it again and the run explorer can show it (redacted). Kept as long as the
    run: deleted with its conversation or Workspace. Plain JSON like messages; older runs have
    none."""

    __tablename__ = "assistant_run_tool_results"
    __table_args__ = (
        sa.CheckConstraint("sent_mode IN ('full', 'digest_over_cap')", name="sent_mode"),
        sa.UniqueConstraint("run_id", "tool_call_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("assistant_runs.id", ondelete="CASCADE")
    )
    tool_call_id: Mapped[str] = mapped_column(sa.String(128))
    """The id the model gave the call, pairing the result with its call."""
    position: Mapped[int]
    """The order of the call within the run."""
    name: Mapped[str] = mapped_column(sa.String(128))
    arguments: Mapped[dict[str, Any]] = mapped_column(JSONB)
    """The call's arguments as the model sent them (unredacted, like the result)."""
    status: Mapped[str] = mapped_column(sa.String(16))
    content: Mapped[str] = mapped_column(sa.Text)
    """The result text exactly as the model received it."""
    digest: Mapped[str | None] = mapped_column(sa.Text)
    """The short form sent instead of ``content`` when it is not sent in full."""
    flagged: Mapped[list[str]] = mapped_column(JSONB)
    """What of the result looked like a prompt injection."""
    columns: Mapped[list[str] | None] = mapped_column(JSONB)
    """For a tabular result (a query), the column names; else ``None``."""
    rows: Mapped[list[list[Any]] | None] = mapped_column(JSONB)
    """For a tabular result, the rows the tool returned."""
    row_count: Mapped[int | None]
    token_size: Mapped[int]
    """Estimated tokens of ``content``."""
    sent_mode: Mapped[str] = mapped_column(sa.String(16))
    """``full``: sent again with follow-ups; ``digest_over_cap``: over the size cap, so only
    ``digest`` is sent."""


class RunFeedbackRecord(Base):
    """A member's rating of the answer of one run: one per member and run, changeable."""

    __tablename__ = "assistant_run_feedback"
    __table_args__ = (
        sa.CheckConstraint("rating IN ('up', 'down')", name="rating"),
        sa.UniqueConstraint("run_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("assistant_runs.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("users.id", ondelete="CASCADE"))
    rating: Mapped[str] = mapped_column(sa.String(8))
    comment: Mapped[str | None] = mapped_column(sa.String(FEEDBACK_COMMENT_MAX_LENGTH))
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
