"""Runs and playbook checks whose playbook or repository vars file the YAML merge limit
refuses (app.yaml_limits), or that hold more YAML values than secret collection reads
(yaml_limits.MAX_YAML_VALUES): their secrets couldn't be hidden from the output, so they end with
a fixed reason naming the file and never reach a worker, and a run gets no SSH certificate.
The test plays the worker over the internal API."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.storage import playbook_path
from app.vault import encrypt_to_vault_envelope
from app.yaml_limits import MAX_YAML_VALUES
from tests.conftest import internal_client
from tests.test_git_runs import _inventory, _synced, _trigger
from tests.test_git_sources import commit, local_git, make_repo  # noqa: F401 - local_git: a fixture
from tests.test_lint_protocol import ClaimedLint, _nothing_to_claim, _row
from tests.test_runs import (
    SUCCESS_PLAYBOOK,
    _create_credential,
    _create_inventory_with_host,
    _create_playbook,
    _create_vault_password,
    _login,
)
from tests.test_secret_store import store  # noqa: F401 - the mocked secret store fixture
from tests.test_ssh_certificates import _create as _create_certificate_credential
from tests.test_ssh_certificates import _run_body, ssh_store  # noqa: F401 - ssh_store: a fixture
from tests.test_yaml_limits import SELF_MERGE, SLOW_PLAYBOOK, SLOW_VARS

pytestmark = pytest.mark.no_worker

REASON = "can't be read: too many YAML merge keys"
PLAY = "- hosts: all\n  gather_facts: false\n  tasks: []\n"


def _claim(**capabilities):
    http = internal_client()
    claim = http.post(
        "/internal/claim",
        json={"worker_id": "w", "wait_seconds": 0, "host_keys": True, **capabilities},
    )
    assert claim.status_code == 200, claim.text
    return http, claim.json()


def _job_is_refused(client: TestClient, run_id: int, **capabilities) -> dict:
    """The run's job, as a worker asks for it: refused, and the run over."""
    http, claim = _claim(**capabilities)
    assert claim["run_id"] == run_id
    job = http.post(
        f"/internal/runs/{run_id}/job",
        json={"job_token": claim["job_token"]},
        headers={"X-Claim-Token": claim["claim_token"]},
    )
    assert job.status_code == 410  # nothing handed to the worker
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "failed" and run["started_at"] is None
    assert run["ssh_certificate"] is None
    no_more = internal_client().post(
        "/internal/claim", json={"worker_id": "w", "wait_seconds": 0, "host_keys": True}
    )
    assert no_more.status_code == 204
    return run


def _saved_before_the_limit(client: TestClient, content: str) -> int:
    """A playbook that saving refuses now, as one saved before the limit was."""
    playbook_id = _create_playbook(client, SUCCESS_PLAYBOOK, name="old.yml")
    playbook_path(playbook_id).write_text(content)
    return playbook_id


@pytest.mark.parametrize("content", [SLOW_PLAYBOOK, SELF_MERGE], ids=["merges", "self-merge"])
@pytest.mark.parametrize("vault", [False, True], ids=["no-vault", "vault-password"])
def test_a_run_whose_playbook_is_refused_ends_before_a_worker_gets_it(
    client: TestClient, tmp_path: Path, content: str, vault: bool
) -> None:
    _login(client)
    body = {
        "playbook_id": _saved_before_the_limit(client, content),
        "inventory_id": _create_inventory_with_host(client, str(tmp_path / "m"))[0],
        "credential_id": _create_credential(client),
    }
    if vault:
        body["vault_password_id"] = _create_vault_password(client)
    run = client.post("/api/runs", json=body)
    assert run.status_code == 201, run.text
    done = _job_is_refused(client, run.json()["id"])
    assert done["status_reason"] == f"not run: the playbook {REASON}"


def test_a_certificate_run_whose_playbook_is_refused_gets_no_certificate(
    client: TestClient,
    ssh_store,  # noqa: F811
    tmp_path: Path,
) -> None:
    _login(client)
    credential = _create_certificate_credential(client).json()
    body = _run_body(client, tmp_path, credential["id"])
    playbook_path(body["playbook_id"]).write_text(SLOW_PLAYBOOK)
    run = client.post("/api/runs", json=body).json()
    signed = len(ssh_store["signed"])
    done = _job_is_refused(client, run["id"], ssh_certificates=True)
    assert done["status_reason"] == f"not run: the playbook {REASON}"
    assert len(ssh_store["signed"]) == signed  # nothing signed for it


def test_a_whole_file_vault_playbook_refused_after_decrypting_gets_no_certificate(
    client: TestClient,
    ssh_store,  # noqa: F811
    tmp_path: Path,
) -> None:
    _login(client)
    password = "playbook-vault-password-31f0"
    credential = _create_certificate_credential(client).json()
    body = _run_body(client, tmp_path, credential["id"])
    body["vault_password_id"] = _create_vault_password(client, name="pv", password=password)
    plain = "- hosts: all\n  vars:\n    marker: decrypted-marker-9c1e\n" + SLOW_PLAYBOOK
    playbook_path(body["playbook_id"]).write_text(encrypt_to_vault_envelope(plain, password))
    run = client.post("/api/runs", json=body).json()
    signed = len(ssh_store["signed"])
    done = _job_is_refused(client, run["id"], ssh_certificates=True)
    assert done["status_reason"] == f"not run: the playbook {REASON}"
    assert "decrypted-marker-9c1e" not in str(done)
    assert len(ssh_store["signed"]) == signed  # nothing signed for it


@pytest.fixture
def admin(client: TestClient, local_git) -> TestClient:  # noqa: F811
    _login(client)
    return client


def test_a_git_run_whose_vars_file_is_refused_ends_before_a_worker_gets_it(
    admin: TestClient, tmp_path: Path
) -> None:
    repo = make_repo(
        tmp_path / "repo",
        {"site.yml": PLAY, "group_vars/all.yml": "a: 1\n", "roles/r/defaults/main.yml": SLOW_VARS},
    )
    ids = _synced(admin, repo)
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path))
    done = _job_is_refused(admin, run["id"])
    assert done["status_reason"] == f"not run: roles/r/defaults/main.yml {REASON}"


def test_a_whole_file_vault_refused_after_decrypting_names_only_the_file(
    admin: TestClient, tmp_path: Path
) -> None:
    password = "repo-vault-password-7e2c"
    vault_id = _create_vault_password(admin, name="repo-vault", password=password)
    plain = "db_password: whole-file-secret-55bd\n" + SLOW_VARS
    repo = make_repo(
        tmp_path / "repo",
        {"site.yml": PLAY, "group_vars/all/vault.yml": encrypt_to_vault_envelope(plain, password)},
    )
    ids = _synced(admin, repo)
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path), vault_password_id=vault_id)
    done = _job_is_refused(admin, run["id"])
    assert done["status_reason"] == f"not run: group_vars/all/vault.yml {REASON}"
    assert "whole-file-secret-55bd" not in str(done)

    # Without the vault password its contents can't be read, so they hide nothing either way.
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path, name="plain"))
    http, claim = _claim()
    job = http.post(
        f"/internal/runs/{run['id']}/job",
        json={"job_token": claim["job_token"]},
        headers={"X-Claim-Token": claim["claim_token"]},
    )
    assert job.status_code == 200


def test_ordinary_broken_yaml_in_a_vars_file_still_runs(admin: TestClient, tmp_path) -> None:
    repo = make_repo(
        tmp_path / "repo", {"site.yml": PLAY, "group_vars/all.yml": "db_password: [unclosed\n"}
    )
    ids = _synced(admin, repo)
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path))
    http, claim = _claim()
    job = http.post(
        f"/internal/runs/{run['id']}/job",
        json={"job_token": claim["job_token"]},
        headers={"X-Claim-Token": claim["claim_token"]},
    )
    assert job.status_code == 200  # Ansible reports it, as before


@pytest.mark.parametrize("content", [SLOW_PLAYBOOK, SELF_MERGE], ids=["merges", "self-merge"])
def test_a_check_of_a_refused_playbook_ends_before_a_worker_gets_it(
    client: TestClient, content: str
) -> None:
    _login(client)
    response = client.post("/api/playbooks/lint", json={"content": content})
    assert response.status_code == 202, response.text
    claimed = ClaimedLint()
    assert claimed.job().status_code == 410
    row = _row(claimed.id)
    assert (row.status, row.error) == ("failed", f"not checked: the playbook {REASON}")
    assert row.started_at is None
    assert _nothing_to_claim()


def test_a_check_of_a_saved_playbook_refused_by_the_limit(client: TestClient) -> None:
    _login(client)
    playbook_id = _saved_before_the_limit(client, SLOW_PLAYBOOK)
    assert client.post(f"/api/playbooks/{playbook_id}/lint").status_code == 202
    claimed = ClaimedLint()
    assert claimed.job().status_code == 410
    assert _row(claimed.id).error == f"not checked: the playbook {REASON}"


def test_a_check_of_a_git_playbook_whose_vars_file_is_refused(
    admin: TestClient, tmp_path: Path
) -> None:
    repo = make_repo(tmp_path / "repo", {"site.yml": PLAY, "host_vars/web.yml": SLOW_VARS})
    ids = _synced(admin, repo)
    assert admin.post(f"/api/playbooks/{ids['site.yml']}/lint").status_code == 202
    claimed = ClaimedLint()
    assert claimed.job().status_code == 410
    row = _row(claimed.id)
    assert (row.status, row.error) == ("failed", f"not checked: host_vars/web.yml {REASON}")
    assert _nothing_to_claim()


def test_a_check_of_a_git_playbook_with_ordinary_files_is_handed_out(
    admin: TestClient, tmp_path: Path
) -> None:
    repo = make_repo(
        tmp_path / "repo", {"site.yml": PLAY, "group_vars/all.yml": "db_password: s3cret-v4lue\n"}
    )
    ids = _synced(admin, repo)
    assert admin.post(f"/api/playbooks/{ids['site.yml']}/lint").status_code == 202
    job = ClaimedLint().job()
    assert job.status_code == 200
    assert "s3cret-v4lue" in job.json()["secrets"]


BIG_FILE = "is too large to check for secrets (over 256 KiB)"
TOO_MANY = "the repository's variable files are too large to check for secrets (over 4 MiB)"


def _big_vars(size: int) -> str:
    return "padding: " + "x" * size + "\n"


def _over_the_total() -> dict[str, str]:
    # 17 files of 250 KiB: each under the per-file cap, together over 4 MiB
    return {f"group_vars/all/part{i:02}.yml": _big_vars(250 * 1024) for i in range(17)}


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ({"group_vars/all/big.yml": _big_vars(257 * 1024)}, f"group_vars/all/big.yml {BIG_FILE}"),
        (_over_the_total(), TOO_MANY),
    ],
    ids=["one-file", "together"],
)
def test_a_git_run_with_vars_files_too_large_to_check_ends_before_a_worker_gets_it(
    admin: TestClient, tmp_path: Path, files: dict, reason: str
) -> None:
    repo = make_repo(tmp_path / "repo", {"site.yml": PLAY, **files})
    ids = _synced(admin, repo)
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path))
    done = _job_is_refused(admin, run["id"])
    assert done["status_reason"] == f"not run: {reason}"


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ({"host_vars/web/big.yml": _big_vars(257 * 1024)}, f"host_vars/web/big.yml {BIG_FILE}"),
        (_over_the_total(), TOO_MANY),
    ],
    ids=["one-file", "together"],
)
def test_a_check_with_vars_files_too_large_to_check_ends_before_a_worker_gets_it(
    admin: TestClient, tmp_path: Path, files: dict, reason: str
) -> None:
    repo = make_repo(tmp_path / "repo", {"site.yml": PLAY, **files})
    ids = _synced(admin, repo)
    assert admin.post(f"/api/playbooks/{ids['site.yml']}/lint").status_code == 202
    claimed = ClaimedLint()
    assert claimed.job().status_code == 410
    row = _row(claimed.id)
    assert (row.status, row.error) == ("failed", f"not checked: {reason}")
    assert _nothing_to_claim()


def test_vars_files_just_under_the_caps_still_run_and_non_utf8_ones_are_read(
    admin: TestClient, tmp_path: Path
) -> None:
    files = {f"group_vars/all/part{i:02}.yml": _big_vars(250 * 1024) for i in range(16)}
    repo = make_repo(tmp_path / "repo", {"site.yml": PLAY, **files})
    # Not UTF-8: read too, as Ansible reads it, its bad byte as a character of its own (19
    # bytes more).
    (repo / "group_vars/all/latin1.yml").write_bytes(b"db_password: caf\xe9\n")
    commit(repo, {}, message="latin-1")
    ids = _synced(admin, repo)
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path))
    http, claim = _claim()
    job = http.post(
        f"/internal/runs/{run['id']}/job",
        json={"job_token": claim["job_token"]},
        headers={"X-Claim-Token": claim["claim_token"]},
    )
    assert job.status_code == 200, job.text
    assert "caf\U0010dce9" in job.json()["secrets"]


def test_a_git_run_with_a_vars_file_nested_too_deeply_gets_no_certificate(
    admin: TestClient,
    ssh_store,  # noqa: F811
    tmp_path: Path,
) -> None:
    from tests.test_yaml_limits import DEEP

    repo = make_repo(tmp_path / "repo", {"site.yml": PLAY, "group_vars/all.yml": DEEP})
    ids = _synced(admin, repo)
    credential = _create_certificate_credential(admin).json()
    run = admin.post(
        "/api/runs",
        json={
            "playbook_id": ids["site.yml"],
            "inventory_id": _inventory(admin, tmp_path),
            "credential_id": credential["id"],
        },
    )
    assert run.status_code == 201, run.text
    signed = len(ssh_store["signed"])
    done = _job_is_refused(admin, run.json()["id"], ssh_certificates=True)
    assert done["status_reason"] == "not run: group_vars/all.yml can't be read: nested too deeply"
    assert len(ssh_store["signed"]) == signed  # nothing signed for it


def test_a_check_with_a_vars_file_nested_too_deeply_ends_before_a_worker_gets_it(
    admin: TestClient, tmp_path: Path
) -> None:
    from tests.test_scrub import ALIAS_DEEP

    repo = make_repo(tmp_path / "repo", {"site.yml": PLAY, "vars/deep.yml": ALIAS_DEEP})
    ids = _synced(admin, repo)
    assert admin.post(f"/api/playbooks/{ids['site.yml']}/lint").status_code == 202
    claimed = ClaimedLint()
    assert claimed.job().status_code == 410
    row = _row(claimed.id)
    assert (row.status, row.error) == (
        "failed",
        "not checked: vars/deep.yml can't be read: nested too deeply",
    )
    assert _nothing_to_claim()


# A vars file or playbook Ansible can't read because a value can't be turned into a date or a
# number (scrub.UNREADABLE): the run or check stops naming the file, never quoting it.
UNREADABLE = "can't be read: a value in it can't be read (a bad date or a number too big, say)"
BAD_DATE = "db_password: 2001-13-45\n"
BIG_NUMBER = '{"api_token": ' + "7" * 4400 + "}"
BAD_PLAYBOOK = PLAY + "  vars:\n    when: 2001-13-45\n"


@pytest.mark.parametrize("bad", [BAD_DATE, BIG_NUMBER], ids=["bad-date", "big-number"])
def test_a_git_run_whose_vars_file_cant_be_read_ends_naming_it(
    admin: TestClient, tmp_path: Path, bad: str
) -> None:
    repo = make_repo(
        tmp_path / "repo", {"site.yml": PLAY, "group_vars/all.yml": "a: 1\n", "vars/x.yml": bad}
    )
    ids = _synced(admin, repo)
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path))
    done = _job_is_refused(admin, run["id"])
    assert done["status_reason"] == f"not run: vars/x.yml {UNREADABLE}"
    assert "2001-13-45" not in str(done) and "7777" not in str(done)


def test_a_run_whose_playbook_cant_be_read_ends_naming_it(
    client: TestClient, tmp_path: Path
) -> None:
    _login(client)
    run = client.post(
        "/api/runs",
        json={
            "playbook_id": _saved_before_the_limit(client, BAD_PLAYBOOK),
            "inventory_id": _create_inventory_with_host(client, str(tmp_path / "m"))[0],
            "credential_id": _create_credential(client),
        },
    )
    assert run.status_code == 201, run.text
    done = _job_is_refused(client, run.json()["id"])
    assert done["status_reason"] == f"not run: the playbook {UNREADABLE}"


def test_a_check_whose_playbook_cant_be_read_ends_naming_it(client: TestClient) -> None:
    _login(client)
    response = client.post("/api/playbooks/lint", json={"content": BAD_PLAYBOOK})
    assert response.status_code == 202, response.text
    claimed = ClaimedLint()
    assert claimed.job().status_code == 410
    row = _row(claimed.id)
    assert (row.status, row.error) == ("failed", f"not checked: the playbook {UNREADABLE}")


def test_a_check_whose_vars_file_cant_be_read_ends_naming_it(
    admin: TestClient, tmp_path: Path
) -> None:
    repo = make_repo(tmp_path / "repo", {"site.yml": PLAY, "group_vars/all.json": BIG_NUMBER})
    ids = _synced(admin, repo)
    response = admin.post(f"/api/playbooks/{ids['site.yml']}/lint")
    assert response.status_code == 202, response.text
    claimed = ClaimedLint()
    assert claimed.job().status_code == 410
    row = _row(claimed.id)
    assert (row.status, row.error) == ("failed", f"not checked: group_vars/all.json {UNREADABLE}")


# A repository whose playbook and vars files hold more YAML values than secret collection reads
# for one run or check (yaml_limits.MAX_YAML_VALUES), with the real limit: the run or check stops
# naming the file being read when the count passed it.
TOO_MANY_VALUES = (
    "can't be read: too many YAML values (more than 250,000 across the playbook and vars files)"
)
PLAY_VALUES = 8  # PLAY: a list, a mapping, 3 keys, 3 values


def _values_files(total: int) -> dict[str, str]:
    """Group vars files holding, with PLAY, exactly `total` YAML values: each a mapping (as
    Ansible requires of group vars) with one variable holding a list of short entries, each
    file under 256 KiB. A file of `n` entries holds n + 3 values (the mapping, the key, the
    list)."""
    entries = [41_000] * 6 + [total - PLAY_VALUES - 6 * (41_000 + 3) - 3]
    assert 0 < entries[-1] <= 41_000
    files = {
        f"group_vars/all/part{i}.yml": f"part{i}:\n" + "  - 1\n" * n for i, n in enumerate(entries)
    }
    assert all(len(text) < 256 * 1024 for text in files.values())
    return files


# The file the count passes the limit in, for _values_files(MAX_YAML_VALUES + 1): the files
# are read in path order (as git archives them), and after part5.yml the count is only 246,026.
PASSED_IN = "group_vars/all/part6.yml"


def _refused_for_values(reason: str, prefix: str) -> None:
    assert reason == f"{prefix}: {PASSED_IN} {TOO_MANY_VALUES}"


def test_a_git_run_with_too_many_values_gets_no_certificate(
    admin: TestClient,
    ssh_store,  # noqa: F811
    tmp_path: Path,
) -> None:
    files = _values_files(MAX_YAML_VALUES + 1)
    repo = make_repo(tmp_path / "repo", {"site.yml": PLAY, **files})
    ids = _synced(admin, repo)
    credential = _create_certificate_credential(admin).json()
    run = admin.post(
        "/api/runs",
        json={
            "playbook_id": ids["site.yml"],
            "inventory_id": _inventory(admin, tmp_path),
            "credential_id": credential["id"],
        },
    )
    assert run.status_code == 201, run.text
    signed = len(ssh_store["signed"])
    done = _job_is_refused(admin, run.json()["id"], ssh_certificates=True)
    _refused_for_values(done["status_reason"], "not run")
    assert len(ssh_store["signed"]) == signed  # nothing signed for it


def test_a_git_run_with_as_many_values_as_the_limit_runs(
    admin: TestClient,
    ssh_store,  # noqa: F811
    tmp_path: Path,
) -> None:
    files = _values_files(MAX_YAML_VALUES - 3)
    files["group_vars/all/secret.yml"] = "db_password: under-the-limit-4c1d\n"  # 3 values
    repo = make_repo(tmp_path / "repo", {"site.yml": PLAY, **files})
    ids = _synced(admin, repo)
    credential = _create_certificate_credential(admin).json()
    run = admin.post(
        "/api/runs",
        json={
            "playbook_id": ids["site.yml"],
            "inventory_id": _inventory(admin, tmp_path),
            "credential_id": credential["id"],
        },
    )
    assert run.status_code == 201, run.text
    signed = len(ssh_store["signed"])
    http, claim = _claim(ssh_certificates=True)
    assert claim["run_id"] == run.json()["id"]
    job = http.post(
        f"/internal/runs/{claim['run_id']}/job",
        json={"job_token": claim["job_token"]},
        headers={"X-Claim-Token": claim["claim_token"]},
    )
    assert job.status_code == 200, job.text
    assert "under-the-limit-4c1d" in job.json()["secrets"]
    assert len(ssh_store["signed"]) == signed + 1  # it runs, with its certificate


def test_a_check_of_a_git_playbook_with_too_many_values_ends_before_a_worker_gets_it(
    admin: TestClient, tmp_path: Path
) -> None:
    files = _values_files(MAX_YAML_VALUES + 1)
    repo = make_repo(tmp_path / "repo", {"site.yml": PLAY, **files})
    ids = _synced(admin, repo)
    assert admin.post(f"/api/playbooks/{ids['site.yml']}/lint").status_code == 202
    claimed = ClaimedLint()
    assert claimed.job().status_code == 410
    row = _row(claimed.id)
    assert row.status == "failed" and row.started_at is None
    _refused_for_values(row.error, "not checked")
    assert _nothing_to_claim()


def test_a_run_whose_playbook_holds_too_many_values_names_the_playbook(
    client: TestClient, tmp_path: Path
) -> None:
    _login(client)
    run = client.post(
        "/api/runs",
        json={
            "playbook_id": _saved_before_the_limit(client, "- 1\n" * MAX_YAML_VALUES),
            "inventory_id": _create_inventory_with_host(client, str(tmp_path / "m"))[0],
            "credential_id": _create_credential(client),
        },
    )
    assert run.status_code == 201, run.text
    done = _job_is_refused(client, run.json()["id"])
    assert done["status_reason"] == f"not run: the playbook {TOO_MANY_VALUES}"
