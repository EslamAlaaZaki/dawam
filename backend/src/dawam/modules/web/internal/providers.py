"""Search adapters behind the Network port (ADR 0008)."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from time import monotonic
from typing import Any, Protocol
from urllib.parse import quote, quote_plus, urlencode, urlsplit

from .config import PRESETS, SearchConfig, origin
from .fetch import MAX_ADDRESS_ATTEMPTS, is_public_address
from .network import HttpRequest, Network, NetworkError

# Socket deadlines cannot interrupt a blocked resolver (including the implicit
# lookup in the two dedicated adapters). Limit both the wait and outstanding workers.
_SEARCH_IO = ThreadPoolExecutor(max_workers=16, thread_name_prefix="web-search")
SEARCH_TIMEOUT_SECONDS = 8.0
MAX_SEARCH_BYTES = 1_000_000
MAX_SNIPPET_CHARS = 600
LANGSEARCH_URL = "https://api.langsearch.com/v1/web-search"


@dataclass(frozen=True)
class ProviderKind:
    kind: str
    label: str
    internal: bool
    """Runs inside the installation's network: the only kind an internal-only Workspace uses."""


KINDS: dict[str, ProviderKind] = {
    **{k: ProviderKind(k, p.label, False) for k, p in PRESETS.items()},
    "searxng": ProviderKind("searxng", "SearXNG", internal=True),
    "langsearch": ProviderKind("langsearch", "LangSearch", internal=False),
}


class SearchError(Exception):
    """The provider could not answer; the message is safe to show (never a key)."""


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str


class SearchProvider(Protocol):
    def search(
        self, query: str, *, limit: int, timeout: float = SEARCH_TIMEOUT_SECONDS
    ) -> list[SearchResult]: ...


def _wait[T](pending: Future[T], timeout: float, label: str) -> T:
    try:
        return pending.result(timeout=timeout)
    except TimeoutError:
        pending.cancel()
        raise SearchError(f"{label} took too long to respond.") from None
    except NetworkError as exc:
        if exc.timeout:
            raise SearchError(f"{label} took too long to respond.") from None
        raise


def _key_forms(key: str) -> list[str]:
    forms = {key, json.dumps(key)[1:-1], quote(key, safe=""), quote_plus(key), quote(key)}
    forms.update(re.sub(r"%[A-F0-9]{2}", lambda m: m[0].lower(), form) for form in list(forms))
    return sorted(forms, key=len, reverse=True)


def _redact(value: Any, forms: list[str]) -> Any:
    if isinstance(value, dict):
        return {_redact(k, forms): _redact(v, forms) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v, forms) for v in value]
    if isinstance(value, str):
        for form in forms:
            value = value.replace(form, "[redacted]")
    return value


def _json(
    network: Network,
    request: HttpRequest,
    label: str,
    denied: str,
    key: str = "",
    preview: list[str] | None = None,
    *,
    bad_request_hint: str = "",
    addresses: Sequence[str | None] = (None,),
    deadline: float | None = None,
) -> Any:
    """Read the JSON answer, trying checked addresses within one deadline.
    ``denied`` replaces the 401/403 error, and ``bad_request_hint`` explains a 400/422."""
    for address in addresses[:MAX_ADDRESS_ATTEMPTS]:
        left = deadline - monotonic() if deadline is not None else request.timeout
        if left <= 0:
            raise SearchError(f"{label} took too long to respond.")
        attempt = replace(request, address=address, timeout=left)
        try:
            got = _wait(_SEARCH_IO.submit(network.send, attempt), left, label)
            break  # Any HTTP reply ends the attempts.
        except NetworkError:
            continue
    else:
        # Even the URL may contain the credential. Never forward a transport diagnostic.
        raise SearchError(f"{label} could not be reached.") from None
    try:
        data = json.loads(got.body)
        # Decode JSON escapes first. Redact before extracting fields, building diagnostics
        # or truncating the preview, including when the service echoes the request URL.
        if key:
            data = _redact(data, _key_forms(key))
        if preview is not None:
            preview.append(json.dumps(data, ensure_ascii=False)[:4000])
    except (ValueError, RecursionError):
        if preview is not None:
            raw = got.body.decode(errors="replace")
            preview.append(_redact(raw, _key_forms(key))[:4000] if key else raw[:4000])
        data = None
    if got.status in (401, 403):
        raise SearchError(denied)
    if not 200 <= got.status < 300:
        hint = bad_request_hint if got.status in (400, 422) else ""
        raise SearchError(f"{label} answered with HTTP {got.status}.{hint}")
    if data is None:
        raise SearchError(f"{label} did not answer with JSON.")
    return data


def _result(title: Any, url: Any, snippet: Any) -> SearchResult | None:
    try:
        if not isinstance(url, str) or urlsplit(url).scheme not in ("http", "https"):
            return None
    except ValueError:
        return None
    return SearchResult(
        str(title or url).strip(), url, " ".join(str(snippet or "").split())[:MAX_SNIPPET_CHARS]
    )


MAX_ENGINES_SHOWN = 8
MAX_ENGINE_TEXT_CHARS = 80


def _blocked_engines(raw: Any) -> tuple[int, str]:
    """The engines SearXNG reports as unresponsive, as ``name (reason)`` text safe to show.
    The JSON field is a list of ``[name, reason]`` pairs; any other shape is skipped."""
    if not isinstance(raw, list):
        return 0, ""
    shown: list[str] = []
    for entry in raw:
        if isinstance(entry, (list, tuple)) and entry:
            name, reason = entry[0], entry[1] if len(entry) > 1 else ""
        elif isinstance(entry, str):
            name, reason = entry, ""
        else:
            continue
        name = " ".join(str(name).split())[:MAX_ENGINE_TEXT_CHARS]
        reason = " ".join(str(reason or "").split())[:MAX_ENGINE_TEXT_CHARS]
        if name:
            shown.append(f"{name} ({reason})" if reason else name)
    extra = len(shown) - MAX_ENGINES_SHOWN
    text = ", ".join(shown[:MAX_ENGINES_SHOWN])
    return len(shown), f"{text} and {extra} more" if extra > 0 else text


class Searxng:
    """``GET <url>/search?q=...&format=json``; the server's ``settings.yml`` must list
    ``json`` under ``search.formats``."""

    def __init__(self, base_url: str, network: Network) -> None:
        self.warning: str | None = None
        self._base_url = base_url.rstrip("/")
        self._network = network

    def search(
        self, query: str, *, limit: int, timeout: float = SEARCH_TIMEOUT_SECONDS
    ) -> list[SearchResult]:
        data = _json(
            self._network,
            HttpRequest(
                "GET",
                f"{self._base_url}/search?{urlencode({'q': query, 'format': 'json'})}",
                headers={"Accept": "application/json"},
                timeout=timeout,
                whole_exchange=True,
                max_bytes=MAX_SEARCH_BYTES,
            ),
            "SearXNG",
            "SearXNG refused the JSON format: add `json` to `search.formats` in its settings.yml.",
        )
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise SearchError("SearXNG did not answer with search results.")
        found = [
            _result(item.get("title"), item.get("url"), item.get("content"))
            for item in data.get("results") or []
            if isinstance(item, dict)
        ]
        results = [r for r in found if r is not None][:limit]
        count, blocked = _blocked_engines(data.get("unresponsive_engines"))
        self.warning = None
        if blocked:
            engines = "engine is" if count == 1 else "engines are"
            self.warning = f"{count} search {engines} blocked: {blocked}. Results may be fewer."
            if not results:
                raise SearchError(
                    f"SearXNG found nothing because its search engines are unavailable: {blocked}."
                )
        return results


class LangSearch:
    """``POST https://api.langsearch.com/v1/web-search`` with a Bearer key."""

    def __init__(self, api_key: str, network: Network, url: str = LANGSEARCH_URL) -> None:
        self._api_key = api_key
        self._network = network
        self._url = url

    def search(
        self, query: str, *, limit: int, timeout: float = SEARCH_TIMEOUT_SECONDS
    ) -> list[SearchResult]:
        body = {"query": query, "count": limit, "summary": True, "freshness": "noLimit"}
        data = _json(
            self._network,
            HttpRequest(
                "POST",
                self._url,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                body=json.dumps(body).encode(),
                timeout=timeout,
                whole_exchange=True,
                max_bytes=MAX_SEARCH_BYTES,
            ),
            "LangSearch",
            "LangSearch rejected the API key.",
            self._api_key,
        )
        payload = _at(data, "data")
        if not isinstance(payload, dict):
            raise SearchError("LangSearch did not answer with search results.")
        web_pages = payload.get("webPages")
        if web_pages is None:
            return []
        pages = _at(web_pages, "value")
        if isinstance(web_pages, dict) and pages is None:
            return []
        if not isinstance(pages, list):
            raise SearchError("LangSearch did not answer with search results.")
        found = [
            _result(item.get("name"), item.get("url"), item.get("summary") or item.get("snippet"))
            for item in pages
            if isinstance(item, dict)
        ]
        return [r for r in found if r is not None][:limit]


def _at(data: Any, path: str) -> Any:
    for part in path.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(part)
    return data


def _list_path(data: Any, prefix: str = "") -> str | None:
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, list):
                return prefix + k
            if path := _list_path(v, prefix + k + "."):
                return path
    return None


def _field_value(value: str) -> Any:
    try:
        return json.loads(value)
    except (ValueError, RecursionError):
        return value


class GenericSearch:
    """GET or JSON POST. Draft tests can preview the redacted answer."""

    def __init__(
        self,
        url: str,
        config: SearchConfig,
        api_key: str,
        network: Network,
        *,
        internal: bool,
        label: str = "The service",
        preview: list[str] | None = None,
    ):
        self.url = url
        self.config = config
        self._key = api_key
        self._network = network
        self.internal = internal
        self.label = label
        self.preview = preview

    def search(
        self, query: str, *, limit: int, timeout: float = SEARCH_TIMEOUT_SECONDS
    ) -> list[SearchResult]:
        deadline = monotonic() + timeout
        try:
            _, host, port = origin(self.url, internal=self.internal)
            addresses = _wait(
                _SEARCH_IO.submit(self._network.resolve, host, port), timeout, self.label
            )
        except (NetworkError, ValueError):
            raise SearchError(
                f"{self.label}: Check the service address and HTTPS setting."
            ) from None
        if not addresses or not all(
            is_public_address(a, allow_private=self.internal) for a in addresses
        ):
            raise SearchError(f"{self.label} resolves to a blocked address.")
        c = self.config
        post = c.method == "POST"
        fields: dict[str, Any] = {c.query_field: [query] if c.query_list else query}
        if c.count_field:
            fields[c.count_field] = limit
        headers = {"Accept": "application/json"}
        if post:
            headers["Content-Type"] = "application/json"
        for f in c.fixed:
            if f.place == "header":
                headers[f.name] = f.value
            else:
                fields[f.name] = _field_value(f.value) if post else f.value
        params = {} if post else fields
        if self._key:
            target = {"header": headers, "body": fields, "url": params}[c.key_place]
            target[c.key_name] = f"{c.prefix} {self._key}" if c.prefix else self._key
        url = self.url
        if params:
            url += ("&" if "?" in url else "?") + urlencode(params, quote_via=quote)
        request = HttpRequest(
            c.method,
            url,
            headers=headers,
            body=json.dumps(fields).encode() if post else None,
            whole_exchange=True,
            max_bytes=MAX_SEARCH_BYTES,
        )
        data = _json(
            self._network,
            request,
            self.label,
            f"{self.label} rejected the API key.",
            self._key,
            self.preview,
            bad_request_hint=" Check the API key and the settings.",
            addresses=addresses,
            deadline=deadline,
        )
        items = _at(data, c.results_path)
        if not isinstance(items, list):
            path = _list_path(data)
            hint = f" The answer has a list at `{path[:300]}`." if path else ""
            raise SearchError(f"{self.label}: No list of results at `{c.results_path}`.{hint}")
        if items:
            sample = items[0]
            for field, path in (
                ("link", c.link_path),
                ("title", c.title_path),
                ("text", c.text_path),
            ):
                if not any(_at(item, path) is not None for item in items):
                    names = ", ".join(sample)[:300] if isinstance(sample, dict) else ""
                    hint = f" They have: {names}." if names else ""
                    raise SearchError(
                        f"{self.label}: The results have no `{path}` field for the {field}.{hint}"
                    )
        results = []
        for item in items:
            link, title, text = (_at(item, p) for p in (c.link_path, c.title_path, c.text_path))
            if isinstance(text, list):
                text = " ".join(map(str, text))
            hit = _result(title, link, text)
            if hit:
                results.append(hit)
                if len(results) >= limit:
                    break
        if items and not results:
            raise SearchError(f"{self.label}: The results have no usable HTTP or HTTPS links.")
        return results
