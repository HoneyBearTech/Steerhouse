"""Runs and checks of a git playbook whose role sits where Ansible finds it outside a roles/
folder: in a folder ansible.cfg's roles_path names (here through a link), or beside the
playbook. The role's defaults are read for secrets, so a token in them never reaches a run's
output or a check's findings. A large file holding a NUL (no YAML or JSON reader accepts one)
in a defaults/ folder doesn't stop a run; a large text file does, whatever its encoding. A
file that isn't UTF-8 is read for secrets too: Ansible reads it as well, and so is a JSON file
indented with tabs, which Ansible reads as JSON (or, after a byte-order mark, with libyaml)."""

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.vault import encrypt_to_vault_envelope, to_yaml_block
from tests.test_git_runs import _inventory, _synced, _trigger
from tests.test_git_sources import admin, commit, local_git, make_repo  # noqa: F401 - fixtures
from tests.test_lint_jobs import _wait
from tests.test_runs import _create_vault_password, _wait_for_completion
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
def test_a_large_file_holding_a_nul_in_a_defaults_folder_doesnt_stop_a_run(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    repo = _roles_path_repo(tmp_path)
    (repo / "lib/web/defaults/logo.png").write_bytes(
        b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4096  # 1 MiB, a NUL from byte 8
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


def _duplicate_key_repo(tmp_path: Path, padding: int) -> Path:
    """A role's defaults in JSON that isn't UTF-8: Ansible escapes the bad byte, reads the file
    as JSON, and the duplicate key drops the string holding it, so api_token loads."""
    repo = make_repo(
        tmp_path / "repo",
        {"site.yml": PLAY, "roles/web/tasks/main.yml": TASKS},
    )
    (repo / "roles/web/defaults").mkdir(parents=True)
    (repo / "roles/web/defaults/main.json").write_bytes(
        b'{"unused":"\xff","unused":"ok","api_token":"'
        + TOKEN.encode()
        + b'","padding":"'
        + b"x" * padding
        + b'"}'
    )
    commit(repo, {})
    return repo


def test_a_token_in_a_defaults_file_that_isnt_utf8_never_reaches_a_runs_output(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    ids = _synced(admin, _duplicate_key_repo(tmp_path, 100 * 1024))
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path))
    done = _wait_for_completion(admin, run["id"], 60)
    assert done["status"] == "success", done  # Ansible read the token
    log = (tmp_path / "runs" / f"{run['id']}.jsonl").read_text()
    assert "shown [REDACTED]" in log  # by the collected value: no pattern matches it
    assert TOKEN not in log


@pytest.mark.no_worker
def test_a_large_defaults_file_that_isnt_utf8_stops_a_run(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    ids = _synced(admin, _duplicate_key_repo(tmp_path, 257 * 1024))
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path))
    assert _job_is_refused(admin, run["id"])["status_reason"] == (
        "not run: roles/web/defaults/main.json is too large to check for secrets (over 256 KiB)"
    )


def _log(admin: TestClient, tmp_path: Path, repo: Path, **extra) -> str:  # noqa: F811
    """The output of a successful run of the repository's site.yml."""
    ids = _synced(admin, repo)
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path), **extra)
    done = _wait_for_completion(admin, run["id"], 60)
    assert done["status"] == "success", done  # Ansible read the token
    return (tmp_path / "runs" / f"{run['id']}.jsonl").read_text()


def test_tokens_under_distinct_bad_byte_keys_never_reach_a_runs_output(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    """With module_strict_utf8_response off, Ansible keeps a key holding a byte that isn't
    UTF-8, each byte its own: two such keys stay two, and so must they when collecting."""
    first = "collision-first-secret-3e9b"
    repo = make_repo(
        tmp_path / "repo",
        {
            "ansible.cfg": "[defaults]\nmodule_strict_utf8_response = False\n",
            "site.yml": PLAY,
            "roles/web/tasks/main.yml": (
                '- ansible.builtin.debug:\n    msg: "shown {{ secrets.values() | list | first }}"\n'
            ),
        },
    )
    (repo / "roles/web/defaults").mkdir(parents=True)
    (repo / "roles/web/defaults/main.json").write_bytes(
        b'{"secrets":{"\xff":"' + first.encode() + b'","\xfe":"collision-second-secret-9c1d"}}'
    )
    commit(repo, {})
    log = _log(admin, tmp_path, repo)
    assert "shown [REDACTED]" in log  # by the collected value: no pattern matches it
    assert first not in log


def test_a_token_in_a_whole_file_vault_with_a_nul_in_its_header_never_reaches_a_runs_output(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    """Ansible ignores the header past its first fields, so it decrypts this file."""
    password = "nul-header-vault-password-5e1a"
    envelope = encrypt_to_vault_envelope(f"api_token: {TOKEN}\n", password)
    header, rest = envelope.split("\n", 1)
    repo = make_repo(tmp_path / "repo", {"site.yml": PLAY, "roles/web/tasks/main.yml": TASKS})
    (repo / "roles/web/defaults").mkdir(parents=True)
    (repo / "roles/web/defaults/main.yml").write_bytes(f"{header};\x00junk\n{rest}\n".encode())
    commit(repo, {})
    vault_id = _create_vault_password(admin, name="nul-header", password=password)
    log = _log(admin, tmp_path, repo, vault_password_id=vault_id)
    assert "shown [REDACTED]" in log  # by the collected value: no pattern matches it
    assert TOKEN not in log


# A role's defaults in JSON indented with tabs: YAML refuses the tabs, and Ansible reads the
# file as JSON. With a byte-order mark in front, JSON refuses it too, and Ansible reads it with
# libyaml, which accepts the tabs inside the braces.
JSON_DEFAULTS = f'{{\n\t"region": "eu-west-1",\n\t"api_token": "{TOKEN}"\n}}\n'


def _json_defaults_repo(tmp_path: Path, bom: bool, tasks: str = TASKS, **files: str) -> Path:
    repo = make_repo(
        tmp_path / "repo", {"site.yml": PLAY, "roles/web/tasks/main.yml": tasks, **files}
    )
    (repo / "roles/web/defaults").mkdir(parents=True)
    (repo / "roles/web/defaults/main.json").write_bytes(
        (b"\xef\xbb\xbf" if bom else b"") + JSON_DEFAULTS.encode()
    )
    commit(repo, {})
    return repo


@pytest.mark.parametrize("bom", [False, True], ids=["tabs", "tabs-and-a-byte-order-mark"])
def test_a_token_in_json_defaults_indented_with_tabs_never_reaches_a_runs_output(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
    bom: bool,
) -> None:
    log = _log(admin, tmp_path, _json_defaults_repo(tmp_path, bom))
    assert "shown [REDACTED]" in log  # by the collected value: no pattern matches it
    assert TOKEN not in log


@pytest.mark.parametrize("bom", [False, True], ids=["tabs", "tabs-and-a-byte-order-mark"])
def test_a_token_in_json_defaults_indented_with_tabs_never_reaches_a_checks_findings(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
    bom: bool,
) -> None:
    repo = _json_defaults_repo(
        tmp_path,
        bom,
        tasks=f"- shell: echo {{{{ api_token }}}} {TOKEN}\n",
        **{".ansible-lint": "skip_list:\n  - name[missing]\n"},
    )
    ids = _synced(admin, repo)
    queued = admin.post(f"/api/playbooks/{ids['site.yml']}/lint").json()
    result = _wait(admin, queued["id"])
    assert result["status"] == "success", result
    # ansible-lint looked into the role: its shell task is a finding
    assert any("roles/web/tasks/main.yml" in str(finding) for finding in result["findings"])
    assert TOKEN not in str(result)


def _outputs(admin: TestClient, tmp_path: Path, repo: Path, **extra) -> list[str]:  # noqa: F811
    """A run of the repository's site.yml, finished (not left running: its output was all
    delivered) and successful: its stored event log, and its output as text and as events."""
    ids = _synced(admin, repo)
    run = _trigger(admin, ids["site.yml"], _inventory(admin, tmp_path), **extra)
    done = _wait_for_completion(admin, run["id"], 60)
    assert done["status"] == "success", done  # Ansible read the value
    return [
        (tmp_path / "runs" / f"{run['id']}.jsonl").read_text(),
        admin.get(f"/api/runs/{run['id']}/log").text,
        admin.get(f"/api/runs/{run['id']}/log", params={"format": "jsonl"}).text,
    ]


def _assert_hidden(outputs: list[str], value: str) -> None:
    """`value` shown as [REDACTED] (by the collected value: no pattern matches these) and in
    none of its forms: as it is, with each byte that isn't UTF-8 as a lone surrogate (as
    Ansible keeps it in event_data) or as "?" (as Ansible prints it), each JSON-escaped too."""
    forms = {value, _BAD_RUN.sub("?", value), _BAD.sub("?", value)}
    forms |= {json.dumps(f)[1:-1] for f in forms} | {
        json.dumps(f, ensure_ascii=False)[1:-1] for f in forms
    }
    for output in outputs:
        assert "shown [REDACTED]" in output
        for form in forms:
            assert form not in output


_BAD = re.compile("[\udc80-\udcff]")
_BAD_RUN = re.compile("[\udc80-\udcff]+")


@pytest.mark.parametrize(
    "field", [";!vault", ";id;!vault", ";a\x0cb"], ids=["vault", "id-vault", "form-feed"]
)
def test_a_token_in_a_whole_file_vault_with_an_odd_first_line_never_reaches_a_runs_output(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
    field: str,
) -> None:
    """Ansible splits the first line on ";" alone and ignores the fields past the fourth, so it
    decrypts this file: `!vault` or a form feed there doesn't stop it."""
    password = "odd-header-vault-password-2c7d"
    envelope = encrypt_to_vault_envelope(f"api_token: {TOKEN}\n", password)
    header, rest = envelope.split("\n", 1)
    repo = make_repo(
        tmp_path / "repo",
        {
            "site.yml": PLAY,
            "roles/web/tasks/main.yml": TASKS,
            "roles/web/defaults/main.yml": f"{header}{field}\n{rest}\n",
        },
    )
    vault_id = _create_vault_password(admin, name="odd-header", password=password)
    _assert_hidden(_outputs(admin, tmp_path, repo, vault_password_id=vault_id), TOKEN)


def test_a_token_after_a_spaced_vault_header_never_reaches_a_runs_output(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    """Not a whole-file vault for Ansible: it doesn't start with $ANSIBLE_VAULT exactly, so it
    is read as YAML, and api_token loads (no vault password involved)."""
    repo = make_repo(
        tmp_path / "repo",
        {
            "site.yml": PLAY,
            "roles/web/tasks/main.yml": TASKS,
            "roles/web/defaults/main.yml": f" $ANSIBLE_VAULT;1.1;AES256: 1\n api_token: {TOKEN}\n",
        },
    )
    _assert_hidden(_outputs(admin, tmp_path, repo), TOKEN)


def test_a_vaulted_value_inside_a_whole_file_vault_never_reaches_a_runs_output(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    """Ansible decrypts the role's defaults, then the vaulted value inside them, and prints it."""
    password = "nested-vault-password-8b3e"
    inner = to_yaml_block(encrypt_to_vault_envelope(TOKEN, password), "api_token")
    repo = make_repo(
        tmp_path / "repo",
        {
            "site.yml": PLAY,
            "roles/web/tasks/main.yml": TASKS,
            "roles/web/defaults/main.yml": encrypt_to_vault_envelope(f"{inner}\n", password),
        },
    )
    vault_id = _create_vault_password(admin, name="nested", password=password)
    _assert_hidden(_outputs(admin, tmp_path, repo, vault_password_id=vault_id), TOKEN)


# Holds a byte that isn't UTF-8 (0xFF), here as Ansible keeps it: a lone surrogate.
BAD_BYTE_VALUE = "vaulted-bad-byte-\udcff-canary-77"


@pytest.mark.parametrize("strict", [True, False], ids=["default", "strict-utf8-off"])
def test_a_vaulted_value_that_isnt_utf8_never_reaches_a_runs_output(
    admin: TestClient,  # noqa: F811
    tmp_path: Path,
    strict: bool,
) -> None:
    """Ansible decrypts it, keeps the byte as an escape and prints it as "?" (with its strict
    UTF-8 check on or off), and keeps the escape in the event's result: the run finishes,
    with the value hidden everywhere."""
    password = "bad-byte-vault-password-6f0a"
    inline = to_yaml_block(encrypt_to_vault_envelope(BAD_BYTE_VALUE, password), "api_token")
    files = {
        "site.yml": PLAY,
        "roles/web/tasks/main.yml": TASKS,
        "roles/web/defaults/main.yml": f"{inline}\n",
    }
    if not strict:
        files["ansible.cfg"] = "[defaults]\nmodule_strict_utf8_response = False\n"
    repo = make_repo(tmp_path / "repo", files)
    vault_id = _create_vault_password(admin, name="bad-byte", password=password)
    outputs = _outputs(admin, tmp_path, repo, vault_password_id=vault_id)
    _assert_hidden(outputs, BAD_BYTE_VALUE)
    assert all("canary-77" not in output for output in outputs)
