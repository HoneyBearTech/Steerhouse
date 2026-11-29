"""POST /api/runs/ssh-keys: who may preview, what is refused, the throttle, the audit entry,
and git-synced playbooks read at their source's current commit."""

import json
import threading

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from app import git_sync, safe_fetch, ssh_key_preview
from app.db import get_sessionmaker
from app.models import AuditEvent, GitSource, Run
from app.routers.ssh_key_preview import (
    BUSY,
    MAX_AT_ONCE,
    MAX_EXTRA_VARS_BYTES,
    preview_throttle,
    running,
)
from tests.conftest import make_user_client
from tests.test_api_keys import _create_key, _key_client
from tests.test_git_runs import _synced
from tests.test_git_sources import commit, local_git, make_repo  # noqa: F401 - a fixture
from tests.test_projects import _member, _project
from tests.test_safe_fetch import OTHER, PUBLIC, Net
from tests.test_ssh_key_preview import KEY_A, KEY_B

PATH = "/api/runs/ssh-keys"
PLAY = """- hosts: all
  vars:
    keys_url: "https://example.com/{{ github_user }}.keys"
  tasks:
    - name: team keys
      ansible.posix.authorized_key:
        user: deploy
        key: "{{ keys_url }}"
    - name: break-glass key
      authorized_key:
        user: root
        key: "{{ admin_key }}"
"""
SECRET = "s3cret-never-in-the-audit-log"


def _playbook(client: TestClient, content: str = PLAY, name: str = "keys.yml", **extra) -> int:
    response = client.post("/api/playbooks", json={"name": name, "content": content, **extra})
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.fixture
def net(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/jdoe-example.keys":
            return httpx.Response(200, text=f"{KEY_A}\n<p>{SECRET}</p>\n")
        return httpx.Response(404)

    return Net(monkeypatch, handler)


def _audit(action: str) -> list[AuditEvent]:
    db = get_sessionmaker()()
    try:
        return (
            db.query(AuditEvent).filter(AuditEvent.action == action).order_by(AuditEvent.id).all()
        )
    finally:
        db.close()


def test_the_keys_a_run_would_install_are_shown(admin_client: TestClient, net) -> None:
    playbook_id = _playbook(admin_client)
    operator = make_user_client("op-keys", "operator")
    response = operator.post(
        PATH,
        json={
            "playbook_id": playbook_id,
            "extra_vars": {"github_user": "jdoe-example", "admin_key": KEY_B},
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["playbook_id"] == playbook_id and body["commit"] is None
    assert body["notes"] == []
    team, root = body["sources"]
    assert team["task"] == "team keys" and team["play"] == "Play 1"
    assert team["url"] == "https://example.com/jdoe-example.keys"
    assert team["status"] == "ok" and team["removes"] is False
    assert [(k["type"], k["comment"], k["supported"]) for k in team["keys"]] == [
        ("ssh-ed25519", "alice@example.com", True)
    ]
    assert team["keys"][0]["fingerprint"].startswith("SHA256:")
    assert team["other_lines"] == 1 and SECRET not in response.text  # counted, never echoed
    assert root["url"] is None and root["keys"][0]["comment"] == "bob@example.org"
    assert [r.headers["host"] for r in net.requests] == ["example.com"]
    assert str(net.requests[0].url) == f"https://{PUBLIC}/jdoe-example.keys"
    # A preview starts nothing.
    db = get_sessionmaker()()
    try:
        assert db.query(Run).count() == 0
    finally:
        db.close()


def test_masked_and_unknown_values_are_reported_not_fetched(admin_client: TestClient, net) -> None:
    playbook_id = _playbook(admin_client)
    response = admin_client.post(
        PATH, json={"playbook_id": playbook_id, "extra_vars": {"admin_key": "[REDACTED]"}}
    )
    assert response.status_code == 200, response.text
    team, root = response.json()["sources"]
    assert (team["status"], team["reason"]) == ("depends", "depends on github_user")
    assert (root["status"], root["reason"]) == (
        "hidden",
        "admin_key is hidden: retype it to preview",
    )
    assert net.requests == []


@pytest.mark.parametrize(
    "body",
    [
        {"playbook_id": 1, "extra_vars": ["not", "an", "object"]},
        {"playbook_id": 1, "extra_vars": "github_user=jdoe-example"},
        {"playbook_id": 1, "extra_vars": None},
        {"extra_vars": {}},
        {"playbook_id": "one"},
    ],
)
def test_malformed_requests_are_refused(admin_client: TestClient, body: dict) -> None:
    assert admin_client.post(PATH, json=body).status_code == 422


def test_refusals(admin_client: TestClient, net) -> None:
    playbook_id = _playbook(admin_client)
    too_big = {"blob": "x" * MAX_EXTRA_VARS_BYTES}
    response = admin_client.post(PATH, json={"playbook_id": playbook_id, "extra_vars": too_big})
    assert response.status_code == 413
    assert admin_client.post(PATH, json={"playbook_id": 99999}).status_code == 404
    # GET isn't a preview, and the path is never read as a run id.
    assert admin_client.get(PATH).status_code in (404, 405, 422)
    assert net.requests == []


def test_an_api_key_may_not_preview(admin_client: TestClient) -> None:
    playbook_id = _playbook(admin_client)
    key = _key_client(_create_key(admin_client, 1, preset="trigger")["token"])
    response = key.post(PATH, json={"playbook_id": playbook_id})
    assert response.status_code == 403
    assert response.json()["detail"] == "API keys cannot use this endpoint"


def test_a_viewer_may_not_preview(admin_client: TestClient, viewer_client: TestClient) -> None:
    playbook_id = _playbook(admin_client)
    assert viewer_client.post(PATH, json={"playbook_id": playbook_id}).status_code == 403


def test_an_operator_in_another_project_gets_not_found(admin_client: TestClient, net) -> None:
    other = _project(admin_client, "Team B")
    playbook_id = _playbook(admin_client, project_id=other)
    operator = make_user_client("op-default", "operator")  # an operator in Default only
    response = operator.post(
        PATH, json={"playbook_id": playbook_id, "extra_vars": {"github_user": "jdoe-example"}}
    )
    assert response.status_code == 404
    # A viewer there who operates elsewhere is told no, not shown the playbook.
    viewer_there = _member(admin_client, "viewer-b", {1: "operator", other: "viewer"})
    assert viewer_there.post(PATH, json={"playbook_id": playbook_id}).status_code == 403
    assert net.requests == []
    assert _audit("run.ssh_keys_preview") == []


def test_at_most_ten_previews_a_minute_per_person(admin_client: TestClient) -> None:
    playbook_id = _playbook(admin_client, "- hosts: all\n  tasks: []\n")
    operator = make_user_client("op-throttle", "operator")
    for _ in range(10):
        assert operator.post(PATH, json={"playbook_id": playbook_id}).status_code == 200
    response = operator.post(PATH, json={"playbook_id": playbook_id})
    assert response.status_code == 429
    assert "try again in a minute" in response.json()["detail"]
    # Someone else isn't held up.
    assert admin_client.post(PATH, json={"playbook_id": playbook_id}).status_code == 200
    preview_throttle.clear()
    assert operator.post(PATH, json={"playbook_id": playbook_id}).status_code == 200


def test_the_audit_entry_holds_the_playbook_hosts_and_counts_only(
    admin_client: TestClient, net
) -> None:
    playbook_id = _playbook(admin_client)
    extra_vars = {"github_user": "jdoe-example", "admin_key": KEY_B, "unused": SECRET}
    response = admin_client.post(PATH, json={"playbook_id": playbook_id, "extra_vars": extra_vars})
    assert response.status_code == 200
    (event,) = _audit("run.ssh_keys_preview")
    assert event.actor_username == "admin" and event.outcome == "success"
    assert (event.target_type, event.target_id, event.target_name) == (
        "playbook",
        playbook_id,
        "keys.yml",
    )
    assert event.project_id == 1
    assert event.detail == {
        "commit": None,
        "hosts": ["example.com"],
        "sources": 2,
        "keys": 2,
        "not_shown": 0,
    }
    stored = json.dumps(
        {c.name: getattr(event, c.name) for c in AuditEvent.__table__.columns}, default=str
    )
    key_a_blob, key_b_blob = KEY_A.split()[1], KEY_B.split()[1]
    for leak in (SECRET, "jdoe-example", key_a_blob, key_b_blob, "SHA256:", "bob@example.org"):
        assert leak not in stored


@pytest.mark.usefixtures("local_git")
def test_a_synced_playbook_is_read_at_the_current_commit(
    admin_client: TestClient, tmp_path, net
) -> None:
    first = "- hosts: all\n  tasks:\n    - authorized_key: {user: a, key: '%s'}\n"
    repo = make_repo(tmp_path / "repo", {"site.yml": first % KEY_A, "old.yml": first % KEY_A})
    ids = _synced(admin_client, repo)
    head = commit(repo, {"site.yml": first % KEY_B})

    def keys() -> tuple[str | None, list[str]]:
        response = admin_client.post(PATH, json={"playbook_id": ids["site.yml"]})
        assert response.status_code == 200, response.text
        body = response.json()
        return body["commit"], [k["comment"] for s in body["sources"] for k in s["keys"]]

    synced_at, comments = keys()
    assert comments == ["alice@example.com"] and synced_at != head  # not synced yet
    assert git_sync.sync_source(ids["_source"]) == "ok"
    assert keys() == (head, ["bob@example.org"])

    # Gone from the repository: refused, as a run would be.
    commit(repo, {"old.yml": None})
    git_sync.sync_source(ids["_source"])
    response = admin_client.post(PATH, json={"playbook_id": ids["old.yml"]})
    assert response.status_code == 409 and "no longer" in response.json()["detail"]

    # A source with no synced commit: refused too.
    db = get_sessionmaker()()
    db.execute(update(GitSource).values(current_snapshot_id=None))
    db.commit()
    db.close()
    response = admin_client.post(PATH, json={"playbook_id": ids["site.yml"]})
    assert response.status_code == 409 and "not synced" in response.json()["detail"]


@pytest.mark.usefixtures("local_git")
def test_a_sync_is_not_held_up_while_a_preview_fetches(
    admin_client: TestClient, tmp_path, monkeypatch
) -> None:
    play = "- hosts: all\n  tasks:\n    - authorized_key: {user: a, key: '%s'}\n"
    repo = make_repo(tmp_path / "repo", {"site.yml": play % "https://example.com/a.keys"})
    ids = _synced(admin_client, repo)
    head = commit(repo, {"site.yml": play % KEY_B})
    outcomes = []

    def handler(request: httpx.Request) -> httpx.Response:
        outcomes.append(git_sync.sync_source(ids["_source"]))  # mid-preview
        return httpx.Response(200, text=KEY_A)

    Net(monkeypatch, handler)
    response = admin_client.post(PATH, json={"playbook_id": ids["site.yml"]})
    assert response.status_code == 200 and response.json()["commit"] != head
    assert outcomes == ["ok"]
    db = get_sessionmaker()()
    try:
        assert db.get(GitSource, ids["_source"]).current_snapshot_id is not None
    finally:
        db.close()


class _Held:
    """Previews that wait (holding their place) until released, run in threads."""

    def __init__(self, monkeypatch) -> None:
        self.started = threading.Semaphore(0)
        self.release = threading.Event()
        self.threads: list[threading.Thread] = []
        self.answers: list[int] = []
        real = ssh_key_preview.preview

        def held(*args, **kwargs):
            self.started.release()
            assert self.release.wait(10)
            return real(*args, **kwargs)

        monkeypatch.setattr(ssh_key_preview, "preview", held)

    def start(self, client: TestClient, playbook_id: int) -> None:
        def go() -> None:
            self.answers.append(client.post(PATH, json={"playbook_id": playbook_id}).status_code)

        thread = threading.Thread(target=go)
        thread.start()
        self.threads.append(thread)
        assert self.started.acquire(timeout=10)  # it is running, holding its place

    def finish(self) -> None:
        self.release.set()
        for thread in self.threads:
            thread.join(10)


def _busy(response) -> bool:
    return (
        response.status_code == 503
        and response.json()["detail"] == BUSY
        and response.headers["retry-after"] == "5"
    )


def test_at_most_two_previews_at_once_and_one_per_person(
    admin_client: TestClient, net, monkeypatch
) -> None:
    playbook_id = _playbook(admin_client)
    operator = make_user_client("op-busy", "operator")
    third = make_user_client("op-busy-2", "operator")
    held = _Held(monkeypatch)
    try:
        held.start(admin_client, playbook_id)
        # The same person can't hold a second place, even with room for one more.
        assert _busy(admin_client.post(PATH, json={"playbook_id": playbook_id}))
        held.start(operator, playbook_id)
        assert len(running) == MAX_AT_ONCE
        # Two are running: anyone else is turned away straight away.
        assert _busy(third.post(PATH, json={"playbook_id": playbook_id}))
    finally:
        held.finish()
    assert held.answers == [200, 200]
    assert running == set()
    assert third.post(PATH, json={"playbook_id": playbook_id}).status_code == 200


def test_a_preview_that_fails_gives_its_place_back(admin_client: TestClient, monkeypatch) -> None:
    playbook_id = _playbook(admin_client)

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(ssh_key_preview, "preview", boom)
    for _ in range(MAX_AT_ONCE + 1):
        with pytest.raises(RuntimeError):
            admin_client.post(PATH, json={"playbook_id": playbook_id})
    assert running == set()


def test_previews_turned_away_as_busy_dont_use_up_the_throttle(
    admin_client: TestClient, net, monkeypatch
) -> None:
    playbook_id = _playbook(admin_client, "- hosts: all\n  tasks: []\n")
    operator = make_user_client("op-busy-throttle", "operator")
    held = _Held(monkeypatch)
    try:
        held.start(operator, playbook_id)
        for _ in range(15):
            assert _busy(operator.post(PATH, json={"playbook_id": playbook_id}))
    finally:
        held.finish()
    assert held.answers == [200]  # the one that ran counted
    held.started = threading.Semaphore(100)
    for _ in range(9):
        assert operator.post(PATH, json={"playbook_id": playbook_id}).status_code == 200
    assert operator.post(PATH, json={"playbook_id": playbook_id}).status_code == 429


def test_the_audit_entry_lists_every_host_contacted(admin_client: TestClient, monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] == "example.com":
            return httpx.Response(302, headers={"location": "https://cdn.example.org/k.keys"})
        return httpx.Response(200, text=KEY_A)

    Net(monkeypatch, handler, {"example.com": [PUBLIC], "cdn.example.org": [OTHER]})
    play = (
        "- hosts: all\n  tasks:\n"
        "    - authorized_key: {user: a, key: 'https://example.com/a.keys'}\n"
        "    - authorized_key: {user: b, key: 'https://lan.example.net/b.keys'}\n"
        "    - authorized_key: {user: c, key: 'http://plain.example.net/c.keys'}\n"
    )
    playbook_id = _playbook(admin_client, play)
    response = admin_client.post(PATH, json={"playbook_id": playbook_id})
    assert response.status_code == 200, response.text
    statuses = [(s["status"], s["reason"]) for s in response.json()["sources"]]
    assert statuses == [
        ("ok", None),
        ("refused", safe_fetch.NOT_REACHABLE),  # doesn't resolve: never contacted
        ("refused", safe_fetch.ONLY_HTTPS),
    ]
    (event,) = _audit("run.ssh_keys_preview")
    assert event.detail["hosts"] == ["example.com", "cdn.example.org"]


@pytest.mark.parametrize(
    "key",
    ["https://[", "https://[::1", "https://example.com/a\\u0000.keys", "https://ex ample.com/"],
)
def test_malformed_key_urls_are_a_refusal_not_an_error(
    admin_client: TestClient, net, key: str
) -> None:
    playbook_id = _playbook(
        admin_client, f'- hosts: all\n  tasks:\n    - authorized_key: {{user: a, key: "{key}"}}\n'
    )
    response = admin_client.post(PATH, json={"playbook_id": playbook_id})
    assert response.status_code == 200, response.text
    (source,) = response.json()["sources"]
    assert (source["status"], source["reason"]) == ("refused", safe_fetch.NOT_REACHABLE)
    assert net.requests == []
    # The same through the extra vars.
    response = admin_client.post(
        PATH, json={"playbook_id": playbook_id, "extra_vars": {"u": "https://[x.keys"}}
    )
    assert response.status_code == 200, response.text
