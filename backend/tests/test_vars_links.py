"""Collecting a git snapshot's vars files through symlinks (app.git_sync.read_vars_texts):
the worker unpacks the snapshot with its links in place and Ansible follows them, so every
file a vars path reaches through links is read for secrets, resolved within the snapshot
only. The snapshots here are built by hand, as tars."""

import itertools
import tarfile
import time

import pytest

from app import git_sync
from app.db import get_sessionmaker
from app.git_sync import (
    _ROOT,
    _VARS_FILE,
    MAX_SYMLINKS,
    VarsRefused,
    VarsTooLarge,
    _folder_state,
    _holds_vars_files,
)
from app.models import GitSnapshot, GitSource
from tests.test_git_runs import _file, _link, _synced, _tar
from tests.test_git_sources import admin, local_git, make_repo  # noqa: F401 - fixtures

KIB = 1024


def _texts(*members) -> list[tuple[str, str]]:
    with tarfile.open(fileobj=_tar(list(members))) as tar:
        return git_sync.read_vars_texts(tar)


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


def test_a_linked_file_is_read_under_the_links_path() -> None:
    assert _texts(
        _file("shared/all.yml", _vars("db_password: one\n")),
        _link("group_vars/all.yml", "../shared/all.yml"),
    ) == [("group_vars/all.yml", "db_password: one\n")]


def test_a_linked_folder_is_read() -> None:
    assert _texts(
        _file("common/main.yml", _vars("a: 1\n")),
        _file("common/deep/more.yml", _vars("b: 2\n")),
        _link("host_vars/web", "../common"),
    ) == [("host_vars/web/main.yml", "a: 1\n"), ("host_vars/web/deep/more.yml", "b: 2\n")]


def test_a_linked_role_gives_its_vars_and_defaults() -> None:
    texts = _texts(
        _file("shared/role/tasks/main.yml", _vars("- debug: {}\n")),
        _file("shared/role/defaults/main.yml", _vars("port: 80\n")),
        _file("shared/role/vars/sub/x.yml", _vars("api_token: t\n")),
        _link("roles/web", "../shared/role"),
    )
    assert texts == [
        ("roles/web/defaults/main.yml", "port: 80\n"),
        ("roles/web/vars/sub/x.yml", "api_token: t\n"),
    ]


def test_a_linked_roles_folder_is_a_link_in_the_middle_of_the_path() -> None:
    assert _texts(
        _file("shared/roles/web/defaults/main.yml", _vars("port: 80\n")),
        _link("roles", "shared/roles"),
    ) == [("roles/web/defaults/main.yml", "port: 80\n")]


def test_linked_vars_files_and_folders() -> None:
    texts = _texts(
        _file("lib/one.yml", _vars("a: 1\n")),
        _file("lib/set/two.yml", _vars("b: 2\n")),
        _file("lib/set/deeper/three.yml", _vars("c: 3\n")),
        _link("vars/one.yml", "../lib/one.yml"),
        _link("playbooks/vars", "../lib/set"),
    )
    # vars/ holds vars files directly in it only, as before
    assert texts == [("vars/one.yml", "a: 1\n"), ("playbooks/vars/two.yml", "b: 2\n")]


def test_links_in_an_inventorys_own_group_and_host_vars() -> None:
    texts = _texts(
        _file("inventory/hosts.ini", _vars("[web]\nweb1\n")),
        _file("shared/web1.yml", _vars("a: 1\n")),
        _file("shared/prod/all.yml", _vars("b: 2\n")),
        _link("inventory/host_vars/web1.yml", "../../shared/web1.yml"),
        _link("inventory/group_vars", "../shared/prod"),
    )
    assert sorted(texts) == [
        ("inventory/group_vars/all.yml", "b: 2\n"),
        ("inventory/host_vars/web1.yml", "a: 1\n"),
    ]


def test_a_chain_of_links() -> None:
    assert _texts(
        _file("real/all.yml", _vars("a: 1\n")),
        *_chain("group_vars/all.yml", 5, "real/all.yml"),
    ) == [("group_vars/all.yml", "a: 1\n")]


def test_a_link_in_the_middle_of_a_target() -> None:
    assert _texts(
        _file("store/v1/all.yml", _vars("a: 1\n")),
        _link("current", "store/v1"),
        _link("group_vars/all.yml", "../current/all.yml"),
    ) == [("group_vars/all.yml", "a: 1\n")]


def test_dotdot_after_a_link_leads_to_its_targets_parent() -> None:
    # As on disk: `a/..` is the parent of a's target (sub), not the root.
    texts = _texts(
        _file("sub/inner/x", _vars("")),
        _file("sub/file.yml", _vars("where: target-parent\n")),
        _file("file.yml", _vars("where: root\n")),
        _link("a", "sub/inner"),
        _link("group_vars/all.yml", "../a/../file.yml"),
    )
    assert texts == [("group_vars/all.yml", "where: target-parent\n")]


def test_regular_files_are_read_as_before() -> None:
    texts = _texts(
        _file("group_vars/all.yml", _vars("a: 1\n")),
        _file("site.yml", _vars("- hosts: all\n")),
        _file("roles/r/defaults/main.yml", _vars("b: 2\n")),
        _file("other/roles/r/defaults/main.yml", _vars("not: read\n")),
        _file("latin1/group_vars/x.yml", b"caf\xe9: 1\n"),  # not UTF-8: skipped
    )
    assert texts == [("group_vars/all.yml", "a: 1\n"), ("roles/r/defaults/main.yml", "b: 2\n")]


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
        _file("docs/notes.yml", _vars("not: vars\n")),
        _link("docs/vars", ""),  # an empty target: nothing, not its own folder
    ) == [("group_vars/all.yml", "a: 1\n")]


def test_a_loop_of_file_links_is_skipped() -> None:
    assert _texts(
        _file("group_vars/all.yml", _vars("a: 1\n")),
        _link("a", "b"),
        _link("b", "a"),
        _link("self", "self"),
        _link("group_vars/loop.yml", "../a"),
        _link("group_vars/self.yml", "../self"),
    ) == [("group_vars/all.yml", "a: 1\n")]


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
    assert texts == [("group_vars/all.yml", "a: 1\n")]


def test_many_links_to_the_same_folders_finish_quickly() -> None:
    # 30 levels of folders, each with 8 links to the next: 8**30 paths to the last one.
    members = [_file("d30/secret.yml", _vars("api_token: deep\n"))]
    for level in range(30):
        members += [_link(f"d{level}/l{i}", f"../d{level + 1}") for i in range(8)]
    members.append(_link("group_vars", "d0"))
    started = time.monotonic()
    texts = _texts(*members)
    assert time.monotonic() - started < 5
    assert texts == [("group_vars" + "/l0" * 30 + "/secret.yml", "api_token: deep\n")]


@pytest.mark.parametrize(
    ("folder_links", "file_links", "read"),
    [
        (0, MAX_SYMLINKS, True),
        (0, MAX_SYMLINKS + 1, False),
        (MAX_SYMLINKS, 0, True),
        (MAX_SYMLINKS + 1, 0, False),
        (20, 20, True),
        (21, 20, False),
        (20, 21, False),
    ],
)
def test_at_most_40_links_on_one_path(folder_links: int, file_links: int, read: bool) -> None:
    """Folder and file links count together, as Linux counts them."""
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
        expected = [("group_vars/d/linked.yml", "a: 1\n")]
    else:
        members.append(_file(f"{folder}/all.yml", _vars("a: 1\n")))
        expected = [("group_vars/d/all.yml", "a: 1\n")]
    assert _texts(*members) == (expected if read else [])


@pytest.mark.parametrize("count", [MAX_SYMLINKS - 1, MAX_SYMLINKS, MAX_SYMLINKS + 1])
def test_links_one_after_another_in_a_target_count_too(count: int) -> None:
    """`../s/s/.../store.yml`, where s -> `.`: each s is one more link on the path."""
    texts = _texts(
        _file("store.yml", _vars("a: 1\n")),
        _link("s", "."),
        _link("group_vars/all.yml", "../" + "s/" * count + "store.yml"),
    )
    assert texts == ([("group_vars/all.yml", "a: 1\n")] if count < MAX_SYMLINKS else [])


def test_a_long_chain_is_read_from_a_link_part_way_down() -> None:
    """A link that is too far for one path still counts on its own from a shorter one."""
    chain = _chain("start", 50, "real/all.yml")
    texts = _texts(
        _file("real/all.yml", _vars("a: 1\n")),
        *chain,
        _link("group_vars/near.yml", "../chain/c45"),
        _link("group_vars/far.yml", "../start"),
    )
    assert texts == [("group_vars/near.yml", "a: 1\n")]


def test_a_linked_file_over_the_size_limit_names_the_links_path() -> None:
    with pytest.raises(VarsTooLarge) as refused:
        _texts(
            _file("shared/big.yml", b"x: " + b"y" * 257 * KIB),
            _link("group_vars/all.yml", "../shared/big.yml"),
        )
    assert str(refused.value) == (
        "group_vars/all.yml is too large to check for secrets (over 256 KiB)"
    )


def test_linked_files_count_toward_the_total() -> None:
    members = [_file(f"shared/p{i:02}.yml", b"x: " + b"y" * 250 * KIB) for i in range(17)]
    links = [_link(f"group_vars/all/p{i:02}.yml", f"../../shared/p{i:02}.yml") for i in range(17)]
    with pytest.raises(VarsTooLarge, match=r"variable files are too large .*over 4 MiB"):
        _texts(*members, *links)
    # One file reached 17 times counts once.
    same = [_link(f"group_vars/all/p{i:02}.yml", "../../shared/p00.yml") for i in range(17)]
    assert len(_texts(members[0], *same)) == 1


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
    with pytest.raises(VarsRefused, match=r"^symlink group_vars/all\.yml points outside"):
        _texts(
            _link("z/z/up", "../../.."),  # reached later on its own
            _link("group_vars/all.yml", "../z/z/up/x.yml"),
        )


@pytest.mark.parametrize(
    "members",
    [
        [_file("a/../group_vars/all.yml")],
        [_link("group_vars", "shared"), _file("group_vars/all.yml")],
        [_file("group_vars"), _file("group_vars/all.yml")],
        [_file("group_vars/all.yml"), _link("group_vars/all.yml", "x")],
    ],
    ids=["dotdot", "inside-a-link", "inside-a-file", "stored-twice"],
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


def test_the_walk_matches_vars_paths_as_before() -> None:
    """The folder states agree with _VARS_FILE on every path over these names."""
    names = ["roles", "vars", "defaults", "group_vars", "host_vars", "x"]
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
        ("group_vars/all.yml", "db_password: sub-secret\n"),
        ("host_vars/web/web.yml", "api_token: host-secret\n"),
    ]
