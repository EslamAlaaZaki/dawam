"""The files module's tables. Private: only this module reads or writes them."""

from __future__ import annotations

import re
import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import UserDefinedType

from dawam.platform.db import Base

PATH_MAX_LENGTH = 255
MIME_MAX_LENGTH = 100
SECTION_MAX_LENGTH = 200
PARTLY_EMBEDDED = "{refused} of {total} passages could not be embedded: {reason}"
"""The ``embedding_error`` of a file some of whose passages have a vector."""
_PARTLY_EMBEDDED = re.compile(r"\d+ of \d+ passages could not be embedded: ")


def is_text_only(embedding_error: str | None) -> bool:
    """Whether a file with this ``embedding_error`` has no vector at all (searched by
    full-text only), as opposed to one partly embedded (``PARTLY_EMBEDDED``)."""
    return embedding_error is not None and not _PARTLY_EMBEDDED.match(embedding_error)


class WorkspaceFileRecord(Base):
    """One file in a file area (spec §6.17). A *document* is an uploaded file of a
    Source System's area that has extracted text; there is no separate document model."""

    __tablename__ = "workspace_files"
    __table_args__ = (
        sa.UniqueConstraint("workspace_id", "owner_kind", "owner_id", "path"),
        sa.CheckConstraint("owner_kind IN ('source_system', 'data_warehouse')", name="owner_kind"),
        sa.CheckConstraint("kind IN ('generated', 'uploaded', 'ai_generated')", name="kind"),
        sa.CheckConstraint(
            "text_status IN ('none', 'extracted', 'no_text_found')", name="text_status"
        ),
        sa.CheckConstraint(
            "index_status IN ('queued', 'extracting', 'ocr', 'chunking', 'embedding', "
            "'indexed', 'failed')",
            name="index_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    owner_kind: Mapped[str] = mapped_column(sa.String(16))
    """``source_system`` or ``data_warehouse``: whose file area the file is in."""
    owner_id: Mapped[uuid.UUID] = mapped_column()
    """The Source System or Data Warehouse (no foreign key: it depends on ``owner_kind``)."""
    path: Mapped[str] = mapped_column(sa.String(PATH_MAX_LENGTH))
    """The file's name in its area. Never used as a location on disk."""
    kind: Mapped[str] = mapped_column(sa.String(16))
    """Where the file came from: ``uploaded`` by a member, ``generated`` by an export a member
    ran with a button, or ``ai_generated`` (a file accepted from Suggested, or a replaced
    ``generated`` one)."""
    mime: Mapped[str] = mapped_column(sa.String(MIME_MAX_LENGTH))
    """The type found by sniffing the content, never the one the client claimed."""
    storage_key: Mapped[str] = mapped_column(sa.String(64))
    """The random key of the bytes in the storage backend."""
    size: Mapped[int] = mapped_column(sa.BigInteger())
    extracted_text: Mapped[str | None] = mapped_column(sa.Text())
    text_status: Mapped[str] = mapped_column(sa.String(16))
    """``none`` (nothing to extract, e.g. an image), ``extracted`` or ``no_text_found``
    (e.g. a scanned PDF). Set by the ``index_document`` job, so ``none`` until it ran."""
    index_status: Mapped[str] = mapped_column(sa.String(16), default="queued")
    """Where the ``index_document`` job is: ``queued``, ``extracting``, ``ocr``,
    ``chunking``, ``embedding``, then ``indexed`` or ``failed``."""
    index_error: Mapped[str | None] = mapped_column(sa.Text())
    """Why indexing ``failed``; ``None`` otherwise."""
    index_note: Mapped[str | None] = mapped_column(sa.Text())
    """Something worth knowing about the last indexing that did not fail it (e.g. the
    self-hosted OCR engine read the scans instead of the vision model); ``None`` otherwise."""
    embedding_error: Mapped[str | None] = mapped_column(sa.Text())
    """Why some or all of an ``indexed`` file's passages have no vector (the provider
    refused or failed, the embedding model failed its test, or a cancelled re-embed never
    reached the file); search still finds them by full-text. ``None`` when every passage
    is embedded or embedding was skipped on purpose (settings). A successful embed clears it."""
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class FileSuggestionRecord(Base):
    """A file the Assistant wrote that waits in a file area's Suggested tab (spec §6.17,
    story 146). Nothing is saved until a member accepts it: the bytes sit in storage under
    their own key and replace the file of the same name on accept. At most one row per file
    name in an area: a newer suggestion replaces the pending one. Whether it adds, updates or
    is out of date is worked out from the area's files each time the rows are read."""

    __tablename__ = "file_suggestions"
    __table_args__ = (
        sa.UniqueConstraint("workspace_id", "owner_kind", "owner_id", "name"),
        sa.CheckConstraint("owner_kind IN ('source_system', 'data_warehouse')", name="owner_kind"),
        sa.CheckConstraint("origin IN ('chat', 'job')", name="origin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    owner_kind: Mapped[str] = mapped_column(sa.String(16))
    """``source_system`` or ``data_warehouse``: the file area the file is suggested for."""
    owner_id: Mapped[uuid.UUID] = mapped_column()
    """The Source System or Data Warehouse (no foreign key: it depends on ``owner_kind``)."""
    name: Mapped[str] = mapped_column(sa.String(PATH_MAX_LENGTH))
    """The file's name in its area."""
    mime: Mapped[str] = mapped_column(sa.String(MIME_MAX_LENGTH))
    storage_key: Mapped[str] = mapped_column(sa.String(64))
    """The random key of the suggested bytes in the storage backend."""
    size: Mapped[int] = mapped_column(sa.BigInteger())
    base_file_id: Mapped[uuid.UUID | None] = mapped_column()
    """The file of the same name the suggestion was made against (it would replace it);
    ``None`` when there was none (no foreign key: that file may be deleted since)."""
    base_storage_key: Mapped[str | None] = mapped_column(sa.String(64))
    """The storage key of that file's bytes (every save writes a new one); a later change makes
    the suggestion out of date."""
    origin: Mapped[str] = mapped_column(sa.String(8))
    """``chat`` or ``job``: where the Assistant wrote the file."""
    conversation_id: Mapped[uuid.UUID | None] = mapped_column()
    """The Assistant conversation it came from (no foreign key); ``None`` if unknown."""
    suggested_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


TITLE_MAX_LENGTH = 200
URL_MAX_LENGTH = 2000
NOTE_MAX_LENGTH = 2000
LINK_KINDS = ("repo", "jira", "confluence", "other")
OBJECT_TYPES = ("table", "column")


class SourceLinkRecord(Base):
    """A link by URL from a Source System to a repository, Jira issue, Confluence page
    or anything else (spec §6.17, story 65)."""

    __tablename__ = "source_links"
    __table_args__ = (
        sa.CheckConstraint("kind IN ('repo', 'jira', 'confluence', 'other')", name="kind"),
        sa.Index("ix_source_links_system_title", "source_system_id", "title", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    source_system_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("source_systems.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(sa.String(16))
    title: Mapped[str] = mapped_column(sa.String(TITLE_MAX_LENGTH))
    url: Mapped[str] = mapped_column(sa.String(URL_MAX_LENGTH))
    note: Mapped[str] = mapped_column(sa.String(NOTE_MAX_LENGTH))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class FileObjectLinkRecord(Base):
    """A document linked to a table or column, so it shows on that page (story 66)."""

    __tablename__ = "file_object_links"
    __table_args__ = (
        sa.CheckConstraint("object_type IN ('table', 'column')", name="object_type"),
        sa.Index("ix_file_object_links_object", "object_type", "object_id"),
    )

    file_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("workspace_files.id", ondelete="CASCADE"), primary_key=True
    )
    object_type: Mapped[str] = mapped_column(sa.String(16), primary_key=True)
    object_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    """A Source Table or Column (no foreign key: it depends on ``object_type``)."""
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class Vector(UserDefinedType[list[float]]):
    """pgvector's ``vector`` without a fixed dimension: the embedding model (and so the
    dimension) is the admin's choice and may change. Values are written and compared in
    raw SQL (``CAST(:v AS vector)``), so this type only has to name the column."""

    cache_ok = True

    def get_col_spec(self, **kw: object) -> str:
        return "vector"


class DocumentChunkRecord(Base):
    """One searchable passage of an uploaded document: its normalised text for full-text
    search and, when the Workspace allows it, its embedding."""

    __tablename__ = "document_chunks"
    __table_args__ = (
        sa.Index("ix_document_chunks_search_vector", "search_vector", postgresql_using="gin"),
        sa.Index("ix_document_chunks_workspace_id", "workspace_id"),
        sa.Index("ix_document_chunks_tags", "tags", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    file_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("workspace_files.id", ondelete="CASCADE"), index=True
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    ordinal: Mapped[int]
    section: Mapped[str] = mapped_column(sa.String(SECTION_MAX_LENGTH))
    content: Mapped[str] = mapped_column(sa.Text())
    context_header: Mapped[str | None] = mapped_column(sa.Text())
    """One sentence from the light model saying where the passage comes from; ``None``: the
    feature was off. Indexed and embedded with ``content``, never shown as the passage."""
    search_text: Mapped[str] = mapped_column(sa.Text())
    """``context_header`` and ``content`` after Arabic normalisation and light stemming
    (Arabic and English): what full-text search
    indexes."""
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR, sa.Computed("to_tsvector('simple', search_text)", persisted=True)
    )
    document_type: Mapped[str | None] = mapped_column(sa.String(16))
    """The file's type (``pdf``, ``xlsx``, ``md``...) when it was indexed."""
    language: Mapped[str | None] = mapped_column(sa.String(8))
    """``ar`` or ``en``, by the script of the passage; ``None`` if it has no letters."""
    page: Mapped[int | None]
    """The 1-based page of a PDF passage; ``None`` for other documents."""
    sheet: Mapped[str | None] = mapped_column(sa.String(SECTION_MAX_LENGTH))
    """The worksheet of a spreadsheet passage; ``None`` for other documents."""
    tags: Mapped[list[str]] = mapped_column(ARRAY(sa.Text()), default=list, server_default="{}")
    """Lower-case labels: the folders of the document's path."""
    embedding: Mapped[list[float] | None] = mapped_column(Vector)
    embedding_model_id: Mapped[uuid.UUID | None] = mapped_column()
    """The model that made ``embedding`` (no foreign key: a model may be deleted, which
    only makes the chunk stale)."""
    embedding_dimension: Mapped[int | None]
    parent_ordinal: Mapped[int | None]
    """Small-to-big retrieval: the position, within the file, of the larger parent section
    this passage was cut from. Passages sharing it are returned as their parent, once."""
    parent_content: Mapped[str | None] = mapped_column(sa.Text())
    """The parent section's text; ``None`` for a passage indexed before parents existed."""


class EmbeddingRebuildRecord(Base):
    """A Workspace whose documents are being embedded again with its new embedding model
    (ADR 0006). While the row exists, search matches text only; the ``reindex_documents``
    job whose ``rebuild_id`` it holds deletes it when it switches to the new vectors."""

    __tablename__ = "document_embedding_rebuilds"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    rebuild_id: Mapped[uuid.UUID]
    """The rebuild that switches; a newer change or re-index replaces it."""
    extract: Mapped[bool] = mapped_column(server_default=sa.false())
    """The rebuild runs the whole ``index_document`` pipeline on every file (Documents were
    just shared). A newer rebuild that supersedes it before it switched keeps this (#573)."""
    started_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
