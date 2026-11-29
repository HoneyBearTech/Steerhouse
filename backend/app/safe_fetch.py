"""Small outgoing GET requests that people who may start runs can trigger (the SSH key preview
reads `https://.../<user>.keys` pages). More people can do that than can choose a webhook or a
git remote, so this is kept tighter than app.notifications.safe_http:

- public addresses only, with no allowlist, so it can't be used to probe the local network;
  `https` on port 443 only; the host resolved and every address it resolves to checked, then
  connected to exactly the checked address with the certificate checked against the real host
  name, no proxy;
- at most MAX_REDIRECTS redirects, each new destination checked again, and each hop on a
  connection of its own (a new TLS handshake and certificate check for every host name);
- one wall-clock deadline for everything, DNS included: every connect, handshake, read and
  write may take only the time that is left (Python's ssl module applies a socket timeout to a
  whole handshake or read, so a server trickling bytes can't stretch one), and none starts
  after the deadline;
- only uncompressed pages, of which at most `max_bytes` / `max_lines` are read;
- coarse reasons on purpose, so the answers can't be used to map names and addresses.
"""

import concurrent.futures
import ipaddress
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx

from app.netguard import Address, DestinationError, literal, public, resolve

__all__ = ["DestinationError", "FetchFailed", "Page", "check", "get_text"]

MAX_REDIRECTS = 3
TIMEOUT_SECONDS = 10.0
MAX_BYTES = 64 * 1024
MAX_LINES = 100
_REDIRECTS = (301, 302, 303, 307, 308)

# The reasons a fetch gives: few, fixed, and the same for a name that doesn't resolve, an
# address that isn't public and a server that can't be reached.
NOT_REACHABLE = "not a reachable public https address"
ONLY_HTTPS = "only https:// addresses on port 443 are fetched"
TOO_SLOW = "took too long"
TOO_MANY_REDIRECTS = f"more than {MAX_REDIRECTS} redirects"
COMPRESSED = "the server sent a compressed page"
NO_LOCATION = "the server sent a redirect without an address"

# None: the real network. Tests put an httpx.MockTransport here, and stub DNS and the clock.
default_transport: httpx.BaseTransport | None = None
_resolve = resolve
_clock = time.monotonic
# Lookups run here so the deadline holds even when the resolver hangs (getaddrinfo can't be
# interrupted; a hung lookup keeps its thread until the system resolver gives up).
_dns = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="key-preview-dns")


class FetchFailed(Exception):
    """The page couldn't be read (an error status, the deadline, a compressed page)."""


@dataclass(frozen=True)
class Destination:
    host: str  # as written in the URL (lowercase), for Host and TLS
    address: Address
    path: str  # path + query


@dataclass(frozen=True)
class Page:
    text: str
    truncated: bool  # more than max_bytes or max_lines: only the start was read


# ------------------------------------------------------------------ the deadline


def _left(deadline: float, timeout: float | None) -> float:
    left = deadline - _clock()
    if left <= 0:
        raise httpcore.TimeoutException(TOO_SLOW)
    return left if timeout is None else min(timeout, left)


class _DeadlineStream(httpcore.NetworkStream):
    """A connection whose every operation ends by the deadline."""

    def __init__(self, stream: httpcore.NetworkStream, deadline: float) -> None:
        self._stream = stream
        self._deadline = deadline

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self._stream.read(max_bytes, _left(self._deadline, timeout))

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._stream.write(buffer, _left(self._deadline, timeout))

    def close(self) -> None:
        self._stream.close()

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        try:
            left = _left(self._deadline, timeout)
        except httpcore.TimeoutException:
            self._stream.close()  # connected, but out of time: don't leave the socket open
            raise
        stream = self._stream.start_tls(ssl_context, server_hostname, left)
        return _DeadlineStream(stream, self._deadline)

    def get_extra_info(self, info: str):
        return self._stream.get_extra_info(info)


class _DeadlineBackend(httpcore.SyncBackend):
    def __init__(self, deadline: float, on_connect: Callable[[], None] | None = None) -> None:
        self._deadline = deadline
        self._on_connect = on_connect

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        stream = super().connect_tcp(
            host, port, _left(self._deadline, timeout), local_address, socket_options
        )
        if self._on_connect is not None:
            self._on_connect()
        return _DeadlineStream(stream, self._deadline)


class DeadlineTransport(httpx.HTTPTransport):
    """httpx's transport on a connection pool that keeps no connection for reuse and gives
    every operation only the time left before `deadline`. `on_connect` is called once a
    connection is open.

    This replaces httpx's private `_pool` (httpx 0.28): tests check that the real path still
    goes through it, so an upgrade that changes this fails them instead of losing the limits."""

    def __init__(self, deadline: float, on_connect: Callable[[], None] | None = None) -> None:
        super().__init__(trust_env=False)
        self._pool = httpcore.ConnectionPool(
            ssl_context=httpx.create_ssl_context(trust_env=False),
            max_connections=1,
            max_keepalive_connections=0,
            keepalive_expiry=0,
            network_backend=_DeadlineBackend(deadline, on_connect),
        )


def _new_transport(deadline: float, on_connect: Callable[[], None]) -> httpx.BaseTransport:
    """A fresh transport for one hop (so no hop reuses another's connection)."""
    return default_transport or DeadlineTransport(deadline, on_connect)


# ------------------------------------------------------------------ destinations


def _lookup(host: str, deadline: float) -> list[Address]:
    future = _dns.submit(_resolve, host, 443)
    try:
        return future.result(timeout=max(deadline - _clock(), 0))
    except concurrent.futures.TimeoutError:
        future.cancel()
        raise FetchFailed(TOO_SLOW) from None
    except (DestinationError, OSError, UnicodeError, ValueError):
        raise DestinationError(NOT_REACHABLE) from None


def check(url: str, deadline: float | None = None) -> Destination:
    """Where `url` would be fetched from, or DestinationError (FetchFailed if the lookup
    doesn't finish by `deadline`)."""
    try:
        parts = urlsplit(url)
        port = parts.port
        hostname = parts.hostname
    except ValueError:
        raise DestinationError(NOT_REACHABLE) from None
    if parts.scheme.lower() != "https" or port not in (None, 443):
        raise DestinationError(ONLY_HTTPS)
    if not hostname or parts.username or parts.password:
        raise DestinationError(NOT_REACHABLE)
    host = hostname.lower()
    if deadline is None:
        deadline = _clock() + TIMEOUT_SECONDS
    addresses = literal(host) or _lookup(host, deadline)
    if not addresses or not all(public(address) for address in addresses):
        raise DestinationError(NOT_REACHABLE)
    path = parts.path or "/"
    if parts.query:
        path += f"?{parts.query}"
    return Destination(host, addresses[0], path)


# ------------------------------------------------------------------ reading


def _host_and_sni(host: str) -> tuple[str, dict]:
    """The Host header and the request extensions for `host` as written in the URL. An address
    written as the host gets brackets in Host when it is IPv6, and no SNI name: SNI carries host
    names only (RFC 6066), and the certificate is then checked against the address."""
    try:
        literal_address = ipaddress.ip_address(host)
    except ValueError:
        return host, {"sni_hostname": host}
    return (f"[{host}]" if literal_address.version == 6 else host), {}


def _status(code: int) -> str:
    if code == 404:
        return "not found (the server answered 404)"
    return f"the server refused (it answered {code // 100}xx)"


def _read(response: httpx.Response, deadline: float, max_bytes: int, max_lines: int) -> Page:
    data = bytearray()
    truncated = False
    # Only uncompressed pages get here (checked first), so these are the bytes received.
    for chunk in response.iter_bytes():
        if _clock() > deadline:
            raise FetchFailed(TOO_SLOW)
        data += chunk
        if len(data) > max_bytes or data.count(b"\n") > max_lines:
            truncated = True  # stop reading: the rest is never downloaded
            break
    lines = bytes(data[:max_bytes]).split(b"\n")
    if truncated and len(data) > max_bytes:
        lines.pop()  # the last line was cut in the middle
    elif lines[-1] == b"":
        lines.pop()  # after the final newline
    if len(lines) > max_lines:
        lines, truncated = lines[:max_lines], True
    return Page(b"\n".join(lines).decode("utf-8", errors="replace"), truncated)


def get_text(
    url: str,
    *,
    deadline: float | None = None,
    max_bytes: int = MAX_BYTES,
    max_lines: int = MAX_LINES,
    contacted: list[str] | None = None,
) -> Page:
    """The start of the page at `url` (see the module docstring). `deadline` is a _clock()
    time the whole fetch, DNS and redirects included, must finish by; at most TIMEOUT_SECONDS
    from now in any case. Every host name a connection was opened to is added to `contacted`.
    DestinationError if a destination is refused or unreachable, FetchFailed otherwise."""
    deadline = min(deadline or float("inf"), _clock() + TIMEOUT_SECONDS)
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        dest = check(current, deadline)

        def opened(host: str = dest.host) -> None:
            if contacted is not None and host not in contacted:
                contacted.append(host)

        address = f"[{dest.address}]" if dest.address.version == 6 else str(dest.address)
        host_header, extensions = _host_and_sni(dest.host)
        try:
            with (
                httpx.Client(
                    transport=_new_transport(deadline, opened),
                    follow_redirects=False,
                    trust_env=False,
                ) as client,
                client.stream(
                    "GET",
                    f"https://{address}:443{dest.path}",
                    headers={
                        "Host": host_header,
                        "User-Agent": "Steerhouse",
                        "Accept": "text/plain",
                        "Accept-Encoding": "identity",
                    },
                    extensions=extensions,
                    timeout=httpx.Timeout(_left(deadline, None)),
                ) as response,
            ):
                opened()  # an answer came, so a connection was open (also with a stand-in)
                if response.status_code in _REDIRECTS:
                    location = response.headers.get("location")
                    if not location:
                        raise FetchFailed(NO_LOCATION)
                    # Against the URL as written (the host name), never the address used.
                    current = urljoin(current, location)
                    continue
                if response.status_code != 200:
                    raise FetchFailed(_status(response.status_code))
                encoding = response.headers.get("content-encoding", "identity").strip().lower()
                if encoding not in ("", "identity"):
                    raise FetchFailed(COMPRESSED)
                return _read(response, deadline, max_bytes, max_lines)
        except (httpx.TimeoutException, httpcore.TimeoutException):
            raise FetchFailed(TOO_SLOW) from None
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            raise DestinationError(NOT_REACHABLE) from None
    raise FetchFailed(TOO_MANY_REDIRECTS)
