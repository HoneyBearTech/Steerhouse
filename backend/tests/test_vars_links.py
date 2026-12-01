"""Collecting a git snapshot's vars files through symlinks (app.git_sync.read_vars_texts):
the worker unpacks the snapshot with its links in place and Ansible follows them, so every
file a vars path reaches through links is read for secrets, resolved within the snapshot
only, and named by its real path in the snapshot. The snapshots here are built by hand, as
tars."""

import itertools
import re
import tarfile
import time

import pytest
from ansible.parsing.vault import VaultLib, VaultSecret

from app import git_sync
from app.db import get_sessionmaker
from app.git_sync import (
    _ROOT,
    VarsRefused,
    VarsTooLarge,
    _folder_state,
    _holds_vars_files,
)
from app.models import GitSnapshot, GitSource
from app.scrub import FileRefused, collect_secrets
from app.vault import encrypt_to_vault_envelope, to_yaml_block
from tests.test_git_runs import _file, _link, _synced, _tar
from tests.test_git_sources import admin, local_git, make_repo  # noqa: F401 - fixtures

KIB = 1024
# The rule as a path pattern, the oracle the walk (git_sync._folder_state) is checked against:
# every file anywhere below a folder named group_vars, host_vars, vars or defaults, matched
# against the path Ansible sees. Any character but `/` may be in a name, newlines too (hence
# DOTALL).
_VARS_FILE = re.compile(r"(^|/)(group_vars|host_vars|vars|defaults)/.+", re.DOTALL)


def _texts(*members) -> list[tuple[str, str]]:
    with tarfile.open(fileobj=_tar(list(members))) as tar:
        return git_sync.read_vars_texts(tar)


def _timed(*members) -> tuple[list[tuple[str, str]], float]:
    """_texts, and the seconds the reading took (building the tar not counted)."""
    with tarfile.open(fileobj=_tar(list(members))) as tar:
        tar.getmembers()
        started = time.monotonic()
        return git_sync.read_vars_texts(tar), time.monotonic() - started


def _special(name: str, kind: bytes):
    info = tarfile.TarInfo(name)
    info.type = kind
    return info, b""


def _vars(text: str) -> bytes:
    return text.encode()


def _chain(first: str, count: int, end: str) -> list:
    """`first` -> c1 -> c2 ... -> `end`: `count` links in all, `first` included."""
    names = [first] + [f"chain/c{i}" for i in range(1, count)]
    targets = [f"chain/c{i}" for i in range(1, count)] + [end]
    return [
        _link(name, "../" * name.count("/") + target)
        for name, target in zip(names, targets, strict=True)
    ]


# ---------------------------------------------------------------- what is read


def test_a_linked_file_is_read_under_its_real_path() -> None:
    assert _texts(
        _file("shared/all.yml", _vars("db_password: one\n")),
        _link("group_vars/all.yml", "../shared/all.yml"),
    ) == [("shared/all.yml", "db_password: one\n")]


def test_a_linked_folder_is_read() -> None:
    assert _texts(
        _file("common/main.yml", _vars("a: 1\n")),
        _file("common/deep/more.yml", _vars("b: 2\n")),
        _link("host_vars/web", "../common"),
    ) == [("common/main.yml", "a: 1\n"), ("common/deep/more.yml", "b: 2\n")]


def test_a_linked_role_gives_its_vars_and_defaults() -> None:
    texts = _texts(
        _file("shared/role/tasks/main.yml", _vars("- debug: {}\n")),
        _file("shared/role/defaults/main.yml", _vars("port: 80\n")),
        _file("shared/role/vars/sub/x.yml", _vars("api_token: t\n")),
        _link("roles/web", "../shared/role"),
    )
    assert texts == [
        ("shared/role/defaults/main.yml", "port: 80\n"),
        ("shared/role/vars/sub/x.yml", "api_token: t\n"),
    ]


def test_a_linked_roles_folder_is_a_link_in_the_middle_of_the_path() -> None:
    assert _texts(
        _file("shared/roles/web/defaults/main.yml", _vars("port: 80\n")),
        _link("roles", "shared/roles"),
    ) == [("shared/roles/web/defaults/main.yml", "port: 80\n")]


def test_linked_vars_files_and_folders() -> None:
    texts = _texts(
        _file("lib/one.yml", _vars("a: 1\n")),
        _file("lib/set/two.yml", _vars("b: 2\n")),
        _file("lib/set/deeper/three.yml", _vars("c: 3\n")),
        _link("vars/one.yml", "../lib/one.yml"),
        _link("playbooks/vars", "../lib/set"),
    )
    # every file below vars/ is read, in folders below it too
    assert sorted(texts) == [
        ("lib/one.yml", "a: 1\n"),
        ("lib/set/deeper/three.yml", "c: 3\n"),
        ("lib/set/two.yml", "b: 2\n"),
    ]


def test_links_in_an_inventorys_own_group_and_host_vars() -> None:
    texts = _texts(
        _file("inventory/hosts.ini", _vars("[web]\nweb1\n")),
        _file("shared/web1.yml", _vars("a: 1\n")),
        _file("shared/prod/all.yml", _vars("b: 2\n")),
        _link("inventory/host_vars/web1.yml", "../../shared/web1.yml"),
        _link("inventory/group_vars", "../shared/prod"),
    )
    assert sorted(texts) == [
        ("shared/prod/all.yml", "b: 2\n"),
        ("shared/web1.yml", "a: 1\n"),
    ]


def test_a_chain_of_links() -> None:
    assert _texts(
        _file("real/all.yml", _vars("a: 1\n")),
        *_chain("group_vars/all.yml", 5, "real/all.yml"),
    ) == [("real/all.yml", "a: 1\n")]


def test_a_link_in_the_middle_of_a_target() -> None:
    assert _texts(
        _file("store/v1/all.yml", _vars("a: 1\n")),
        _link("current", "store/v1"),
        _link("group_vars/all.yml", "../current/all.yml"),
    ) == [("store/v1/all.yml", "a: 1\n")]


def test_a_target_is_read_as_the_worker_writes_it() -> None:
    # Its unpacking tidies `../x/l/../q` into `../x/q`, so x/l is never followed there.
    texts = _texts(
        _file("x/q/a.yml", _vars("where: x\n")),
        _file("p/q/a.yml", _vars("where: p\n")),
        _link("x/l", "../p/q"),
        _link("group_vars/z", "../x/l/../q"),
    )
    assert texts == [("x/q/a.yml", "where: x\n")]


def test_an_empty_target_is_the_links_own_folder_as_unpacked() -> None:
    # The worker's unpacking writes an empty target as `.`.
    assert _texts(
        _file("all.yml", _vars("db_password: one\n")),
        _link("group_vars", ""),
    ) == [("all.yml", "db_password: one\n")]


def test_a_name_holding_dotdot_is_read_where_it_is_unpacked() -> None:
    assert _texts(_file("tmp/../group_vars/all.yml", _vars("a: 1\n"))) == [
        ("group_vars/all.yml", "a: 1\n")
    ]


def test_regular_files_are_read() -> None:
    texts = _texts(
        _file("group_vars/all.yml", _vars("a: 1\n")),
        _file("site.yml", _vars("- hosts: all\n")),
        _file("roles/r/defaults/main.yml", _vars("b: 2\n")),
        _file("roles/r/tasks/main.yml", _vars("- debug: {}\n")),
        _file("other/roles/r/defaults/main.yml", _vars("c: 3\n")),
        _file("other/roles/defaults/main.yml", _vars("any: defaults folder\n")),
        _file("docs/notes.yml", _vars("not: read\n")),
        _file("latin1/group_vars/x.yml", b"caf\xe9: 1\n"),  # not UTF-8: read too
        _file("vars/x.bin", b"a: 1\n\x00"),  # a NUL: skipped
    )
    assert sorted(texts) == [
        ("group_vars/all.yml", "a: 1\n"),
        ("latin1/group_vars/x.yml", "caf\U0010dce9: 1\n"),
        ("other/roles/defaults/main.yml", "any: defaults folder\n"),
        ("other/roles/r/defaults/main.yml", "c: 3\n"),
        ("roles/r/defaults/main.yml", "b: 2\n"),
    ]


@pytest.mark.parametrize("linked", [False, True])
def test_roles_in_a_roles_folder_anywhere_are_read(linked: bool) -> None:
    """Ansible finds a playbook's roles in a roles/ folder beside it, too."""
    role = "lib/web" if linked else "playbooks/roles/web"
    members = [
        _file("playbooks/site.yml", _vars("- hosts: all\n  roles: [web]\n")),
        _file(f"{role}/tasks/main.yml", _vars("- debug: {}\n")),
        _file(f"{role}/defaults/main.yml", _vars("port: 80\n")),
        _file(f"{role}/vars/main.yml", _vars("api_token: t\n")),
        _file(f"{role}/files/notes.yml", _vars("not: read\n")),
    ]
    if linked:
        members.append(_link("playbooks/roles/web", "../../lib/web"))
    assert sorted(_texts(*members)) == [
        (f"{role}/defaults/main.yml", "port: 80\n"),
        (f"{role}/vars/main.yml", "api_token: t\n"),
    ]


# ---------------------------------------------------------------- roles wherever Ansible finds them


def _role(folder: str, token: str) -> list:
    """A role in `folder`: tasks, files and templates (never read) and its defaults."""
    return [
        _file(f"{folder}/tasks/main.yml", _vars("- debug: {}\n")),
        _file(f"{folder}/files/notes.yml", _vars("not: read\n")),
        _file(f"{folder}/templates/x.yml.j2", _vars("not: read\n")),
        _file(f"{folder}/defaults/main.yml", _vars(f"api_token: {token}\n")),
    ]


@pytest.mark.parametrize("linked", [False, True], ids=["plain", "linked"])
def test_a_role_in_a_roles_path_folder_is_read(linked: bool) -> None:
    """ansible.cfg's roles_path names folders by any name; ansible.cfg itself isn't read."""
    members = [
        _file("ansible.cfg", _vars("[defaults]\nroles_path = linked-roles\n")),
        _file("site.yml", _vars("- hosts: all\n  roles: [web]\n")),
        *_role("lib/web" if linked else "linked-roles/web", "t"),
    ]
    if linked:
        members.append(_link("linked-roles", "lib"))
    folder = "lib/web" if linked else "linked-roles/web"
    assert _texts(*members) == [(f"{folder}/defaults/main.yml", "api_token: t\n")]


def test_a_role_beside_a_playbook_with_no_roles_folder_is_read() -> None:
    assert _texts(
        _file("playbooks/site.yml", _vars("- hosts: all\n  roles: [web]\n")),
        *_role("playbooks/web", "t"),
    ) == [("playbooks/web/defaults/main.yml", "api_token: t\n")]


def test_a_role_named_by_a_path_is_read() -> None:
    assert _texts(
        _file("playbooks/site.yml", _vars("- hosts: all\n  roles: [../lib/web]\n")),
        *_role("lib/web", "t"),
    ) == [("lib/web/defaults/main.yml", "api_token: t\n")]


def test_a_role_beside_the_role_that_depends_on_it_is_read() -> None:
    texts = _texts(
        _file("site.yml", _vars("- hosts: all\n  roles: [../shared/app]\n")),
        _file("shared/app/meta/main.yml", _vars("dependencies: [common]\n")),
        *_role("shared/app", "app"),
        *_role("shared/common", "common"),
    )
    assert sorted(texts) == [
        ("shared/app/defaults/main.yml", "api_token: app\n"),
        ("shared/common/defaults/main.yml", "api_token: common\n"),
    ]


def test_a_role_with_only_defaults_is_read() -> None:
    assert _texts(_file("solo/defaults/main.yml", _vars("api_token: t\n"))) == [
        ("solo/defaults/main.yml", "api_token: t\n")
    ]


def test_a_main_folder_of_defaults_and_files_below_vars_are_read() -> None:
    """Ansible reads a defaults/main/ folder of files, and a role loads other files from
    below its vars/ and defaults/ by name (vars_from, defaults_from)."""
    texts = _texts(
        _file("lib/web/defaults/main/a.yml", _vars("a: 1\n")),
        _file("lib/web/defaults/main/b.yml", _vars("b: 2\n")),
        _file("lib/web/vars/prod/db.yml", _vars("db_password: p\n")),
        _file("lib/web/vars/prod/deeper/x.yml", _vars("x: 3\n")),
    )
    assert sorted(texts) == [
        ("lib/web/defaults/main/a.yml", "a: 1\n"),
        ("lib/web/defaults/main/b.yml", "b: 2\n"),
        ("lib/web/vars/prod/db.yml", "db_password: p\n"),
        ("lib/web/vars/prod/deeper/x.yml", "x: 3\n"),
    ]


def test_a_role_in_a_collection_kept_in_the_repository_is_read() -> None:
    role = "collections/ansible_collections/ns/coll/roles/r"
    texts = _texts(
        _file("collections/ansible_collections/ns/coll/galaxy.yml", _vars("name: coll\n")),
        *_role(role, "t"),
    )
    assert texts == [(f"{role}/defaults/main.yml", "api_token: t\n")]


def test_a_folder_reached_both_inside_and_outside_a_vars_folder_is_read_once() -> None:
    """lib is walked as plain folders from the root and as vars folders through vars/l: each
    file is read once, under its real path."""
    texts = _texts(
        _file("lib/a.yml", _vars("a: 1\n")),
        _file("lib/defaults/b.yml", _vars("b: 2\n")),
        _link("vars/l", "../lib"),
        _link("lib/again", "."),
    )
    assert sorted(texts) == [("lib/a.yml", "a: 1\n"), ("lib/defaults/b.yml", "b: 2\n")]


def test_a_linked_file_outside_a_vars_path_is_not_read() -> None:
    assert (
        _texts(
            _file("shared/all.yml", _vars("a: 1\n")),
            _link("docs/all.yml", "../shared/all.yml"),
            _link("group_vars", "shared/all.yml"),  # a file where a folder belongs
        )
        == []
    )


# ---------------------------------------------------------------- edge cases


def test_a_link_to_nothing_is_skipped() -> None:
    assert _texts(
        _file("group_vars/all.yml", _vars("a: 1\n")),
        _link("group_vars/gone.yml", "../missing.yml"),
        _link("host_vars", "nowhere"),
        _link("vars/x.yml", "../group_vars/all.yml/inside"),  # a file used as a folder
    ) == [("group_vars/all.yml", "a: 1\n")]


def test_a_loop_of_file_links_is_skipped_though_the_worker_may_refuse_it(tmp_path) -> None:
    """A link into a loop has nothing to read, so collecting skips it and the run goes on to
    the worker. The worker's unpacking refuses some such snapshots itself (tarfile's filter
    can't resolve group_vars/loop.yml), and the run fails there: nothing is run or shown."""
    from app import run_worker

    members = [
        _file("group_vars/all.yml", _vars("a: 1\n")),
        _link("a", "b"),
        _link("b", "a"),
        _link("self", "self"),
        _link("group_vars/loop.yml", "../a"),
        _link("group_vars/self.yml", "../self"),
    ]
    assert _texts(*members) == [("group_vars/all.yml", "a: 1\n")]
    with pytest.raises(OSError, match="Too many levels of symbolic links"):
        run_worker.unpack_project(_tar(members), tmp_path)


def test_folder_loops_end_and_each_file_is_read_once() -> None:
    texts = _texts(
        _file("group_vars/all.yml", _vars("a: 1\n")),
        _link("loop", "."),
        _link("group_vars/again", "."),
        _link("group_vars/up", ".."),
    )
    assert texts == [("group_vars/all.yml", "a: 1\n")]


def test_two_paths_to_one_file_read_it_once() -> None:
    texts = _texts(
        _file("shared/x.yml", _vars("a: 1\n")),
        _link("group_vars/all.yml", "../shared/x.yml"),
        _link("host_vars/web.yml", "../shared/x.yml"),
    )
    assert texts == [("shared/x.yml", "a: 1\n")]


def test_many_links_to_the_same_folders_finish_quickly() -> None:
    # 30 levels of folders, each with 8 links to the next: 8**30 paths to the last one.
    members = [_file("d30/secret.yml", _vars("api_token: deep\n"))]
    for level in range(30):
        members += [_link(f"d{level}/l{i}", f"../d{level + 1}") for i in range(8)]
    members.append(_link("group_vars", "d0"))
    started = time.monotonic()
    texts = _texts(*members)
    assert time.monotonic() - started < 5
    assert texts == [("d30/secret.yml", "api_token: deep\n")]


@pytest.mark.parametrize(
    ("folder_links", "file_links"),
    [(0, 40), (0, 41), (40, 0), (41, 0), (20, 21), (100, 100)],
)
def test_a_path_through_any_number_of_links_is_read(folder_links: int, file_links: int) -> None:
    """Folder and file links on one path, past the 40 Linux opens a path through: Ansible
    canonicalizes some folders before opening what is below them, so it may get further."""
    members = [_file("store/all.yml", _vars("a: 1\n"))]
    folder = "real" if folder_links else "group_vars/d"
    if folder_links:  # group_vars/d -> f1 -> f2 ... -> real
        names = ["group_vars/d"] + [f"folders/f{i}" for i in range(1, folder_links)]
        targets = [f"folders/f{i}" for i in range(1, folder_links)] + ["real"]
        members += [
            _link(name, "../" * name.count("/") + target)
            for name, target in zip(names, targets, strict=True)
        ]
    if file_links:  # linked.yml -> c1 -> ... -> store/all.yml
        members += _chain(f"{folder}/linked.yml", file_links, "store/all.yml")
        expected = [("store/all.yml", "a: 1\n")]
    else:
        members.append(_file(f"{folder}/all.yml", _vars("a: 1\n")))
        expected = [(f"{folder}/all.yml", "a: 1\n")]
    assert _texts(*members) == expected


@pytest.mark.parametrize("count", [39, 40, 41, 500])
def test_links_one_after_another_in_a_target_are_followed(count: int) -> None:
    """`../s/s/.../store.yml`, where s -> `.`: one more link on the path for each s."""
    texts = _texts(
        _file("store.yml", _vars("a: 1\n")),
        _link("s", "."),
        _link("group_vars/all.yml", "../" + "s/" * count + "store.yml"),
    )
    assert texts == [("store.yml", "a: 1\n")]


def test_a_role_behind_a_link_with_a_chain_of_40_below_it_is_read() -> None:
    """Ansible opens a role's folder by its real path (roles/web is lib/role), so it reads
    defaults/main.yml through its 40 links, though the path through roles/web takes 41."""
    texts = _texts(
        _file("store/value.yml", _vars("api_token: role-canonical-value\n")),
        _link("roles/web", "../lib/role"),
        *_chain("lib/role/defaults/main.yml", 40, "store/value.yml"),
    )
    assert texts == [("store/value.yml", "api_token: role-canonical-value\n")]


def test_a_long_chain_is_read_once() -> None:
    texts = _texts(
        _file("real/all.yml", _vars("a: 1\n")),
        *_chain("start", 50, "real/all.yml"),
        _link("group_vars/near.yml", "../chain/c45"),
        _link("group_vars/far.yml", "../start"),
    )
    assert texts == [("real/all.yml", "a: 1\n")]


def test_a_linked_file_over_the_size_limit_is_named_by_its_real_path() -> None:
    with pytest.raises(VarsTooLarge) as refused:
        _texts(
            _file("shared/big.yml", b"x: " + b"y" * 257 * KIB),
            _link("group_vars/all.yml", "../shared/big.yml"),
        )
    assert str(refused.value) == "shared/big.yml is too large to check for secrets (over 256 KiB)"


def test_linked_files_count_toward_the_total() -> None:
    members = [_file(f"shared/p{i:02}.yml", b"x: " + b"y" * 250 * KIB) for i in range(17)]
    links = [_link(f"group_vars/all/p{i:02}.yml", f"../../shared/p{i:02}.yml") for i in range(17)]
    with pytest.raises(VarsTooLarge, match=r"variable files are too large .*over 4 MiB"):
        _texts(*members, *links)
    # One file reached 17 times counts once.
    same = [_link(f"group_vars/all/p{i:02}.yml", "../../shared/p00.yml") for i in range(17)]
    assert len(_texts(members[0], *same)) == 1


PICTURE = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4 * KIB  # 1 MiB, a NUL from byte 8


def test_a_large_file_holding_a_nul_is_skipped() -> None:
    """No YAML or JSON reader accepts a NUL, Ansible's included, so it doesn't stop the run
    whatever its size."""
    assert _texts(
        _file("files/defaults/logo.png", PICTURE),
        _file("lib/web/defaults/main.yml", _vars("api_token: t\n")),
    ) == [("lib/web/defaults/main.yml", "api_token: t\n")]


# Ansible reads a file that isn't UTF-8 (the bytes escaped, a deprecation warning), tries it as
# JSON, and a duplicate key drops the string holding the bad byte: api_token loads.
DUPLICATE = b'{"unused":"\xff","unused":"ok","api_token":"json-secret-3e9b"'


@pytest.mark.parametrize(
    "content",
    [
        b"x: " + b"y" * 257 * KIB,
        b"x: " + b"y" * 256 * KIB + PICTURE,  # no NUL as far as it is read
        b"x" * (256 * KIB - 1) + "\u00e9".encode() + b"\n",  # a character cut at the limit
        b"x: " + b"\xff" * 257 * KIB,  # not UTF-8, no NUL
        DUPLICATE + b',"padding":"' + b"x" * 257 * KIB + b'"}',
    ],
    ids=["text", "text-then-binary", "character-at-the-limit", "not-utf-8", "duplicate-key"],
)
def test_a_large_file_with_no_nul_in_its_beginning_is_refused(content: bytes) -> None:
    with pytest.raises(VarsTooLarge) as refused:
        _texts(_file("lib/web/defaults/main.json", content))
    assert str(refused.value) == (
        "lib/web/defaults/main.json is too large to check for secrets (over 256 KiB)"
    )


def _collected(texts, vault_password: str | None = None) -> set[str]:
    return collect_secrets(
        ssh_key_pem=None,
        vault_password=vault_password,
        playbook_text="- hosts: all\n",
        extra_vars=None,
        host_vars=[],
        repo_vars_texts=texts,
    )


def test_a_file_that_isnt_utf8_is_read_with_a_character_for_each_bad_byte() -> None:
    """As Ansible reads it, but each byte that isn't UTF-8 as U+10DC80 to U+10DCFF, which the
    scrubber's YAML reader accepts (Ansible's escaped byte, a lone surrogate, it refuses)."""
    content = DUPLICATE + b',"padding":"' + b"x" * 200 * KIB + b'"}'
    [(path, text)] = _texts(_file("roles/web/defaults/main.json", content))
    assert path == "roles/web/defaults/main.json"
    assert text == '{"unused":"\U0010dcff' + content[12:].decode()
    assert "json-secret-3e9b" in _collected([(path, text)])


def test_distinct_bad_bytes_stay_distinct_keys() -> None:
    """Ansible (with module_strict_utf8_response off) keeps both keys, so both values."""
    content = b'{"secrets":{"\xff":"first-secret-3e9b","\xfe":"second-secret-9c1d"}}'
    texts = _texts(_file("roles/web/defaults/main.json", content))
    assert texts[0][1] == (
        '{"secrets":{"\U0010dcff":"first-secret-3e9b","\U0010dcfe":"second-secret-9c1d"}}'
    )
    assert {"first-secret-3e9b", "second-secret-9c1d"} <= _collected(texts)


def test_each_bad_byte_of_a_sequence_is_a_character_of_its_own() -> None:
    assert _texts(_file("vars/x.yml", b"a: \xe2\x82\n")) == [
        ("vars/x.yml", "a: \U0010dce2\U0010dc82\n")
    ]


def test_those_characters_as_utf8_are_read_when_no_byte_is_bad() -> None:
    text = "a: \U0010dcff\n"
    assert _texts(_file("vars/x.yml", text.encode())) == [("vars/x.yml", text)]


def test_bad_bytes_beside_the_characters_they_are_read_as_are_refused() -> None:
    """The two couldn't be told apart, so distinct keys could merge and leave a value out."""
    with pytest.raises(VarsRefused) as refused:
        _texts(_file("vars/x.json", '{"\U0010dcff": "a", "'.encode() + b'\xff": "b"}'))
    assert str(refused.value) == (
        "vars/x.json can't be read: it holds bytes that aren't UTF-8 and the characters "
        "U+10DC80 to U+10DCFF they are read as"
    )


def test_a_latin1_vars_file_is_read_for_secrets() -> None:
    password = "latin-vault-password-77c1"
    vaulted = to_yaml_block(encrypt_to_vault_envelope("latin-vaulted-secret-4d2e", password), "v")
    text = f"# caf\U0010dce9\n{vaulted}\ndb_password: latin-plain-secret-19ab\n"
    content = text.replace("\U0010dce9", "\u00e9").encode("latin-1")
    texts = _texts(_file("group_vars/all.yml", content))
    assert texts == [("group_vars/all.yml", text)]
    assert {"latin-vaulted-secret-4d2e", "latin-plain-secret-19ab"} <= _collected(texts, password)


VAULT_PASSWORD = "nul-vault-password-5e1a"


def _nul_header_vault(plain: str = "api_token: vault-nul-secret-71d0\n") -> bytes:
    """A whole-file vault with a NUL in a header field Ansible ignores: Ansible decrypts it."""
    envelope = encrypt_to_vault_envelope(plain, VAULT_PASSWORD)
    header, rest = envelope.split("\n", 1)
    return f"{header};\x00junk\n{rest}\n".encode()


def test_a_whole_file_vault_with_a_nul_in_its_header_is_read() -> None:
    content = _nul_header_vault()
    texts = _texts(_file("roles/web/defaults/main.yml", content))
    assert texts == [("roles/web/defaults/main.yml", content.decode())]
    assert "vault-nul-secret-71d0" in _collected(texts, VAULT_PASSWORD)


def test_a_whole_file_vault_with_a_nul_counts_toward_the_limits() -> None:
    big = _nul_header_vault("padding: " + "x" * 130 * KIB + "\n")  # hex: over 256 KiB
    assert len(big) > 256 * KIB
    with pytest.raises(VarsTooLarge, match=r"vars/big.yml is too large .*over 256 KiB"):
        _texts(_file("vars/big.yml", big))
    text = [_file(f"vars/p{i:02}.yml", b"x: " + b"y" * 250 * KIB) for i in range(16)]
    with pytest.raises(VarsTooLarge, match=r"over 4 MiB"):
        _texts(*text, _file("vars/vault.yml", _nul_header_vault("x: " + "y" * 50 * KIB + "\n")))


def test_a_file_with_a_nul_whose_vault_header_is_not_first_is_skipped() -> None:
    """Ansible checks for the header with nothing stripped first."""
    assert _texts(_file("vars/v.yml", b" " + _nul_header_vault())) == []


def test_a_whole_file_vault_whose_content_isnt_utf8_is_read_for_secrets() -> None:
    """Ansible decrypts it, then reads it like any file that isn't UTF-8."""
    plain = b'{"u":"\xff","u":"ok","api_token":"vault-latin-secret-82b4"}'
    secret = VaultSecret(VAULT_PASSWORD.encode())
    envelope = VaultLib(secrets=[("default", secret)]).encrypt(plain, secret=secret)
    texts = _texts(_file("group_vars/all.yml", envelope))
    assert "vault-latin-secret-82b4" in _collected(texts, VAULT_PASSWORD)


def test_a_whole_file_vault_holding_bad_bytes_and_their_characters_is_refused() -> None:
    plain = '{"\U0010dcff": "a", "'.encode() + b'\xff": "b"}'
    secret = VaultSecret(VAULT_PASSWORD.encode())
    envelope = VaultLib(secrets=[("default", secret)]).encrypt(plain, secret=secret)
    texts = _texts(_file("group_vars/all.yml", envelope))
    with pytest.raises(FileRefused, match=r"^group_vars/all.yml can't be read: it holds bytes"):
        _collected(texts, VAULT_PASSWORD)


def test_a_file_just_at_the_limit_is_read() -> None:
    content = "x: " + "y" * (256 * KIB - 4) + "\n"
    assert _texts(_file("vars/main.yml", content.encode())) == [("vars/main.yml", content)]


def test_no_more_of_a_file_than_the_limit_is_read(monkeypatch) -> None:
    read: list[int] = []
    extract = tarfile.TarFile.extractfile

    def counted(self, member):
        handle = extract(self, member)
        original = handle.read

        def read_some(size=-1):
            data = original(size)
            read.append(len(data))
            return data

        handle.read = read_some
        return handle

    monkeypatch.setattr(tarfile.TarFile, "extractfile", counted)
    assert _texts(_file("defaults/big.bin", PICTURE * 4)) == []
    assert read == [256 * KIB + 1]


def test_files_holding_a_nul_dont_count_toward_the_total() -> None:
    text = [_file(f"vars/p{i:02}.yml", b"x: " + b"y" * 250 * KIB) for i in range(16)]
    # Each 1 MiB, a NUL early: read only as far as the limit, then skipped.
    binary = [_file(f"vars/b{i:02}.bin", b"\xff\x00" + PICTURE) for i in range(16)]
    # 4,000 KiB of text, then 16 MiB skipped (walked in the tar's order)
    assert len(_texts(*text, *binary)) == 16
    with pytest.raises(VarsTooLarge, match=r"over 4 MiB"):
        _texts(*text, *binary, _file("vars/one-more.yml", b"x: " + b"y" * 100 * KIB))


def test_files_that_arent_utf8_count_toward_the_total() -> None:
    text = [_file(f"vars/p{i:02}.yml", b"x: " + b"y" * 250 * KIB) for i in range(16)]
    with pytest.raises(VarsTooLarge, match=r"over 4 MiB"):
        _texts(*text, _file("vars/latin.yml", b"x: " + b"\xe9" * 100 * KIB))


@pytest.mark.parametrize(
    ("link", "reason"),
    [
        (_link("group_vars/all.yml", "/etc/passwd"), "group_vars/all.yml"),
        (_link("group_vars/all.yml", "../../outside.yml"), "group_vars/all.yml"),
        (_link("host_vars", "../elsewhere"), "host_vars"),
        (_link("docs/notes", "../../../etc"), "docs/notes"),
    ],
    ids=["absolute", "climbing", "folder", "anywhere"],
)
def test_a_link_pointing_outside_is_refused(link, reason: str) -> None:
    with pytest.raises(VarsRefused) as refused:
        _texts(_file("group_vars/x.yml", _vars("a: 1\n")), link)
    assert str(refused.value) == (
        f"symlink {reason} points outside the repository, so it can't be checked for secrets"
    )
    assert not isinstance(refused.value, VarsTooLarge)


def test_a_link_reaching_outside_through_another_link_is_refused() -> None:
    with pytest.raises(VarsRefused, match=r"^symlink z/z/up points outside"):
        _texts(
            _link("z/z/up", "../../.."),
            _link("group_vars/all.yml", "../z/z/up/x.yml"),
        )


def test_the_walk_refuses_a_link_out_past_the_unpacking_checks(monkeypatch) -> None:
    """Should the unpacking checks ever let one through, resolving it still fails closed."""

    def unchecked(member):
        parts = [p for p in member.name.split("/") if p]
        return parts, (member.linkname if member.issym() else None)

    monkeypatch.setattr(git_sync, "_as_unpacked", unchecked)
    with pytest.raises(VarsRefused, match=r"^symlink group_vars/all\.yml points outside"):
        _texts(
            _link("group_vars/all.yml", "../z/z/up/x.yml"),
            _link("z/z/up", "../../.."),  # walked after group_vars, which comes first
        )


@pytest.mark.parametrize(
    "members",
    [
        [_file("../group_vars/all.yml")],
        [_file("a/../../group_vars/all.yml")],
        [_file("/")],
        [_link(".", "group_vars")],
        [_link("group_vars", "shared"), _file("group_vars/all.yml")],
        [_file("group_vars/all.yml"), _file("group_vars")],
        [_file("group_vars/all.yml"), _link("group_vars/all.yml", "x")],
        [_file("shared/x"), _link("group_vars/all.yml", "shared/x", tarfile.LNKTYPE)],
        [_special("group_vars/dev", tarfile.CHRTYPE)],
        [_special("group_vars/pipe", tarfile.FIFOTYPE)],
    ],
    ids=[
        "dotdot",
        "dotdot-later",
        "root-as-a-file",
        "root-as-a-link",
        "inside-a-link",
        "inside-a-file",
        "stored-twice",
        "hardlink",
        "device",
        "fifo",
    ],
)
def test_a_snapshot_git_would_never_write_is_refused(members) -> None:
    with pytest.raises(VarsRefused, match=r"^the repository snapshot can't be checked"):
        _texts(*members)


def test_a_file_stored_twice_is_read_as_unpacked() -> None:
    root = tarfile.TarInfo("./")
    root.type = tarfile.DIRTYPE
    assert _texts(
        (root, b""),
        _file("group_vars/all.yml", _vars("a: old\n")),
        _file("group_vars/all.yml", _vars("a: new\n")),
    ) == [("group_vars/all.yml", "a: new\n")]


def test_the_walk_matches_vars_paths() -> None:
    """The folder states agree with _VARS_FILE on every path over these names, newlines in
    names too."""
    names = [
        "roles",
        "vars",
        "defaults",
        "group_vars",
        "host_vars",
        "x",
        "\n",
        "vars\n",
        "defaults\n",
    ]
    for depth in range(1, 6):
        for parts in itertools.product(names, repeat=depth):
            state = _ROOT
            for folder in parts[:-1]:
                state = _folder_state(state, folder)
            path = "/".join(parts)
            assert _holds_vars_files(state) is bool(_VARS_FILE.search(path)), path


def test_a_subfolder_source_is_its_own_root(admin, tmp_path) -> None:  # noqa: F811
    repo = make_repo(
        tmp_path / "repo",
        {
            "ansible/site.yml": "- hosts: all\n  tasks: []\n",
            "ansible/shared/all.yml": "db_password: sub-secret\n",
            "ansible/common/web.yml": "api_token: host-secret\n",
        },
        {
            "ansible/group_vars/all.yml": "../shared/all.yml",
            "ansible/host_vars/web": "../common",
        },
    )
    ids = _synced(admin, repo, subdir="ansible")
    db = get_sessionmaker()()
    source = db.get(GitSource, ids["_source"])
    texts = git_sync.vars_texts(db.get(GitSnapshot, source.current_snapshot_id))
    db.close()
    assert sorted(texts) == [
        ("common/web.yml", "api_token: host-secret\n"),
        ("shared/all.yml", "db_password: sub-secret\n"),
    ]


# ---------------------------------------------------------------- as the worker unpacks it


def _on_disk(project) -> dict[str, str]:
    """{real path: text} of the vars files found on disk, walking with the OS's own links
    (its 40-link limit too); a folder already walked in the same state is not walked again."""
    import os
    import stat

    found: dict[str, str] = {}
    seen: set = set()
    todo = [("", _ROOT)]
    while todo:
        rel, state = todo.pop()
        full = os.path.join(project, rel)
        if (os.path.realpath(full), state) in seen:
            continue
        seen.add((os.path.realpath(full), state))
        try:
            names = sorted(os.listdir(full))
        except OSError:  # too many links
            continue
        for name in names:
            path = f"{rel}/{name}" if rel else name
            try:
                mode = os.stat(os.path.join(project, path)).st_mode
            except OSError:  # nothing there, or too many links
                continue
            if stat.S_ISDIR(mode):
                todo.append((path, _folder_state(state, name)))
            elif stat.S_ISREG(mode) and _VARS_FILE.search(path):
                real = os.path.relpath(os.path.realpath(os.path.join(project, path)), project)
                found.setdefault(real, (project / path).read_text())
    return found


def test_what_is_read_is_what_the_worker_unpacks(tmp_path) -> None:
    from app import run_worker

    locked = _file("shared/locked.yml", _vars("locked: shared/locked.yml\n"))
    locked[0].mode = 0o000  # the unpacking makes it readable
    members = [
        _file(name, _vars(f"where: {name}\n"))
        for name in (
            "shared/all.yml",
            "common/web.yml",
            "x/q/a.yml",
            "p/q/a.yml",
            "lib/role/defaults/main.yml",
            "lib/role/tasks/main.yml",
            "lib/app/vars/main.yml",
            "playbooks/roles/db/defaults/main.yml",
            "store/v.yml",
            "inventory/hosts",
            "tmp/../group_vars/tidied.yml",
            "docs/readme.yml",
            "lib/set/deeper/three.yml",
            "playbooks/web/defaults/main.yml",
            "playbooks/web/tasks/main.yml",
            "collections/ansible_collections/ns/coll/roles/r/defaults/main/a.yml",
            "solo/vars/sub/deeper/x.yml",
            "store2/notes.txt",
        )
    ]
    members += [
        locked,
        _link("group_vars/all.yml", "../shared/all.yml"),
        _link("group_vars/locked.yml", "../shared/locked.yml"),
        _link("host_vars/web", "../common"),
        _link("group_vars/empty", ""),
        _link("x/l", "../p/q"),
        _link("group_vars/z", "../x/l/../q"),
        _link("roles/web", "../lib/role"),
        _link("playbooks/roles/app", "../../lib/app"),
        _link("vars", "store"),
        _link("docs/vars", ""),
        _link("playbooks/vars", "../lib/set"),
        _link("linked-roles", "lib"),
        _link("other/defaults", "../store2"),
        _link("loop", "."),
        _link("a", "b"),
        _link("b", "a"),  # a link into this loop makes the unpacking itself fail (above)
        _link("host_vars/gone", "../nothing"),
        _link("inventory/group_vars", "../shared/"),
        _file("deep/far.yml", _vars("where: deep/far.yml\n")),
        *_chain("group_vars/far.yml", 41, "deep/far.yml"),  # more than the OS opens
    ]
    project = tmp_path / "project"
    project.mkdir()
    run_worker.unpack_project(_tar(members), project)
    on_disk = _on_disk(project)
    assert sorted(on_disk) == [
        "collections/ansible_collections/ns/coll/roles/r/defaults/main/a.yml",
        "common/web.yml",
        "docs/readme.yml",  # docs/vars -> .
        "group_vars/tidied.yml",
        "lib/app/vars/main.yml",
        "lib/role/defaults/main.yml",
        "lib/set/deeper/three.yml",
        "playbooks/roles/db/defaults/main.yml",
        "playbooks/web/defaults/main.yml",
        "shared/all.yml",
        "shared/locked.yml",
        "solo/vars/sub/deeper/x.yml",
        "store/v.yml",
        "store2/notes.txt",
        "x/q/a.yml",  # not p/q/a.yml
    ]
    # Everything the unpacked tree lets you open is read, under the same real path, and the
    # file 41 links away too.
    assert dict(_texts(*members)) == {**on_disk, "deep/far.yml": "where: deep/far.yml\n"}


@pytest.mark.parametrize(
    ("kind", "name", "target"),
    [
        (tarfile.SYMTYPE, "a/b", "../c"),
        (tarfile.SYMTYPE, "a", ""),
        (tarfile.SYMTYPE, "a/b", "x/l/../q"),
        (tarfile.SYMTYPE, "a/b", "./c//d/"),
        (tarfile.SYMTYPE, "a/b", "../../c"),
        (tarfile.SYMTYPE, "a/b", "c/../../.."),
        (tarfile.SYMTYPE, "a", "/etc"),
        (tarfile.SYMTYPE, "a", "."),
        (tarfile.SYMTYPE, ".", "a"),
        (tarfile.SYMTYPE, "/abs/a", "b"),
        (tarfile.SYMTYPE, "x/../a", "b"),
        (tarfile.REGTYPE, "/abs/f", ""),
        (tarfile.REGTYPE, "a/../b", ""),
        (tarfile.REGTYPE, "a/./b", ""),
        (tarfile.REGTYPE, "../f", ""),
        (tarfile.REGTYPE, "a/../../f", ""),
        (tarfile.DIRTYPE, "x/..", ""),
    ],
)
def test_the_unpacking_is_modelled_as_tarfile_does_it(tmp_path, kind, name, target) -> None:
    """_as_unpacked against tarfile's own "data" filter, which the worker unpacks with."""
    member = tarfile.TarInfo(name)
    member.type, member.linkname = kind, target
    try:
        filtered = tarfile.data_filter(member, str(tmp_path / "dest"))
    except tarfile.FilterError:
        with pytest.raises(VarsRefused):
            git_sync._as_unpacked(member)
        return
    parts, linkname = git_sync._as_unpacked(member)
    assert parts == [p for p in filtered.name.split("/") if p not in ("", ".")]
    assert linkname == (filtered.linkname if member.issym() else None)


# ---------------------------------------------------------------- messages and time


def test_paths_in_messages_and_names_have_unprintable_characters_escaped() -> None:
    odd = "group_vars/a\nb\x1b[31m" + chr(0x202E) + "\\.yml"
    escaped = "group_vars/a\\nb\\x1b[31m\\u202e\\\\.yml"
    assert _texts(_file(odd, _vars("a: 1\n"))) == [(escaped, "a: 1\n")]
    with pytest.raises(VarsTooLarge) as refused:
        _texts(_file(odd, b"x" * 257 * KIB))
    assert str(refused.value) == f"{escaped} is too large to check for secrets (over 256 KiB)"
    with pytest.raises(VarsRefused) as refused:
        _texts(_link("group_vars/\r\n", "/etc"))
    assert str(refused.value).startswith("symlink group_vars/\\r\\n points outside")


def test_a_deep_tree_is_read_quickly() -> None:
    deep = "group_vars/" + "/".join(["d"] * 1600)
    folders = [deep[: i + 1] for i, c in enumerate(deep) if c == "/"] + [deep]
    members = [_special(folder, tarfile.DIRTYPE) for folder in folders]
    members.append(_file(f"{deep}/f.yml", _vars("a: 1\n")))
    texts, seconds = _timed(*members)
    assert seconds < 2  # about 12 s when each folder rebuilt its ancestors' paths
    assert texts == [(f"{deep}/f.yml", "a: 1\n")]


def test_a_fan_of_links_between_many_folders_is_walked_quickly() -> None:
    # 2,000 folders, each with 20 links to others: every folder reachable many ways, and
    # each walked once per state.
    members = [_file(f"d{i}/v.yml", _vars(f"n: {i}\n")) for i in range(2000)]
    members += [
        _link(f"d{i}/l{j}", f"../d{(i * 7 + j * 131 + 1) % 2000}")
        for i in range(2000)
        for j in range(20)
    ]
    members.append(_link("group_vars", "d0"))
    texts, seconds = _timed(*members)
    assert seconds < 6  # 42,001 entries, more than a repository may have: about 1 s
    assert len(texts) == 2000


def test_a_fan_of_links_into_and_out_of_vars_folders_is_walked_quickly() -> None:
    # As above, and each folder also has a vars link to the next: every folder is walked
    # both as a plain folder and as one below a vars folder, and only twice.
    members = [_file(f"d{i}/v.yml", _vars(f"n: {i}\n")) for i in range(2000)]
    members += [
        _link(f"d{i}/l{j}", f"../d{(i * 7 + j * 131 + 1) % 2000}")
        for i in range(2000)
        for j in range(20)
    ]
    members += [_link(f"d{i}/vars", f"../d{(i + 1) % 2000}") for i in range(2000)]
    texts, seconds = _timed(*members)
    assert seconds < 6  # 44,000 entries: about 1 s
    assert len(texts) == 2000


def _folder_chain(count: int, link_name: str) -> list:
    """group_vars -> d0, and each d<i>/<link_name> -> ../d<i+1>, with a v.yml in each: the
    path Ansible reaches d<i>/v.yml through holds i + 1 links."""
    members = [_file(f"d{i}/v.yml", _vars("x: 1\n")) for i in range(count)]
    members += [_link(f"d{i}/{link_name}", f"../d{i + 1}") for i in range(count - 1)]
    return [*members, _link("group_vars", "d0")]


def test_a_chain_of_folders_is_read_in_linear_time() -> None:
    # Named by the path Ansible sees, the files' names added up to about 32 million
    # characters, in about 8 s.
    texts, seconds = _timed(*_folder_chain(8000, "n"))
    assert seconds < 4  # about 0.3 s
    assert len(texts) == 8000
    assert texts[0] == ("d0/v.yml", "x: 1\n")
    assert sum(len(path) for path, _ in texts) < 100_000


def test_long_link_names_in_a_chain_of_folders_are_read_in_linear_time() -> None:
    # 1,000 links of 200 characters, a 2.5 MB tar: the paths Ansible sees add up to 100
    # million characters, which took about 9 s to name the files by.
    texts, seconds = _timed(*_folder_chain(1000, "n" * 200))
    assert seconds < 2  # about 0.03 s
    assert len(texts) == 1000
    assert sum(len(path) for path, _ in texts) < 20_000


def test_a_deep_tree_of_folders_no_member_names_is_read_quickly() -> None:
    # One file 20,000 folders down, the folders only implied by its name.
    deep = "group_vars/" + "/".join(["d"] * 20_000)
    texts, seconds = _timed(_file(f"{deep}/f.yml", _vars("a: 1\n")))
    assert seconds < 2  # about 0.05 s; 3.5 s when each folder kept its own path
    assert texts == [(f"{deep}/f.yml", "a: 1\n")]


def test_a_long_chain_of_links_is_resolved_quickly() -> None:
    # c/l0 -> l1/z, c/l1 -> l2/z, ...: each link is resolved once, whatever reaches it.
    count = 20_000
    members = [_link(f"c/l{i}", f"l{i + 1}/z") for i in range(count)]
    members += [_link(f"c/l{count}", "."), _file("c/z", _vars(""))]
    members += [_link(f"group_vars/g{i}", f"../c/l{i}") for i in range(0, count, 97)]
    texts, seconds = _timed(*members)
    assert seconds < 2  # about 9 s when links cut short by the limit were resolved again
    assert texts == []
