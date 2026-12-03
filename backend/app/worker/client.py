import re
from typing import Any

import httpx


class ApiUnavailable(Exception):
    """The API could not be reached or had a problem of its own; worth retrying."""


class ApiTimedOut(ApiUnavailable):
    """The request was sent, but no answer came in time (a read timeout): the API may have
    acted on it, so asking again can't be assumed safe."""


class ApiRefused(Exception):
    """The API answered, but not with what was asked for; retrying won't help."""


# How long a request may take to connect, be sent and be answered, unless it says otherwise.
REQUEST_SECONDS = 15.0
# On an answer that renewed the claim's lease (a job hand-out, a refresh's combine job), set
# by the API from when it handled the request (app.internal_api.LEASE_RENEWED).
LEASE_RENEWED = "X-Lease-Renewed"

_SURROGATE_RUN = re.compile("[\ud800-\udfff]+")


def deliverable(value: Any) -> Any:
    """A body as it can be sent: each run of lone surrogates in its text turned into one "?",
    as Ansible prints them. httpx sends JSON as strict UTF-8, which can't hold one, so a run,
    check or refresh whose report held one would never report. Ansible keeps bytes that
    aren't UTF-8 as lone surrogates in a run's event_data, and a check's findings or an error
    can hold them too. Text without one is untouched. A key that comes to another's name gets
    a "#n" suffix, as when hiding secrets, so no value is overwritten."""
    if isinstance(value, str):
        return _SURROGATE_RUN.sub("?", value)
    if isinstance(value, list):
        return [deliverable(v) for v in value]
    if isinstance(value, dict):
        out: dict = {}
        for k, v in value.items():
            new_k = deliverable(k) if isinstance(k, str) else k
            if new_k != k:
                base, n = new_k, 2
                while new_k in out or new_k in value:
                    new_k, n = f"{base}#{n}", n + 1
            out[new_k] = deliverable(v)
        return out
    return value


class ApiClient:
    """The worker's only way out: POSTs to the internal API. `http` is an httpx.Client with
    the base URL and the Authorization header set (tests pass a TestClient instead). Every
    JSON body goes out deliverable."""

    def __init__(self, http: httpx.Client) -> None:
        self.http = http

    def post(
        self,
        path: str,
        body: dict,
        *,
        claim_token: str | None = None,
        timeout: float | httpx.Timeout = REQUEST_SECONDS,
    ) -> httpx.Response:
        headers = {"X-Claim-Token": claim_token} if claim_token else {}
        try:
            response = self.http.post(
                path, json=deliverable(body), headers=headers, timeout=timeout
            )
        except httpx.ReadTimeout as exc:
            raise ApiTimedOut(f"{path}: {exc.__class__.__name__}: {exc}") from exc
        except httpx.HTTPError as exc:
            raise ApiUnavailable(f"{path}: {exc.__class__.__name__}: {exc}") from exc
        if response.status_code >= 500 or response.status_code in (401, 429):
            raise ApiUnavailable(f"{path}: HTTP {response.status_code}")
        return response

    def post_bytes(
        self, path: str, data: bytes, *, claim_token: str, headers: dict, timeout: float = 60.0
    ) -> httpx.Response:
        """POSTs raw bytes (a chunk of an inventory refresh's output)."""
        sent = {"X-Claim-Token": claim_token, "Content-Type": "application/octet-stream", **headers}
        try:
            response = self.http.post(path, content=data, headers=sent, timeout=timeout)
        except httpx.HTTPError as exc:
            raise ApiUnavailable(f"{path}: {exc.__class__.__name__}: {exc}") from exc
        if response.status_code >= 500 or response.status_code in (401, 429):
            raise ApiUnavailable(f"{path}: HTTP {response.status_code}")
        return response

    def download(
        self, path: str, body: dict, *, claim_token: str, max_bytes: int, timeout: float = 120.0
    ) -> bytes:
        """POSTs and returns the response body, refusing to read more than max_bytes."""
        headers = {"X-Claim-Token": claim_token}
        try:
            with self.http.stream(
                "POST", path, json=deliverable(body), headers=headers, timeout=timeout
            ) as response:
                if response.status_code >= 500 or response.status_code in (401, 429):
                    raise ApiUnavailable(f"{path}: HTTP {response.status_code}")
                if response.status_code != 200:
                    raise ApiRefused(f"{path}: HTTP {response.status_code}")
                chunks: list[bytes] = []
                received = 0
                for chunk in response.iter_bytes():
                    received += len(chunk)
                    if received > max_bytes:
                        raise ApiRefused(f"{path}: more than {max_bytes} bytes")
                    chunks.append(chunk)
                return b"".join(chunks)
        except httpx.HTTPError as exc:
            raise ApiUnavailable(f"{path}: {exc.__class__.__name__}: {exc}") from exc
