"""Outbound web access for the assistant: the admin's settings and search providers, and
the searches and fetches themselves (ADR 0008).

Authorization is the caller's job: the admin router restricts the settings to admins, and
the assistant's tools run as the member through ``BoundTools``. Off by default (no
settings row). Which search provider a Workspace uses follows its internal-only flag
(``internal_only``, a port the composition root fills from the llm module): an
internal-only Workspace only ever uses an internal provider, whatever the admin
picked for the others. Every query and every fetch is audited (channel ``ai``) before it
leaves. API keys are sealed with ``SecretBox`` and never returned: callers get
``has_api_key``.

A page DAWAM cannot read itself goes down a chain of readers when the fetch says it may
(``reader_may_try``), or when the page is empty or thin (#547: a reader's text is used only if
it is longer and not a block page); the first read that is used stops the chain:

- Crawl4AI (#545), a browser on the installation's own locked-down network, when
  ``DAWAM_CRAWL4AI_URL`` is set. Internal-only Workspaces and URLs with a query string may use it.
- Jina Reader, an outside service, only when the URL has no query string and the Workspace is
  not internal-only. The optional key (``DAWAM_JINA_API_KEY``) is only ever sent to Jina.

There is no setting for either beyond the web access switch. One fetch spends at most
``FETCH_BUDGET_SECONDS`` across all its steps.
"""

from __future__ import annotations

import json
import secrets
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from time import monotonic
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.audit import record_audit
from dawam.platform.clock import Clock
from dawam.platform.crypto import DecryptionError, SecretBox
from dawam.platform.errors import ApiError
from dawam.platform.pii_validators import redact_text

from .internal.config import PRESETS, SearchConfig, origin
from .internal.crawl4ai import READER as CRAWL4AI_READER
from .internal.crawl4ai import read_through_crawl4ai
from .internal.fetch import FetchedPage, FetchError, fetch_page, looks_blocked
from .internal.jina import READER as JINA_READER
from .internal.jina import READER_TIMEOUT_SECONDS as JINA_TIMEOUT_SECONDS
from .internal.jina import read_through_jina
from .internal.network import Network, SystemNetwork
from .internal.providers import (
    KINDS,
    LANGSEARCH_URL,
    SEARCH_TIMEOUT_SECONDS,
    GenericSearch,
    LangSearch,
    SearchError,
    SearchProvider,
    SearchResult,
    Searxng,
)
from .internal.strip import strip_values
from .tables import URL_MAX_LENGTH, WebProviderRecord, WebSettingsRecord

API_KEY_CONTEXT = "web.search_provider.api_key"
API_KEY_MAX_LENGTH = 1000
MAX_RESULTS = 10
TEST_QUERY = "latest PostgreSQL version"
AUDIT_SEARCH = "web_search"
AUDIT_FETCH = "web_fetch"
MAX_AUDIT_URL_CHARS = 500
SEARCH_BUDGET_SECONDS = 20.0
FETCH_BUDGET_SECONDS = 45.0
"""One ``fetch``, across its own fetch and every reader (#545)."""
MIN_JINA_SECONDS = 5.0
"""Jina is skipped with less than this left: it could not finish."""
MIN_CRAWL4AI_SECONDS = 25.0
"""Crawl4AI is skipped with less than this left: a page holds it for up to 20 s plus a 4 s delay."""


@dataclass(frozen=True)
class WebProvider:
    kind: str
    label: str
    internal: bool
    base_url: str
    has_api_key: bool
    config: SearchConfig | None
    test_warning: str | None
    test_ok: bool | None
    test_error: str | None
    last_tested_at: datetime | None
    updated_at: datetime


@dataclass(frozen=True)
class WebSettings:
    enabled: bool
    normal_provider: str | None
    internal_provider: str | None
    normal_backups: list[str]
    internal_backups: list[str]
    providers: list[WebProvider]
    updated_at: datetime | None


@dataclass(frozen=True)
class WebSearch:
    provider: str
    query: str
    """The query as it was sent, values stripped."""
    results: list[SearchResult]
    provider_label: str


@dataclass(frozen=True)
class _Draft:
    kind: str
    url: str
    internal: bool
    name: str | None = None
    config: SearchConfig | None = None
    key: str = field(default="", repr=False)

    def context(self) -> str:
        # SecretBox authenticates the exact normalized draft, including the resolved key.
        return "web.test." + json.dumps(
            [
                self.kind,
                self.url,
                self.internal,
                self.name,
                self.config.model_dump() if self.config else None,
                self.key,
            ],
            sort_keys=True,
        )


@dataclass(frozen=True)
class DraftResult:
    results: list[SearchResult]
    error: str | None
    warning: str | None
    answer: str | None
    test_token: str


def _test(provider: SearchProvider) -> tuple[list[SearchResult], str | None, str | None]:
    try:
        results = provider.search(TEST_QUERY, limit=3)
        error = None
    except SearchError as exc:
        results, error = [], str(exc)
    return results, error, provider.warning if isinstance(provider, Searxng) else None


def _lock_settings(db: Session) -> None:
    """Serialize short admin writes, including the first registration and custom count."""
    db.execute(sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtext("web.settings"))))


def _internal(record: WebProviderRecord) -> bool:
    if record.kind in KINDS:
        return KINDS[record.kind].internal
    return record.kind.startswith("custom-") and record.internal


def _invalid(message: str, field: str) -> ApiError:
    return ApiError(422, "invalid_web_config", message, {"field": field})


def _unknown_kind(kind: str) -> ApiError:
    return ApiError(404, "web_provider_not_found", f"There is no search provider `{kind}`.")


def _clean_url(value: str) -> str:
    url = value.strip().rstrip("/")
    if not url:
        raise _invalid("The URL must not be empty.", "base_url")
    if len(url) > URL_MAX_LENGTH:
        raise _invalid(f"The URL must be at most {URL_MAX_LENGTH} characters.", "base_url")
    try:
        origin(url, internal=True)
    except ValueError as exc:
        raise _invalid(str(exc), "base_url") from None
    if "?" in url:
        raise _invalid("The URL must not hold a query.", "base_url")
    return url


class WebService:
    def __init__(
        self,
        engine: sa.Engine,
        *,
        encryption_key: bytes,
        clock: Clock,
        network: Network | None = None,
        internal_only: Callable[[uuid.UUID], bool] = lambda _workspace_id: True,
        jina_api_key: str | None = None,
        crawl4ai_url: str | None = None,
        crawl4ai_api_token: str | None = None,
    ) -> None:
        self._engine = engine
        self._box = SecretBox(encryption_key)
        self._clock = clock
        self._network = network or SystemNetwork()
        self._internal_only = internal_only
        self._jina_api_key = jina_api_key
        self._crawl4ai_url = crawl4ai_url
        self._crawl4ai_api_token = crawl4ai_api_token

    # -- admin -------------------------------------------------------------------------

    def settings(self) -> WebSettings:
        with Session(self._engine) as db:
            return self._settings(db)

    def update_settings(
        self,
        *,
        enabled: bool,
        normal_provider: str | None,
        internal_provider: str | None,
        normal_backups: list[str] | None = None,
        internal_backups: list[str] | None = None,
    ) -> WebSettings:
        with Session(self._engine) as db, db.begin():
            _lock_settings(db)
            registered = {r.kind: r for r in db.scalars(sa.select(WebProviderRecord))}
            row = db.get(WebSettingsRecord, 1)
            if row is None:
                row = WebSettingsRecord(id=1, normal_backups=[], internal_backups=[])
                db.add(row)

            def backups(first: str | None, others: list[str], group: str) -> list[str]:
                for kind in [first, *others]:
                    if kind is None:
                        continue
                    field = group + ("_provider" if kind == first else "_backups")
                    if kind not in registered:
                        raise _invalid("Register the provider before choosing it.", field)
                    if group == "internal" and not _internal(registered[kind]):
                        raise _invalid("Only internal providers can be picked.", field)
                return list(dict.fromkeys(k for k in others if k != first))

            row.enabled = enabled
            row.normal_provider = normal_provider
            row.internal_provider = internal_provider
            row.normal_backups = backups(
                normal_provider,
                row.normal_backups if normal_backups is None else normal_backups,
                "normal",
            )
            row.internal_backups = backups(
                internal_provider,
                row.internal_backups if internal_backups is None else internal_backups,
                "internal",
            )
            row.updated_at = self._clock()
            db.flush()
            return self._settings(db)

    def _draft(
        self,
        db: Session,
        kind: str,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        name: str | None = None,
        internal: bool = False,
        config: SearchConfig | None = None,
    ) -> _Draft:
        """Saving and testing resolve the same settings, including the stored key's origin."""
        record = db.get(WebProviderRecord, kind)
        if kind == "searxng":
            return _Draft(kind, _clean_url(base_url or ""), True)
        if kind in KINDS:
            preset = PRESETS.get(kind)
            url = preset.base_url if preset else LANGSEARCH_URL
            config = None
            name = None
            internal = False
        else:
            if kind != "custom" and (not kind.startswith("custom-") or record is None):
                raise _unknown_kind(kind)
            name = (name or "").strip()
            if not name or len(name) > 100 or not name.isprintable():
                raise _invalid("Enter a provider name of up to 100 characters.", "name")
            if config is None:
                raise _invalid("Enter the request and answer settings.", "config")
            url = (base_url or "").strip()
        try:
            address = origin(url, internal=internal)
        except ValueError as exc:
            raise _invalid(str(exc), "base_url") from None
        key = (api_key or "").strip()
        if api_key is None and record and record.secret_encrypted:
            if address != origin(record.base_url, internal=True):
                raise _invalid("Enter the API key again for the new address.", "api_key")
            key = self._key(record)
        if not key and kind in KINDS:
            raise ApiError(
                422,
                "api_key_required",
                f"{KINDS[kind].label} needs an API key.",
                {"field": "api_key"},
            )
        if (api_key and not api_key.isprintable()) or len(key) > API_KEY_MAX_LENGTH:
            raise _invalid("Invalid API key.", "api_key")
        if key and config and not config.key_name:
            raise _invalid("Enter a name for the API key.", "key_name")
        if key and (not config or config.key_place == "header") and not key.isascii():
            raise _invalid("Use printable ASCII for header values.", "api_key")
        return _Draft(kind, url, internal, name, config, key)

    def save_provider(
        self,
        kind: str,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        name: str | None = None,
        internal: bool = False,
        config: SearchConfig | None = None,
        test_token: str | None = None,
    ) -> WebSettings:
        """Register a preset, create a custom kind or edit a provider. An omitted key
        keeps the stored one at the same origin. Only a recent, matching server test counts."""
        with Session(self._engine) as db, db.begin():
            _lock_settings(db)
            draft = self._draft(
                db,
                kind,
                base_url=base_url,
                api_key=api_key,
                name=name,
                internal=internal,
                config=config,
            )
            if kind == "custom":
                count = db.scalar(
                    sa.select(sa.func.count())
                    .select_from(WebProviderRecord)
                    .where(WebProviderRecord.kind.startswith("custom-"))
                )
                if count is not None and count >= 20:
                    raise _invalid("At most 20 custom providers can be registered.", "kind")
                kind = "custom-" + secrets.token_hex(4)
                while db.get(WebProviderRecord, kind) is not None:
                    kind = "custom-" + secrets.token_hex(4)
            now = self._clock()
            record = db.get(WebProviderRecord, kind)
            if record is None:
                record = WebProviderRecord(kind=kind, created_at=now)
                db.add(record)
            elif _internal(record) and not draft.internal:
                self._unpick(db, kind, internal_only=True)
            record.base_url = draft.url
            record.name = draft.name
            record.internal = draft.internal
            record.config = draft.config.model_dump() if draft.config else None
            record.secret_encrypted = self._seal(draft.key) if draft.key else None
            record.updated_at = now
            record.test_ok = record.test_error = record.test_warning = record.last_tested_at = None
            if test_token:
                try:
                    receipt = self._box.decrypt(test_token, context=draft.context())
                except DecryptionError:
                    pass
                else:
                    tested, error, warning = json.loads(receipt)
                    at = datetime.fromisoformat(tested)
                    if 0 <= (now - at).total_seconds() <= 300:
                        record.test_ok = error is None
                        record.test_error = error
                        record.test_warning = warning
                        record.last_tested_at = at
            db.flush()
            return self._settings(db)

    def _unpick(self, db: Session, kind: str, *, internal_only: bool = False) -> None:
        row = db.get(WebSettingsRecord, 1)
        if row is None:
            return

        def remove(first: str | None, backups: list[str]) -> tuple[str | None, list[str]]:
            rest = [k for k in backups if k != kind]
            if first == kind:
                return (rest[0] if rest else None, rest[1:])
            return first, rest

        row.internal_provider, row.internal_backups = remove(
            row.internal_provider, row.internal_backups
        )
        if not internal_only:
            row.normal_provider, row.normal_backups = remove(
                row.normal_provider, row.normal_backups
            )
        row.updated_at = self._clock()

    def delete_provider(self, kind: str) -> WebSettings:
        """Remove a provider from both orders, promoting its first backup."""
        with Session(self._engine) as db, db.begin():
            _lock_settings(db)
            record = db.get(WebProviderRecord, kind)
            if record is None:
                raise _unknown_kind(kind)
            db.delete(record)
            self._unpick(db, kind)
            db.flush()
            return self._settings(db)

    def test_draft(self, kind: str, **fields: Any) -> DraftResult:
        with Session(self._engine) as db:
            draft = self._draft(db, kind, **fields)
        preview: list[str] = []
        provider = self._provider(draft, preview)
        results, error, warning = _test(provider)
        receipt = json.dumps([self._clock().isoformat(), error, warning])
        return DraftResult(
            results,
            error,
            warning,
            preview[0] if preview and (draft.config or error) else None,
            self._box.encrypt(receipt, context=draft.context()),
        )

    def test_provider(self, kind: str) -> WebProvider:
        """Run a search without holding a transaction. Discard a stale test after an edit."""
        with Session(self._engine) as db:
            record = db.get(WebProviderRecord, kind)
            if record is None:
                raise _unknown_kind(kind)
            draft = self._stored(record)
        _, error, warning = _test(self._provider(draft))
        with Session(self._engine) as db, db.begin():
            _lock_settings(db)
            record = db.get(WebProviderRecord, kind)
            if record is None:
                raise _unknown_kind(kind)
            if self._stored(record) == draft:
                record.test_ok = error is None
                record.test_error = error
                record.test_warning = warning
                record.last_tested_at = self._clock()
            return _provider_view(record)

    # -- the assistant's tools -------------------------------------------------------------

    def search_provider(self, workspace_id: uuid.UUID) -> str | None:
        """The provider the Workspace's searches go to; ``None``: web search is not offered
        (off, or no provider for this kind of Workspace). Never an external provider for an
        internal-only Workspace."""
        internal_only = self._internal_only(workspace_id)
        with Session(self._engine) as db:
            order = self._search_order(db, internal_only)
            if not order:
                return None
            record = db.get(WebProviderRecord, order[0])
            if record is None or (internal_only and not _internal(record)):
                return None
            return record.kind

    def fetch_available(self, workspace_id: uuid.UUID) -> bool:
        """Web fetch shares the switch. An internal-only Workspace reads the web only once
        the admin gave internal-only Workspaces web access (an internal provider)."""
        with Session(self._engine) as db:
            row = db.get(WebSettingsRecord, 1)
            if row is None or not row.enabled:
                return False
        if not self._internal_only(workspace_id):
            return True
        return self.search_provider(workspace_id) is not None

    def search(
        self, actor_id: uuid.UUID, workspace_id: uuid.UUID, query: str, *, limit: int = 5
    ) -> WebSearch:
        deadline = monotonic() + SEARCH_BUDGET_SECONDS
        with Session(self._engine) as db:
            order = self._search_order(db, self._internal_only(workspace_id))
        if not order:
            raise ApiError(403, "web_search_off", "Web search is not available here.")
        sent = strip_values(query)
        if not sent:
            raise ApiError(
                422,
                "empty_query",
                "Nothing is left of the query once values are removed: search for concepts, "
                "never for data values.",
            )
        size = max(1, min(limit, MAX_RESULTS))
        failures: list[str] = []
        for kind in order:
            if monotonic() >= deadline:
                break
            attempt = self._attempt(workspace_id, actor_id, kind, sent, failures=failures)
            if attempt is None:
                continue
            provider, label = attempt
            left = deadline - monotonic()
            if left <= 0:
                break
            try:
                results = provider.search(
                    sent, limit=size, timeout=min(SEARCH_TIMEOUT_SECONDS, left)
                )
                return WebSearch(kind, sent, results, label)
            except SearchError as exc:
                failures.append(str(exc))
        raise ApiError(
            502,
            "web_search_failed",
            "Web search is unavailable right now. " + " ".join(failures),
        )

    def _search_order(self, db: Session, internal_only: bool) -> list[str]:
        """Only the configured providers for this Workspace, starting with its first."""
        row = db.get(WebSettingsRecord, 1)
        if not row or not row.enabled:
            return []
        if internal_only:
            return [row.internal_provider, *row.internal_backups] if row.internal_provider else []
        return [row.normal_provider, *row.normal_backups] if row.normal_provider else []

    def _attempt(
        self,
        workspace_id: uuid.UUID,
        actor_id: uuid.UUID,
        kind: str,
        sent: str,
        *,
        failures: list[str],
    ) -> tuple[SearchProvider, str] | None:
        """Recheck eligibility immediately before each call, then audit the attempt.
        An unreadable key fails this attempt only, so a backup can still answer."""
        with Session(self._engine) as db, db.begin():
            internal_only = self._internal_only(workspace_id)
            if kind not in self._search_order(db, internal_only):
                return None
            record = db.get(WebProviderRecord, kind)
            if record is None or (internal_only and not _internal(record)):
                return None
            try:
                provider = self._provider(self._stored(record))
            except ApiError as exc:
                failures.append(exc.message)
                return None
            label = KINDS[kind].label if kind in KINDS else record.name or kind
            record_audit(
                db,
                workspace_id=workspace_id,
                actor_id=actor_id,
                entity_type=AUDIT_SEARCH,
                entity_id=kind,
                action=None,
                object_name=None,
                old=None,
                new={"query": sent, "provider": kind},
                at=self._clock(),
                via="ai",
            )
        return provider, label

    def fetch(self, actor_id: uuid.UUID, workspace_id: uuid.UUID, url: str) -> FetchedPage:
        if not self.fetch_available(workspace_id):
            raise ApiError(403, "web_fetch_off", "Web fetch is not available here.")
        deadline = monotonic() + FETCH_BUDGET_SECONDS
        self._audit_fetch(actor_id, workspace_id, url)
        try:
            page = fetch_page(self._network, url, deadline=deadline, clock=monotonic)
        except FetchError as exc:
            if exc.reader_may_try:
                read = next(self._reader_reads(actor_id, workspace_id, url, deadline), None)
                if read is not None:
                    return read
            status = 403 if exc.code == "address_blocked" else 502
            raise ApiError(status, exc.code, exc.message) from None
        if page.text and not page.thin:
            return page
        # Empty or thin (#547): the readers get the same chance as after an error, and the
        # longer text wins. Nothing is lost: failed or shorter reads leave DAWAM's own text.
        for read in self._reader_reads(actor_id, workspace_id, url, deadline):
            if len(read.text) > len(page.text) and not (
                page.text and looks_blocked(read.title, read.text)
            ):
                return read  # a thin page's own text is not replaced by a block page
        if not page.text:
            raise ApiError(502, "empty_page", "The page has no text to read.")
        return page

    def _reader_reads(
        self, actor_id: uuid.UUID, workspace_id: uuid.UUID, url: str, deadline: float
    ) -> Iterator[FetchedPage]:
        """What each reader in the chain could read. One at a time: the caller stops the chain
        by not asking for the next, so nothing further is audited or sent."""
        if (read := self._read_through_crawl4ai(actor_id, workspace_id, url, deadline)) is not None:
            yield read
        if (read := self._read_through_jina(actor_id, workspace_id, url, deadline)) is not None:
            yield read

    def _crawl4ai_target(self, workspace_id: uuid.UUID, url: str) -> str | None:
        """What may be sent to Crawl4AI, ``None``: nothing may. It stays on this network, so
        the query string may too; the switch is read again here, right before the call."""
        if self._crawl4ai_url is None or not self.fetch_available(workspace_id):
            return None
        return urlunsplit(urlsplit(url.strip())._replace(fragment=""))

    def _jina_target(self, workspace_id: uuid.UUID, url: str) -> str | None:
        """What may be sent to Jina, ``None``: nothing may. A query string can carry a token or
        data; a fragment is not part of the address. Internal-only and the switch are read
        again here, right before the call, not when the fetch began."""
        parts = urlsplit(url.strip())
        if parts.query:
            return None
        if self._internal_only(workspace_id) or not self.fetch_available(workspace_id):
            return None
        return urlunsplit(parts._replace(fragment=""))

    def _read_through_crawl4ai(
        self, actor_id: uuid.UUID, workspace_id: uuid.UUID, url: str, deadline: float
    ) -> FetchedPage | None:
        """The page through Crawl4AI, ``None`` when it was not tried or could not read it."""
        target = self._crawl4ai_target(workspace_id, url)
        if (
            target is None
            or self._crawl4ai_url is None
            or deadline - monotonic() < MIN_CRAWL4AI_SECONDS
        ):
            return None
        self._audit_fetch(actor_id, workspace_id, target, reader=CRAWL4AI_READER)
        try:
            return read_through_crawl4ai(
                self._network,
                self._crawl4ai_url,
                target,
                api_token=self._crawl4ai_api_token,
            )
        except FetchError:
            return None

    def _read_through_jina(
        self, actor_id: uuid.UUID, workspace_id: uuid.UUID, url: str, deadline: float
    ) -> FetchedPage | None:
        """The page through Jina, ``None`` when it was not tried or could not read it."""
        target = self._jina_target(workspace_id, url)
        left = deadline - monotonic()
        if target is None or left < MIN_JINA_SECONDS:
            return None
        self._audit_fetch(actor_id, workspace_id, target, reader=JINA_READER)
        try:
            return read_through_jina(
                self._network,
                target,
                api_key=self._jina_api_key,
                timeout=min(JINA_TIMEOUT_SECONDS, left),
            )
        except FetchError:
            return None

    def _audit_fetch(
        self, actor_id: uuid.UUID, workspace_id: uuid.UUID, url: str, *, reader: str | None = None
    ) -> None:
        host = (urlsplit(url.strip()).hostname or "")[:64] or "unknown"
        new = {"url": redact_text(url.strip(), entities=False)[:MAX_AUDIT_URL_CHARS]}
        if reader is not None:
            new["reader"] = reader
        with Session(self._engine) as db, db.begin():
            record_audit(
                db,
                workspace_id=workspace_id,
                actor_id=actor_id,
                entity_type=AUDIT_FETCH,
                entity_id=host,
                action=None,
                object_name=None,
                old=None,
                new=new,
                at=self._clock(),
                via="ai",
            )

    # -- helpers -------------------------------------------------------------------------

    def _seal(self, secret: str) -> str:
        return self._box.encrypt(secret, context=API_KEY_CONTEXT)

    def _key(self, record: WebProviderRecord) -> str:
        if not record.secret_encrypted and record.kind.startswith("custom-"):
            return ""
        try:
            return self._box.decrypt(record.secret_encrypted or "", context=API_KEY_CONTEXT)
        except DecryptionError:
            raise ApiError(
                409, "api_key_unreadable", "The stored API key cannot be read: enter it again."
            ) from None

    def _stored(self, record: WebProviderRecord) -> _Draft:
        return _Draft(
            record.kind,
            record.base_url,
            _internal(record),
            record.name,
            SearchConfig.model_validate(record.config) if record.config else None,
            "" if record.kind == "searxng" else self._key(record),
        )

    def _provider(self, draft: _Draft, preview: list[str] | None = None) -> SearchProvider:
        if draft.kind == "searxng":
            return Searxng(draft.url, self._network)
        if draft.kind == "langsearch":
            return LangSearch(draft.key, self._network)
        preset = PRESETS.get(draft.kind)
        config = preset.config if preset else draft.config
        if config is None:
            raise _unknown_kind(draft.kind)
        return GenericSearch(
            preset.base_url if preset else draft.url,
            config,
            draft.key,
            self._network,
            internal=draft.internal,
            label=preset.label if preset else draft.name or draft.kind,
            preview=preview,
        )

    def _settings(self, db: Session) -> WebSettings:
        row = db.get(WebSettingsRecord, 1)
        providers = [
            _provider_view(r)
            for r in db.scalars(sa.select(WebProviderRecord).order_by(WebProviderRecord.kind))
        ]
        return WebSettings(
            enabled=row.enabled if row else False,
            normal_provider=row.normal_provider if row else None,
            internal_provider=row.internal_provider if row else None,
            normal_backups=row.normal_backups if row else [],
            internal_backups=row.internal_backups if row else [],
            providers=providers,
            updated_at=row.updated_at if row else None,
        )


def _provider_view(record: WebProviderRecord) -> WebProvider:
    kind = KINDS.get(record.kind)
    return WebProvider(
        kind=record.kind,
        label=kind.label if kind else record.name or record.kind,
        internal=_internal(record),
        config=SearchConfig.model_validate(record.config) if record.config else None,
        test_warning=record.test_warning,
        base_url=record.base_url,
        has_api_key=record.secret_encrypted is not None,
        test_ok=record.test_ok,
        test_error=record.test_error,
        last_tested_at=record.last_tested_at,
        updated_at=record.updated_at,
    )
