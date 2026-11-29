"""Small outgoing GET requests that people who may start runs can trigger (the SSH key preview
reads `https://.../<user>.keys` pages). More people can do that than can choose a webhook or a
git remote, so this is kept tighter than app.notifications.safe_http: public addresses only
(no allowlist, so it can't be used to probe the local network), `https` on port 443 only, the
host resolved and every address it resolves to checked, then connected to exactly the checked
address with the certificate checked against the real host name, no proxy, at most
MAX_REDIRECTS redirects (each new destination checked again), a deadline, and only the first
`max_bytes` / `max_lines` of the body read.
"""

import time
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

from app.netguard import Address, DestinationError, literal, public, resolve

__all__ = ["DestinationError", "FetchFailed", "Page", "check", "get_text"]

MAX_REDIRECTS = 3
TIMEOUT_SECONDS = 10.0
MAX_BYTES = 64 * 1024
MAX_LINES = 100
_REDIRECTS = (301, 302, 303, 307, 308)

# None: the real network. Tests put an httpx.MockTransport here, and stub DNS and the clock.
default_transport: httpx.BaseTransport | None = None
_resolve = resolve
_clock = time.monotonic


class FetchFailed(Exception):
    """The page couldn't be read (an error status, a timeout, a connection or TLS failure)."""


@dataclass(frozen=True)
class Destination:
    host: str  # as written in the URL (lowercase), for Host and TLS
    address: Address
    path: str  # path + query


@dataclass(frozen=True)
class Page:
    text: str
    truncated: bool  # more than max_bytes or max_lines: only the start was read


def check(url: str) -> Destination:
    """Where `url` would be fetched from, or DestinationError."""
    parts = urlsplit(url)
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise DestinationError("only https:// addresses are fetched")
    if parts.username or parts.password:
        raise DestinationError("the address must not contain a user name or password")
    try:
        port = parts.port
    except ValueError as exc:
        raise DestinationError("the address has an invalid port") from exc
    if port not in (None, 443):
        raise DestinationError("only the standard https port (443) is used")
    host = parts.hostname.lower()
    addresses = literal(host) or _resolve(host, 443)
    if not addresses:
        raise DestinationError(f"cannot resolve {host}", retryable=True)
    if not all(public(address) for address in addresses):
        raise DestinationError("not a public address")
    path = parts.path or "/"
    if parts.query:
        path += f"?{parts.query}"
    return Destination(host, addresses[0], path)


def _read(response: httpx.Response, deadline: float, max_bytes: int, max_lines: int) -> Page:
    data = bytearray()
    truncated = False
    for chunk in response.iter_bytes():
        if _clock() > deadline:
            raise FetchFailed("the server took too long")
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
    transport: httpx.BaseTransport | None = None,
) -> Page:
    """The start of the page at `url` (see the module docstring). `deadline` is a _clock()
    time the whole fetch, redirects included, must finish by; at most TIMEOUT_SECONDS from
    now in any case. DestinationError if a destination is refused, FetchFailed otherwise."""
    deadline = min(deadline or float("inf"), _clock() + TIMEOUT_SECONDS)
    current = url
    with httpx.Client(
        transport=transport or default_transport,
        follow_redirects=False,
        trust_env=False,
        verify=True,
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            dest = check(current)
            remaining = deadline - _clock()
            if remaining <= 0:
                raise FetchFailed("the server took too long")
            address = f"[{dest.address}]" if dest.address.version == 6 else str(dest.address)
            try:
                with client.stream(
                    "GET",
                    f"https://{address}:443{dest.path}",
                    headers={
                        "Host": dest.host,
                        "User-Agent": "Steerhouse",
                        "Accept": "text/plain",
                    },
                    extensions={"sni_hostname": dest.host},
                    timeout=httpx.Timeout(remaining),
                ) as response:
                    if response.status_code in _REDIRECTS:
                        location = response.headers.get("location")
                        if not location:
                            raise FetchFailed("the server sent a redirect without an address")
                        # Against the URL as written (the host name), never the address used.
                        current = urljoin(current, location)
                        continue
                    if response.status_code != 200:
                        raise FetchFailed(f"the server answered {response.status_code}")
                    return _read(response, deadline, max_bytes, max_lines)
            except httpx.TimeoutException as exc:
                raise FetchFailed("the server took too long") from exc
            except httpx.HTTPError as exc:
                raise FetchFailed("the server couldn't be reached") from exc
    raise FetchFailed(f"more than {MAX_REDIRECTS} redirects")
