"""Runs and checks of a git playbook whose role sits where Ansible finds it outside a roles/
folder: in a folder ansible.cfg's roles_path names (here through a link), or beside the
playbook. The role's defaults are read for secrets, so a token in them never reaches a run's
output or a check's findings. A large file that isn't text in a defaults/ folder doesn't stop
a run; a large text file does."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.test_git_runs import _inventory, _synced, _trigger
from tests.test_git_sources import admin, commit, local_git, make_repo  # noqa: F401 - fixtures
from tests.test_lint_jobs import _wait
from tests.test_runs import _wait_for_completion
from tests.test_vars_links_runs import _job
from tests.test_yaml_limit_runs import _job_is_refused

TOKEN = "roles-path-secret-3e9b"
PLAY = "- hosts: all\n  connection: local\n  gather_facts: false\n  roles: [web]\n"
# Fails the run if api_token isn't defined, so a run that succeeds read the role's defaults.
TASKS = '- ansible.builtin.debug:\n    msg: "shown {{ api_token }}"\n'


def _roles_path_repo(tmp_path: Path, tasks: str = TASKS, **files: str) -> Path:
    """ansible.cfg names linked-roles, a link to lib, which holds the role."""
    return make_repo(
        tmp_path / "repo",
        {
            "ansible.cfg": "[defaults]\nroles_path = linked-roles\n",
            "site.yml": PLAY,
            "lib/web/tasks/main.yml": tasks,
            "lib/web/defaults/main.yml": f"api_token: {TOKEN}\n",
            **files,
        },
        {"linked-roles": "lib"},
    )


def _beside_repo(tmp_path: Path) -> Path:
    """The role beside the playbook, with no roles/ folder anywhere."""
    return make_repo(
        tmp_path / "repo",
        {
            "playbooks/site.yml": PLAY,
            "playbooks/web/tasks/main.yml": TASKS,
            "playbooks/web/defaults/main.yml": f"api_token: {TOKEN}\n",
        },
    )


@pytest.mark.parametrize(
    ("repo", "playbook"),
    [(_roles_path_repo, "site.yml"), (_beside_repo, "playbooks/site.yml")],
    ids=["roles-path", "beside-the-playbook"],
)
def test_a_token_in_a_roles_defaults_never_reaches_a_runs_output(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
    repo,
    playbook: str,
) -> None:
    ids = _synced(admin, repo(tmp_path))
    run = _trigger(admin, ids[playbook], _inventory(admin, tmp_path))
    done = _wait_for_completion(admin, run["id"], 60)
    assert done["status"] == "success", done  # Ansible found the role and read the token
    log = (tmp_path / "runs" / f"{run['id']}.jsonl").read_text()
    assert "shown [REDACTED]" in log  # by the collected value: no pattern matches it
    assert TOKEN not in log


def test_a_token_in_a_roles_defaults_never_reaches_a_checks_findings(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    repo = _roles_path_repo(
        tmp_path,
        tasks=f"- shell: echo {{{{ api_token }}}} {TOKEN}\n",
        **{".ansible-lint": "skip_list:\n  - name[missing]\n"},
    )
    ids = _synced(admin, repo)
    queued = admin.post(f"/api/playbooks/{ids['site.yml']}/lint").json()
    result = _wait(admin, queued["id"])
    assert result["status"] == "success", result
    # ansible-lint looked into the role: its shell task is a finding
    assert any("lib/web/tasks/main.yml" in str(finding) for finding in result["findings"])
    assert TOKEN not in str(result)


@pytest.mark.no_worker
def test_a_large_file_that_isnt_text_in_a_defaults_folder_doesnt_stop_a_run(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    repo = _roles_path_repo(tmp_path)
    (repo / "lib/web/defaults/logo.png").write_bytes(
        b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4096  # 1 MiB
    )
    commit(repo, {})
    ids = _synced(admin, repo)
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path))
    assert TOKEN in _job(run["id"])["secrets"]


@pytest.mark.no_worker
def test_a_large_text_file_in_a_defaults_folder_stops_a_run(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    repo = _roles_path_repo(
        tmp_path, **{"lib/web/defaults/big.yml": "padding: " + "x" * 257 * 1024 + "\n"}
    )
    ids = _synced(admin, repo)
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path))
    assert _job_is_refused(admin, run["id"])["status_reason"] == (
        "not run: lib/web/defaults/big.yml is too large to check for secrets (over 256 KiB)"
    )
