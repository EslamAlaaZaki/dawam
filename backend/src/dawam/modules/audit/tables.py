"""The audit module's tables. Private: only this module reads or writes them."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from dawam.platform.db import Base

ENTITY_TYPE_MAX_LENGTH = 64
ENTITY_ID_MAX_LENGTH = 64
NAME_MAX_LENGTH = 400
"""Longer actor and object names are cut to this many characters."""
VIA_VALUES = (
    "user",
    "ai",
    "regeneration",
    "sync",
    "propagation",
    "import",
    "platform_change",
    "system_code_change",
    "system",
)
ACTION_VALUES = (
    "add",
    "rename",
    "edit",
    "delete",
    "upload",
    "accept",
    "reject",
    "start",
    "cancel",
)
"""The kinds of change the Audit page lists. Entries without one (settings, PII rules,
AI calls, ...) are kept but not listed."""


class AuditEntryRecord(Base):
    """One change to a critical entity (spec §7 ``AuditEntry``). Append-only, with no
    foreign keys: it keeps the actor's and the object's names as they were, so it stays
    readable after the member leaves or the object is deleted."""

    __tablename__ = "audit_entries"
    __table_args__ = (
        sa.CheckConstraint("via IN (" + ", ".join(f"'{v}'" for v in VIA_VALUES) + ")", name="via"),
        sa.CheckConstraint(
            "action IN (" + ", ".join(f"'{v}'" for v in ACTION_VALUES) + ")", name="action"
        ),
        sa.Index(
            "ix_audit_entries_entity", "workspace_id", "entity_type", "entity_id", "created_at"
        ),
        sa.Index("ix_audit_entries_trail", "workspace_id", "created_at", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column()
    """The Workspace's id (no foreign key: deleting the Workspace deletes its entries in code)."""
    actor_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    """Who made the change; null for the system (e.g. indexing an uploaded file)."""
    actor_name: Mapped[str | None] = mapped_column(sa.String(NAME_MAX_LENGTH))
    """The actor's display name at the time of the change."""
    via: Mapped[str] = mapped_column(sa.String(24))
    action: Mapped[str | None] = mapped_column(sa.String(16))
    """The kind of change the Audit page lists it under; null: recorded but not listed."""
    object_name: Mapped[str | None] = mapped_column(sa.String(NAME_MAX_LENGTH))
    """The object's name at the time of the change, e.g. ``core.dim_customer.email``."""
    entity_type: Mapped[str] = mapped_column(sa.String(ENTITY_TYPE_MAX_LENGTH))
    entity_id: Mapped[str] = mapped_column(sa.String(ENTITY_ID_MAX_LENGTH))
    old: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    new: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
