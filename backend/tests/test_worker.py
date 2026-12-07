import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
import uvicorn
from sqlalchemy import text, update

from app.config import DEFAULT_WORKER_TOKEN, MIN_WORKER_TOKEN_LENGTH
from app.db import get_engine, get_sessionmaker
from app.internal_api import internal_app
from app.models import AuditEvent, Run
from app.reaper import reap_once
from app.run_executor import kill_leftovers
from app.run_isolation import identity_for_slot
from app.worker import runner
from app.worker import settings as worker_settings
from app.worker.__main__ import FORBIDDEN_ENV, load_settings
from app.worker.client import (
    LEASE_RENEWED,
    REQUEST_SECONDS,
    ApiClient,
    ApiTimedOut,
    ApiUnavailable,
)
from app.worker.egress import EgressError, EgressRefused
from app.worker.runner import JOB_TOO_SLOW, MAX_EVENT_BYTES, RunTask, Worker, _bounded
from tests.conftest import start_worker
from tests.test_runs import (
    FAILURE_PLAYBOOK,
    PAUSE_PLAYBOOK,
    SUCCESS_PLAYBOOK,
    _create_credential,
    _create_inventory_with_host,
    _create_playbook,
    _login,
    _noting_run_dir,
    _run_dir,
    _wait_for_completion,
    _wait_for_status,
)

BACKEND = Path(__file__).resolve().parents[1]


def _trigger(client, tmp_path, playbook: str = PAUSE_PLAYBOOK, **extra) -> int:
    _login(client)
    response = client.post(
        "/api/runs",
        json={
            "playbook_id": _create_playbook(client, playbook),
            "inventory_id": _create_inventory_with_host(client, str(tmp_path / "m.txt"))[0],
            "credential_id": _create_credential(client),
            **extra,
        },
    )
    assert response.status_code == 201
    return response.json()["id"]


def _set(run_id: int, **values) -> None:
    with get_engine().begin() as conn:
        conn.execute(update(Run).where(Run.id == run_id).values(**values))


def _log(tmp_path, run_id: int) -> list[dict]:
    path = tmp_path / "runs" / f"{run_id}.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


# ------------------------------------------------------------------ in-process worker


def test_a_run_past_its_timeout_is_stopped(client, tmp_path) -> None:
    run_id = _trigger(client, tmp_path, timeout_seconds=1)
    run = _wait_for_completion(client, run_id)
    assert (run["status"], run["status_reason"]) == ("timed_out", "timed out after 1 s")
    assert run["return_code"] is not None
    assert not (tmp_path / "m.txt").exists()


# A run that can't end by itself in time: only the worker stopping it ends it before a test's
# wait does. A working test worker stops its runs when a test ends; if stopping is broken, the
# test fails and its teardown can wait for the rest of the pause.
LONG_PAUSE_PLAYBOOK = PAUSE_PLAYBOOK.replace("seconds: 3", "seconds: 60")
assert LONG_PAUSE_PLAYBOOK != PAUSE_PLAYBOOK


# Waits until the test creates the host's marker file (at most 25 s, so it can't hang).
RELEASED_PLAYBOOK = """\
- hosts: all
  connection: local
  gather_facts: false
  tasks:
    - name: wait until the test releases the run
      ansible.builtin.wait_for:
        path: "{{ marker_path }}"
        timeout: 25
"""


def test_a_running_run_is_cancelled(client, tmp_path) -> None:
    run_id = _trigger(client, tmp_path, playbook=LONG_PAUSE_PLAYBOOK)
    _wait_for_status(client, run_id, "running")
    # "running" begins at the claim, and started_at at the job's hand-out, both before ansible
    # runs; a cancel before then is "cancelled before it started", the case tested elsewhere.
    # Output means ansible's process is running and the cancel has to stop it.
    _wait_for_output(tmp_path, run_id)
    _set(run_id, cancel_requested_at=text("now()"), cancel_requested_by="alice")
    started = time.monotonic()
    run = _wait_for_completion(client, run_id, timeout=25)
    assert (run["status"], run["status_reason"]) == ("cancelled", "cancelled by alice")
    # A cancel takes about 2.5 s on a quiet machine and up to about 5 s on a busy one; the
    # 60 s pause can't have ended by itself.
    assert time.monotonic() - started < 20


def test_stopping_the_worker_fails_its_runs(client, tmp_path) -> None:
    run_id = _trigger(client, tmp_path)
    _wait_for_status(client, run_id, "running")
    client.worker.stop()
    run = client.get(f"/api/runs/{run_id}").json()
    assert (run["status"], run["status_reason"]) == ("failed", "stopped: the worker shut down")


def test_stopping_the_worker_lets_its_runs_finish_within_the_drain(
    client, tmp_path, monkeypatch
) -> None:
    worker = client.worker
    run_id = _trigger(client, tmp_path, playbook=RELEASED_PLAYBOOK)
    _wait_for_output(tmp_path, run_id)  # ansible runs, waiting for the marker
    stopper = threading.Thread(target=worker.stop, kwargs={"drain_seconds": 30}, daemon=True)
    # stop() asks for the worker's runs on each round of its drain: a third ask from its
    # thread means it is draining (without a drain it asks twice, then stops the runs).
    asks = 0
    draining = threading.Event()
    snapshot = worker._snapshot

    def counted_snapshot() -> list[RunTask]:
        nonlocal asks
        if threading.current_thread() is stopper:
            asks += 1
            if asks >= 3:
                draining.set()
        return snapshot()

    monkeypatch.setattr(worker, "_snapshot", counted_snapshot)
    stopper.start()
    try:
        assert draining.wait(15), "stop(drain_seconds=30) didn't wait for the running run"
        assert worker._stopping.is_set()
        assert worker.active_run_ids() == [run_id]  # still waiting for the marker
    finally:
        (tmp_path / "m.txt").touch()  # releases the run: it can only finish in the drain
        stopper.join(30)
    assert not stopper.is_alive(), "stop() didn't return"
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "success", run["status_reason"]


def test_a_reaped_run_is_stopped_and_not_overwritten(client, tmp_path) -> None:
    run_id = _trigger(client, tmp_path, playbook=LONG_PAUSE_PLAYBOOK)
    _wait_for_status(client, run_id, "running")
    # Reaped only once ansible runs: reaped earlier, the job's hand-out would be refused and
    # the worker would drop the run without ever having to stop ansible.
    _wait_for_output(tmp_path, run_id)
    # The worker's heartbeat may renew the lease between the two calls (it is still alive);
    # expire it again until the reaper sees it expired.
    reaped: list[int] = []
    for _ in range(20):
        _set(run_id, lease_expires_at=text("now() - interval '1 second'"))
        reaped = reap_once()
        if reaped:
            break
        time.sleep(0.05)
    assert reaped == [run_id]
    deadline = time.monotonic() + 20  # the 60 s pause can't end by itself before then
    while client.worker.active_run_ids() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert client.worker.active_run_ids() == []  # heard "gone" and stopped ansible
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "failed" and run["status_reason"].startswith("worker lost")


class _NoHeartbeats(ApiClient):
    def post(self, path, body, **kwargs):
        if path == "/internal/heartbeat":
            raise ApiUnavailable("simulated network trouble")
        return super().post(path, body, **kwargs)


@pytest.mark.no_worker
def test_a_worker_that_cannot_renew_its_lease_stops_the_run(client, tmp_path) -> None:
    worker = start_worker(tmp_path / "galaxy", fence_seconds=1)
    worker.client = _NoHeartbeats(worker.client.http)
    try:
        run_id = _trigger(client, tmp_path)
        run = _wait_for_completion(client, run_id)
    finally:
        worker.stop()
    assert run["status"] == "failed"
    assert run["status_reason"] == "stopped: the worker could not reach the API to renew its lease"


class _SlowJob:
    """The API gets the job request (and spends the job), but its answer never comes in time:
    the worker's read times out."""

    def __init__(self, http) -> None:
        self.http = http
        self.job_requests = 0

    def post(self, path: str, **kwargs):
        response = self.http.post(path, **kwargs)
        if path.endswith("/job"):
            self.job_requests += 1
            raise httpx.ReadTimeout("simulated: no answer in time")
        return response

    def stream(self, *args, **kwargs):
        return self.http.stream(*args, **kwargs)


@pytest.mark.no_worker
def test_a_job_that_doesnt_come_in_time_ends_the_run_with_a_reason(client, tmp_path) -> None:
    worker = start_worker(tmp_path / "galaxy")
    slow = _SlowJob(worker.client.http)
    worker.client = ApiClient(slow)
    try:
        run_id = _trigger(client, tmp_path)
        run = _wait_for_completion(client, run_id)
    finally:
        worker.stop()
    assert (run["status"], run["status_reason"]) == ("failed", JOB_TOO_SLOW)
    assert slow.job_requests == 1  # never asked again: the job was spent


def test_every_event_reaches_the_log_in_order(client, tmp_path) -> None:
    run_id = _trigger(client, tmp_path, playbook=SUCCESS_PLAYBOOK)
    assert _wait_for_completion(client, run_id)["status"] == "success"
    events = _log(tmp_path, run_id)
    assert [e["counter"] for e in events] == list(range(1, len(events) + 1))
    assert events[-1]["event"] == "playbook_on_stats"


def test_an_oversized_event_is_truncated_not_lost() -> None:
    event = {"event": "runner_on_ok", "uuid": "u", "counter": 7, "stdout": "x" * MAX_EVENT_BYTES}
    small = _bounded(event)
    assert (small["event"], small["uuid"], small["counter"]) == ("runner_on_ok", "u", 7)
    assert len(json.dumps(small)) < 70_000
    assert small["stdout"].endswith("exceeded 1048576 bytes]")
    assert _bounded({"stdout": "fine"}) == {"stdout": "fine"}


# ------------------------------------------------------------------ worker process


def test_the_worker_imports_nothing_that_could_reach_the_database_or_the_key() -> None:
    code = (
        "import sys, app.worker.__main__, app.worker.runner; "
        "print('\\n'.join(sorted(m for m in sys.modules if m.split('.')[0] in "
        "('app', 'sqlalchemy', 'psycopg', 'fastapi', 'cryptography'))))"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", code],
        cwd=BACKEND,
        env={"PATH": os.environ["PATH"]},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    allowed = {
        "app",
        "app.host_keys",  # standard library (ansible only when the API asks for addresses)
        "app.json_limits",  # json, re and itertools only
        "app.process_hardening",
        "app.run_executor",
        "app.run_isolation",
        "app.scrub",
        "app.storable_text",  # re only
        "app.subprocess_env",
        "app.vault",
        "app.yaml_limits",  # standard library and yaml only
    }
    unexpected = [m for m in loaded if m not in allowed and not m.startswith("app.worker")]
    # cryptography comes in through ansible's vault support, never app.crypto.
    assert [m for m in unexpected if not m.startswith("cryptography")] == []


def test_the_worker_token_is_removed_from_the_environment(monkeypatch) -> None:
    for name in FORBIDDEN_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("WORKER_TOKEN", "t" * 40)
    assert load_settings().worker_token == "t" * 40
    assert "WORKER_TOKEN" not in os.environ


def test_worker_and_api_agree_on_the_default_token() -> None:
    assert worker_settings.DEFAULT_WORKER_TOKEN == DEFAULT_WORKER_TOKEN
    assert worker_settings.MIN_WORKER_TOKEN_LENGTH == MIN_WORKER_TOKEN_LENGTH


def _worker_env(tmp_path, api_url: str = "http://127.0.0.1:9", **extra: str) -> dict[str, str]:
    return {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", str(tmp_path)),
        "TMPDIR": str(tmp_path),
        "STEERHOUSE_API_URL": api_url,
        "GALAXY_DIR": str(tmp_path / "galaxy"),
        "WORKER_ID": "process-worker",
        **extra,
    }


def _start_worker_process(env: dict[str, str]) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-m", "app.worker"],
        cwd=BACKEND,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"CREDENTIAL_ENCRYPTION_KEY": "k"}, "CREDENTIAL_ENCRYPTION_KEY must not be set"),
        ({"DATABASE_URL": "postgresql://x"}, "DATABASE_URL must not be set"),
        ({"AUTH_SECRET_KEY": "k"}, "AUTH_SECRET_KEY must not be set"),
        ({"ENVIRONMENT": "production"}, "WORKER_TOKEN still has its insecure default"),
        ({"ENVIRONMENT": "production", "WORKER_TOKEN": "short"}, "at least 32 characters"),
    ],
)
def test_the_worker_refuses_to_start_when_misconfigured(tmp_path, extra, message) -> None:
    proc = _start_worker_process(_worker_env(tmp_path, **extra))
    output, _ = proc.communicate(timeout=30)
    assert proc.returncode != 0
    assert message in output


@pytest.fixture
def internal_api_url(client):
    """The internal API on a real port, for worker processes."""
    server = uvicorn.Server(
        uvicorn.Config(internal_app, host="127.0.0.1", port=0, lifespan="off", log_level="error")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(10)


def test_a_worker_with_the_wrong_token_refuses_to_start(tmp_path, internal_api_url) -> None:
    env = _worker_env(tmp_path, internal_api_url, WORKER_TOKEN="w" * 40)
    proc = _start_worker_process(env)
    output, _ = proc.communicate(timeout=30)
    assert proc.returncode != 0
    assert "The API refused WORKER_TOKEN" in output


@pytest.mark.no_worker
def test_a_worker_process_finishes_its_run_when_asked_to_stop(
    client, tmp_path, internal_api_url
) -> None:
    """SIGTERM through the worker's real entry point, while the separate worker process's
    run is running: the run still succeeds and the worker exits 0. That the drain itself
    waits for a running run: test_stopping_the_worker_lets_its_runs_finish_within_the_drain."""
    proc = _start_worker_process(_worker_env(tmp_path, internal_api_url))
    lines: list[str] = []  # the worker's output so far (extend() adds each line as it comes)
    reader = threading.Thread(target=lines.extend, args=(proc.stdout,), daemon=True)
    reader.start()
    run_id = run_dir = None
    try:
        run_id = _trigger(client, tmp_path, playbook=_noting_run_dir(RELEASED_PLAYBOOK))
        run = _wait_for_status(client, run_id, "running")
        assert run["worker_id"] == "process-worker"
        # "running" begins at the claim, before the worker takes the run on; output means
        # ansible is running (and waiting for the marker).
        _wait_for_output(tmp_path, run_id)
        run_dir = _run_dir(tmp_path / "m.txt", run_id)
        proc.send_signal(signal.SIGTERM)
        deadline = time.monotonic() + 15
        while not any("stopping:" in line for line in lines):
            assert time.monotonic() < deadline, "".join(lines)
            time.sleep(0.05)
        # The stop reached the worker while its run was still running.
        assert client.get(f"/api/runs/{run_id}").json()["status"] == "running"
        (tmp_path / "m.txt").touch()  # releases the run
        proc.wait(timeout=30)
    finally:
        # Also when something above failed: with the marker the playbook ends by itself, the
        # worker is reaped, and a worker that had to be killed leaves its run a moment to end.
        (tmp_path / "m.txt").touch()
        proc.kill()
        proc.wait(10)
        reader.join(10)
        proc.stdout.close()
        if run_dir is not None and proc.returncode != 0:
            _gone(str(run_dir), timeout=15)
    output = "".join(lines)
    assert proc.returncode == 0, output
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "success", output
    assert "stopped" in output


@pytest.mark.no_worker
def test_a_killed_worker_process_is_reaped_as_lost(client, tmp_path, internal_api_url) -> None:
    proc = _start_worker_process(_worker_env(tmp_path, internal_api_url))
    run_dir = None
    try:
        try:
            # A long pause: the run must still be going when the worker is killed.
            run_id = _trigger(client, tmp_path, playbook=_noting_run_dir(LONG_PAUSE_PLAYBOOK))
            _wait_for_output(tmp_path, run_id)  # ansible is running, not just the claim
            run_dir = str(_run_dir(tmp_path / "m.txt", run_id))
            proc.kill()  # SIGKILL: no drain, no report
            proc.wait(10)
        finally:
            proc.kill()
            proc.stdout.close()
        assert client.get(f"/api/runs/{run_id}").json()["status"] == "running"
        _set(run_id, lease_expires_at=text("now() - interval '1 second'"))  # skip the 60 s wait
        assert reap_once() == [run_id]
        run = client.get(f"/api/runs/{run_id}").json()
        assert run["status"] == "failed"
        assert run["status_reason"].startswith("worker lost: no heartbeat from process-worker")
        db = get_sessionmaker()()
        assert db.query(AuditEvent).filter(AuditEvent.action == "run.worker_lost").count() == 1
        db.close()
        # A dead worker's ansible lives on outside a container (in one, the kernel ends the whole
        # PID namespace with its PID 1); clean up the way the worker itself would have.
        # By its whole folder, like the worker (all names mkdtemp makes from one prefix are equally
        # long, so it can't also match a longer one).
        assert _processes_mentioning(run_dir)  # still running: there is something to clean up
        kill_leftovers(run_dir)
        assert _gone(run_dir)
    finally:
        # Also when something above failed: don't leave the long pause running.
        if run_dir is not None:
            kill_leftovers(run_dir)


def _wait_for_output(tmp_path, run_id: int, timeout: float = 15.0) -> None:
    log = tmp_path / "runs" / f"{run_id}.jsonl"
    deadline = time.monotonic() + timeout
    while not (log.exists() and log.stat().st_size):
        assert time.monotonic() < deadline, "no output from the run"
        time.sleep(0.1)


def _processes_mentioning(fragment: str) -> list[str]:
    out = subprocess.run(
        ["ps", "-axwwo", "pid=,command="], capture_output=True, text=True, check=False
    ).stdout
    return [line for line in out.splitlines() if fragment in line]


def _gone(fragment: str, timeout: float = 5.0) -> bool:
    """Killed processes take a moment to be reaped and leave the process table."""
    deadline = time.monotonic() + timeout
    while _processes_mentioning(fragment):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.1)
    return True


def test_nothing_of_a_stopped_run_outlives_it(client, tmp_path) -> None:
    """ansible's task workers leave ansible-playbook's session, so a cancel that only kills
    its process group would leave them running (and hung)."""
    # Time enough, on a busy machine too, to write down the folder before timing out.
    playbook = _noting_run_dir(LONG_PAUSE_PLAYBOOK)
    run_id = _trigger(client, tmp_path, playbook=playbook, timeout_seconds=15)
    assert _wait_for_completion(client, run_id, timeout=45)["status"] == "timed_out"
    assert _gone(str(_run_dir(tmp_path / "m.txt", run_id, timeout=0)))


def test_the_ssh_agent_line_is_not_recorded(client, tmp_path) -> None:
    # ansible-runner prints "Identity added: <temp path> (<key comment>)" when it loads the
    # run's key; that's not the playbook's output.
    run_id = _trigger(
        client, tmp_path, playbook=SUCCESS_PLAYBOOK, extra_vars={"marker_path": str(tmp_path / "m")}
    )
    assert _wait_for_completion(client, run_id)["status"] == "success"
    events = _log(tmp_path, run_id)
    assert events and not any(str(e.get("stdout", "")).startswith("Identity added") for e in events)
    assert any("PLAY RECAP" in str(e.get("stdout", "")) for e in events)


def test_run_lists_filter_by_status_and_limit(client, tmp_path) -> None:
    first = _trigger(
        client, tmp_path, playbook=SUCCESS_PLAYBOOK, extra_vars={"marker_path": str(tmp_path / "a")}
    )
    _wait_for_completion(client, first)
    used = client.get(f"/api/runs/{first}").json()
    failing = client.post("/api/playbooks", json={"name": "fail.yml", "content": FAILURE_PLAYBOOK})
    second = client.post(
        "/api/runs",
        json={
            "playbook_id": failing.json()["id"],
            "inventory_id": used["inventory_id"],
            "credential_id": used["credential_id"],
        },
    ).json()["id"]
    _wait_for_completion(client, second)
    assert [r["id"] for r in client.get("/api/runs", params={"limit": 1}).json()] == [second]
    assert [r["id"] for r in client.get("/api/runs", params={"status": "failed"}).json()] == [
        second
    ]
    both = client.get("/api/runs", params=[("status", "failed"), ("status", "success")]).json()
    assert {r["id"] for r in both} == {first, second}
    assert client.get("/api/runs", params={"status": "nope"}).status_code == 422
    assert client.get("/api/runs", params={"limit": 0}).status_code == 422


# ------------------------------------------------------------------ egress allowlists


class _FakeFilter:
    def __init__(self) -> None:
        self.healthy = True
        self.allowlists_ready = True
        self.calls: list[tuple] = []
        self.fail_release = 0
        self.fail_allow = False
        self.refused_list: list[dict] = []

    def allow(self, identity, allowlist) -> None:
        if self.fail_allow:
            raise EgressError("nft broke")
        self.calls.append(("allow", identity.uid, allowlist))

    def release(self, identity) -> None:
        if self.fail_release:
            self.fail_release -= 1
            raise EgressError("busy")
        self.calls.append(("release", identity.uid))

    def refused(self, identity) -> list[dict]:
        return self.refused_list


class _FakeClient:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.posts: list[tuple[str, dict]] = []

    def post(self, path: str, body: dict, claim_token: str | None = None, timeout=None):
        self.posts.append((path, body))
        return types.SimpleNamespace(status_code=self.status)


def _egress_worker(status: int = 200) -> tuple[Worker, _FakeFilter, _FakeClient]:
    egress_filter, fake_client = _FakeFilter(), _FakeClient(status)
    worker = Worker(fake_client, worker_id="w", egress_filter=egress_filter)
    return worker, egress_filter, fake_client


SPEC = {"hosts": [{"host": "web1", "address": "192.0.2.1", "required": True}]}


def test_the_worker_offers_allowlists_only_while_its_filter_is_healthy_and_tested() -> None:
    worker, egress_filter, _ = _egress_worker()
    assert worker.egress_allowlist() is True
    egress_filter.healthy = False
    assert worker.egress_allowlist() is False
    egress_filter.healthy, egress_filter.allowlists_ready = True, False
    assert worker.egress_allowlist() is False
    assert Worker(_FakeClient(), worker_id="w").egress_allowlist() is False


def test_a_restricted_run_is_allowlisted_and_reported_before_it_starts() -> None:
    worker, egress_filter, fake_client = _egress_worker()
    slot = identity_for_slot(2)
    assert worker._restrict(RunTask(7, "claim"), SPEC, slot) is None
    [(action, uid, allowlist)] = egress_filter.calls
    assert (action, uid, [str(n) for n in allowlist.hosts]) == ("allow", 20002, ["192.0.2.1/32"])
    [(path, report)] = fake_client.posts
    assert path == "/internal/runs/7/egress"
    assert report["hosts"] == [{"host": "web1", "address": "192.0.2.1", "addresses": ["192.0.2.1"]}]
    assert slot.uid in worker._allowlisted  # until the slot is swept


def test_a_restricted_run_that_cant_be_allowlisted_is_refused(monkeypatch) -> None:
    worker, egress_filter, _ = _egress_worker()
    task = RunTask(7, "claim")
    assert worker._restrict(task, SPEC, None) == "this worker can't restrict network egress"
    egress_filter.allowlists_ready = False
    assert worker._restrict(task, SPEC, identity_for_slot(0)) == (
        "this worker can't restrict network egress"
    )
    egress_filter.allowlists_ready = True

    def unresolvable(spec):
        raise EgressRefused("its inventory restricts network egress, and web3's address ...")

    monkeypatch.setattr(runner, "resolve_allowlist", unresolvable)
    assert worker._restrict(task, SPEC, identity_for_slot(0)).startswith("its inventory restricts")
    monkeypatch.undo()
    egress_filter.fail_allow = True
    assert worker._restrict(task, SPEC, identity_for_slot(0)) == (
        "the worker couldn't restrict its network egress"
    )
    refused_report, _, _ = _egress_worker(status=410)
    assert refused_report._restrict(task, SPEC, identity_for_slot(0)) == (
        "the worker couldn't report its network allowlist"
    )
    assert identity_for_slot(0).uid in refused_report._allowlisted  # released after the sweep


def test_the_allowlist_is_lifted_only_after_the_sweep(monkeypatch) -> None:
    worker, egress_filter, _ = _egress_worker()
    slot = identity_for_slot(1)
    worker._allowlisted.add(slot.uid)
    monkeypatch.setattr(
        runner, "sweep", lambda identity: egress_filter.calls.append(("sweep",)) or True
    )
    worker._stopping.set()  # straight to the slot's last clean-up
    worker._slot(slot)
    assert egress_filter.calls == [("sweep",), ("release", 20001)]
    assert worker._allowlisted == set()


def test_a_slot_doesnt_claim_until_its_allowlist_is_released(monkeypatch) -> None:
    worker, egress_filter, _ = _egress_worker()
    slot = identity_for_slot(1)
    monkeypatch.setattr(runner, "_DIRTY_SLOT_RETRY_SECONDS", 0.01)
    assert worker._release_until_done(slot) is True and egress_filter.calls == []  # none
    worker._allowlisted.add(slot.uid)
    egress_filter.fail_release = 2
    assert worker._release_until_done(slot) is True
    assert egress_filter.calls == [("release", 20001)]
    worker._allowlisted.add(slot.uid)
    egress_filter.fail_release = 10**6
    worker._stopping.set()
    assert worker._release_until_done(slot) is False  # stopping wins


def test_refused_connections_reach_complete() -> None:
    worker, egress_filter, fake_client = _egress_worker()
    egress_filter.refused_list = [{"address": "203.0.113.5", "protocol": "tcp", "port": 443}]
    refused = worker._egress_refused(identity_for_slot(0))
    worker._complete(RunTask(7, "claim"), 0, "failed", None, 2, {}, egress_refused=refused)
    [(path, body)] = fake_client.posts
    assert path == "/internal/runs/7/complete"
    assert body["egress_refused"] == egress_filter.refused_list
    assert worker._egress_refused(None) is None


def test_the_api_client_sends_every_body_deliverable() -> None:
    """A lone surrogate (a byte that wasn't UTF-8) can't go out as UTF-8 JSON, and the
    database can't store a NUL: each is sent as "?", in keys too, and nothing else changes."""
    import httpx

    from app.worker.client import ApiClient

    sent: list[bytes] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request.content)
        return httpx.Response(200, content=b"ok")

    http = httpx.Client(base_url="http://api", transport=httpx.MockTransport(handle))
    client = ApiClient(http)
    client.post("/internal/x", {"reason": "bad \udcff\udcfe name", "k\udcff": ["é", 1]})
    client.download("/internal/y", {"error": "\ud800"}, claim_token="t", max_bytes=10)
    client.post("/internal/z", {"reason": "nul \x00 here", "k\x00": {"n": "\x00"}})
    assert [json.loads(body) for body in sent] == [
        {"reason": "bad ? name", "k?": ["é", 1]},
        {"error": "?"},
        {"reason": "nul ? here", "k?": {"n": "?"}},
    ]


# ------------------------------------------------------------------ waiting for a job


class _JobServer:
    """An internal API on a real socket whose job answer takes `delay` seconds: every request
    is recorded, a job request answered with a job, any other with {}."""

    def __init__(self, delay: float) -> None:
        self.requests: list[tuple[str, dict]] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                server.requests.append((self.path, body))
                if self.path.endswith("/job"):
                    time.sleep(delay)
                answer = {"timeout_seconds": 60} if self.path.endswith("/job") else {}
                data = json.dumps(answer).encode()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass  # the worker stopped waiting

            def log_message(self, *args) -> None:
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()


@pytest.fixture
def job_server(request):
    server = _JobServer(request.param)
    yield server
    server.close()


def _job_worker(server: _JobServer) -> Worker:
    return Worker(ApiClient(httpx.Client(base_url=server.url)), worker_id="w")


@pytest.mark.parametrize("job_server", [0.5], indirect=True)
def test_a_slow_job_within_the_wait_is_received(job_server, monkeypatch) -> None:
    monkeypatch.setattr(runner, "JOB_WAIT_SECONDS", 3.0)
    job = _job_worker(job_server)._fetch_job(RunTask(7, "claim"), "job-token")
    assert job == {"timeout_seconds": 60}
    assert job_server.requests == [("/internal/runs/7/job", {"job_token": "job-token"})]


def test_the_job_request_waits_40_seconds_for_its_answer_only() -> None:
    """The production wait, for reading the answer; connecting and sending keep the usual
    15 s, so an API that can't be reached is still noticed (and retried) as soon as before."""
    timeouts: list = []

    class Recorded:
        def post(self, path, body, *, claim_token=None, timeout=None):
            timeouts.append(timeout)
            return types.SimpleNamespace(status_code=200, headers={}, json=lambda: {"ok": True})

    assert Worker(Recorded(), worker_id="w")._fetch_job(RunTask(7, "claim"), "t") == {"ok": True}
    [timeout] = timeouts
    assert isinstance(timeout, httpx.Timeout)
    assert (timeout.read, runner.JOB_WAIT_SECONDS) == (40.0, 40.0)
    assert timeout.connect == timeout.write == timeout.pool == REQUEST_SECONDS == 15.0


def test_the_job_request_still_connects_within_the_usual_time(monkeypatch) -> None:
    """Through httpx itself: an API that doesn't take the connection fails it within the usual
    15 s (here shortened), not the job's 40, and the request is retried, never ended as "too
    slow" (it was never sent)."""
    import socket

    monkeypatch.setattr(runner, "REQUEST_SECONDS", 0.3)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(0)
    port = listener.getsockname()[1]
    queued = []
    for _ in range(4):  # a full backlog: further connections are never taken
        waiting = socket.socket()
        waiting.setblocking(False)
        with contextlib.suppress(BlockingIOError):
            waiting.connect(("127.0.0.1", port))
        queued.append(waiting)
    errors: list[str] = []

    class Recorded(ApiClient):
        def post(self, path, body, **kwargs):
            try:
                return super().post(path, body, **kwargs)
            except ApiUnavailable as exc:
                errors.append(str(exc))
                raise

    monkeypatch.setattr(runner.time, "sleep", lambda _seconds: None)
    client = Recorded(httpx.Client(base_url=f"http://127.0.0.1:{port}"))
    started = time.monotonic()
    try:
        assert Worker(client, worker_id="w")._fetch_job(RunTask(7, "claim"), "t") is None
    finally:
        for sock in [listener, *queued]:
            sock.close()
    assert len(errors) == 6 and all("ConnectTimeout" in e for e in errors)
    assert time.monotonic() - started < 15


@pytest.mark.parametrize(
    ("kind", "complete", "body"),
    [
        ("run", "/internal/runs/7/complete", {"status": "failed", "reason": JOB_TOO_SLOW}),
        ("refresh", "/internal/refreshes/7/complete", {"status": "failed", "error": JOB_TOO_SLOW}),
        ("lint", "/internal/lints/7/complete", {"status": "failed", "error": JOB_TOO_SLOW}),
        ("keyscan", "/internal/keyscans/7/complete", {"status": "failed", "error": JOB_TOO_SLOW}),
    ],
)
@pytest.mark.parametrize("job_server", [1.5], indirect=True)
def test_a_job_that_doesnt_come_in_time_isnt_asked_for_again(
    job_server, monkeypatch, kind, complete, body
) -> None:
    monkeypatch.setattr(runner, "JOB_WAIT_SECONDS", 0.3)
    assert _job_worker(job_server)._fetch_job(RunTask(7, "claim", kind), "job-token") is None
    [(job_path, _), (path, sent)] = job_server.requests
    assert job_path.endswith("/7/job")
    assert path == complete and sent.items() >= body.items()
    if kind == "run":
        assert (sent["last_seq"], sent["return_code"]) == (0, None)


def test_a_job_request_that_couldnt_be_sent_is_retried(monkeypatch) -> None:
    sent: list[str] = []

    class Flaky:
        def post(self, path, body, **kwargs):
            sent.append(path)
            if len(sent) == 1:
                raise ApiUnavailable("connection refused")
            return types.SimpleNamespace(status_code=200, headers={}, json=lambda: {"ok": True})

    monkeypatch.setattr(runner.time, "sleep", lambda _seconds: None)
    job = Worker(Flaky(), worker_id="w")._fetch_job(RunTask(7, "claim"), "job-token")
    assert job == {"ok": True}
    assert sent == ["/internal/runs/7/job", "/internal/runs/7/job"]


def test_only_a_read_timeout_is_told_apart_from_other_failures() -> None:
    def failing(error: Exception):
        def handler(request):
            raise error

        return ApiClient(httpx.Client(transport=httpx.MockTransport(handler), base_url="http://a"))

    with pytest.raises(ApiTimedOut):
        failing(httpx.ReadTimeout("slow")).post("/x", {})
    others = (httpx.ConnectError("refused"), httpx.ConnectTimeout("slow"), httpx.ReadError("x"))
    for error in others:
        with pytest.raises(ApiUnavailable) as raised:
            failing(error).post("/x", {})
        assert not isinstance(raised.value, ApiTimedOut)
    assert issubclass(ApiTimedOut, ApiUnavailable)  # every other caller retries it as before


def test_the_job_wait_stays_inside_the_self_fence() -> None:
    worker = Worker(types.SimpleNamespace(), worker_id="w")
    assert worker.fence_seconds > runner.JOB_WAIT_SECONDS


# ------------------------------------------------------------------ heartbeat answers

KINDS = ("run", "refresh", "lint", "keyscan")
_ANSWER_LISTS = {
    "runs": "run_id",
    "refreshes": "refresh_id",
    "lints": "lint_id",
    "keyscans": "scan_id",
}


class _Heartbeats:
    """An API whose every heartbeat answers `state` for each task it names; it records the
    heartbeats sent."""

    def __init__(self, state: str) -> None:
        self.state = state
        self.sent: list[dict] = []

    def post(self, path: str, body: dict, claim_token=None, timeout=None):
        assert path == "/internal/heartbeat"
        self.sent.append(body)
        answers = {
            name: [{key: item[key], "state": self.state} for item in body[name]]
            for name, key in _ANSWER_LISTS.items()
        }
        return types.SimpleNamespace(status_code=200, json=lambda: answers)


def _beating(state: str, fence_seconds: float = 45.0) -> tuple[Worker, _Heartbeats, list]:
    """A worker with a task of each kind, whose heartbeats all hear `state`."""
    api = _Heartbeats(state)
    worker = Worker(api, worker_id="w", fence_seconds=fence_seconds)
    tasks = [RunTask(7, "claim", kind) for kind in KINDS]
    for task in tasks:
        worker._tasks[task.key] = task
    return worker, api, tasks


def test_the_heartbeat_says_the_worker_understands_busy() -> None:
    worker, api, _ = _beating("ok")
    worker.beat()
    [sent] = api.sent
    assert sent["busy_answers"] is True
    assert all(len(sent[name]) == 1 for name in _ANSWER_LISTS)  # one task of each kind


@pytest.mark.parametrize(
    ("state", "renewed", "stopped"),
    [
        ("ok", True, None),
        ("cancel", True, runner.CANCELLED),
        ("gone", False, runner.GONE),
        # Still the worker's (another request holds it, e.g. its job is being prepared), but
        # not renewed: neither a stop nor a check-in.
        ("busy", False, None),
        ("an-answer-from-a-newer-api", False, None),
    ],
)
def test_only_ok_and_cancel_count_as_a_check_in(state, renewed, stopped) -> None:
    worker, _, tasks = _beating(state)
    earlier = time.monotonic() - 10
    for task in tasks:
        task.renewed = earlier
    worker.beat()
    for task in tasks:
        assert (task.renewed > earlier) is renewed, task.kind
        assert task.handle.stop_reason == stopped, task.kind


def test_a_task_that_only_hears_busy_and_never_gets_its_job_still_stops() -> None:
    worker, _, tasks = _beating("busy", fence_seconds=0.3)
    worker.beat()
    assert all(task.handle.stop_reason is None for task in tasks)
    time.sleep(0.4)
    worker.beat()
    assert all(task.handle.stop_reason == runner.LEASE_LOST for task in tasks)


class _SlowAnswers:
    """An API whose answer (`status`, with the lease header unless `renewed` is False) comes
    `delay` seconds after the request was sent; it records when each was sent."""

    def __init__(self, status: int = 200, renewed: bool = True, delay: float = 0.5) -> None:
        self.status, self.renewed, self.delay = status, renewed, delay
        self.sent: list[float] = []

    def post(self, path, body, *, claim_token=None, timeout=None):
        self.sent.append(time.monotonic())
        time.sleep(self.delay)
        headers = {LEASE_RENEWED: "1"} if self.renewed else {}
        return types.SimpleNamespace(
            status_code=self.status, headers=headers, json=lambda: {"ok": True}
        )


@pytest.mark.parametrize("kind", KINDS)
def test_a_job_the_api_renewed_counts_as_a_check_in_from_when_it_was_asked_for(kind) -> None:
    """The API renews the lease as it hands the job out, for every kind, and says so: the
    worker counts from when it sent the request, since the lease can only start after that,
    not from when the answer arrived (a slow answer would eat into the margin)."""
    api = _SlowAnswers()
    worker = Worker(api, worker_id="w")
    task = RunTask(7, "claim", kind)
    task.renewed = time.monotonic() - 10
    asked = time.monotonic()
    assert worker._fetch_job(task, "job-token") == {"ok": True}
    [sent] = api.sent
    assert asked <= task.renewed <= sent
    assert time.monotonic() - task.renewed >= api.delay  # not the arrival
    # So a heartbeat that hears "busy" right after doesn't stop it.
    worker.client = _Heartbeats("busy")
    worker._tasks[task.key] = task
    worker.beat()
    assert task.handle.stop_reason is None


@pytest.mark.parametrize(
    ("status", "renewed"),
    [
        (200, False),  # an older API: it renewed nothing (or doesn't say so)
        (410, True),  # refused: no job, no check-in
    ],
)
@pytest.mark.parametrize("kind", KINDS)
def test_a_job_the_api_didnt_say_it_renewed_isnt_a_check_in(kind, status, renewed) -> None:
    worker = Worker(_SlowAnswers(status, renewed, delay=0), worker_id="w")
    task = RunTask(7, "claim", kind)
    earlier = task.renewed = time.monotonic() - 10
    worker._fetch_job(task, "job-token")
    assert task.renewed == earlier


@pytest.mark.parametrize("renewed", [True, False])
def test_a_refreshs_combine_job_counts_as_a_check_in_only_when_renewed(renewed) -> None:
    """The API holds the refresh's row while it stores the sources and builds the combine job
    (heartbeats hear "busy" then), and renews its lease with the combine job."""
    api = _SlowAnswers(renewed=renewed)
    worker = Worker(api, worker_id="w")
    task = RunTask(7, "claim", "refresh")
    earlier = task.renewed = time.monotonic() - 10
    asked = time.monotonic()
    assert worker._report_sources(task, []) == {"ok": True}
    [sent] = api.sent
    if renewed:
        assert asked <= task.renewed <= sent  # when it was sent, not when the answer came
    else:
        assert task.renewed == earlier


class _Clock:
    """A monotonic clock that only moves when told to."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _SlowClaim:
    """An API whose claim answer (`claim`, plus kind, ids and tokens) arrives `delay` seconds
    on `clock` after it was sent; it records when the claim was sent. Its heartbeats fail."""

    def __init__(self, clock: _Clock, claim: dict, kind: str = "run", delay: float = 30.0):
        self.clock, self.delay = clock, delay
        self.claim = {"kind": kind, "run_id": 7, "claim_token": "c", "job_token": "j", **claim}
        self.sent: list[float] = []

    def post(self, path, body, *, claim_token=None, timeout=None):
        if path != "/internal/claim":
            raise ApiUnavailable(f"{path}: unreachable")
        self.sent.append(self.clock.now)
        self.clock.now += self.delay
        return types.SimpleNamespace(status_code=200, json=lambda: dict(self.claim))


def _claimed_by_slot(monkeypatch, api: _SlowClaim) -> tuple[Worker, RunTask]:
    """The task one claim through the worker's own claim loop gives, on `api`'s clock."""
    monkeypatch.setattr(
        runner, "time", types.SimpleNamespace(monotonic=api.clock, sleep=time.sleep)
    )
    worker = Worker(api, worker_id="w")
    claimed: list[RunTask] = []

    def execute(task, job_token, identity=None) -> None:
        claimed.append(task)
        worker._stopping.set()

    for name in ("_execute", "_execute_refresh", "_execute_lint", "_execute_keyscan"):
        monkeypatch.setattr(worker, name, execute)
    worker._slot()
    [task] = claimed
    return worker, task


@pytest.mark.parametrize("kind", KINDS)
def test_a_new_claims_lease_counts_from_its_send_time_plus_the_apis_wait(monkeypatch, kind) -> None:
    """The API's lease starts when it makes the claim, which it says it started `waited_seconds`
    after receiving the request: never earlier than the send time plus that, however late the
    answer arrives."""
    api = _SlowClaim(_Clock(), {"waited_seconds": 2.5}, kind)
    _, task = _claimed_by_slot(monkeypatch, api)
    [sent] = api.sent
    assert task.kind == kind
    assert task.renewed == sent + 2.5  # not the arrival, 30 s after it was sent


@pytest.mark.parametrize(
    "claim",
    [
        {},  # an older API
        {"waited_seconds": "2.5"},
        {"waited_seconds": True},
        {"waited_seconds": None},
        {"waited_seconds": -1},
        {"waited_seconds": float("nan")},
        {"waited_seconds": float("inf")},
        {"waited_seconds": 30.5},  # longer than the whole request took here
    ],
)
def test_a_claim_without_a_usable_wait_counts_from_its_arrival(monkeypatch, claim) -> None:
    api = _SlowClaim(_Clock(), claim)
    _, task = _claimed_by_slot(monkeypatch, api)
    [sent] = api.sent
    assert task.renewed == sent + api.delay  # when the answer arrived, as before


@pytest.mark.parametrize("waited", [10**400, -(10**400)])  # valid JSON, too large for a float
def test_a_huge_integer_wait_counts_from_the_arrival(waited) -> None:
    assert runner.claim_started({"waited_seconds": waited}, 1000.0, 1030.0) == 1030.0


def test_a_slot_keeps_claiming_after_a_huge_integer_wait(monkeypatch) -> None:
    """A bad value only falls back to the arrival: it doesn't end the slot's thread with the
    task claimed and never run."""
    api = _SlowClaim(_Clock(), {"waited_seconds": 10**400})
    monkeypatch.setattr(
        runner, "time", types.SimpleNamespace(monotonic=api.clock, sleep=time.sleep)
    )
    worker = Worker(api, worker_id="w")
    claimed: list[RunTask] = []

    def execute(task, job_token, identity=None) -> None:
        claimed.append(task)
        api.claim["waited_seconds"] = 2.0
        api.claim["run_id"] += 1
        if len(claimed) == 2:
            worker._stopping.set()

    monkeypatch.setattr(worker, "_execute", execute)
    worker._slot()
    assert [task.run_id for task in claimed] == [7, 8]
    first, second = api.sent
    assert claimed[0].renewed == first + api.delay  # the arrival
    assert claimed[1].renewed == second + 2.0


@pytest.mark.parametrize("waited", [0, 30])  # claimed at once, or just before answering
def test_the_whole_request_is_a_usable_wait(monkeypatch, waited) -> None:
    api = _SlowClaim(_Clock(), {"waited_seconds": waited})
    _, task = _claimed_by_slot(monkeypatch, api)
    assert task.renewed == api.sent[0] + waited


def test_a_late_claim_answer_whose_heartbeats_fail_stops_before_the_lease_ends(
    monkeypatch,
) -> None:
    """The API's lease (60 s) starts no earlier than the send time plus its wait; the worker
    stops the task fence_seconds after that, even though the answer took 30 s to arrive."""
    api = _SlowClaim(_Clock(), {"waited_seconds": 2.0})
    worker, task = _claimed_by_slot(monkeypatch, api)
    lease_start = api.sent[0] + 2.0
    worker._tasks[task.key] = task
    api.clock.now = lease_start + worker.fence_seconds - 1
    worker.beat()  # fails
    assert task.handle.stop_reason is None
    api.clock.now = lease_start + worker.fence_seconds + 0.5
    worker.beat()  # fails again; counted from the arrival it would run on for 30 s more
    assert task.handle.stop_reason == runner.LEASE_LOST
    assert api.clock.now < lease_start + 60  # inside the API's lease


class _WakeApi:
    """An API that answers jobs and refresh sources at once (with the lease header unless
    `renewed` is False) and records when each heartbeat came; a heartbeat waits for `gate`
    while it is cleared."""

    def __init__(self, renewed: bool = True) -> None:
        self.renewed = renewed
        self.beats: list[float] = []
        self.beat_started = threading.Semaphore(0)
        self.gate = threading.Event()
        self.gate.set()

    def post(self, path, body, *, claim_token=None, timeout=None):
        if path == "/internal/heartbeat":
            self.beats.append(time.monotonic())
            self.beat_started.release()
            assert self.gate.wait(30)
            answers = {name: [] for name in _ANSWER_LISTS}
            return types.SimpleNamespace(status_code=200, json=lambda: answers)
        headers = {LEASE_RENEWED: "1"} if self.renewed else {}
        return types.SimpleNamespace(status_code=200, headers=headers, json=lambda: {"ok": True})

    def next_beat(self, timeout: float = 10.0) -> bool:
        return self.beat_started.acquire(timeout=timeout)


def _heartbeating(api: _WakeApi, heartbeat_seconds: float = 30.0) -> Worker:
    """A worker with only its heartbeat thread running."""
    worker = Worker(api, worker_id="w", heartbeat_seconds=heartbeat_seconds)
    worker._heartbeat_thread = threading.Thread(target=worker._heartbeat_loop, daemon=True)
    worker._heartbeat_thread.start()
    return worker


@pytest.mark.parametrize("kind", KINDS)
def test_a_heartbeat_goes_out_right_after_a_job_arrives(kind) -> None:
    """So a failed one still leaves time for another before the self-fence. With heartbeats
    30 s apart, only the job's arrival can explain one within 10 s."""
    api = _WakeApi()
    worker = _heartbeating(api)
    try:
        assert not api.next_beat(timeout=0.2)
        assert worker._fetch_job(RunTask(7, "claim", kind), "job-token") == {"ok": True}
        assert api.next_beat()
        assert len(api.beats) == 1
    finally:
        worker.stop()


@pytest.mark.parametrize("renewed", [True, False])
def test_a_heartbeat_goes_out_right_after_a_renewed_combine_job(renewed) -> None:
    api = _WakeApi(renewed=renewed)
    worker = _heartbeating(api)
    try:
        assert worker._report_sources(RunTask(7, "claim", "refresh"), []) == {"ok": True}
        assert api.next_beat(timeout=10.0 if renewed else 0.5) is renewed
    finally:
        worker.stop()


def test_a_wake_during_a_heartbeat_sends_one_more_right_after_it() -> None:
    """Any number of wakes while a heartbeat is under way give one more, not one each."""
    api = _WakeApi()
    worker = _heartbeating(api)
    try:
        api.gate.clear()
        worker._fetch_job(RunTask(7, "claim"), "job-token")
        assert api.next_beat()  # under way, held at the gate
        for n in range(20):
            worker._fetch_job(RunTask(n, "claim"), "job-token")
        api.gate.set()
        assert api.next_beat()
        assert not api.next_beat(timeout=1.0)  # then back to every 30 s
        assert len(api.beats) == 2
    finally:
        worker.stop()


def test_heartbeats_keep_their_pace_after_a_wake() -> None:
    """A wake sends one heartbeat at once; it doesn't leave the thread beating without pause."""
    api = _WakeApi()
    worker = _heartbeating(api, heartbeat_seconds=0.3)
    try:
        assert api.next_beat()
        worker._fetch_job(RunTask(7, "claim"), "job-token")
        for _ in range(3):
            assert api.next_beat()
    finally:
        worker.stop()
    gaps = [later - earlier for earlier, later in zip(api.beats, api.beats[1:], strict=False)]
    assert len([gap for gap in gaps if gap < 0.25]) <= 1  # only the wake's own


class _StopBeforeClear:
    """The heartbeat thread's wake, which calls the worker's stop() from another thread at the
    loop's first clear, and lets that clear go ahead only once stop() has set the wake."""

    def __init__(self, worker: Worker) -> None:
        self.worker = worker
        self.inner = threading.Event()
        self.stop_woke = threading.Event()
        self.stopper: threading.Thread | None = None

    def wait(self, timeout=None) -> bool:
        return self.inner.wait(timeout)

    def set(self) -> None:
        self.inner.set()
        if self.worker._heartbeat_stop.is_set():
            self.stop_woke.set()

    def clear(self) -> None:
        if self.stopper is None:
            self.stopper = threading.Thread(target=self.worker.stop, daemon=True)
            self.stopper.start()
            assert self.stop_woke.wait(10)
        self.inner.clear()


def test_a_stop_that_comes_while_the_heartbeat_wakes_still_ends_it_at_once() -> None:
    """stop() sets the stop and the wake just before the loop clears the wake: the clear hides
    the wake, but the loop still sees the stop, without another heartbeat or a 30 s wait."""
    api = _WakeApi()
    worker = Worker(api, worker_id="w", heartbeat_seconds=30.0)
    wake = worker._heartbeat_wake = _StopBeforeClear(worker)
    worker._heartbeat_thread = threading.Thread(target=worker._heartbeat_loop, daemon=True)
    worker._heartbeat_thread.start()
    wake.set()  # as a job's arrival does
    worker._heartbeat_thread.join(timeout=10)
    assert not worker._heartbeat_thread.is_alive()
    assert wake.stopper is not None
    wake.stopper.join(timeout=10)
    assert not wake.stopper.is_alive()  # stop() returned
    assert api.beats == []


def test_stopping_the_worker_ends_a_waiting_heartbeat_thread_at_once() -> None:
    api = _WakeApi()
    worker = _heartbeating(api)
    started = time.monotonic()
    worker.stop()
    assert time.monotonic() - started < 5  # not the 30 s between heartbeats
    assert worker._heartbeat_thread is not None and not worker._heartbeat_thread.is_alive()
    assert api.beats == []


def test_worker_and_api_agree_on_the_lease_header() -> None:
    from app import internal_api
    from app.worker import client

    assert client.LEASE_RENEWED == internal_api.LEASE_RENEWED == "X-Lease-Renewed"
