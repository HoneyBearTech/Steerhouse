"""The merge-limited YAML loader (app.yaml_limits): slow merge-key files and mappings that
merge themselves are refused in milliseconds, ordinary merges load exactly as before, the
limit is per file, and each loader keeps its handling of Ansible's `!vault` tag."""

import time

import pytest
import yaml

from app import ssh_key_preview
from app.scrub import _PlaybookLoader, _VaultText
from app.yaml_limits import MAX_MERGED, BoundedLoader, TooMuchMerging, safe_load


def merge_chain(levels: int = 30, width: int = 5, indent: str = "") -> str:
    """Mappings that merge the one before `width` times: width**levels entries copied."""
    lines = [f"{indent}a0: &a0 {{x: hi}}"]
    for level in range(1, levels + 1):
        refs = ", ".join([f"*a{level - 1}"] * width)
        lines.append(f"{indent}a{level}: &a{level} {{<<: [{refs}], y{level}: v}}")
    return "\n".join(lines) + "\n"


def wide_merges(keys: int = 2000, copies: int = 3000) -> str:
    """One big mapping merged by many others."""
    base = "base: &b {" + ", ".join(f"k{i}: {i}" for i in range(keys)) + "}\n"
    return base + "".join(f"h{i}: {{<<: *b}}\n" for i in range(copies))


# A repository vars file, and a playbook, that the reader refuses.
SLOW_VARS = merge_chain()
SLOW_PLAYBOOK = "- hosts: all\n  vars:\n" + merge_chain(indent="    ") + "  tasks: []\n"
SELF_MERGE = "a: &a {<<: *a, x: 1}\n"


def _refused_quickly(text: str, loader: type[BoundedLoader] = BoundedLoader) -> TooMuchMerging:
    start = time.perf_counter()
    with pytest.raises(TooMuchMerging) as caught:
        safe_load(text, loader)
    assert time.perf_counter() - start < 1  # milliseconds; minutes or more without the limit
    return caught.value


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(merge_chain(), id="merges-of-merges"),
        pytest.param(merge_chain(levels=40, width=2), id="doubling"),
        pytest.param(SLOW_PLAYBOOK, id="playbook"),
        pytest.param(wide_merges(), id="one-big-mapping-many-times"),
    ],
)
def test_slow_merge_files_are_refused_quickly(text: str) -> None:
    refused = _refused_quickly(text)
    assert isinstance(refused, yaml.YAMLError)  # handled wherever YAML errors already are
    assert str(refused) == "too many merged YAML entries"


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(SELF_MERGE, id="directly"),
        pytest.param("a: &a {<<: [{y: 2}, *a]}\n", id="in-a-list"),
        pytest.param("a: &a {b: &b {<<: *a}, <<: *b}\n", id="through-another"),
        pytest.param("a: &a {b: {c: &c {<<: *a}}, <<: *c}\n", id="through-a-nested-one"),
        pytest.param("- &a {<<: {<<: *a}}\n", id="through-an-inline-one"),
    ],
)
def test_a_mapping_that_merges_itself_is_refused(text: str) -> None:
    refused = _refused_quickly(text)
    assert str(refused) == "a YAML mapping merges itself"
    # the SSH key preview's own loader too, which used to recurse until Python gave up
    _refused_quickly(text, ssh_key_preview._PreviewLoader)


def test_the_refusal_quotes_nothing_from_the_file() -> None:
    text = "secret_marker_value: &s {pw: secret_marker_value}\n" + wide_merges(copies=100)
    for case in (text, SELF_MERGE.replace("x: 1", "x: secret_marker_value")):
        refused = _refused_quickly(case, type("Low", (BoundedLoader,), {"max_merged": 10}))
        assert "secret_marker_value" not in str(refused)
        assert getattr(refused, "problem_mark", None) is None


ORDINARY = [
    "base: &base {a: 1, b: 2}\nchild: {<<: *base, b: 3, c: 4}\n",
    "x: &x {a: 1}\ny: &y {a: 2, b: 2}\nz: {<<: [*x, *y], c: 3}\n",  # the first one wins
    "a: &a {k: 1}\nb: &b {<<: *a, l: 2}\nc: {<<: *b, m: 3}\nd: {<<: [*b, *a]}\n",
    "- &d {user: deploy, key: k}\n- {<<: *d, user: other}\n- {<<: *d}\n- *d\n",
    "a: &a {k: [1, 2]}\nb: {<<: *a}\nc: {<<: {inline: yes}, k: 0}\n",
    "a: &a {k: 1}\nb: {<<: *a, <<: {l: 2}}\n",  # two merge keys in one mapping
    "plain: &p [1, 2]\nref: *p\nm: &m {a: 1}\nrefs: [*m, *m, *m]\n",  # aliases without merges
    "e: &e {}\nm: {<<: [*e, *e], a: 1}\n",
    "? !!merge <<\n: {a: 1}\nb: 2\n",
    "= : value\n",  # the value key, which flattening turns into a string
]


@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary_merges_load_exactly_as_before(text: str) -> None:
    assert safe_load(text) == yaml.safe_load(text)
    assert yaml.load(text, Loader=_PlaybookLoader) == yaml.safe_load(text)  # noqa: S506


def test_merge_errors_are_the_same_as_before() -> None:
    for text in ("a: {<<: 1}\n", "a: {<<: [1]}\n", "a: &s [x]\nb: {<<: [*s]}\n"):
        with pytest.raises(yaml.constructor.ConstructorError) as before:
            yaml.safe_load(text)
        with pytest.raises(yaml.constructor.ConstructorError) as now:
            safe_load(text)
        assert str(now.value) == str(before.value)


def _defaults_for(hosts: int, keys: int = 200) -> str:
    defaults = "d: &d {" + ", ".join(f"k{i}: {i}" for i in range(keys)) + "}\n"
    return defaults + "".join(f"h{i}: {{<<: *d, x: {i}}}\n" for i in range(hosts))


def test_the_limit_is_100000_merged_entries() -> None:
    assert MAX_MERGED == 100_000
    loaded = safe_load(_defaults_for(500))  # a 200-key defaults mapping merged by 500 hosts
    assert loaded["h499"] == {**loaded["d"], "x": 499}
    _refused_quickly(_defaults_for(501))


def test_an_empty_mapping_merged_counts_as_one() -> None:
    low = type("Low", (BoundedLoader,), {"max_merged": 10})
    merges = "e: &e {}\nm: {<<: [" + ", ".join(["*e"] * 10) + "]}\n"
    assert safe_load(merges, low)["m"] == {}
    _refused_quickly(merges.replace("[*e", "[*e, *e"), low)


def test_the_limit_applies_per_file() -> None:
    half = _defaults_for(300)  # 60,000 merged entries
    assert safe_load(half) == safe_load(half)  # each file gets the whole limit
    both = half + "".join(f"g{i}: {{<<: *d}}\n" for i in range(300))
    _refused_quickly(both)


def test_a_loader_can_have_a_lower_limit() -> None:
    assert ssh_key_preview._PreviewLoader.max_merged == ssh_key_preview.MAX_MERGED == 10_000
    assert safe_load(_defaults_for(50), ssh_key_preview._PreviewLoader)["h49"]["x"] == 49
    _refused_quickly(_defaults_for(51), ssh_key_preview._PreviewLoader)


VAULTED = "pw: !vault |\n  $ANSIBLE_VAULT;1.1;AES256\n  6162\n"


def test_the_playbook_loaders_keep_reading_vault_values() -> None:
    for loader in (_PlaybookLoader, ssh_key_preview._PreviewLoader):
        value = safe_load(VAULTED, loader)["pw"]
        assert isinstance(value, _VaultText) and value.startswith("$ANSIBLE_VAULT;1.1")


def test_the_plain_loader_refuses_vault_values_as_safe_load_does() -> None:
    # Galaxy requirements, inventory source settings and lint settings never took them.
    with pytest.raises(yaml.constructor.ConstructorError):
        yaml.safe_load(VAULTED)
    with pytest.raises(yaml.constructor.ConstructorError):
        safe_load(VAULTED)
