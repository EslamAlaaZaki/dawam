"""Web fetch: read one page a member pointed the assistant at, safely (ADR 0008).

The URL comes from the model, so it is treated as hostile (SSRF): only ``http``/``https``
on the default ports, no credentials, and every address the host resolves to must be on
the public internet. The connection goes to an address that was checked (no second
lookup per hop); when it fails or times out, the next checked address is tried (at most
three, twenty seconds in all). Every redirect is checked the same way before it is followed.
The body is capped in size and time, only text types are read, and HTML is reduced to its
text without menus and page furniture (nav, footer, aside, a page-level header).

A failure says whether the page may be read through the reader instead (``reader_may_try``,
ADR 0008): only when the address was checked and the site itself did not give the page. Off
unless a failure turns it on, so a new failure stays inside the installation by default.
"""

from __future__ import annotations

import ipaddress
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

from .network import WEB_DNS, HttpReply, HttpRequest, Network, NetworkError, bounded

MAX_FETCH_BYTES = 2_000_000
"""What is read of a page's body; the rest is cut."""
FETCH_TIMEOUT_SECONDS = 10.0
MAX_ADDRESS_ATTEMPTS = 3
"""Addresses tried for one request (redirect hop)."""
HOP_TIMEOUT_SECONDS = 20.0
"""All attempts for one hop together."""
MAX_REDIRECTS = 5
MAX_URL_LENGTH = 2000
MAX_TEXT_CHARS = 500_000
"""Text retained per page for paging within an answer."""
MAX_TITLE_CHARS = 300
"""What of a title a reader's answer may set."""
MIN_USEFUL_TEXT_CHARS = 1500
"""The minimum useful length of cleaned text, except for built-in non-HTML reads."""
TEXT_TYPES = (
    "text/html",
    "application/xhtml+xml",
    "text/plain",
    "text/markdown",
    "text/csv",
    "application/json",
    "application/xml",
    "text/xml",
)
BLOCK_PHRASES = (
    "access denied",
    "just a moment",
    "attention required",
    "security verification",
    "request blocked",
    "could not be satisfied",
    "verify you",
    "not a robot",
    "prove your humanity",
    "human verification",
    "been blocked",
    "captcha",
    "enable javascript",
    "please enable js",
)
"""Lower-case phrases of a bot-protection or cookie page. A reader's answer whose title or
first ``BLOCK_CHECK_CHARS`` characters hold one is a block page, not the page (#547)."""
BLOCK_CHECK_CHARS = 600
PORTS = {"http": 80, "https": 443}
USER_AGENT = "DAWAM-web-fetch/1.0"
OWN_READER = "builtin"

_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_AWS_IPV6_METADATA = ipaddress.ip_address("fd00:ec2::254")
_INVALID_TEXT = re.compile(r"[\x00\ud800-\udfff]")


class FetchError(Exception):
    def __init__(self, code: str, message: str, *, reader_may_try: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.reader_may_try = reader_may_try


@dataclass(frozen=True)
class FetchedPage:
    url: str
    """Where the page was read, after redirects."""
    content_type: str
    title: str | None
    text: str
    truncated: bool
    reader: str = OWN_READER
    """Kind of the reader that returned this page."""
    reader_label: str = "Built-in reader"
    thin: bool = False
    """An HTML page with under ``MIN_USEFUL_TEXT_CHARS`` of text once cleaned (before the cut)."""


def looks_blocked(title: str | None, text: str) -> bool:
    """Do the title or the start of the text read like a block, CAPTCHA or cookie page?"""
    head = f"{title or ''}\n{text[:BLOCK_CHECK_CHARS]}".lower()
    return any(phrase in head for phrase in BLOCK_PHRASES)


def is_public_address(address: str, *, allow_private: bool = False) -> bool:
    """Is ``address`` on the public internet? Private, loopback, link-local (cloud
    metadata), shared, reserved and multicast ranges are not, nor is an IPv6 address that
    embeds one (IPv4-mapped, NAT64, 6to4, Teredo). Internal search may also use
    private network addresses."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if ip == _AWS_IPV6_METADATA:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = ip.ipv4_mapped or ip.sixtofour
        if ip.teredo:
            embedded = ip.teredo[1]
        if ip in _NAT64:
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if embedded is not None and not is_public_address(
            str(embedded), allow_private=allow_private
        ):
            return False
        if allow_private and ip.ipv4_mapped:
            return True  # the embedded address has passed the same checks
    if allow_private and ip.is_private and not ip.is_reserved:
        return not (ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast)
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def _checked(url: str) -> tuple[str, int]:
    """The host and port of an acceptable URL, or ``invalid_url``."""
    invalid = FetchError(
        "invalid_url", "Only http:// and https:// URLs on the usual ports can be read."
    )
    if (
        len(url) > MAX_URL_LENGTH
        or "\\" in url
        or any(c.isspace() or not c.isprintable() for c in url)
    ):
        raise invalid
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise invalid from None
    if (
        parts.scheme not in PORTS
        or not parts.hostname
        or parts.username is not None
        or "%" in parts.netloc
    ):
        raise invalid
    if port is not None and port != PORTS[parts.scheme]:
        raise invalid
    return parts.hostname, PORTS[parts.scheme]


def _public_addresses(network: Network, host: str, port: int, timeout: float) -> list[str]:
    """The addresses of ``host`` to try, in order, when every address it has is public."""
    blocked = FetchError(
        "address_blocked",
        "This address is on a private or internal network, which web fetch never reads.",
    )
    try:
        addresses = bounded(lambda: network.resolve(host, port), timeout, pool=WEB_DNS)
    except NetworkError as exc:
        if exc.timeout:
            raise FetchError("timeout", "The host name lookup took too long.") from None
        raise FetchError("unreachable", "The host name could not be resolved.") from None
    if not addresses or not all(is_public_address(a) for a in addresses):
        raise blocked
    return addresses[:MAX_ADDRESS_ATTEMPTS]


def final_url(value: object, original: str) -> str:
    """A reader may report a redirect. Only keep a well-formed web address."""
    if isinstance(value, str):
        try:
            _checked(value)
        except FetchError:
            pass
        else:
            return value.partition("#")[0]
    return original


def reject_pdf(got: HttpReply) -> None:
    """A binary PDF is never page text, even if a reader mislabels it."""
    mime = got.headers.get("content-type", "").partition(";")[0].strip().lower()
    if mime == "application/pdf" or got.body.startswith(b"%PDF-"):
        raise FetchError("pdf", "This page is a PDF.", reader_may_try=True)


def checked_addresses(network: Network, url: str, timeout: float = 45.0) -> list[str]:
    """Validate the original target before any reader, and each built-in redirect."""
    return _public_addresses(network, *_checked(url), timeout)


def fetch_checked(
    network: Network,
    current: str,
    first_addresses: list[str] | None = None,
    *,
    max_bytes: int = MAX_FETCH_BYTES,
    timeout: float = FETCH_TIMEOUT_SECONDS,
    deadline: float | None = None,
    clock: Callable[[], float] | None = None,
) -> FetchedPage:
    """Use initial checked IPs, if supplied, for the first hop only. Redirects always
    require fresh validation. Running past ``deadline`` on ``clock`` is a timeout."""
    now = clock or time.monotonic
    for _ in range(MAX_REDIRECTS + 1):
        if deadline is not None and now() >= deadline:
            raise FetchError("timeout", "The server did not answer in time.", reader_may_try=True)
        addresses = first_addresses or checked_addresses(
            network, current, deadline - now() if deadline is not None else HOP_TIMEOUT_SECONDS
        )
        first_addresses = None
        hop_ends = now() + HOP_TIMEOUT_SECONDS
        if deadline is not None:
            hop_ends = min(hop_ends, deadline)
        got: HttpReply | None = None
        failure = NetworkError("The server could not be reached.")
        for attempt, address in enumerate(addresses):
            left = hop_ends - now()
            if left <= 0:
                if not attempt:
                    failure = NetworkError("The server did not answer in time.", timeout=True)
                break
            try:
                got = network.send(
                    HttpRequest(
                        "GET",
                        current,
                        headers={"User-Agent": USER_AGENT, "Accept": ", ".join(TEXT_TYPES)},
                        timeout=min(timeout, left),
                        max_bytes=max_bytes,
                        address=address,
                        whole_exchange=True,
                    )
                )
                break
            except NetworkError as exc:
                failure = exc  # only a failed connection moves on; any reply ends the hop
        if got is None:
            code = "timeout" if failure.timeout else "unreachable"
            raise FetchError(code, str(failure), reader_may_try=True) from None
        if got.status in (301, 302, 303, 307, 308):
            location = got.headers.get("location")
            if not location:
                raise FetchError("http_error", "The page redirected without saying where.")
            try:
                current = urljoin(current, location).partition("#")[0]
            except ValueError:
                raise FetchError("invalid_url", "Invalid redirect address.") from None
            continue
        if got.status >= 400:
            raise FetchError(
                "http_error", f"The server answered with HTTP {got.status}.", reader_may_try=True
            )
        content_type = got.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        reject_pdf(got)
        if content_type not in TEXT_TYPES:
            raise FetchError(
                "unsupported_type",
                f"Web fetch reads text pages only, not `{content_type or 'unknown'}`.",
            )
        raw = decoded(got)
        is_html = "html" in content_type
        title, text = _html_text(raw) if is_html else (None, raw.strip())
        truncated = got.truncated or len(text) > MAX_TEXT_CHARS
        thin = is_html and len(text) < MIN_USEFUL_TEXT_CHARS
        return FetchedPage(
            current, content_type, title, text[:MAX_TEXT_CHARS], truncated, thin=thin
        )
    raise FetchError("too_many_redirects", f"The page redirected more than {MAX_REDIRECTS} times.")


def decoded(got: HttpReply) -> str:
    charset = _charset(got.headers.get("content-type", ""))
    return clean_text(got.body.decode(charset, errors="replace"))


def clean_text(text: str) -> str:
    """Replace NULs and lone surrogates, which cannot be stored in PostgreSQL JSONB."""
    return _INVALID_TEXT.sub("\ufffd", text)


def decoded_json(body: bytes) -> Any:
    """Decode JSON escapes, then clean all strings including keys and nested values."""

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            return clean_text(value)
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, dict):
            return {clean_text(key): clean(item) for key, item in value.items()}
        return value

    return clean(json.loads(body))


def _charset(content_type: str) -> str:
    match = re.search(r"charset=([\w-]+)", content_type, re.IGNORECASE)
    if match:
        try:
            "".encode(match.group(1))
            return match.group(1)
        except LookupError:
            pass
    return "utf-8"


class _TextOnly(HTMLParser):
    SKIP = frozenset({"script", "style", "noscript", "template", "svg"})
    BLOCK = frozenset(
        {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "pre"}
    )
    FURNITURE = frozenset({"nav", "header", "footer", "aside"})
    """Menus and page furniture, dropped with their contents (#547). A ``header`` inside an
    ``article`` or ``section`` is the content's own heading, so it stays."""
    CONTENT_ROOTS = ("article", "section", "main")
    ENDS_FURNITURE = frozenset({"main", "article", "body"})
    """Furniture never contains these: one starting inside it means the furniture was left open."""
    VOID = frozenset(
        {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source"}
        | {"track", "wbr", "param"}
    )
    MAX_DEPTH = 500
    """Open tags tracked at once. Deeper ones are not tracked, so a hostile page costs linear
    time and its text is never lost."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title: list[str] = []
        self._skipping = 0
        self._in_title = False
        self._open: list[str] = []
        self._row_has_cell: list[bool] = []  # one entry per open row, including nested tables
        self._counts: dict[str, int] = {}  # open tags by name, so no end tag scans the stack
        self._furniture_at: int | None = None  # index in ``_open`` of the outermost furniture
        self._held: list[str] = []  # what the open furniture contains, kept in case it never closes

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self._in_title = True
            return
        if tag in self.SKIP:
            self._skipping += 1
            return
        if self._furniture_at is not None and tag in self.ENDS_FURNITURE:
            self._end_furniture()  # left open: what it held is page text
        if tag not in self.VOID and len(self._open) < self.MAX_DEPTH:
            if (
                self._furniture_at is None
                and tag in self.FURNITURE
                and not (tag == "header" and self._in_content())
                and not self._skipping
            ):
                self._furniture_at = len(self._open)
                self._held = []
            self._open.append(tag)
            self._counts[tag] = self._counts.get(tag, 0) + 1
            if tag == "tr":
                self._row_has_cell.append(False)
        if tag in ("td", "th"):
            if self._row_has_cell:
                if self._row_has_cell[-1]:
                    self._emit(" | ")
                self._row_has_cell[-1] = True  # empty cells still occupy a column
            else:
                self._emit(" ")
        elif tag in self.BLOCK:
            self._emit("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        elif tag in self.SKIP:
            self._skipping = max(0, self._skipping - 1)
        else:
            if self._counts.get(tag):  # a stray end tag closes nothing
                while True:  # closes what it holds too; each tag is popped once
                    top = len(self._open) - 1
                    if self._furniture_at == top:
                        if self._open[top] == tag:
                            self._furniture_at = None  # its own end tag: contents are dropped
                            self._held = []
                        else:
                            self._end_furniture()  # an ancestor closed it: keep what it held
                    closed = self._open.pop()
                    if closed == "tr":
                        self._row_has_cell.pop()
                    self._counts[closed] -= 1
                    if closed == tag:
                        break
            if tag in self.BLOCK:
                self._emit("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title.append(data)
        elif not self._skipping:
            # Source indentation between cells must not split a row across lines.
            self._emit(data.replace("\n", " ") if self._row_has_cell else data)

    def _in_content(self) -> bool:
        return any(self._counts.get(root) for root in self.CONTENT_ROOTS)

    def _emit(self, text: str) -> None:
        (self.parts if self._furniture_at is None else self._held).append(text)

    def _end_furniture(self) -> None:
        """Furniture that was left open: what it held is page text after all."""
        self.parts.extend(self._held)
        self._held = []
        self._furniture_at = None

    def close(self) -> None:
        super().close()
        if self._furniture_at is not None:
            self._end_furniture()  # never closed: do not lose the rest of the page


def _html_text(html: str) -> tuple[str | None, str]:
    parser = _TextOnly()
    parser.feed(html)
    parser.close()
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(parser.parts))
    text = re.sub(r"\s*\n\s*", "\n", text).strip()
    title = " ".join("".join(parser.title).split()) or None
    return title[:MAX_TITLE_CHARS] if title else None, text
