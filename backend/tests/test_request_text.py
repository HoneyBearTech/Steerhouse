"""The public API refuses a NUL character or half of a two-part character (a lone surrogate)
anywhere in a request - a path, a query string, a JSON body's values and keys at any depth -
with a 422 naming where, never what, before anything is read or written (app.request_text).
Requests it has nothing to say about work as before: no body, an empty body, a body that isn't
JSON, a body sent to a route that takes none, and the live run output's websocket."""

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from starlette.websockets import WebSocketDisconnect

from app.db import get_sessionmaker
from app.models import AuditEvent, Credential, LintJob, Run
from app.request_text import MAX_ERRORS
from app.storable_text import HALF_CHARACTER_MESSAGE, NUL_MESSAGE

HALF = "\ud800"  # half of a two-part character, as JSON can carry it ("\ud800")
BOTH = pytest.mark.parametrize(
    ("bad", "message"), [("\x00", NUL_MESSAGE), (HALF, HALF_CHARACTER_MESSAGE)]
)


def _raw(client: TestClient, method: str, url: str, body, content_type="application/json"):
    """`body` as JSON written by hand (ASCII escapes), which can carry a lone surrogate that the
    test client's own JSON encoding can't send."""
    data = json.dumps(body, ensure_ascii=True).encode()
    return client.request(method, url, content=data, headers={"Content-Type": content_type})


def _login(client: TestClient) -> None:
    response = client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
    assert response.status_code == 200, response.text


def _refused(response, *places: tuple[list, str]) -> None:
    """A 422 in the usual shape listing exactly `places` (location, message), with nothing of
    what was sent in it: no "input", no "ctx", no bad character."""
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert [(e["loc"], e["msg"]) for e in detail] == [(list(loc), msg) for loc, msg in places]
    assert all(set(e) == {"type", "loc", "msg"} for e in detail)
    text = response.text
    for sent in ("\\u0000", "\\ud800", "\\udcff", "\x00", "secret-key-name"):
        assert sent not in text


def _count(model) -> int:
    db = get_sessionmaker()()
    try:
        return db.scalar(select(func.count()).select_from(model))
    finally:
        db.close()


# --- every kind of place ------------------------------------------------------------------


@BOTH
def test_a_limited_text_field(client: TestClient, bad: str, message: str) -> None:
    _login(client)
    response = _raw(client, "POST", "/api/projects", {"name": f"p{bad}q"})
    _refused(response, (["body", "name"], message))
    assert [p["name"] for p in client.get("/api/projects").json()] == ["Default"]


@BOTH
def test_the_login_forms_user_name_and_password_before_sign_in(
    client: TestClient, bad: str, message: str
) -> None:
    """Refused before the login is tried: no failed attempt is audited or counted."""
    audited = _count(AuditEvent)
    response = _raw(client, "POST", "/api/auth/login", {"username": f"admin{bad}", "password": "x"})
    _refused(response, (["body", "username"], message))
    response = _raw(client, "POST", "/api/auth/login", {"username": "admin", "password": bad})
    _refused(response, (["body", "password"], message))
    assert _count(AuditEvent) == audited
    _login(client)  # not throttled by them


@BOTH
def test_unlimited_text_fields_a_private_key_and_a_current_password(
    client: TestClient, bad: str, message: str
) -> None:
    _login(client)
    body = {"name": "c", "private_key": f"-----BEGIN OPENSSH PRIVATE KEY-----{bad}"}
    _refused(_raw(client, "POST", "/api/credentials", body), (["body", "private_key"], message))
    assert _count(Credential) == 0
    body = {"current_password": f"admin{bad}", "new_password": "a-long-new-password-1"}
    response = _raw(client, "POST", "/api/auth/change-password", body)
    _refused(response, (["body", "current_password"], message))
    _login(client)  # the password didn't change


def test_the_vault_tools_text_to_encrypt(client: TestClient) -> None:
    _login(client)
    body = {"vault_password_id": 1, "plaintext": "a\x00b", "var_name": "v"}
    _refused(_raw(client, "POST", "/api/vault/encrypt", body), (["body", "plaintext"], NUL_MESSAGE))


def _inventory(client: TestClient) -> int:
    response = client.post("/api/inventories", json={"name": "inv"})
    assert response.status_code == 201, response.text
    return response.json()["id"]


@BOTH
def test_a_json_value_and_a_json_key(client: TestClient, bad: str, message: str) -> None:
    """A key holding the character is shown as "<key>", never by its name."""
    _login(client)
    inventory_id = _inventory(client)
    url = f"/api/inventories/{inventory_id}/hosts"
    body = {"hostname": "web1", "vars": {"ok": "fine", "a": f"x{bad}"}}
    _refused(_raw(client, "POST", url, body), (["body", "vars", "a"], message))
    body = {"hostname": "web1", "vars": {f"secret-key-name{bad}": "fine"}}
    _refused(_raw(client, "POST", url, body), (["body", "vars", "<key>"], message))
    # Both: the key first, then what is under it, at the same place.
    body = {"hostname": "web1", "vars": {f"k{bad}": {"inner": bad}}}
    _refused(
        _raw(client, "POST", url, body),
        (["body", "vars", "<key>"], message),
        (["body", "vars", "<key>", "inner"], message),
    )
    assert client.get(f"/api/inventories/{inventory_id}").json()["hosts"] == []


def test_a_nested_list_in_a_runs_extra_vars(client: TestClient) -> None:
    _login(client)
    body = {
        "playbook_id": 1,
        "inventory_id": 1,
        "credential_id": 1,
        "extra_vars": {"l": [1, "ok", {"m": ["a", "b\x00"]}], "h": HALF},
    }
    _refused(
        _raw(client, "POST", "/api/runs", body),
        (["body", "extra_vars", "l", 2, "m", 1], NUL_MESSAGE),
        (["body", "extra_vars", "h"], HALF_CHARACTER_MESSAGE),
    )
    assert _count(Run) == 0


@BOTH
def test_the_unsaved_playbook_check(client: TestClient, bad: str, message: str) -> None:
    """A lone surrogate here used to fail inside the check's queueing (a 500)."""
    _login(client)
    response = _raw(client, "POST", "/api/playbooks/lint", {"content": f"a: {bad}\n"})
    _refused(response, (["body", "content"], message))
    assert _count(LintJob) == 0


def test_the_audit_logs_filters_a_query_value_and_key(client: TestClient) -> None:
    _login(client)
    _refused(client.get("/api/audit?actor=ad%00min"), (["query", "actor"], NUL_MESSAGE))
    _refused(
        client.get("/api/audit?secret-key-name%00=1&action=%00"),
        (["query", "<key>"], NUL_MESSAGE),
        (["query", "action"], NUL_MESSAGE),
    )
    # Half a character can't arrive in a query: it decodes to the replacement character.
    assert client.get("/api/audit?actor=%ED%A0%80").status_code == 200


def test_a_path_value(client: TestClient) -> None:
    _refused(client.get("/api/auth/oidc/a%00b/login"), (["path", "slug"], NUL_MESSAGE))


def test_before_sign_in_is_checked(client: TestClient) -> None:
    """Not signed in: a 422 for the text, as said in the plan (it tells nothing about the
    system); the same request without it is a 401."""
    response = _raw(client, "POST", "/api/projects", {"name": "a\x00"})
    _refused(response, (["body", "name"], NUL_MESSAGE))
    assert _raw(client, "POST", "/api/projects", {"name": "a"}).status_code == 401


def test_at_most_a_few_places_are_listed(client: TestClient) -> None:
    _login(client)
    body = {"hostname": "h", "vars": {"l": ["\x00"] * 1000}}
    response = _raw(client, "POST", "/api/inventories/1/hosts", body)
    assert response.status_code == 422
    assert len(response.json()["detail"]) == MAX_ERRORS


def test_deep_nesting_is_walked_without_recursion(client: TestClient) -> None:
    _login(client)
    inventory_id = _inventory(client)
    deep: object = "\x00"
    for _ in range(400):
        deep = [deep]
    body = {"hostname": "h", "vars": {"d": deep}}
    response = _raw(client, "POST", f"/api/inventories/{inventory_id}/hosts", body)
    _refused(response, (["body", "vars", "d", *[0] * 400], NUL_MESSAGE))


# --- what it leaves alone -----------------------------------------------------------------


def test_requests_with_no_body_or_an_empty_one_work_as_before(client: TestClient) -> None:
    """The web pages send a JSON content type on every request, with or without a body."""
    json_type = {"Content-Type": "application/json"}
    _login(client)
    assert client.get("/api/projects", headers=json_type).status_code == 200
    # A route that takes no body, sent none.
    assert client.post("/api/auth/logout", headers=json_type).status_code == 200
    _login(client)
    # A route that takes a body, sent an empty one: FastAPI's own "missing", not a 500.
    response = client.request("POST", "/api/projects", content=b"", headers=json_type)
    assert response.status_code == 422
    assert [e["type"] for e in response.json()["detail"]] == ["missing"]


def test_a_body_sent_to_a_route_that_takes_none_is_not_read(client: TestClient) -> None:
    _login(client)
    response = _raw(client, "POST", "/api/auth/logout", {"x": "\x00", "y": HALF})
    assert response.status_code == 200, response.text


def test_invalid_json_and_a_body_that_isnt_json_are_left_to_fastapi(client: TestClient) -> None:
    _login(client)
    json_type = {"Content-Type": "application/json"}
    response = client.request(
        "POST", "/api/projects", content=b'{"name": "a\\u0000', headers=json_type
    )
    assert response.status_code == 422
    assert [e["type"] for e in response.json()["detail"]] == ["json_invalid"]
    for content_type in ("text/plain", None):
        headers = {"Content-Type": content_type} if content_type else {}
        response = client.request(
            "POST", "/api/projects", content=b'{"name": "a\\u0000"}', headers=headers
        )
        assert response.status_code == 422, response.text  # not a model: not stored
    assert [p["name"] for p in client.get("/api/projects").json()] == ["Default"]


def test_a_json_subtype_is_checked_too(client: TestClient) -> None:
    _login(client)
    body = {"name": "a\x00"}
    response = _raw(client, "POST", "/api/projects", body, "application/merge-patch+json")
    _refused(response, (["body", "name"], NUL_MESSAGE))


def test_ordinary_text_is_untouched(client: TestClient) -> None:
    _login(client)
    name = "plain ünïcode 😀 \t\n\u200b\ufffd"
    response = _raw(client, "POST", "/api/projects", {"name": name})
    assert response.status_code == 201, response.text
    assert response.json()["name"] == name


def test_the_live_run_output_websocket_is_let_through(client: TestClient) -> None:
    """The check is on the websocket route too and lets it go: the route's own sign-in check
    answers (a policy close), not a crash."""
    for url in ("/api/runs/1/ws", "/api/runs/1/ws?from=0&x=%00"):
        with (
            pytest.raises(WebSocketDisconnect) as closed,
            client.websocket_connect(url) as ws,
        ):
            ws.receive_text()
        assert closed.value.code == 1008
