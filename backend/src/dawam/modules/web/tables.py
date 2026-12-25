"""The web module's tables. Private: only this module reads or writes them."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from dawam.platform.db import Base

KIND_MAX_LENGTH = 16
URL_MAX_LENGTH = 500


class WebSettingsRecord(Base):
    """The installation's one row of web access settings (ADR 0008). No row: web search
    and web fetch are off."""

    __tablename__ = "web_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    """Always 1: there is one row."""
    enabled: Mapped[bool]
    """The one switch for web search and web fetch."""
    normal_provider: Mapped[str | None] = mapped_column(sa.String(KIND_MAX_LENGTH))
    """The search provider of Workspaces that are not internal-only (any registered one)."""
    internal_provider: Mapped[str | None] = mapped_column(sa.String(KIND_MAX_LENGTH))
    """The search provider of internal-only Workspaces: an internal one only."""
    normal_backups: Mapped[list[str]] = mapped_column(sa.JSON, server_default="[]")
    """Remaining search providers in order for normal Workspaces."""
    internal_backups: Mapped[list[str]] = mapped_column(sa.JSON, server_default="[]")
    """Remaining internal search providers in order for internal-only Workspaces."""
    normal_readers: Mapped[list[str]] = mapped_column(
        sa.JSON, server_default='["builtin","crawl4ai","jina"]'
    )
    """Page readers in order for normal Workspaces. Empty disables page reading."""
    internal_readers: Mapped[list[str]] = mapped_column(
        sa.JSON, server_default='["builtin","crawl4ai"]'
    )
    """Internal page readers in order for internal-only Workspaces."""
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class WebProviderRecord(Base):
    """A registered search provider, one per kind, with what its last test found."""

    __tablename__ = "web_search_providers"

    kind: Mapped[str] = mapped_column(sa.String(KIND_MAX_LENGTH), primary_key=True)
    base_url: Mapped[str] = mapped_column(sa.String(URL_MAX_LENGTH))
    name: Mapped[str | None] = mapped_column(sa.String(100))
    """Admin's display name for a custom provider."""
    internal: Mapped[bool] = mapped_column(server_default=sa.false())
    """Runs inside the installation's network and may serve internal-only Workspaces."""
    config: Mapped[dict[str, Any] | None] = mapped_column(sa.JSON(none_as_null=True))
    """Non-secret request fields and answer paths for a custom JSON search API."""
    secret_encrypted: Mapped[str | None] = mapped_column(sa.Text)
    """The API key sealed with ``SecretBox``; never returned by any API."""
    test_ok: Mapped[bool | None]
    """Null: not tested since it was saved."""
    test_error: Mapped[str | None] = mapped_column(sa.Text)
    test_warning: Mapped[str | None] = mapped_column(sa.Text)
    """Engines SearXNG reported as blocked, even if others returned results."""
    last_tested_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class WebReaderRecord(Base):
    """A registered page reader. Removing its row also disables deployment defaults."""

    __tablename__ = "web_readers"

    kind: Mapped[str] = mapped_column(sa.String(KIND_MAX_LENGTH), primary_key=True)
    """Built-in, dedicated or preset identifier, or an assigned custom identifier."""
    base_url: Mapped[str] = mapped_column(sa.String(URL_MAX_LENGTH))
    """Service address. Empty for the built-in reader or a deployment-supplied Crawl4AI URL."""
    name: Mapped[str | None] = mapped_column(sa.String(100))
    """Admin's display name for a custom reader."""
    internal: Mapped[bool]
    """Runs inside the installation and may serve internal-only Workspaces."""
    config: Mapped[dict[str, Any] | None] = mapped_column(sa.JSON(none_as_null=True))
    """Non-secret request and response settings for a custom reader."""
    secret_encrypted: Mapped[str | None] = mapped_column(sa.Text)
    """Sealed API key or token. Deployment defaults are never copied here."""
    test_ok: Mapped[bool | None]
    """Null until this configuration is tested."""
    test_error: Mapped[str | None] = mapped_column(sa.Text)
    last_tested_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
