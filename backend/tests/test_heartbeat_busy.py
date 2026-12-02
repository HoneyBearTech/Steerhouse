"""Heartbeats while another request holds a row locked (a job being prepared, a result being
recorded): a worker that understands "busy" gets it at once for that row, and its other rows
are renewed; an older worker's heartbeat waits for the lock, as before."""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update

from app.db import get_engine, get_sessionmaker
from app.models import HostKeyScan, InventoryRefresh, LintJob, Run
from tests.conftest import internal_client
from tests.test_inventory_refresh_protocol import ClaimedRefresh
from tests.test_inventory_refresh_protocol import _setup as _refresh_setup
from tests.test_lint_protocol import ClaimedLint
from tests.test_lint_protocol import _check as _lint_check
from tests.test_runs import (
    SUCCESS_PLAYBOOK,
    _create_credential,
    _create_inventory_with_host,
    _create_playbook,
    _login,
)

pytestmark = pytest.mark.no_worker  # these tests play the worker themselves

# Generous: the point is that it doesn't wait for the lock (held for much longer below), not
# how fast it is, and the suite runs under load.
QUICK_SECONDS = 3.0


@dataclass
class Item:
    """A claimed run, check, refresh or scan, and how a heartbeat names it."""

    kind: str  # the heartbeat's list
    key: str  # its id's name in that list
    model: Any
    id: int
    claim_token: str

    def entry(self, claim_token: str | None = None) -> dict:
        return {self.key: self.id, "claim_token": claim_token or self.claim_token}


def _run(client: TestClient, name: str = "test") -> Item:
    _login(client)
    queued = client.post(
        "/api/runs",
        json={
            "playbook_id": _create_playbook(client, SUCCESS_PLAYBOOK, f"{name}.yml"),
            "inventory_id": _create_inventory_with_host(client, "/dev/null", f"{name}-inv")[0],
            "credential_id": _create_credential(client, f"{name}-cred"),
        },
    )
    assert queued.status_code == 201, queued.text
    claim = internal_client().post(
        "/internal/claim", json={"worker_id": "w", "wait_seconds": 0, "host_keys": True}
    )
    assert claim.status_code == 200, claim.text
    body = claim.json()
    assert body["run_id"] == queued.json()["id"]
    return Item("runs", "run_id", Run, body["run_id"], body["claim_token"])


def _lint(client: TestClient) -> Item:
    _login(client)
    _lint_check(client)
    claimed = ClaimedLint()
    return Item("lints", "lint_id", LintJob, claimed.id, claimed.claim_token)


def _refresh(client: TestClient) -> Item:
    _refresh_setup(client)
    claimed = ClaimedRefresh()
    return Item("refreshes", "refresh_id", InventoryRefresh, claimed.id, claimed.claim_token)


def _scan(client: TestClient) -> Item:
    _login(client)
    inventory_id = client.post("/api/inventories", json={"name": "scan-inv"}).json()["id"]
    added = client.post(f"/api/inventories/{inventory_id}/hosts", json={"hostname": "web1"})
    assert added.status_code == 201, added.text
    started = client.post(f"/api/inventories/{inventory_id}/host-key-scans", json={})
    assert started.status_code == 202, started.text
    claim = internal_client().post(
        "/internal/claim", json={"worker_id": "w", "wait_seconds": 0, "kinds": ["keyscan"]}
    )
    assert claim.status_code == 200, claim.text
    body = claim.json()
    assert (body["kind"], body["run_id"]) == ("keyscan", started.json()["id"])
    return Item("keyscans", "scan_id", HostKeyScan, body["run_id"], body["claim_token"])


KINDS: dict[str, Callable[[TestClient], Item]] = {
    "run": _run,
    "check": _lint,
    "refresh": _refresh,
    "scan": _scan,
}


def _lease(item: Item) -> tuple:
    """The row's lease and last heartbeat (an unlocked read: it doesn't wait for a lock)."""
    with get_sessionmaker()() as db:
        row = db.get(item.model, item.id)
        return row.lease_expires_at, row.heartbeat_at


class RowLock:
    """Holds an item's row locked (SELECT ... FOR UPDATE, as the job hand-out and the other
    requests do) in a second database session, until released: at the latest after
    `at_most` seconds, so a heartbeat that waits for it fails the test rather than hangs it."""

    def __init__(self, item: Item, at_most: float = 15.0) -> None:
        self._lock = threading.Lock()
        self.conn = get_engine().connect()
        self.conn.execute(
            select(item.model.id).where(item.model.id == item.id).with_for_update()
        ).one()
        self._timer = threading.Timer(at_most, self.release)
        self._timer.start()

    def release(self) -> None:
        with self._lock:
            if self.conn is not None:
                self.conn.rollback()
                self.conn.close()
                self.conn = None
        self._timer.cancel()


def _beat(entries: dict[str, list[dict]], busy_answers: bool = True) -> tuple[dict, float]:
    """The heartbeat's answers, and how long it took."""
    started = time.monotonic()
    response = internal_client().post(
        "/internal/heartbeat",
        json={"worker_id": "w", "busy_answers": busy_answers, "runs": [], **entries},
    )
    assert response.status_code == 200, response.text
    return response.json(), time.monotonic() - started


def _states(answers: dict, item: Item) -> list[str]:
    return [answer["state"] for answer in answers[item.kind]]


@pytest.mark.parametrize("kind", list(KINDS))
def test_a_locked_row_is_busy_and_the_others_are_renewed_at_once(client, kind: str) -> None:
    locked = KINDS[kind](client)
    other = _run(client, "other")  # another of the worker's tasks, free
    entries: dict[str, list[dict]] = {"runs": [other.entry()]}
    entries.setdefault(locked.kind, [])
    entries[locked.kind] += [locked.entry(), locked.entry("someone-else")]
    leased = _lease(locked)
    before = _lease(other)

    lock = RowLock(locked)
    try:
        answers, took = _beat(entries)
        assert took < QUICK_SECONDS
        assert _lease(locked) == leased  # not renewed
        assert _lease(other) != before
        assert answers["runs"][0] == {"run_id": other.id, "state": "ok"}
        # Still this claim's, but not renewed; another claim on the same locked row is gone.
        assert _states(answers, locked)[-2:] == ["busy", "gone"]
    finally:
        lock.release()

    # Once the lock is gone, the next heartbeat renews it as before.
    answers, _ = _beat(entries)
    assert _states(answers, locked)[-2:] == ["ok", "gone"]
    renewed = _lease(locked)
    assert renewed[0] > leased[0]
    assert (renewed[0] - renewed[1]).total_seconds() == 60

    # A locked row that ended (here: failed by someone else) is gone, not busy.
    with get_engine().begin() as conn:
        conn.execute(
            update(locked.model).where(locked.model.id == locked.id).values(status="failed")
        )
    lock = RowLock(locked)
    try:
        answers, took = _beat({locked.kind: [locked.entry()]})
        assert took < QUICK_SECONDS
        assert answers[locked.kind] == [{locked.key: locked.id, "state": "gone"}]
    finally:
        lock.release()


def _waiting_for_a_lock() -> bool:
    """Whether some database session waits for a row lock now (the heartbeat, below)."""
    with get_engine().connect() as conn:
        return bool(conn.execute(text("select count(*) from pg_locks where not granted")).scalar())


def test_an_older_workers_heartbeat_still_waits_for_the_lock(client) -> None:
    """A worker that doesn't send busy_answers would take "busy" as renewed: it gets today's
    answer, after the lock is released."""
    item = _run(client)
    leased = _lease(item)
    lock = RowLock(item)
    result: list = []
    beat = threading.Thread(
        target=lambda: result.append(_beat({"runs": [item.entry()]}, busy_answers=False)[0])
    )
    try:
        beat.start()
        deadline = time.monotonic() + 10
        while not _waiting_for_a_lock() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _waiting_for_a_lock()  # the heartbeat waits for the row
        assert beat.is_alive() and not result
    finally:
        lock.release()
    beat.join(timeout=30)
    assert result == [{"runs": [{"run_id": item.id, "state": "ok"}], **_NO_OTHERS}]
    assert _lease(item)[0] > leased[0]


_NO_OTHERS = {"refreshes": [], "lints": [], "keyscans": []}


@pytest.mark.parametrize("busy_answers", [True, False])
@pytest.mark.parametrize("kind", list(KINDS))
def test_a_heartbeat_never_shortens_a_lease(client, kind: str, busy_answers: bool) -> None:
    """A job handed out after the heartbeat's transaction began sets a lease from then, later
    than the heartbeat's own; the heartbeat keeps the later one."""
    item = KINDS[kind](client)
    with get_engine().begin() as conn:
        conn.execute(
            update(item.model)
            .where(item.model.id == item.id)
            .values(lease_expires_at=text("now() + interval '10 minutes'"))
        )
    leased, _ = _lease(item)
    answers, _ = _beat({item.kind: [item.entry()]}, busy_answers=busy_answers)
    assert answers[item.kind] == [{item.key: item.id, "state": "ok"}]
    lease, heartbeat_at = _lease(item)
    assert lease == leased  # not cut back to 60 seconds
    assert heartbeat_at is not None and (lease - heartbeat_at).total_seconds() > 500
