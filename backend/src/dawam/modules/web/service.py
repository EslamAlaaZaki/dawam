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

Page readers follow separate orders. The original link is checked before any attempt.
Only internal readers may receive a query string or serve an internal-only Workspace.
One fetch spends at most FETCH_BUDGET_SECONDS across all attempts.
"""

from __future__ import annotations

import json
import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.audit import record_audit
from dawam.platform.clock import Clock
from dawam.platform.crypto import DecryptionError, SecretBox
from dawam.platform.errors import ApiError
from dawam.platform.pii_validators import redact_text

from .internal.config import PRESETS, READER_PRESETS, ReaderConfig, SearchConfig, origin
from .internal.crawl4ai import READER as CRAWL4AI_READER
from .internal.crawl4ai import read_through_crawl4ai
from .internal.fetch import (
    MIN_USEFUL_TEXT_CHARS,
    FetchedPage,
    FetchError,
    checked_addresses,
    clean_text,
    fetch_checked,
)
from .internal.jina import READER as JINA_READER
from .internal.jina import READER_TIMEOUT_SECONDS as JINA_TIMEOUT_SECONDS
from .internal.jina import read_through_jina
from .internal.network import Network, SystemNetwork
from .internal.providers import (
    KINDS,
    LANGSEARCH_URL,
    SEARCH_TIMEOUT_SECONDS,
    GenericReader,
    GenericSearch,
    LangSearch,
    ProviderKind,
    SearchError,
    SearchProvider,
    SearchResult,
    Searxng,
)
from .internal.strip import strip_values
from .tables import URL_MAX_LENGTH, WebProviderRecord, WebReaderRecord, WebSettingsRecord

READER_KINDS = {
    "builtin": ProviderKind("builtin", "Built-in reader", True),
    "crawl4ai": ProviderKind("crawl4ai", "Crawl4AI", True),
    "jina": ProviderKind("jina", "Jina Reader", False),
    **{k: ProviderKind(k, p.label, False) for k, p in READER_PRESETS.items()},
}
TEST_PAGE = "https://www.postgresql.org/support/versioning/"
DEFAULT_READERS = ["builtin", "crawl4ai", "jina"]
READER_KEY_CONTEXT = "web.reader.api_key"
Record = WebProviderRecord | WebReaderRecord
_UNSET = object()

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
    config: SearchConfig | ReaderConfig | None
    test_warning: str | None
    test_ok: bool | None
    test_error: str | None
    last_tested_at: datetime | None
    updated_at: datetime
    url_from_env: bool = False
    key_from_env: bool = False


@dataclass(frozen=True)
class WebSettings:
    enabled: bool
    normal_provider: str | None
    internal_provider: str | None
    normal_backups: list[str]
    internal_backups: list[str]
    providers: list[WebProvider]
    readers: list[WebProvider]
    normal_readers: list[str]
    internal_readers: list[str]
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
    config: SearchConfig | ReaderConfig | None = None
    key: str = field(default="", repr=False)

    reader: bool = False
    url_from_env: bool = False
    key_from_env: bool = False

    def context(self) -> str:
        # SecretBox authenticates the exact normalized draft, including the resolved key.
        return "web.test." + json.dumps(
            [
                self.reader,
                self.url_from_env,
                self.key_from_env,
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


def _internal(record: Record) -> bool:
    kinds = READER_KINDS if isinstance(record, WebReaderRecord) else KINDS
    if record.kind in kinds:
        return kinds[record.kind].internal
    return record.kind.startswith("custom-") and record.internal


def _invalid(message: str, field: str) -> ApiError:
    return ApiError(422, "invalid_web_config", message, {"field": field})


def _unknown_kind(kind: str, reader: bool = False) -> ApiError:
    if reader:
        return ApiError(404, "web_reader_not_found", f"There is no page reader {kind!r}.")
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
        enabled: bool | None = None,
        normal_provider: str | object | None = _UNSET,
        internal_provider: str | object | None = _UNSET,
        normal_readers: list[str] | None = None,
        internal_readers: list[str] | None = None,
        normal_backups: list[str] | None = None,
        internal_backups: list[str] | None = None,
    ) -> WebSettings:
        with Session(self._engine) as db, db.begin():
            _lock_settings(db)
            registered = {r.kind: r for r in db.scalars(sa.select(WebProviderRecord))}
            row = db.get(WebSettingsRecord, 1)
            if row is None:
                row = WebSettingsRecord(id=1, enabled=False, normal_backups=[], internal_backups=[])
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

            row.updated_at = self._clock()
            if enabled is not None:
                row.enabled = enabled
            if normal_provider is None or isinstance(normal_provider, str):
                row.normal_provider = normal_provider
            if internal_provider is None or isinstance(internal_provider, str):
                row.internal_provider = internal_provider
            if normal_provider is not _UNSET or normal_backups is not None:
                row.normal_backups = backups(
                    row.normal_provider,
                    row.normal_backups if normal_backups is None else normal_backups,
                    "normal",
                )
            if internal_provider is not _UNSET or internal_backups is not None:
                row.internal_backups = backups(
                    row.internal_provider,
                    row.internal_backups if internal_backups is None else internal_backups,
                    "internal",
                )
            for group, order in (
                ("normal_readers", normal_readers),
                ("internal_readers", internal_readers),
            ):
                if order is None:
                    continue
                for kind in order:
                    reader = db.get(WebReaderRecord, kind)
                    if not reader or not self._added(reader):
                        raise _invalid("Register the reader before choosing it.", group)
                    if group == "internal_readers" and not _internal(reader):
                        raise _invalid("Only internal readers can be picked.", group)
                updated = list(dict.fromkeys(order))
                previous = getattr(row, group)
                if previous is None:
                    previous = (
                        DEFAULT_READERS[:2] if group == "internal_readers" else DEFAULT_READERS
                    )
                position = 0
                for kind in previous:
                    if kind in updated:
                        position += 1
                        continue
                    reader = db.get(WebReaderRecord, kind)
                    if reader is not None and not self._added(reader):
                        # Preserve the slot of a reader the admin could not see in the form.
                        updated.insert(position, kind)
                        position += 1
                setattr(row, group, updated)
            db.flush()
            return self._settings(db)

    def _added(self, r: WebReaderRecord) -> bool:
        return r.kind != "crawl4ai" or bool(r.base_url or self._crawl4ai_url)

    def _env_key(self, kind: str, url_from_env: bool) -> str:
        if kind == "jina":
            return self._jina_api_key or ""
        if kind == "crawl4ai" and url_from_env:
            return self._crawl4ai_api_token or ""
        return ""

    def _draft(
        self,
        db: Session,
        kind: str,
        *,
        reader: bool = False,
        base_url: str | None = None,
        api_key: str | None = None,
        name: str | None = None,
        internal: bool = False,
        config: SearchConfig | ReaderConfig | None = None,
    ) -> _Draft:
        """Resolve the same effective address and key for tests and saves. Never persist
        deployment secrets. An explicitly supplied browser URL always needs its own token."""
        kinds = READER_KINDS if reader else KINDS
        record = db.get(WebReaderRecord, kind) if reader else db.get(WebProviderRecord, kind)
        url_from_env = False
        if not reader and kind == "searxng":
            return _Draft(kind, _clean_url(base_url or ""), True)
        if reader and kind == "builtin":
            raise _invalid("The built-in reader cannot be changed.", "kind")
        if kind in kinds:
            name = None
            config = None
            internal = kinds[kind].internal
            if reader and kind == "crawl4ai":
                url_from_env = base_url is None
                url = _clean_url((self._crawl4ai_url if url_from_env else base_url) or "")
            elif reader:
                url = "https://r.jina.ai/{url}" if kind == "jina" else READER_PRESETS[kind].base_url
            else:
                url = PRESETS[kind].base_url if kind in PRESETS else LANGSEARCH_URL
        else:
            if kind != "custom" and (not kind.startswith("custom-") or record is None):
                raise _unknown_kind(kind, reader)
            name = (name or "").strip()
            if not name or len(name) > 100 or not name.isprintable():
                raise _invalid("Enter a name of up to 100 characters.", "name")
            if config is None or reader != isinstance(config, ReaderConfig):
                raise _invalid("Enter the request and answer settings.", "config")
            url = (base_url or "").strip()
        try:
            address = origin(url, internal=internal)
            if isinstance(config, ReaderConfig):
                config.check_url(url)
        except ValueError as exc:
            raise _invalid(str(exc), "base_url") from None
        key = (api_key or "").strip()
        if api_key is None and record and record.secret_encrypted:
            if address != origin(record.base_url, internal=True):
                raise _invalid("Enter the API key again for the new address.", "api_key")
            key = self._key(record)
        key_from_env = False
        if reader and not key:
            key = self._env_key(kind, url_from_env)
            key_from_env = bool(key)
        if not key and kind in kinds and kind not in ("crawl4ai", "jina"):
            raise ApiError(
                422,
                "api_key_required",
                f"{kinds[kind].label} needs an API key.",
                {"field": "api_key"},
            )
        if (api_key and not api_key.isprintable()) or len(key) > API_KEY_MAX_LENGTH:
            raise _invalid("Invalid API key.", "api_key")
        if key and config and not config.key_name:
            raise _invalid("Enter a name for the API key.", "key_name")
        if key and (not config or config.key_place == "header") and not key.isascii():
            raise _invalid("Use printable ASCII for header values.", "api_key")
        return _Draft(kind, url, internal, name, config, key, reader, url_from_env, key_from_env)

    def save_provider(
        self,
        kind: str,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        name: str | None = None,
        internal: bool = False,
        config: SearchConfig | ReaderConfig | None = None,
        test_token: str | None = None,
        reader: bool = False,
    ) -> WebSettings:
        """Register a preset, create a custom kind or edit a provider. An omitted key
        keeps the stored one at the same origin. Only a recent, matching server test counts."""
        with Session(self._engine) as db, db.begin():
            _lock_settings(db)
            draft = self._draft(
                db,
                kind,
                reader=reader,
                base_url=base_url,
                api_key=api_key,
                name=name,
                internal=internal,
                config=config,
            )
            table = WebReaderRecord if reader else WebProviderRecord
            if kind == "custom":
                count = db.scalar(
                    sa.select(sa.func.count())
                    .select_from(table)
                    .where(table.kind.startswith("custom-"))
                )
                if count is not None and count >= 20:
                    noun = "readers" if reader else "providers"
                    raise _invalid(f"At most 20 custom {noun} can be registered.", "kind")
                kind = "custom-" + secrets.token_hex(4)
                while db.get(table, kind) is not None:
                    kind = "custom-" + secrets.token_hex(4)
            now = self._clock()
            record = db.get(WebReaderRecord, kind) if reader else db.get(WebProviderRecord, kind)
            if record is None:
                record = table(kind=kind, created_at=now)
                db.add(record)
            elif _internal(record) and not draft.internal:
                self._unpick(db, kind, reader=reader, internal_only=True)
            store_key = bool(draft.key and not draft.key_from_env)
            # Pin an explicit token to the current address even if the URL came from deployment.
            record.base_url = "" if draft.url_from_env and not store_key else draft.url
            record.name = draft.name
            record.internal = draft.internal
            record.config = draft.config.model_dump() if draft.config else None
            record.secret_encrypted = (
                self._box.encrypt(
                    draft.key, context=READER_KEY_CONTEXT if reader else API_KEY_CONTEXT
                )
                if store_key
                else None
            )
            record.updated_at = now
            record.test_ok = record.test_error = record.last_tested_at = None
            if isinstance(record, WebProviderRecord):
                record.test_warning = None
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
                        if isinstance(record, WebProviderRecord):
                            record.test_warning = warning
                        record.last_tested_at = at
            db.flush()
            return self._settings(db)

    def _unpick(
        self, db: Session, kind: str, *, reader: bool = False, internal_only: bool = False
    ) -> None:
        row = db.get(WebSettingsRecord, 1)
        if reader:
            if row is None:
                row = WebSettingsRecord(
                    id=1,
                    enabled=False,
                    normal_readers=DEFAULT_READERS,
                    internal_readers=DEFAULT_READERS[:2],
                )
                db.add(row)
            row.internal_readers = [k for k in row.internal_readers if k != kind]
            if not internal_only:
                row.normal_readers = [k for k in row.normal_readers if k != kind]
            row.updated_at = self._clock()
            return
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

    def delete_provider(self, kind: str, *, reader: bool = False) -> WebSettings:
        """Remove a provider from both orders, promoting its first backup."""
        with Session(self._engine) as db, db.begin():
            _lock_settings(db)
            if reader and kind == "builtin":
                raise _invalid("The built-in reader cannot be removed.", "kind")
            record = db.get(WebReaderRecord, kind) if reader else db.get(WebProviderRecord, kind)
            if record is None or (isinstance(record, WebReaderRecord) and not self._added(record)):
                raise _unknown_kind(kind, reader)
            db.delete(record)
            self._unpick(db, kind, reader=reader)
            db.flush()
            return self._settings(db)

    def test_draft(self, kind: str, **fields: Any) -> DraftResult:
        with Session(self._engine) as db:
            draft = self._draft(db, kind, **fields)
        preview: list[str] = []
        if draft.reader:
            results, error = self._test_reader(draft, preview)
            warning = None
        else:
            results, error, warning = _test(self._provider(draft, preview))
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

    def _test_reader(
        self, draft: _Draft, preview: list[str]
    ) -> tuple[list[SearchResult], str | None]:
        try:
            deadline = monotonic() + FETCH_BUDGET_SECONDS
            addresses = checked_addresses(self._network, TEST_PAGE)
            page = self._read(draft, TEST_PAGE, addresses, deadline, preview)
            if not page.text:
                return [], "The page has no text to read."
            return [SearchResult(page.title or page.url, page.url, page.text[:600])], None
        except (FetchError, SearchError) as exc:
            return [], str(exc)

    def test_reader(self, kind: str) -> DraftResult:
        """Read the sample outside the transaction. An intervening edit invalidates the test."""
        with Session(self._engine) as db:
            record = db.get(WebReaderRecord, kind)
            if record is None or not self._added(record):
                raise _unknown_kind(kind, True)
            draft = self._stored_reader(record)
        preview: list[str] = []
        results, error = self._test_reader(draft, preview)
        with Session(self._engine) as db, db.begin():
            _lock_settings(db)
            record = db.get(WebReaderRecord, kind)
            if record is None:
                raise _unknown_kind(kind, True)
            if self._stored_reader(record) == draft:
                record.test_ok = error is None
                record.test_error = error
                record.last_tested_at = self._clock()
        return DraftResult(
            results, error, None, preview[0] if preview and draft.config else None, ""
        )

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

    def _reader_order(self, db: Session, internal_only: bool) -> dict[str, WebReaderRecord]:
        """Return only eligible registrations, in the selected order. Use the same
        records to check eligibility and build an attempt, even during an admin edit."""
        row = db.get(WebSettingsRecord, 1)
        if not row or not row.enabled:
            return {}
        if internal_only:
            provider = (
                db.get(WebProviderRecord, row.internal_provider) if row.internal_provider else None
            )
            if not provider or not _internal(provider):
                return {}
        order = row.internal_readers if internal_only else row.normal_readers
        if not order:
            return {}
        registered = {
            r.kind: r
            for r in db.scalars(sa.select(WebReaderRecord).where(WebReaderRecord.kind.in_(order)))
            if self._added(r) and (not internal_only or _internal(r))
        }
        return {k: registered[k] for k in order if k in registered}

    def fetch_available(self, workspace_id: uuid.UUID) -> bool:
        """Internal-only Workspaces need both an internal search provider and a reader."""
        with Session(self._engine) as db:
            return bool(self._reader_order(db, self._internal_only(workspace_id)))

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
        """Check the original URL once after checking whether the readers may accept it.
        Stop on an unsafe redirect, keep a thin page unless a later read improves it,
        and preserve the first failure for recovery."""
        deadline = monotonic() + FETCH_BUDGET_SECONDS
        target = url.strip().partition("#")[0]
        has_query = "?" in target
        with Session(self._engine) as db:
            readers = self._reader_order(db, self._internal_only(workspace_id))
            order = list(readers)
            if not order:
                raise ApiError(403, "web_fetch_off", "Web fetch is not available here.")
            if has_query and not any(_internal(record) for record in readers.values()):
                raise _query_reader_required()
        try:
            addresses = checked_addresses(self._network, target, deadline - monotonic())
        except FetchError as exc:
            self._audit_fetch(actor_id, workspace_id, target)
            raise _fetch_error(exc) from None
        thin: FetchedPage | None = None
        error: ApiError | None = None
        pdf = False
        skipped_query = False
        allowed_reader = False
        for kind in order:
            if pdf and kind in ("builtin", "crawl4ai"):
                continue
            with Session(self._engine) as db:
                record = self._reader_order(db, self._internal_only(workspace_id)).get(kind)
                if record is None:
                    continue
                if has_query and not _internal(record):
                    skipped_query = True
                    continue
                allowed_reader = True
                try:
                    draft = self._stored_reader(record)
                except ApiError as exc:
                    error = error or exc
                    continue
            left = deadline - monotonic()
            if left <= 0:
                break
            if (kind == "crawl4ai" and left < MIN_CRAWL4AI_SECONDS) or (
                kind == "jina" and left < MIN_JINA_SECONDS
            ):
                continue
            self._audit_fetch(actor_id, workspace_id, target, reader=kind)
            try:
                page = self._read(draft, target, addresses, deadline)
            except FetchError as exc:
                if kind == "builtin" and not exc.reader_may_try:
                    if thin is not None and exc.code not in ("address_blocked", "invalid_url"):
                        return thin
                    raise _fetch_error(exc) from None
                pdf = pdf or exc.code == "pdf"
                error = error or _fetch_error(exc)
                continue
            except SearchError as exc:
                error = error or ApiError(502, "reader_failed", str(exc))
                continue
            if not page.text:
                error = error or ApiError(502, "empty_page", "The page has no text to read.")
            elif thin:
                if len(page.text) > len(thin.text):
                    return page
            elif page.thin or (kind != "builtin" and len(page.text) < MIN_USEFUL_TEXT_CHARS):
                thin = page
            else:
                return page
        if thin:
            return thin
        if pdf:
            raise ApiError(
                502, "pdf", "This page is a PDF and no reader in the list could read it."
            )
        if skipped_query and not allowed_reader:
            raise _query_reader_required()
        raise error or ApiError(502, "reader_failed", "No eligible reader could read this page.")

    def _read(
        self,
        draft: _Draft,
        url: str,
        addresses: list[str],
        deadline: float,
        preview: list[str] | None = None,
    ) -> FetchedPage:
        left = deadline - monotonic()
        if left <= 0:
            raise FetchError("timeout", "The page took too long to read.", reader_may_try=True)
        if draft.kind == "builtin":
            return fetch_checked(
                self._network, url, deadline=deadline, clock=monotonic, first_addresses=addresses
            )
        if draft.kind == CRAWL4AI_READER:
            return read_through_crawl4ai(
                self._network, draft.url, url, api_token=draft.key, timeout=left
            )
        if draft.kind == JINA_READER:
            return read_through_jina(
                self._network, url, api_key=draft.key, timeout=min(JINA_TIMEOUT_SECONDS, left)
            )
        preset = READER_PRESETS.get(draft.kind)
        config = preset.config if preset else draft.config
        if not isinstance(config, ReaderConfig):
            raise FetchError("reader_failed", "Missing reader configuration.")
        reader = GenericReader(
            preset.base_url if preset else draft.url,
            config,
            draft.key,
            self._network,
            internal=draft.internal,
            label=preset.label if preset else draft.name or draft.kind,
            preview=None if preset else preview,
        )
        return replace(reader.read(url, timeout=left), reader=draft.kind)

    def _audit_fetch(
        self, actor_id: uuid.UUID, workspace_id: uuid.UUID, url: str, *, reader: str | None = None
    ) -> None:
        url = clean_text(url)
        try:
            parts = urlsplit(url)
            host = (parts.hostname or "")[:64] or "unknown"
            if parts.username is not None:
                url = parts._replace(netloc=parts.netloc.rpartition("@")[2]).geturl()
        except ValueError:
            host = "unknown"
            url = "[invalid URL]"
        new = {"url": redact_text(url, entities=False)[:MAX_AUDIT_URL_CHARS]}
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

    def _key(self, record: Record) -> str:
        reader = isinstance(record, WebReaderRecord)
        if not record.secret_encrypted and (
            record.kind.startswith("custom-") or (reader and record.kind not in READER_PRESETS)
        ):
            return ""
        try:
            return self._box.decrypt(
                record.secret_encrypted or "",
                context=READER_KEY_CONTEXT if reader else API_KEY_CONTEXT,
            )
        except DecryptionError:
            raise ApiError(
                409, "api_key_unreadable", "The stored API key cannot be read: enter it again."
            ) from None

    def _stored_reader(self, record: WebReaderRecord) -> _Draft:
        view = self._reader_view(record)
        key = (
            self._env_key(record.kind, view.url_from_env)
            if view.key_from_env
            else self._key(record)
        )
        return _Draft(
            record.kind,
            view.base_url,
            view.internal,
            record.name,
            view.config,
            key,
            True,
            view.url_from_env,
            view.key_from_env,
        )

    def _reader_view(self, record: WebReaderRecord) -> WebProvider:
        kind = READER_KINDS.get(record.kind)
        env_url = record.kind == "crawl4ai" and not record.base_url
        env_key = not record.secret_encrypted and bool(self._env_key(record.kind, env_url))
        return WebProvider(
            kind=record.kind,
            label=kind.label if kind else record.name or record.kind,
            internal=_internal(record),
            base_url=(self._crawl4ai_url or "") if env_url else record.base_url,
            has_api_key=bool(record.secret_encrypted or env_key),
            config=ReaderConfig.model_validate(record.config) if record.config else None,
            test_warning=None,
            test_ok=record.test_ok,
            test_error=record.test_error,
            last_tested_at=record.last_tested_at,
            updated_at=record.updated_at,
            url_from_env=env_url,
            key_from_env=env_key,
        )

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
        if not isinstance(config, SearchConfig):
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
        readers = [
            self._reader_view(r)
            for r in db.scalars(
                sa.select(WebReaderRecord).order_by(
                    WebReaderRecord.created_at, WebReaderRecord.kind
                )
            )
            if self._added(r)
        ]
        readers.sort(
            key=lambda r: (
                DEFAULT_READERS.index(r.kind) if r.kind in DEFAULT_READERS else len(DEFAULT_READERS)
            )
        )
        registered = {r.kind for r in readers}
        normal = row.normal_readers if row else DEFAULT_READERS
        internal = row.internal_readers if row else DEFAULT_READERS[:2]
        return WebSettings(
            readers=readers,
            normal_readers=[k for k in normal if k in registered],
            internal_readers=[k for k in internal if k in registered],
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


def _fetch_error(exc: FetchError) -> ApiError:
    return ApiError(403 if exc.code == "address_blocked" else 502, exc.code, exc.message)


def _query_reader_required() -> ApiError:
    return ApiError(
        403,
        "reader_ineligible",
        "Only internal page readers can receive a URL with a query string.",
    )
