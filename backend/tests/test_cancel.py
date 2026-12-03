"""Cancel, the reasons a queued run is still waiting, the worker registry, and a queued galaxy
install's wait."""

import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from psycopg.errors import QueryCanceled
from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.exc import OperationalError

from app import internal_api, reaper
from app.db import get_engine, get_sessionmaker
from app.models import AuditEvent, GalaxyInstall, Run, RunCancelRequest, Worker
from app.notify import run_topic
from app.queue import QUEUE_TOPIC, apply_cancel_request
from app.reaper import reap_once
from app.routers import runs as runs_router
from app.secret_store import SecretStoreError
from app.worker.client import ApiClient
from app.worker.runner import Worker as WorkerProcess
from tests.conftest import _NoTimeout, internal_client, make_user_client
from tests.test_internal_api import Claimed
from tests.test_projects import _member, _project
from tests.test_queue import _claim, _queue_runs
from tests.test_reaper import _same_run
from tests.test_runs import _login

pytestmark = pytest.mark.no_worker  # these tests play the worker themselves


def _audit(action: str) -> list[AuditEvent]:
    db = get_sessionmaker()()
    try:
        return db.query(AuditEvent).filter(AuditEvent.action == action).all()
    finally:
        db.close()


def _heartbeat(worker_id: str, slots: int = 1, runs: list | None = None, host_keys: bool = True):
    response = internal_client().post(
        "/internal/heartbeat",
        json={"worker_id": worker_id, "slots": slots, "runs": runs or [], "host_keys": host_keys},
    )
    assert response.status_code == 200
    return response.json()["runs"]


def _waiting(client, run_id: int) -> str | None:
    return client.get(f"/api/runs/{run_id}").json()["waiting_reason"]


# ------------------------------------------------------------------ cancel


def test_a_queued_run_is_cancelled_at_once_and_its_inventory_moves_on(client, tmp_path) -> None:
    [[first, second]] = _queue_runs(client, 1, 2).values()

    response = client.post(f"/api/runs/{first}/cancel")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "cancelled"
    assert body["status_reason"] == "cancelled by admin before it started"
    assert body["cancel_requested_by"] == "admin" and body["finished_at"] is not None
    log = (tmp_path / "runs" / f"{first}.jsonl").read_text().splitlines()
    assert len(log) == 1 and "cancelled by admin before it started" in log[0]
    [event] = _audit("run.cancel")
    assert (event.target_id, event.actor_username, event.detail) == (
        first,
        "admin",
        {"was": "queued"},
    )

    assert _claim().run_id == second  # the FIFO rule no longer waits for it
    finished = client.post(f"/api/runs/{first}/cancel")
    assert finished.status_code == 409
    assert "already finished (cancelled)" in finished.json()["detail"]


def test_a_running_run_is_marked_and_its_worker_told_to_stop(client) -> None:
    claimed = Claimed(client)
    assert claimed.job().status_code == 200

    response = client.post(f"/api/runs/{claimed.run_id}/cancel")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "running"
    assert body["cancel_requested_at"] is not None and body["cancel_requested_by"] == "admin"
    [event] = _audit("run.cancel")
    assert event.detail == {"was": "running"}

    # The worker hears it on its next heartbeat or event batch.
    hb = _heartbeat("w", runs=[{"run_id": claimed.run_id, "claim_token": claimed.claim_token}])
    assert hb == [{"run_id": claimed.run_id, "state": "cancel"}]
    assert claimed.events(1, 1).json() == {"acked_seq": 1, "cancel": True}

    # Asking again changes nothing (and isn't audited twice).
    again = client.post(f"/api/runs/{claimed.run_id}/cancel").json()
    assert again["cancel_requested_at"] == body["cancel_requested_at"]
    assert len(_audit("run.cancel")) == 1

    assert claimed.complete(1, "cancelled").status_code == 200
    row = claimed.row()
    assert (row.status, row.status_reason) == ("cancelled", "cancelled by admin")
    assert client.post(f"/api/runs/{claimed.run_id}/cancel").status_code == 409


def test_a_run_cancelled_between_its_claim_and_its_job_never_starts(client) -> None:
    claimed = Claimed(client)
    assert client.post(f"/api/runs/{claimed.run_id}/cancel").status_code == 200
    assert claimed.job().status_code == 410  # no secrets handed out
    row = claimed.row()
    assert (row.status, row.status_reason, row.started_at) == (
        "cancelled",
        "cancelled before it started",
        None,
    )


def test_cancel_needs_runs_trigger_in_the_runs_project(client) -> None:
    [[run_id]] = _queue_runs(client, 1, 1).values()
    viewer = make_user_client("viewer1", "viewer")
    # An operator elsewhere can't even tell the run exists.
    outsider = _member(client, "outsider", {_project(client, "Other"): "operator"})
    operator = make_user_client("operator1", "operator")

    assert viewer.post(f"/api/runs/{run_id}/cancel").status_code == 403
    assert outsider.post(f"/api/runs/{run_id}/cancel").status_code == 404
    assert client.post("/api/runs/999999/cancel").status_code == 404
    denied = [e for e in _audit("permission.denied") if e.actor_username == "viewer1"]
    assert denied and denied[0].detail == {"required": "runs:trigger"}

    response = operator.post(f"/api/runs/{run_id}/cancel")
    assert response.status_code == 200
    assert response.json()["cancel_requested_by"] == "operator1"


# ------------------------------------------------------------------ cancel while the row is locked

# Generous: the cancel waits about 2 s for the lock, then answers; the suite runs under load.
ANSWERED_WITHIN = 10.0


class HeldRow:
    """Holds a run's row locked from a second database connection, as the job hand-out does
    while it prepares the job (FOR NO KEY UPDATE; key_share=False: FOR UPDATE, as a queue claim,
    a reaper pass or a project delete does), until released: at the latest after `at_most`
    seconds, so a request that waits for it fails the test rather than hangs it."""

    def __init__(self, run_id: int, at_most: float = 20.0, key_share: bool = True) -> None:
        self._lock = threading.Lock()
        self.conn = get_engine().connect()
        self.conn.execute(
            select(Run.id).where(Run.id == run_id).with_for_update(key_share=key_share)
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


def _timed_cancel(client, run_id: int):
    started = time.monotonic()
    response = client.post(f"/api/runs/{run_id}/cancel")
    return response, time.monotonic() - started


def _requests() -> list[tuple]:
    with get_engine().connect() as conn:
        return [
            tuple(row)
            for row in conn.execute(
                select(
                    RunCancelRequest.run_id,
                    RunCancelRequest.requested_by,
                    RunCancelRequest.requested_at,
                ).order_by(RunCancelRequest.run_id)
            )
        ]


def _write_down(run_id: int, by: str = "alice", seconds_ago: int = 10) -> None:
    """A cancel written down beside the run, as a cancel that couldn't lock it does."""
    with get_engine().begin() as conn:
        conn.execute(
            insert(RunCancelRequest).values(
                run_id=run_id,
                requested_by=by,
                requested_at=text(f"now() - interval '{seconds_ago} seconds'"),
            )
        )


def _no_build(monkeypatch) -> list[int]:
    """Replaces build_job: returns the runs it was asked to build (none, if all goes well)."""
    built: list[int] = []

    def build(db, run):
        built.append(run.id)
        raise AssertionError("no job should be built")

    monkeypatch.setattr(internal_api, "build_job", build)
    return built


def test_a_cancel_while_the_job_is_prepared_is_written_down_and_answered_at_once(
    client, monkeypatch
) -> None:
    claimed = Claimed(client)
    built = _no_build(monkeypatch)
    held = HeldRow(claimed.run_id)
    try:
        response, took = _timed_cancel(client, claimed.run_id)
        assert response.status_code == 200, response.text
        assert 1.5 <= took < ANSWERED_WITHIN  # it waited for the lock a little, then went on
        body = response.json()
        assert body["status"] == "running"
        assert body["cancel_requested_at"] is not None and body["cancel_requested_by"] == "admin"
        [(run_id, by, _at)] = _requests()
        assert (run_id, by) == (claimed.run_id, "admin")
        assert claimed.row().cancel_requested_at is None  # not on the run's row (yet)
        [event] = _audit("run.cancel")
        assert (event.target_id, event.detail) == (claimed.run_id, {"was": "running"})

        # Shown as being cancelled: the run's page and the list.
        shown = client.get(f"/api/runs/{claimed.run_id}").json()
        assert (shown["cancel_requested_at"], shown["cancel_requested_by"]) == (
            body["cancel_requested_at"],
            "admin",
        )
        [listed] = [r for r in client.get("/api/runs").json() if r["id"] == claimed.run_id]
        assert listed["cancel_requested_at"] == body["cancel_requested_at"]

        # A second click adds nothing and isn't audited again.
        operator = make_user_client("operator1", "operator")
        again, took = _timed_cancel(operator, claimed.run_id)
        assert again.status_code == 200 and took < ANSWERED_WITHIN
        assert again.json()["cancel_requested_at"] == body["cancel_requested_at"]
        assert again.json()["cancel_requested_by"] == "admin"
        assert len(_requests()) == 1 and len(_audit("run.cancel")) == 1
    finally:
        held.release()

    # The hand-out finds it: cancelled before it started, and nothing is handed out.
    assert claimed.job().status_code == 410
    assert built == []
    row = claimed.row()
    assert (row.status, row.status_reason, row.started_at) == (
        "cancelled",
        "cancelled before it started",
        None,
    )
    assert row.cancel_requested_by == "admin"
    assert row.cancel_requested_at.isoformat() == body["cancel_requested_at"].replace("Z", "+00:00")
    assert _requests() == [] and len(_audit("run.cancel")) == 1


def test_while_locked_a_missing_or_finished_run_is_still_refused(client) -> None:
    claimed = Claimed(client)
    assert claimed.job().status_code == 200
    assert claimed.complete(0).status_code == 200
    held = HeldRow(claimed.run_id)
    try:
        response, took = _timed_cancel(client, claimed.run_id)
        assert response.status_code == 409 and took < ANSWERED_WITHIN
        assert "already finished (success)" in response.json()["detail"]
        assert client.post("/api/runs/999999/cancel").status_code == 404
    finally:
        held.release()
    assert _requests() == [] and _audit("run.cancel") == []


def test_a_run_deleted_while_its_cancel_waits_is_not_found(client) -> None:
    [[run_id]] = _queue_runs(client, 1, 1).values()
    # Its project is being deleted: the delete holds the row until it commits.
    deleting = get_engine().connect()
    deleting.execute(delete(Run).where(Run.id == run_id))
    committer = threading.Timer(3.0, deleting.commit)
    committer.start()
    try:
        response, took = _timed_cancel(client, run_id)
    finally:
        committer.join()
        deleting.close()
    assert response.status_code == 404 and took < ANSWERED_WITHIN
    assert response.json()["detail"] == "Run not found"
    assert _requests() == [] and _audit("run.cancel") == []


def test_a_lock_held_briefly_is_waited_for(client) -> None:
    claimed = Claimed(client)
    held = HeldRow(claimed.run_id, at_most=0.5)
    try:
        response, took = _timed_cancel(client, claimed.run_id)
    finally:
        held.release()
    assert response.status_code == 200 and took < ANSWERED_WITHIN
    row = claimed.row()  # marked on the run's row itself, as without a lock
    assert (row.cancel_requested_by, row.cancel_requested_at is not None) == ("admin", True)
    assert _requests() == [] and len(_audit("run.cancel")) == 1


def test_the_lock_wait_is_for_the_cancels_own_read_only(client) -> None:
    claimed = Claimed(client)
    with get_sessionmaker()() as db:
        before = db.scalar(text("SHOW lock_timeout"))
        assert runs_router._locked_for_cancel(db, claimed.run_id).id == claimed.run_id
        assert db.scalar(text("SHOW lock_timeout")) == before
        db.rollback()
        held = HeldRow(claimed.run_id)
        try:
            assert runs_router._locked_for_cancel(db, claimed.run_id) is None
            assert db.scalar(text("SHOW lock_timeout")) == before
        finally:
            held.release()
            db.rollback()


def test_a_row_held_for_update_a_little_longer_is_cancelled_in_a_second_round(
    client, monkeypatch
) -> None:
    claimed = Claimed(client)
    assert claimed.job().status_code == 200
    # Held FOR UPDATE through the whole first round (the lock wait, then the wait to write
    # the cancel down, both run out), and let go as the second round's lock wait starts, which
    # then gets it. The timer is only a watchdog, so a stuck test fails instead of hanging.
    held = HeldRow(claimed.run_id, at_most=60.0, key_share=False)
    tries: list[float] = []
    locked_for_cancel = runs_router._locked_for_cancel

    def counted(db, run_id, wait):
        tries.append(wait)
        if len(tries) == 2:
            held.release()
        return locked_for_cancel(db, run_id, wait)

    monkeypatch.setattr(runs_router, "_locked_for_cancel", counted)
    try:
        response, took = _timed_cancel(client, claimed.run_id)
    finally:
        held.release()
    assert response.status_code == 200, response.text
    assert len(tries) == 2
    assert took >= 2 * runs_router.CANCEL_LOCK_WAIT - 0.2  # both of the first round's waits
    row = claimed.row()  # marked on the run's row itself
    assert (row.cancel_requested_by, row.cancel_requested_at is not None) == ("admin", True)
    assert _requests() == [] and len(_audit("run.cancel")) == 1


def test_a_row_held_for_update_throughout_gets_busy_and_nothing_is_written(client) -> None:
    claimed = Claimed(client)
    assert claimed.job().status_code == 200
    limit = runs_router.CANCEL_TIME_LIMIT
    # Held until the cancel has answered; the timer is only a watchdog.
    held = HeldRow(claimed.run_id, at_most=limit + 50, key_share=False)
    try:
        response, took = _timed_cancel(client, claimed.run_id)
    finally:
        held.release()
    assert response.status_code == 503, response.text
    # The limit counts from after the permission checks; the upper bound leaves a busy
    # machine's slack for getting the request that far.
    assert limit - 0.2 <= took < limit + 20
    assert response.headers["Retry-After"] == "5"
    assert response.json()["detail"] == (
        f"Run #{claimed.run_id} is busy; try cancelling again in a few seconds"
    )
    row = claimed.row()
    assert (row.status, row.cancel_requested_at, row.cancel_requested_by) == ("running", None, None)
    assert _requests() == [] and _audit("run.cancel") == []

    # Once it is free, the cancel goes through as usual.
    assert client.post(f"/api/runs/{claimed.run_id}/cancel").status_code == 200
    assert claimed.row().cancel_requested_by == "admin" and len(_audit("run.cancel")) == 1


def test_the_lock_wait_to_write_a_cancel_down_is_for_its_own_write_only(client) -> None:
    claimed = Claimed(client)
    assert claimed.job().status_code == 200
    user = SimpleNamespace(username="admin")  # only its name is used before the write
    with get_sessionmaker()() as db:
        # The connection's own setting; not committed, so the session keeps this connection
        # and the rollback at the end undoes it.
        db.execute(text("SET lock_timeout = '7s'"))
        held = HeldRow(claimed.run_id, key_share=False)
        try:
            started = time.monotonic()
            assert runs_router._write_cancel_down(db, None, user, claimed.run_id, 0.5) is None
            assert time.monotonic() - started < ANSWERED_WITHIN
            assert db.scalar(text("SHOW lock_timeout")) == "7s"
        finally:
            held.release()
        assert _requests() == []
        db.rollback()


def test_while_locked_a_run_already_being_cancelled_changes_nothing(client) -> None:
    claimed = Claimed(client)
    assert claimed.job().status_code == 200
    first = client.post(f"/api/runs/{claimed.run_id}/cancel").json()
    held = HeldRow(claimed.run_id)
    try:
        again, took = _timed_cancel(client, claimed.run_id)
    finally:
        held.release()
    assert again.status_code == 200 and took < ANSWERED_WITHIN
    assert again.json()["cancel_requested_at"] == first["cancel_requested_at"]
    assert _requests() == [] and len(_audit("run.cancel")) == 1


def test_a_run_gone_before_either_read_is_not_found(client) -> None:
    _login(client)
    with get_sessionmaker()() as db:
        for read in (
            lambda: runs_router._locked_for_cancel(db, 999999),
            lambda: runs_router._write_cancel_down(db, None, None, 999999),
        ):
            with pytest.raises(HTTPException) as gone:
                read()
            assert (gone.value.status_code, gone.value.detail) == (404, "Run not found")


def test_other_database_errors_while_waiting_for_the_lock_are_not_swallowed(client) -> None:
    claimed = Claimed(client)
    held = HeldRow(claimed.run_id)
    try:
        with get_sessionmaker()() as db:
            db.execute(text("SET LOCAL statement_timeout = '200ms'"))  # before the lock wait ends
            with pytest.raises(OperationalError) as failed:
                runs_router._locked_for_cancel(db, claimed.run_id)
            assert isinstance(failed.value.orig, QueryCanceled)
    finally:
        held.release()


def test_a_cancel_that_gets_the_lock_applies_one_written_down_first(client) -> None:
    claimed = Claimed(client)
    assert claimed.job().status_code == 200
    _write_down(claimed.run_id, "alice")
    [(_, _, asked_at)] = _requests()

    response = client.post(f"/api/runs/{claimed.run_id}/cancel")
    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["cancel_requested_by"]) == ("running", "alice")
    row = claimed.row()
    assert (row.cancel_requested_by, row.cancel_requested_at) == ("alice", asked_at)
    assert _requests() == [] and _audit("run.cancel") == []  # audited when it was written down

    # A queued run's is applied at once: cancelled with the request's name.
    queued = client.post("/api/runs", json=_same_run(client, claimed.run_id)).json()["id"]
    _write_down(queued, "alice")
    response = client.post(f"/api/runs/{queued}/cancel")
    assert response.status_code == 200
    assert (response.json()["status"], response.json()["status_reason"]) == (
        "cancelled",
        "cancelled by alice before it started",
    )
    assert _requests() == [] and _audit("run.cancel") == []


def test_a_cancel_written_down_while_the_job_is_prepared_stops_the_hand_out(
    client, monkeypatch
) -> None:
    claimed = Claimed(client)
    answers: list = []
    real = internal_api.build_job

    def build_while_cancelled(db, run):
        payload = real(db, run)
        # The job has its certificate by now (a credential that signs one).
        run.ssh_certificate = {"serial": 7, "principals": ["deploy"], "certificate": "x"}
        clicked = threading.Thread(target=lambda: answers.append(_timed_cancel(client, run.id)))
        clicked.start()
        clicked.join(ANSWERED_WITHIN)
        return payload

    monkeypatch.setattr(internal_api, "build_job", build_while_cancelled)
    assert claimed.job().status_code == 410  # nothing handed out
    [(response, took)] = answers
    assert response.status_code == 200 and took < ANSWERED_WITHIN
    assert response.json()["cancel_requested_by"] == "admin"

    row = claimed.row()
    assert (row.status, row.status_reason, row.started_at) == (
        "cancelled",
        "cancelled before it started",
        None,
    )
    assert row.cancel_requested_by == "admin" and row.claim_token_hash is None
    assert _requests() == [] and len(_audit("run.cancel")) == 1
    [issued] = _audit("credential.certificate_issued")  # made for nothing, but recorded
    assert issued.detail["run_id"] == claimed.run_id and issued.detail["serial"] == 7


def test_a_cancel_written_down_when_the_store_is_down_cancels_instead_of_requeueing(
    client, monkeypatch
) -> None:
    claimed = Claimed(client)

    def store_down(db, run):
        _write_down(run.id, "alice")  # while the job is prepared
        raise SecretStoreError("sealed")

    monkeypatch.setattr(internal_api, "build_job", store_down)
    assert claimed.job().status_code == 410
    row = claimed.row()
    assert (row.status, row.status_reason, row.cancel_requested_by) == (
        "cancelled",
        "cancelled before it started",
        "alice",
    )
    assert _requests() == []


def test_the_reaper_applies_one_written_down_after_the_hand_out(client) -> None:
    claimed = Claimed(client)
    assert claimed.job().status_code == 200
    _write_down(claimed.run_id, "alice")  # just after the hand-out's last look
    entry = [{"run_id": claimed.run_id, "claim_token": claimed.claim_token}]
    assert _heartbeat("w", runs=entry) == [{"run_id": claimed.run_id, "state": "ok"}]

    assert reap_once() == []  # still running: its worker stops it
    row = claimed.row()
    assert (row.status, row.cancel_requested_by) == ("running", "alice")
    assert _requests() == []
    assert _heartbeat("w", runs=entry) == [{"run_id": claimed.run_id, "state": "cancel"}]


def test_the_reaper_cancels_a_queued_run_and_wakes_its_viewers_and_the_queue(
    client, monkeypatch
) -> None:
    [[first, second]] = _queue_runs(client, 1, 2).values()
    _write_down(first, "alice")
    topics: list[str] = []
    monkeypatch.setattr(reaper.notifier, "notify", topics.append)

    assert reap_once() == [first]
    row = _same(first)
    assert (row.status, row.status_reason) == ("cancelled", "cancelled by alice before it started")
    assert run_topic(first) in topics and QUEUE_TOPIC in topics
    assert _requests() == [] and _audit("run.cancel") == []
    assert _claim().run_id == second


def test_reapers_at_once_apply_each_request_once(client) -> None:
    queued = [run for runs in _queue_runs(client, 4, 1).values() for run in runs]
    for run_id in queued:
        _write_down(run_id)
    start = threading.Barrier(3)
    ended: list[int] = []

    def reap() -> None:
        start.wait()
        ended.extend(reap_once())

    reapers = [threading.Thread(target=reap) for _ in range(3)]
    for thread in reapers:
        thread.start()
    for thread in reapers:
        thread.join(30)
    assert sorted(ended) == sorted(queued)  # each once
    assert _requests() == []
    assert {_same(run_id).status for run_id in queued} == {"cancelled"}


def test_a_request_whose_run_is_locked_waits_for_the_next_pass(client) -> None:
    claimed = Claimed(client)
    _write_down(claimed.run_id)
    held = HeldRow(claimed.run_id)
    try:
        assert reap_once() == []
        assert len(_requests()) == 1  # skipped, not waited for
    finally:
        held.release()
    reap_once()
    assert _requests() == [] and claimed.row().cancel_requested_by == "alice"


def test_a_cancel_applied_while_the_run_is_read_is_still_shown(client, monkeypatch) -> None:
    claimed = Claimed(client)
    assert claimed.job().status_code == 200
    cancel_states = runs_router._cancel_states

    def applied_first(db, runs):
        """The reaper (or the hand-out) applies the written-down cancel after the run's own
        fields were read and before its cancel is: copied onto the run, and removed."""
        with get_sessionmaker()() as other:
            run = other.scalars(select(Run).where(Run.id == claimed.run_id).with_for_update()).one()
            assert apply_cancel_request(other, run) == "marked"
            other.commit()
        return cancel_states(db, runs)

    monkeypatch.setattr(runs_router, "_cancel_states", applied_first)
    for read in (
        lambda: client.get(f"/api/runs/{claimed.run_id}").json(),
        lambda: next(r for r in client.get("/api/runs").json() if r["id"] == claimed.run_id),
    ):
        with get_engine().begin() as conn:  # not marked yet, and written down
            conn.execute(
                update(Run)
                .where(Run.id == claimed.run_id)
                .values(cancel_requested_at=None, cancel_requested_by=None)
            )
        _write_down(claimed.run_id, "alice")
        [(_, _, asked_at)] = _requests()
        shown = read()
        assert shown["status"] == "running"
        assert shown["cancel_requested_by"] == "alice"
        assert shown["cancel_requested_at"].replace("Z", "+00:00") == asked_at.isoformat()
        assert _requests() == [] and claimed.row().cancel_requested_at == asked_at


def test_a_finished_run_never_shows_a_left_over_request_and_the_reaper_removes_it(
    client,
) -> None:
    claimed = Claimed(client)
    assert claimed.job().status_code == 200
    assert claimed.complete(0).status_code == 200
    _write_down(claimed.run_id)
    shown = client.get(f"/api/runs/{claimed.run_id}").json()
    assert (shown["status"], shown["cancel_requested_at"]) == ("success", None)
    [listed] = [r for r in client.get("/api/runs").json() if r["id"] == claimed.run_id]
    assert listed["cancel_requested_by"] is None

    assert reap_once() == []
    assert _requests() == []
    row = claimed.row()
    assert (row.status, row.cancel_requested_at) == ("success", None)


def test_the_cancel_grace_counts_from_when_it_was_written_down(client) -> None:
    claimed = Claimed(client)
    assert claimed.job().status_code == 200
    _write_down(claimed.run_id, "alice", seconds_ago=91)
    assert reap_once() == [claimed.run_id]
    row = claimed.row()
    assert (row.status, row.status_reason) == (
        "cancelled",
        "cancelled by alice (its worker did not confirm)",
    )


def test_a_project_with_a_written_down_cancel_can_be_deleted(client) -> None:
    _login(client)
    project_id = _project(client, "Doomed")
    db = get_sessionmaker()()
    run = Run(
        project_id=project_id,
        playbook_name="p.yml",
        inventory_name="inv",
        credential_name="cred",
        triggered_by="admin",
        status="running",
    )
    db.add(run)
    db.commit()
    run_id = run.id
    db.close()
    _write_down(run_id)

    assert client.delete(f"/api/projects/{project_id}").status_code == 204
    assert _requests() == [] and _same(run_id) is None


def _same(run_id: int) -> Run | None:
    with get_sessionmaker()() as db:
        return db.get(Run, run_id)


# ------------------------------------------------------------------ why a run waits


def test_a_queued_run_says_what_it_is_waiting_for(client) -> None:
    queued = _queue_runs(client, 2, 1)
    (_inv_a, [run_a]), (_inv_b, [run_b]) = queued.items()
    assert _waiting(client, run_a) == "No worker is online: start one to run queued runs"

    # A worker from before managed host keys can't run it: its inventory checks them.
    _heartbeat("w", slots=1, host_keys=False)
    assert _waiting(client, run_a) == (
        "Waiting for a worker that checks SSH host keys (upgrade your workers)"
    )
    _heartbeat("w", slots=1)
    assert _waiting(client, run_a) == "Waiting for a worker…"

    assert _claim("w").run_id == run_a  # its one slot is now busy
    assert _waiting(client, run_b) == "Waiting for a free worker (all are busy)"
    _heartbeat("w", slots=2)
    assert _waiting(client, run_b) == "Waiting for a worker…"

    behind_running = client.post("/api/runs", json=_same_run(client, run_a)).json()["id"]
    behind_queued = client.post("/api/runs", json=_same_run(client, run_a)).json()["id"]
    assert _waiting(client, behind_running) == f"Waiting behind run #{run_a} (same inventory)"
    assert (
        _waiting(client, behind_queued) == f"Waiting behind run #{behind_running} (same inventory)"
    )

    db = get_sessionmaker()()
    db.add(GalaxyInstall(status="queued", triggered_by="admin", requirements_snapshot="x"))
    db.commit()
    db.close()
    assert _waiting(client, run_b) == "Waiting for a galaxy install to finish"

    # Only a single run's page carries it (the list would cost queries per row), and only while
    # the run is queued.
    assert all(r["waiting_reason"] is None for r in client.get("/api/runs").json())
    assert _waiting(client, run_a) is None


def test_a_worker_that_is_gone_no_longer_counts_as_online(client) -> None:
    [[run_id]] = _queue_runs(client, 1, 1).values()
    _heartbeat("w")
    with get_engine().begin() as conn:
        conn.execute(update(Worker).values(last_seen_at=text("now() - interval '31 seconds'")))
    assert _waiting(client, run_id) == "No worker is online: start one to run queued runs"


# ------------------------------------------------------------------ worker registry


def test_workers_report_in_by_claiming_and_heartbeating(client) -> None:
    _queue_runs(client, 1, 1)
    claim = internal_client().post(
        "/internal/claim",
        json={"worker_id": "host-a:1", "slots": 3, "wait_seconds": 0, "host_keys": True},
    )
    assert claim.status_code == 200
    _heartbeat("host-b:2", slots=2)
    _heartbeat("host-c:3")
    with get_engine().begin() as conn:
        conn.execute(
            update(Worker)
            .where(Worker.id == "host-c:3")
            .values(last_seen_at=text("now() - interval '5 minutes'"))
        )

    workers = client.get("/api/workers").json()
    # Most recently seen first.
    assert [(w["id"], w["slots"], w["running"], w["online"]) for w in workers] == [
        ("host-b:2", 2, 0, True),
        ("host-a:1", 3, 1, True),
        ("host-c:3", 1, 0, False),
    ]
    assert make_user_client("operator1", "operator").get("/api/workers").status_code == 403


def test_workers_report_whether_their_runs_are_isolated(client) -> None:
    _login(client)
    claim = internal_client().post(
        "/internal/claim",
        json={"worker_id": "iso", "slots": 1, "isolated": True, "wait_seconds": 0},
    )
    assert claim.status_code == 204  # nothing queued, but it reported in
    _heartbeat_as("plain", isolated=False)
    _heartbeat("old")  # a worker from before 4C doesn't say
    workers = {w["id"]: w["isolated"] for w in client.get("/api/workers").json()}
    assert workers == {"iso": True, "plain": False, "old": None}
    # A worker that restarts without isolation is shown as such.
    _heartbeat_as("iso", isolated=False)
    assert {w["id"]: w["isolated"] for w in client.get("/api/workers").json()}["iso"] is False


def test_workers_report_whether_their_runs_can_reach_the_api(client) -> None:
    _login(client)
    for worker_id, filtered in (("closed", True), ("open", False)):
        body = {"worker_id": worker_id, "isolated": True, "egress_filtered": filtered, "runs": []}
        assert internal_client().post("/internal/heartbeat", json=body).status_code == 200
    _heartbeat_as("old", isolated=True)  # a worker from before the egress filter doesn't say
    workers = {w["id"]: w["egress_filtered"] for w in client.get("/api/workers").json()}
    assert workers == {"closed": True, "open": False, "old": None}


def _heartbeat_as(worker_id: str, isolated: bool) -> None:
    response = internal_client().post(
        "/internal/heartbeat", json={"worker_id": worker_id, "isolated": isolated, "runs": []}
    )
    assert response.status_code == 200


def test_the_reaper_forgets_workers_not_seen_for_a_day(client) -> None:
    _heartbeat("old")
    _heartbeat("recent")
    with get_engine().begin() as conn:
        conn.execute(
            update(Worker)
            .where(Worker.id == "old")
            .values(last_seen_at=text("now() - interval '25 hours'"))
        )
    reap_once()
    _login(client)
    assert [w["id"] for w in client.get("/api/workers").json()] == ["recent"]


def test_an_idle_worker_still_heartbeats(client, tmp_path) -> None:
    worker = WorkerProcess(
        ApiClient(_NoTimeout(internal_client())), worker_id="idle:1", slots=2, galaxy_dir=tmp_path
    )
    worker.beat()  # no runs
    db = get_sessionmaker()()
    try:
        assert db.get(Worker, "idle:1").slots == 2
    finally:
        db.close()


# ------------------------------------------------------------------ galaxy


def test_a_queued_install_says_how_many_runs_it_waits_for(client) -> None:
    Claimed(client)
    db = get_sessionmaker()()
    install = GalaxyInstall(status="queued", triggered_by="admin", requirements_snapshot="x")
    done = GalaxyInstall(status="success", triggered_by="admin", requirements_snapshot="x")
    db.add_all([install, done])
    db.commit()
    install_id, done_id = install.id, done.id
    db.close()

    listed = {i["id"]: i["waiting_for_runs"] for i in client.get("/api/galaxy/installs").json()}
    assert listed == {install_id: 1, done_id: None}
    assert client.get(f"/api/galaxy/installs/{install_id}").json()["waiting_for_runs"] == 1
