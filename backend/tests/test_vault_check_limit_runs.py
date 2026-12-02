"""Runs whose secrets would take more vault password checks than VAULT_CHECK_LIMIT allows
(app.vault.VaultChecks): they end before a worker gets them, with one reason for the run
naming the setting (never a file, never a total), and get no SSH certificate. Under the
limit the job is handed out as before. Runs and checks whose secrets aren't found within
app.vault.PREPARE_SECONDS end the same way. The test plays the worker over the internal API."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.vault import encrypt_to_vault_envelope, to_yaml_block
from tests.test_git_runs import _inventory, _synced, _trigger
from tests.test_git_sources import admin, local_git, make_repo  # noqa: F401 - fixtures
from tests.test_lint_protocol import ClaimedLint, _row
from tests.test_runs import _create_credential, _create_vault_password, _login
from tests.test_scrub import expire_during_last
from tests.test_secret_store import store  # noqa: F401 - the mocked secret store fixture
from tests.test_ssh_certificates import _create as _create_certificate_credential
from tests.test_ssh_certificates import _run_body, ssh_store  # noqa: F401 - ssh_store: a fixture
from tests.test_yaml_limit_runs import _claim, _job_is_refused

pytestmark = pytest.mark.no_worker

PASSWORD = "check-limit-password-4b1d"
PLAY = "- hosts: all\n  gather_facts: false\n  tasks: []\n"


def _reason(limit: int) -> str:
    return (
        f"not run: more than {limit} vault password checks would be needed to find this"
        " run's secrets; the limit is the VAULT_CHECK_LIMIT setting"
    )


@pytest.fixture
def limit(monkeypatch):
    def apply(value: int) -> None:
        monkeypatch.setenv("VAULT_CHECK_LIMIT", str(value))
        get_settings.cache_clear()

    yield apply
    get_settings.cache_clear()


def _locked(prefix: str, count: int) -> dict[str, str]:
    return {f"v{i}": encrypt_to_vault_envelope(f"{prefix}-{i}", PASSWORD) for i in range(count)}


def _job(run_id: int) -> dict:
    http, claim = _claim()
    assert claim["run_id"] == run_id
    job = http.post(
        f"/internal/runs/{run_id}/job",
        json={"job_token": claim["job_token"]},
        headers={"X-Claim-Token": claim["claim_token"]},
    )
    assert job.status_code == 200, job.text
    return job.json()


def test_a_git_run_needing_more_checks_than_the_limit_ends_before_a_worker_gets_it(
    admin: TestClient,  # noqa: F811 - the fixture
    tmp_path: Path,
    limit,
) -> None:
    values = _locked("repo-locked-value", 2)
    whole = encrypt_to_vault_envelope("db_password: whole-file-value-8d2e\n", PASSWORD)
    repo = make_repo(
        tmp_path / "repo",
        {
            "site.yml": PLAY,
            "group_vars/all.yml": "\n".join(to_yaml_block(t, k) for k, t in values.items()),
            "group_vars/web/vault.yml": whole,  # the same file twice costs one check
            "host_vars/web/vault.yml": whole,
        },
    )
    ids = _synced(admin, repo)
    vault_id = _create_vault_password(admin, name="repo-vault", password=PASSWORD)
    limit(2)
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path), vault_password_id=vault_id)
    done = _job_is_refused(admin, run["id"])
    assert done["status_reason"] == _reason(2)
    assert "group_vars" not in done["status_reason"]

    limit(3)
    run = admin.post(
        "/api/runs",
        json={
            "playbook_id": ids["site.yml"],
            "inventory_id": _inventory(admin, tmp_path, name="i3"),
            "credential_id": _create_credential(admin, name="c3"),
            "vault_password_id": vault_id,
        },
    )
    assert run.status_code == 201, run.text
    secrets = _job(run.json()["id"])["secrets"]
    assert {"repo-locked-value-0", "repo-locked-value-1", "whole-file-value-8d2e"} <= set(secrets)


def test_a_certificate_run_needing_more_checks_than_the_limit_gets_no_certificate(
    client: TestClient,
    ssh_store,  # noqa: F811
    tmp_path: Path,
    limit,
) -> None:
    _login(client)
    credential = _create_certificate_credential(client).json()
    body = _run_body(client, tmp_path, credential["id"])
    body["vault_password_id"] = _create_vault_password(client, name="pv", password=PASSWORD)
    body["extra_vars"] = _locked("extra-locked-value", 3)
    limit(2)
    run = client.post("/api/runs", json=body)
    assert run.status_code == 201, run.text
    signed = len(ssh_store["signed"])
    done = _job_is_refused(client, run.json()["id"], ssh_certificates=True)
    assert done["status_reason"] == _reason(2)
    assert "extra-locked-value" not in str(done)
    assert len(ssh_store["signed"]) == signed  # nothing signed for it


@pytest.fixture
def late(monkeypatch):
    """The job's preparation runs past its deadline: app.vault.clock() reads 0 when the job is
    started, then 1000 (fake time, no sleeping)."""
    from app import vault

    times = iter([0.0])
    monkeypatch.setattr(vault, "clock", lambda: next(times, 1000.0))


def test_a_run_whose_secrets_arent_found_in_time_ends_without_a_certificate(
    client: TestClient,
    ssh_store,  # noqa: F811
    tmp_path: Path,
    late,
) -> None:
    _login(client)
    credential = _create_certificate_credential(client).json()
    body = _run_body(client, tmp_path, credential["id"])
    body["vault_password_id"] = _create_vault_password(client, name="pv", password=PASSWORD)
    body["extra_vars"] = _locked("late-locked-value", 1)
    run = client.post("/api/runs", json=body)
    assert run.status_code == 201, run.text
    signed = len(ssh_store["signed"])
    done = _job_is_refused(client, run.json()["id"], ssh_certificates=True)
    assert done["status_reason"] == "not run: the job took too long to prepare"
    assert len(ssh_store["signed"]) == signed  # nothing signed for it


def test_a_check_whose_secrets_arent_found_in_time_ends_with_the_reason(
    client: TestClient, late
) -> None:
    _login(client)
    response = client.post("/api/playbooks/lint", json={"content": PLAY})
    assert response.status_code == 202, response.text
    claimed = ClaimedLint()
    assert claimed.job().status_code == 410
    row = _row(claimed.id)
    assert (row.status, row.error) == ("failed", "not checked: the job took too long to prepare")
    assert row.started_at is None


def test_the_deadline_leaves_the_job_inside_the_workers_wait() -> None:
    from app.vault import JOB_TOO_SLOW, PREPARE_SECONDS
    from app.worker import runner

    assert PREPARE_SECONDS < runner.JOB_WAIT_SECONDS
    assert runner.JOB_TOO_SLOW == JOB_TOO_SLOW


_LAST_STEP_REPOS = {
    # Nothing to look through and no vault password: reading the last file ends it.
    "parse": {"site.yml": PLAY},
    # No vaulted value: looking through the last file ends it.
    "walk": {"site.yml": PLAY, "group_vars/all.yml": "db_password: plain-value-3c1f\n"},
    "decryption": {
        "site.yml": PLAY,
        "group_vars/all.yml": to_yaml_block(
            encrypt_to_vault_envelope("locked-value-3c1f", PASSWORD), "db_password"
        ),
    },
}


@pytest.mark.parametrize("step", ["parse", "walk", "decryption"])
def test_a_run_whose_last_step_passes_the_deadline_ends_with_the_reason(
    admin: TestClient,  # noqa: F811 - the fixture
    tmp_path: Path,
    monkeypatch,
    step: str,
) -> None:
    state = expire_during_last(monkeypatch, step)
    ids = _synced(admin, make_repo(tmp_path / "repo", _LAST_STEP_REPOS[step]))
    extra = {}
    if step != "parse":
        extra["vault_password_id"] = _create_vault_password(admin, name="v", password=PASSWORD)
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path), **extra)
    done = _job_is_refused(admin, run["id"])
    assert done["status_reason"] == "not run: the job took too long to prepare"
    assert state["expired"] and state["calls"] == state["last"]


@pytest.mark.parametrize("step", ["parse", "walk"])  # a check has no vault password
def test_a_check_whose_last_step_passes_the_deadline_ends_with_the_reason(
    admin: TestClient,  # noqa: F811 - the fixture
    tmp_path: Path,
    monkeypatch,
    step: str,
) -> None:
    state = expire_during_last(monkeypatch, step)
    if step == "parse":  # a pasted playbook: its one reading is all there is
        response = admin.post("/api/playbooks/lint", json={"content": PLAY})
    else:
        ids = _synced(admin, make_repo(tmp_path / "repo", _LAST_STEP_REPOS[step]))
        response = admin.post(f"/api/playbooks/{ids['site.yml']}/lint")
    assert response.status_code == 202, response.text
    claimed = ClaimedLint()
    assert claimed.job().status_code == 410
    row = _row(claimed.id)
    assert (row.status, row.error) == ("failed", "not checked: the job took too long to prepare")
    assert state["expired"] and state["calls"] == state["last"]
