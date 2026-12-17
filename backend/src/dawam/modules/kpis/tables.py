"""The kpis module's tables. Private: only this module reads or writes them."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from dawam.platform.db import Base

NAME_MAX_LENGTH = 200
TEXT_MAX_LENGTH = 4000
SQL_MAX_LENGTH = 20000
UNIT_MAX_LENGTH = 50
AGGREGATION_MAX_LENGTH = 50
OWNER_MAX_LENGTH = 200
REFRESH_MAX_LENGTH = 100
TARGET_TEXT_MAX_LENGTH = 100
MAX_TARGETS = 20
NOT_COMPUTABLE_NOTE_MAX_LENGTH = 1000
NOT_COMPUTABLE_REASONS = ("needs_redesign", "not_in_sources")

ORIGINS = ("user", "ai", "rule")
REVIEW_STATES = ("live", "suggested", "accepted", "rejected")
CATALOG_STATES = ("live", "accepted")
"""The review states of the KPIs tab: the catalog that DW generation, links, lineage, the
score, exports and the assistant read; suggested and rejected KPIs are left out."""


class KpiRecord(Base):
    """A documented KPI (spec §6.13). ``review_state`` says whether an AI suggestion was
    accepted or rejected."""

    __tablename__ = "kpis"
    __table_args__ = (
        sa.CheckConstraint("origin IN ('user', 'ai', 'rule')", name="origin"),
        sa.CheckConstraint(
            "review_state IN ('live', 'suggested', 'accepted', 'rejected')", name="review_state"
        ),
        sa.Index("ix_kpis_workspace_system", "workspace_id", "source_system_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    source_system_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("source_systems.id", ondelete="SET NULL")
    )
    """The Source System the KPI is documented under; ``None``: the Data Warehouse.
    A Source System purge re-homes KPIs linked to DW columns and deletes the rest.
    The FK can clear the reference during a Workspace delete, which deletes the KPI too."""
    name: Mapped[str] = mapped_column(sa.String(NAME_MAX_LENGTH))
    definition: Mapped[str] = mapped_column(sa.String(TEXT_MAX_LENGTH))
    """The business definition."""
    formula_text: Mapped[str] = mapped_column(sa.String(TEXT_MAX_LENGTH))
    """The formula in words."""
    formula_sql: Mapped[str | None] = mapped_column(sa.String(SQL_MAX_LENGTH))
    """The formula as SQL against the DW Schema; ``None`` until the DW exists."""
    unit: Mapped[str] = mapped_column(sa.String(UNIT_MAX_LENGTH))
    aggregation: Mapped[str] = mapped_column(sa.String(AGGREGATION_MAX_LENGTH))
    owner: Mapped[str] = mapped_column(sa.String(OWNER_MAX_LENGTH))
    refresh_frequency: Mapped[str] = mapped_column(sa.String(REFRESH_MAX_LENGTH))
    targets: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    """A list of ``{"label": ..., "value": ...}``."""
    origin: Mapped[str] = mapped_column(sa.String(8))
    rationale: Mapped[str | None] = mapped_column(sa.String(TEXT_MAX_LENGTH))
    """Why the AI suggested the KPI; ``None`` for any other origin."""
    based_on: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=sa.text("'[]'::jsonb")
    )
    """The tables an AI suggestion is based on (checked when it is suggested): under a Source
    System its tables (``schema.table``); under the Data Warehouse tables of two or more
    Source Systems (``SYSTEM.schema.table``) or of the DW model (``core.table``); empty for
    any other KPI."""
    review_state: Mapped[str] = mapped_column(sa.String(16), default="live", server_default="live")
    """``live``: added by hand or by a rule; ``suggested``: an AI suggestion waiting for a
    decision; ``accepted``: a suggestion someone accepted; ``rejected``: one someone
    rejected, or an accepted one someone deleted (``removed``). Only ``live`` and
    ``accepted`` KPIs count elsewhere (the KPIs tab)."""
    suggestion_key: Mapped[str | None] = mapped_column(sa.String(200))
    """The key of the rule-based suggestion the KPI was accepted from; ``None`` for any
    other KPI. It keeps the suggestion from coming back, even after a rename or a removal."""
    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("users.id", ondelete="SET NULL")
    )
    """Who accepted, rejected or removed the suggestion; ``None`` until someone does."""
    decided_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    removed: Mapped[bool] = mapped_column(default=False, server_default=sa.false())
    """A rejected KPI that was accepted and then deleted ("Removed by"), not rejected."""
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    not_computable_note: Mapped[str | None] = mapped_column(
        sa.String(NOT_COMPUTABLE_NOTE_MAX_LENGTH)
    )
    """What is missing for the model to compute the KPI, when it is marked; ``None`` without a
    note. Only meaningful while ``not_computable_at`` is set."""
    not_computable_reason: Mapped[str | None] = mapped_column(sa.String(16))
    """Why the model can't compute the KPI, when it is marked: ``needs_redesign`` (the data is in
    Staging but Core or Mart doesn't model it) or ``not_in_sources`` (no Source System has it);
    ``None`` on a mark made before the split, which reads as ``not_in_sources``."""
    not_computable_tables: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=sa.text("'[]'")
    )
    """The Staging table names that hold the data, with ``needs_redesign``."""
    not_computable_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    """When someone marked the KPI as one the model can't compute yet; ``None``: not marked.
    A marked KPI has no links, and saving links clears the mark."""
    version: Mapped[int] = mapped_column()
    """Starts at 1 and goes up by one on every edit (optimistic concurrency, spec §8.3)."""


MAX_LINKS = 100


class KpiLinkRecord(Base):
    """A KPI's use of a DW column (spec §6.13): the highest Layer holding the measure."""

    __tablename__ = "kpi_links"

    kpi_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("kpis.id", ondelete="CASCADE"), primary_key=True
    )
    dw_column_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("dw_columns.id", ondelete="CASCADE"), primary_key=True, index=True
    )


SUGGESTION_KEY_MAX_LENGTH = 200


class KpiSuggestionDismissalRecord(Base):
    """A rule-based KPI suggestion a user dismissed; it stays hidden (spec §6.13)."""

    __tablename__ = "kpi_suggestion_dismissals"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(sa.String(SUGGESTION_KEY_MAX_LENGTH), primary_key=True)
    """The suggestion's stable key (its kind and the Core measures it traces to)."""
    dismissed_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("users.id", ondelete="SET NULL")
    )
    dismissed_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class KpiLinkSuggestionRecord(Base):
    """What the Auto-link job suggests for one KPI (spec §6.13): the DW columns to link, or a
    note of what the model lacks to compute it. It waits here until a user accepts, edits or
    rejects it, and changes nothing meanwhile. One per KPI; a new job replaces it."""

    __tablename__ = "kpi_link_suggestions"

    kpi_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("kpis.id", ondelete="CASCADE"), primary_key=True
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    columns: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default=sa.text("'[]'"))
    """The ids of the Core or Mart columns to link; empty with a note."""
    column_names: Mapped[dict[str, str]] = mapped_column(
        JSONB, default=dict, server_default=sa.text("'{}'")
    )
    """Each linked column's ``table.column`` when it was suggested: a renamed one makes the
    suggestion out of date."""
    cannot_compute_note: Mapped[str | None] = mapped_column(
        sa.String(NOT_COMPUTABLE_NOTE_MAX_LENGTH)
    )
    """What is missing for the model to compute the KPI; ``None`` when columns are suggested."""
    cannot_compute_reason: Mapped[str | None] = mapped_column(sa.String(16))
    """``needs_redesign`` or ``not_in_sources`` (as ``kpis.not_computable_reason``); ``None`` when
    columns are suggested."""
    staging_tables: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=sa.text("'[]'")
    )
    """The Staging table names that hold the data, with ``needs_redesign``."""
    formula_sql: Mapped[str | None] = mapped_column(sa.Text)
    """The Formula SQL to save with the links, checked against them; ``None`` keeps the KPI's
    own (none was suggested, it failed its checks, or it is the same)."""
    kpi_formula_sql: Mapped[str | None] = mapped_column(sa.Text)
    """The KPI's Formula SQL when it was suggested: a change makes the suggestion out of
    date."""
    job_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid)
    """The Auto-link job that made the suggestion."""
    schema_version: Mapped[str] = mapped_column(sa.String(64))
    """A fingerprint of the DW Schema (Core and Mart tables and columns) when it was made."""
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
