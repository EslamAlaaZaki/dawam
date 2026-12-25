"""The network, as a port: name resolution and one HTTP exchange.

Everything the web module sends goes through ``Network``, so tests fake it and CI never
reaches a search provider or a web page. ``SystemNetwork`` is the real one (standard
library only). A request may name the ``address`` to connect to: web fetch resolves and
checks a host itself, then connects to the address it checked, so a second lookup (DNS
rebinding) cannot swap in another. TLS is still verified against the URL's host name.
"""

from __future__ import annotations

import http.client
import socket
import ssl
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlsplit

# Keep address checks independent of slow readers. Allow for the default 200 API
# request threads plus concurrent agent tools and jobs. Workers start on demand.
WEB_DNS = ThreadPoolExecutor(max_workers=32, thread_name_prefix="web-dns")
WEB_IO = ThreadPoolExecutor(max_workers=256, thread_name_prefix="web-io")


READ_CHUNK = 64 * 1024


class NetworkError(Exception):
    """The server could not be reached, or did not answer in time."""

    def __init__(self, message: str, *, timeout: bool = False) -> None:
        super().__init__(message)
        self.timeout = timeout


@dataclass(frozen=True)
class HttpRequest:
    method: str
    url: str = field(repr=False)  # a search key may be a query parameter
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)  # may hold an API key
    body: bytes | None = field(default=None, repr=False)
    timeout: float = 10.0
    max_bytes: int = 1_000_000
    """Read at most this many bytes of the body (``HttpReply.truncated`` says if more came)."""
    address: str | None = None
    """The IP address to connect to; ``None``: resolve the URL's host as usual."""
    whole_exchange: bool = False
    """``timeout`` bounds the whole exchange, not each wait for the server. Search, web fetch and
    Crawl4AI use it. Other callers keep each wait's own timeout."""


@dataclass(frozen=True)
class HttpReply:
    status: int
    headers: Mapping[str, str]
    """Header names in lower case."""
    body: bytes
    truncated: bool = False


class Network(Protocol):
    def resolve(self, host: str, port: int) -> list[str]:
        """Every address ``host`` resolves to; ``NetworkError`` when it resolves to none."""
        ...

    def send(self, request: HttpRequest) -> HttpReply:
        """One exchange: redirects are not followed, an HTTP error status is a reply."""
        ...


class SystemNetwork:
    def resolve(self, host: str, port: int) -> list[str]:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except (socket.gaierror, UnicodeError):
            raise NetworkError("The host name could not be resolved.") from None
        addresses = [str(info[4][0]) for info in infos]
        if not addresses:
            raise NetworkError("The host name could not be resolved.")
        return list(dict.fromkeys(addresses))

    def send(self, request: HttpRequest) -> HttpReply:
        started = time.monotonic()
        parts = urlsplit(request.url)
        host = parts.hostname or ""
        https = parts.scheme == "https"
        port = parts.port or (443 if https else 80)
        target = parts.path or "/"
        if parts.query:
            target += f"?{parts.query}"
        connection: http.client.HTTPConnection = (
            _PinnedHttps(host, port, request.address, timeout=request.timeout)
            if https
            else _PinnedHttp(host, port, request.address, timeout=request.timeout)
        )
        try:
            connection.request(
                request.method, target, body=request.body, headers=dict(request.headers)
            )
            sock = connection.sock if request.whole_exchange else None
            if sock is not None:  # kept: getresponse may drop it from the connection
                _spend(sock, started + request.timeout)
            response = connection.getresponse()
            deadline = (started if sock is not None else time.monotonic()) + request.timeout
            body = _read(response, request.max_bytes + 1, deadline, sock)
            headers = {key.lower(): value for key, value in response.getheaders()}
            return HttpReply(
                response.status,
                headers,
                body[: request.max_bytes],
                truncated=len(body) > request.max_bytes,
            )
        except TimeoutError:
            raise NetworkError("The server did not answer in time.", timeout=True) from None
        except (OSError, http.client.HTTPException, ValueError):
            # ValueError: a URL or header http.client refuses; its message quotes the value,
            # which may be an API key, so it goes no further.
            raise NetworkError("The server could not be reached.") from None
        finally:
            connection.close()


def _spend(sock: socket.socket | None, deadline: float) -> None:
    """Out of time, or the next read on ``sock`` (if given) waits at most until ``deadline``."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError
    if sock is not None and sock.fileno() != -1:  # the end of the body closes it
        sock.settimeout(left)


def _read(
    response: http.client.HTTPResponse, limit: int, deadline: float, sock: socket.socket | None
) -> bytes:
    """Up to ``limit`` bytes of the body, chunk by chunk: a server that trickles its body
    still runs out of time (the socket timeout alone applies to each read)."""
    chunks: list[bytes] = []
    size = 0
    while size < limit:
        _spend(sock, deadline)
        chunk = response.read1(min(READ_CHUNK, limit - size))
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    return b"".join(chunks)


class _PinnedHttp(http.client.HTTPConnection):
    def __init__(self, host: str, port: int, address: str | None, *, timeout: float) -> None:
        super().__init__(host, port, timeout=timeout)
        self._address = address

    def connect(self) -> None:
        self.sock = socket.create_connection((self._address or self.host, self.port), self.timeout)


class _PinnedHttps(http.client.HTTPSConnection):
    _context: ssl.SSLContext  # initialized by HTTPSConnection

    def __init__(self, host: str, port: int, address: str | None, *, timeout: float) -> None:
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self._address = address

    def connect(self) -> None:
        sock = socket.create_connection((self._address or self.host, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def bounded[T](
    operation: Callable[[], T], timeout: float, *, pool: ThreadPoolExecutor | None = None
) -> T:
    """Return within the remaining budget, even when the operation stalls."""
    if timeout <= 0:
        raise NetworkError("The server did not answer in time.", timeout=True)
    pending = (pool or WEB_IO).submit(operation)
    try:
        return pending.result(timeout=timeout)
    except TimeoutError:
        pending.cancel()
        raise NetworkError("The server did not answer in time.", timeout=True) from None
