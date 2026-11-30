"""Runs and checks of a git playbook whose vars sit only behind symlinks (a linked group_vars
file, a linked host_vars folder): their secrets are collected and kept out of a run's output
and a check's findings, and a linked file that can't be checked stops the run or check before
a worker gets it, with no SSH certificate."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import get_sessionmaker
from app.models import GitSource, Run
from app.vault import encrypt_to_vault_envelope, to_yaml_block
from tests.test_git_runs import _file, _inventory, _link, _synced, _tampered_tar, _trigger
from tests.test_git_sources import admin, local_git, make_repo  # noqa: F401 - fixtures
from tests.test_lint_jobs import _wait
from tests.test_lint_protocol import ClaimedLint, _nothing_to_claim, _row
from tests.test_runs import _create_vault_password, _wait_for_completion
from tests.test_secret_store import store  # noqa: F401 - the mocked secret store fixture
from tests.test_ssh_certificates import _create as _create_certificate_credential
from tests.test_ssh_certificates import ssh_store  # noqa: F401 - a fixture
from tests.test_yaml_limit_runs import _claim, _job_is_refused

PASSWORD = "linked-vault-password-4b1e"
VAULTED = "linked-vaulted-secret-8d2f"
PLAIN = "linked-plain-secret-61ac"
HOST = "linked-host-secret-07e9"
SECRETS = (VAULTED, PLAIN, HOST)
SITE = (
    "- hosts: all\n  connection: local\n  gather_facts: false\n  tasks:\n"
    "    - ansible.builtin.debug:\n"
    '        msg: "{{ inline }} {{ db_password }} {{ api_token }}"\n'
)
# Fails the run if api_token isn't defined. A neutral message: printed under its own name
# (`var: api_token`), the scrubber's secret-name pattern would hide it whether it was
# collected or not.
SHOWN = '- ansible.builtin.debug:\n    msg: "shown {{ api_token }}"\n'
LINKS = {"group_vars/all.yml": "../shared/all.yml", "host_vars/localhost": "../common/web"}
OUTSIDE = (
    "symlink group_vars/all.yml points outside the repository, so it can't be checked for secrets"
)


def _linked_repo(tmp_path: Path) -> Path:
    """The vars only behind links: their own paths aren't vars paths."""
    inline = to_yaml_block(encrypt_to_vault_envelope(VAULTED, PASSWORD), "inline")
    return make_repo(
        tmp_path / "repo",
        {
            "site.yml": SITE,
            "shared/all.yml": f"{inline}\ndb_password: {PLAIN}\n",
            "common/web/main.yml": f"api_token: {HOST}\n",
        },
        LINKS,
    )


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


def _check(client: TestClient, playbook_id: int) -> ClaimedLint:
    assert client.post(f"/api/playbooks/{playbook_id}/lint").status_code == 202
    return ClaimedLint()


@pytest.mark.no_worker
def test_secrets_behind_links_are_collected_for_a_run_and_a_check(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    vault_id = _create_vault_password(admin, name="linked", password=PASSWORD)
    ids = _synced(admin, _linked_repo(tmp_path))
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path), vault_password_id=vault_id)
    assert set(SECRETS) <= set(_job(run["id"])["secrets"])

    job = _check(admin, ids["site.yml"]).job()
    assert job.status_code == 200, job.text
    assert {PLAIN, HOST} <= set(job.json()["secrets"])  # a check has no vault password


def test_secrets_behind_links_never_reach_a_runs_output(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    vault_id = _create_vault_password(admin, name="linked", password=PASSWORD)
    ids = _synced(admin, _linked_repo(tmp_path))
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path), vault_password_id=vault_id)
    done = _wait_for_completion(admin, run["id"], 60)
    assert done["status"] == "success", done  # Ansible read every linked value
    log = (tmp_path / "runs" / f"{run['id']}.jsonl").read_text()
    assert "REDACTED" in log
    for secret in (*SECRETS, PASSWORD):
        assert secret not in log, secret


def test_secrets_behind_links_never_reach_a_checks_findings(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    repo = make_repo(
        tmp_path / "repo",
        {
            "site.yml": "- name: Site\n  hosts: all\n  roles:\n    - web\n",
            "roles/web/tasks/main.yml": f"- shell: echo {{{{ db_password }}}} {PLAIN}\n",
            "shared/all.yml": f"db_password: {PLAIN}\n",
            ".ansible-lint": "skip_list:\n  - name[missing]\n",
        },
        {"group_vars/all.yml": "../shared/all.yml"},
    )
    ids = _synced(admin, repo)
    queued = admin.post(f"/api/playbooks/{ids['site.yml']}/lint").json()
    result = _wait(admin, queued["id"])
    assert result["status"] == "success", result
    assert result["findings"]
    assert PLAIN not in str(result)


def test_a_role_behind_a_link_with_40_more_below_it_never_reaches_a_runs_output(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    """Ansible opens the role's folder by its real path (lib/role), so it reads defaults/
    main.yml through its 40 links, though roles/web/defaults/main.yml takes 41."""
    token = "role-canonical-secret-5f3a"
    chain = {"lib/role/defaults/main.yml": "../../../chain/c1"}
    chain |= {f"chain/c{n}": f"c{n + 1}" for n in range(1, 39)}
    chain["chain/c39"] = "../store/value.yml"
    repo = make_repo(
        tmp_path / "repo",
        {
            "site.yml": (
                "- hosts: all\n  connection: local\n  gather_facts: false\n  roles: [web]\n"
            ),
            "lib/role/tasks/main.yml": SHOWN,
            "store/value.yml": f"api_token: {token}\n",
        },
        {"roles/web": "../lib/role", **chain},
    )
    ids = _synced(admin, repo)
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path))
    done = _wait_for_completion(admin, run["id"], 60)
    assert done["status"] == "success", done  # Ansible read the token
    log = (tmp_path / "runs" / f"{run['id']}.jsonl").read_text()
    assert "shown [REDACTED]" in log  # by the collected value: no pattern matches it
    assert token not in log


@pytest.mark.parametrize("linked", [False, True], ids=["plain", "linked"])
def test_a_role_beside_a_playbook_never_reaches_a_runs_output(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
    linked: bool,
) -> None:
    """Ansible finds a playbook's roles in the roles/ folder beside it, too: here
    playbooks/roles/web, a folder or a link to lib/web, whose defaults link to the token."""
    token = "role-beside-playbook-secret-2c7d"
    role = "lib/web" if linked else "playbooks/roles/web"
    up = "../" * (role.count("/") + 2)  # from the role's defaults/ to the root
    links = {f"{role}/defaults/main.yml": f"{up}store/value.yml"}
    if linked:
        links["playbooks/roles/web"] = "../../lib/web"
    repo = make_repo(
        tmp_path / "repo",
        {
            "playbooks/site.yml": (
                "- hosts: all\n  connection: local\n  gather_facts: false\n  roles: [web]\n"
            ),
            f"{role}/tasks/main.yml": SHOWN,
            "store/value.yml": f"api_token: {token}\n",
        },
        links,
    )
    ids = _synced(admin, repo)
    run = _trigger(admin, ids["playbooks/site.yml"], _inventory(admin, tmp_path))
    done = _wait_for_completion(admin, run["id"], 60)
    assert done["status"] == "success", done
    log = (tmp_path / "runs" / f"{run['id']}.jsonl").read_text()
    assert "is undefined" not in log  # Ansible read the token
    assert "shown [REDACTED]" in log  # by the collected value: no pattern matches it
    assert token not in log


def _too_large(tmp_path: Path) -> dict[str, int]:
    return make_repo(
        tmp_path / "repo",
        {"site.yml": SITE, "shared/all.yml": "padding: " + "x" * 257 * 1024 + "\n"},
        {"group_vars/all.yml": "../shared/all.yml"},
    )


TOO_LARGE = "shared/all.yml is too large to check for secrets (over 256 KiB)"


@pytest.mark.no_worker
def test_a_linked_vars_file_too_large_to_check_stops_a_run(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    ids = _synced(admin, _too_large(tmp_path))
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path))
    assert _job_is_refused(admin, run["id"])["status_reason"] == f"not run: {TOO_LARGE}"


@pytest.mark.no_worker
def test_a_linked_vars_file_too_large_to_check_stops_a_check(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    ids = _synced(admin, _too_large(tmp_path))
    claimed = _check(admin, ids["site.yml"])
    assert claimed.job().status_code == 410
    row = _row(claimed.id)
    assert (row.status, row.error) == ("failed", f"not checked: {TOO_LARGE}")
    assert row.started_at is None
    assert _nothing_to_claim()


def _with_an_outside_link(snapshot_id: int) -> None:
    """A stored copy that got past sync, or predates it: a vars link pointing out."""
    _tampered_tar(
        snapshot_id,
        [_file("site.yml", SITE.encode()), _link("group_vars/all.yml", "../../outside.yml")],
    )


@pytest.mark.no_worker
def test_a_snapshot_with_a_link_pointing_outside_stops_a_run_with_no_certificate(
    admin: TestClient,  # noqa: F811
    ssh_store,  # noqa: F811
    tmp_path: Path,
) -> None:
    ids = _synced(admin, make_repo(tmp_path / "repo", {"site.yml": SITE}))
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
    db = get_sessionmaker()()
    _with_an_outside_link(db.get(Run, run.json()["id"]).git_snapshot_id)
    db.close()
    signed = len(ssh_store["signed"])
    done = _job_is_refused(admin, run.json()["id"], ssh_certificates=True)
    assert done["status_reason"] == f"not run: {OUTSIDE}"
    assert len(ssh_store["signed"]) == signed  # nothing signed for it


@pytest.mark.no_worker
def test_a_snapshot_with_a_link_pointing_outside_stops_a_check(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    ids = _synced(admin, make_repo(tmp_path / "repo", {"site.yml": SITE}))
    db = get_sessionmaker()()
    snapshot_id = db.get(GitSource, ids["_source"]).current_snapshot_id
    db.close()
    _with_an_outside_link(snapshot_id)
    claimed = _check(admin, ids["site.yml"])
    assert claimed.job().status_code == 410
    row = _row(claimed.id)
    assert (row.status, row.error) == ("failed", f"not checked: {OUTSIDE}")
    assert _nothing_to_claim()
