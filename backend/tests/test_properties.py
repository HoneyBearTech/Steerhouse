"""Property-based tests (Hypothesis) for the code that handles untrusted text:
the output scrubber, the vault helpers, the inventory renderer, the SSH host key parser and
passkey (WebAuthn) responses.

Each property is a plain Hypothesis test so a coverage-guided fuzzer can
reuse it later via `test_x.hypothesis.fuzz_one_input`.
"""

import base64
import contextlib
import datetime as dt
import functools
import json
import math
import re
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from ansible.parsing.yaml.loader import AnsibleLoader
from hypothesis import example, given, settings
from hypothesis import strategies as st

from app import passkeys
from app.host_keys import KEY_TYPES, check_key, host_key_problem, normalise_name, parse_known_hosts
from app.inventory_render import hostname_problem, merge, render, target_hosts
from app.models import User, WebAuthnCredential
from app.scrub import (
    REDACTED,
    UNREADABLE,
    FileRefused,
    Scrubber,
    YamlValues,
    _collect_named_values,
    _collect_vault_texts,
    _PlaybookLoader,
    _readings,
    _VaultText,
    collect_secrets,
)
from app.storable_text import find_unstorable, holds_unstorable
from app.vault import (
    VaultError,
    decrypt_every_form,
    decrypt_like_ansible,
    decrypt_vault_text,
    encrypt_to_vault_envelope,
    to_yaml_block,
)
from app.worker.client import deliverable
from app.yaml_limits import MAX_MERGED
from tests.soft_authenticator import SoftAuthenticator, b64u

# st.text() never yields lone surrogates; JSON parsed by the stdlib can.
any_text = st.text(st.one_of(st.characters(), st.characters(categories=["Cs"])))

# The redaction marker itself can combine with neighbouring text into a new
# occurrence of a secret that contains "[" or "]" (or is part of the marker),
# so the no-leak properties exclude those secrets.
marker_safe = st.text(min_size=8).filter(
    lambda s: "[" not in s and "]" not in s and s.strip("\r\n") not in REDACTED
)

plain_text = st.text()


def json_values(text: st.SearchStrategy[str] = plain_text) -> st.SearchStrategy:
    leaves = st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | text
    return st.recursive(
        leaves,
        lambda c: st.lists(c, max_size=3) | st.dictionaries(text, c, max_size=3),
        max_leaves=12,
    )


def _core(secret: str) -> str:
    return secret.strip("\r\n")


def _strings(obj: object) -> list[str]:
    """Every string in a JSON-like value, dict keys included."""
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [s for k, v in obj.items() for s in [*_strings(k), *_strings(v)]]
    if isinstance(obj, list):
        return [s for v in obj for s in _strings(v)]
    return []


def _same_shape(a: object, b: object) -> bool:
    """Same nesting and entry counts: scrubbing must never drop a value.

    `*_lines` lists are exempt: a secret spanning two lines collapses them.
    """
    if isinstance(a, dict):
        return (
            isinstance(b, dict)
            and len(a) == len(b)
            and all(
                str(k).endswith("_lines") or _same_shape(x, y)
                for (k, x), y in zip(a.items(), b.values(), strict=True)
            )
        )
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same_shape(x, y) for x, y in zip(a, b, strict=True))
    return True


# --- scrubber -----------------------------------------------------------------


@given(st.lists(any_text, max_size=4), any_text)
@example(["\ud800abcdefgh"], "x\ud800abcdefghy")
def test_scrub_text_never_raises(secrets: list[str], text: str) -> None:
    Scrubber(secrets).scrub_text(text)


@given(st.lists(marker_safe, min_size=1, max_size=4), st.lists(st.text(), max_size=5), st.data())
def test_long_secrets_never_survive_scrubbing(
    secrets: list[str], filler: list[str], data: st.DataObject
) -> None:
    parts = list(filler)
    for secret in secrets:
        parts.insert(data.draw(st.integers(0, len(parts))), secret)

    out = Scrubber(secrets).scrub_text("".join(parts))

    for secret in secrets:
        if len(_core(secret)) >= 8:
            assert _core(secret) not in out


@given(
    st.text(st.characters(categories=["L", "N"]), min_size=4, max_size=7),
    st.lists(st.text(), max_size=4),
)
def test_short_secrets_never_survive_as_whole_words(secret: str, others: list[str]) -> None:
    text = " ".join([*others[:2], secret, *others[2:]])

    out = Scrubber([secret]).scrub_text(text)

    assert not re.search(rf"(?<!\w){re.escape(secret)}(?!\w)", out)


@given(st.lists(st.text(), max_size=3), st.text())
def test_scrub_text_is_idempotent(secrets: list[str], text: str) -> None:
    scrubber = Scrubber(secrets)
    once = scrubber.scrub_text(text)
    assert scrubber.scrub_text(once) == once


@st.composite
def events_with_secret(draw: st.DrawFn) -> tuple[str, dict]:
    secret = draw(marker_safe.filter(lambda s: len(_core(s)) >= 8))
    maybe_secret = st.builds(
        lambda pre, post, embed: pre + secret + post if embed else pre + post,
        st.text(max_size=5),
        st.text(max_size=5),
        st.booleans(),
    )
    event = draw(st.dictionaries(maybe_secret, json_values(maybe_secret), max_size=4))
    lines = draw(st.lists(maybe_secret, max_size=4))
    event["event_data"] = {"res": {"stdout_lines": lines, "stdout": "\n".join(lines)}}
    return secret, event


@given(events_with_secret())
@example(
    (
        "tokentokentoken",
        {"res": {"tokentokentoken": 1, "[REDACTED]": 2, "xtokentokentoken": 3, "[REDACTED]#2": 4}},
    )
)
def test_scrub_event_leaks_no_secret_in_keys_or_values_and_drops_nothing(
    case: tuple[str, dict],
) -> None:
    secret, event = case

    out = Scrubber([secret]).scrub_event(event)

    assert out.get("event") != "redaction_error"
    assert not any(_core(secret) in s for s in _strings(out))
    assert _same_shape(event, out)


@given(json_values(any_text))
def test_scrub_event_never_hits_the_fail_closed_path(event: object) -> None:
    out = Scrubber(["hunter2hunter2", "abcd"]).scrub_event({"event_data": event})
    assert out.get("event") != "redaction_error"


@given(json_values(any_text))
def test_a_delivered_event_can_always_be_sent_and_stored_and_other_text_is_kept(
    event: object,
) -> None:
    """Nothing the database can't store is left (no NUL, no lone surrogate), and the shared
    check that refuses requests (app.request_text) agrees on what that is."""
    sent = deliverable({"event_data": event})
    json.dumps(sent, ensure_ascii=False).encode()  # as the worker sends it: strict UTF-8
    assert _same_shape({"event_data": event}, sent)
    assert not holds_unstorable(sent)
    assert find_unstorable(sent, ()) == []
    unstorable = any(re.search("[\x00\ud800-\udfff]", s) for s in _strings(event))
    assert holds_unstorable(event) == unstorable
    assert bool(find_unstorable(event, ())) == unstorable
    if not unstorable:
        assert sent == {"event_data": event}


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("-----BEGIN RSA PRIVATE KEY-----" * 20_000, id="unterminated-keys"),
        pytest.param("://a:" * 100_000, id="url-userinfo-repeat"),
        pytest.param("://a:" + "b" * 500_000, id="url-userinfo-long"),
        pytest.param("ghp_" + "a" * 500_000 + "_", id="github-token-long"),
        pytest.param("password=" * 50_000, id="assignment-repeat"),
        pytest.param("authorization: bearer " * 30_000, id="bearer-repeat"),
        pytest.param("abcd" * 200_000, id="short-secret-run"),
        pytest.param("hunter2hunterabc " * 50_000, id="near-miss-secret"),
    ],
)
def test_scrub_text_stays_fast_on_pathological_input(text: str) -> None:
    scrubber = Scrubber(["hunter2hunter2", "abcd"])
    start = time.perf_counter()
    scrubber.scrub_text(text)
    assert time.perf_counter() - start < 2  # linear today: ~0.03 s each


@given(any_text)
@settings(deadline=None)
def test_collect_secrets_never_raises_on_any_playbook_text(playbook_text: str) -> None:
    # Only FileRefused (the YAML merge limit, or nested too deeply), whose message is fixed: it
    # stops the run.
    with contextlib.suppress(FileRefused):
        collect_secrets(
            ssh_key_pem="k",
            vault_password="pw",
            playbook_text=playbook_text,
            extra_vars=None,
            host_vars=[],
            repo_vars_texts=[("group_vars/all.yml", playbook_text)],
        )


def test_collect_secrets_refuses_a_playbook_nested_too_deeply() -> None:
    # Ansible may still read it, so its secrets can't count as none: the run stops.
    with pytest.raises(FileRefused) as refused:
        collect_secrets(
            ssh_key_pem="k",
            vault_password="pw",
            playbook_text="[" * 5000 + "]" * 5000,
            extra_vars=None,
            host_vars=[],
        )
    assert str(refused.value) == "the playbook can't be read: nested too deeply"


def test_collect_secrets_stays_fast_on_yaml_alias_bomb() -> None:
    # Each level references the previous one 10 times: 10**9 leaves if the
    # walk followed every alias instead of visiting each container once.
    playbook = "a: &a [x, x, x, x, x, x, x, x, x, x]\n"
    for i in range(8):
        prev, cur = chr(97 + i), chr(98 + i)
        playbook += f"{cur}: &{cur} [" + ", ".join([f"*{prev}"] * 10) + "]\n"

    start = time.perf_counter()
    collect_secrets(
        ssh_key_pem="k", vault_password="pw", playbook_text=playbook, extra_vars=None, host_vars=[]
    )
    assert time.perf_counter() - start < 2


@st.composite
def merge_heavy_yaml(draw) -> tuple[str, int]:
    """A file of mappings that merge earlier ones (some many times over, some themselves),
    and how many entries its merges would copy (-1: a mapping merges itself)."""
    sizes: list[int] = []
    lines: list[str] = []
    copied = 0
    for level in range(draw(st.integers(1, 25))):
        refs = draw(st.lists(st.integers(0, level - 1), max_size=6)) if level else []
        own = draw(st.integers(0 if refs else 1, 4))
        entries = [f"l{level}k{i}: v" for i in range(own)]
        if refs:
            entries.insert(0, "<<: [" + ", ".join(f"*m{r}" for r in refs) + "]")
        lines.append(f"m{level}: &m{level} {{{', '.join(entries)}}}")
        copied += sum(max(sizes[r], 1) for r in refs)
        sizes.append(sum(sizes[r] for r in refs) + own)
    if draw(st.booleans()):
        target = draw(st.integers(0, len(lines) - 1))
        lines[target] = lines[target].replace("{", f"{{<<: *m{target}, ", 1)
        copied = -1
    return "\n".join(lines) + "\n", copied


@given(merge_heavy_yaml(), st.booleans())
@settings(deadline=None, max_examples=200)
def test_merge_heavy_yaml_is_refused_quickly_instead_of_hanging(
    case: tuple[str, int], as_vars_file: bool
) -> None:
    text, copied = case
    start = time.perf_counter()
    try:
        collect_secrets(
            ssh_key_pem="k",
            vault_password="pw",
            playbook_text="" if as_vars_file else text,
            extra_vars=None,
            host_vars=[],
            repo_vars_texts=[("vars/m.yml", text)] if as_vars_file else (),
        )
        refused = None
    except FileRefused as exc:
        refused = str(exc)
    assert time.perf_counter() - start < 2  # 6**25 copies without the limit
    name = "vars/m.yml" if as_vars_file else "the playbook"
    if copied == -1 or copied > MAX_MERGED:
        assert refused == f"{name} can't be read: too many YAML merge keys"
    else:
        assert refused is None


# --- vault ----------------------------------------------------------------------

vault_envelopes = st.builds(
    lambda version, extra, body: f"$ANSIBLE_VAULT;{version};AES256{extra}\n{body}",
    st.sampled_from(["1.1", "1.2", "1.0", "2.0", "x"]),
    st.sampled_from(["", ";label", ";a;b"]),
    st.lists(st.text("0123456789abcdef", max_size=80) | st.text(max_size=20), max_size=6).map(
        "\n".join
    ),
)


@given(st.one_of(any_text, vault_envelopes), any_text)
@example("x", "\ud800")
@example("\ud800", "pw")
@settings(deadline=None)
def test_decrypt_raises_only_vault_error(text: str, password: str) -> None:
    with contextlib.suppress(VaultError):
        decrypt_vault_text(text, password)
    with contextlib.suppress(VaultError):
        decrypt_like_ansible(text, password)
    with contextlib.suppress(VaultError):
        decrypt_every_form(text, password)


# A real vaulted text (password "pw"), its first line and its lines' breaks changed: what
# Ansible decrypts, secret collection must too.
_HEADER, _BODY = encrypt_to_vault_envelope("odd-envelope-secret", "pw").split("\n", 1)
_BREAKS = st.sampled_from(["\n", "\r\n", "\r", "\x0c", "\x0b", "\x1c", "\x85", "\u2028", " "])
odd_envelopes = st.builds(
    lambda before, field, first, other, after: (
        before + _HEADER + field + first + _BODY.rstrip("\n").replace("\n", other) + after
    ),
    st.sampled_from(["", " ", "\n", "!vault |\n"]),
    st.text(st.one_of(st.characters(), st.characters(categories=["Cs"])), max_size=8).map(
        lambda t: ";" + t if t else t
    ),
    _BREAKS,
    _BREAKS,
    st.sampled_from(["", "\n", "\n\n", "  \n", "\r\n"]),
)


@given(odd_envelopes, st.sampled_from(["pw", "wrong"]))
@example(_HEADER + ";!vault\n" + _BODY, "pw")
@example(_HEADER + ";a\x0cb\n" + _BODY, "pw")
@settings(max_examples=300, deadline=None)
def test_decrypting_for_secrets_gets_whatever_ansible_decrypts(text: str, password: str) -> None:
    from ansible.errors import AnsibleError
    from ansible.parsing.vault import VaultLib, VaultSecret

    try:
        theirs = VaultLib([("default", VaultSecret(password.encode()))]).decrypt(
            text.encode("ascii")
        )
    except (UnicodeEncodeError, AnsibleError):
        theirs = None
    try:
        ours = decrypt_like_ansible(text, password)
    except VaultError:
        ours = None
    if theirs is not None:
        assert ours == theirs == b"odd-envelope-secret"
    assert ours in (None, b"odd-envelope-secret")
    if password == "wrong":
        assert ours is None


@given(any_text, any_text)
@example("x", "\ud800")
@example("\ud800", "pw")
@settings(max_examples=30, deadline=None)
def test_encrypt_raises_only_vault_error(plaintext: str, password: str) -> None:
    with contextlib.suppress(VaultError):
        encrypt_to_vault_envelope(plaintext, password)


@given(
    st.text(),
    st.text(min_size=1),
    st.none() | st.from_regex(r"[a-z_][a-z0-9_]{0,15}", fullmatch=True),
)
@settings(max_examples=30, deadline=None)
def test_vault_round_trips_and_rejects_tampering(
    plaintext: str, password: str, var_name: str | None
) -> None:
    envelope = encrypt_to_vault_envelope(plaintext, password)
    block = to_yaml_block(envelope, var_name)

    assert decrypt_vault_text(envelope, password) == plaintext
    assert decrypt_vault_text(block, password) == plaintext
    if var_name is not None:
        # The block is also what collect_secrets finds in a playbook.
        loaded = yaml.load(block, Loader=_PlaybookLoader)  # noqa: S506
        assert decrypt_vault_text(loaded[var_name], password) == plaintext

    body = envelope.rstrip()
    tampered = body[:-1] + ("1" if body[-1] == "0" else "0")
    for bad_text, bad_password in [(tampered, password), (envelope, password + "x")]:
        with pytest.raises(VaultError):
            decrypt_vault_text(bad_text, bad_password)


# --- files read for secrets, as Ansible reads them ----------------------------------------


def _plain_value(value):
    """A loaded file's data as plain values, to compare ours with Ansible's: Ansible's tagged
    types (and ours) as their base type, a vaulted value as ("vault", its text), a scalar
    with its type's name (1 and 1.0 differ) and NaN as itself."""
    from ansible.parsing.vault import EncryptedString

    if isinstance(value, EncryptedString):
        return ("vault", value._ciphertext)
    if isinstance(value, _VaultText):
        return ("vault", str(value))
    if isinstance(value, dict):
        return {_plain_value(k): _plain_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain_value(v) for v in value]
    if isinstance(value, tuple):  # an !!omap's pairs
        return ("tuple", *(_plain_value(v) for v in value))
    if isinstance(value, (set, frozenset)):
        return frozenset(_plain_value(v) for v in value)
    if value is None or isinstance(value, (bool, str)):
        return value if not isinstance(value, str) else str(value)
    if isinstance(value, float) and math.isnan(value):
        return ("float", "nan")
    for kind in (dt.datetime, dt.date):
        if isinstance(value, kind):
            return (kind.__name__, value.isoformat())
    for kind in (int, float, bytes):
        if isinstance(value, kind):
            return (kind.__name__, kind(value))
    raise AssertionError(f"unexpected {type(value)!r}")


def _as_collected(value):
    """Ansible's reading of a file in the types secret collection reads: its tags dropped, a
    vaulted value (EncryptedString) as the vaulted text collection finds."""
    from ansible.module_utils._internal._datatag import AnsibleTagHelper
    from ansible.parsing.vault import EncryptedString

    if isinstance(value, EncryptedString):
        return _VaultText(value._ciphertext)
    if isinstance(value, dict):
        return {_as_collected(k): _as_collected(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_as_collected(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_as_collected(v) for v in value)
    if isinstance(value, (set, frozenset)):
        return {_as_collected(v) for v in value}
    if value is None or isinstance(value, bool):
        return value
    for kind in (str, int, float):
        if isinstance(value, kind):
            return kind(value)
    return AnsibleTagHelper.untag(value)


def _taken(readings: list) -> tuple[set[str], set[str]]:
    """What secret collection takes from a file's readings: the values under secret-looking
    keys, and the vaulted texts it decrypts."""
    named: set[str] = set()
    vaulted: list[str] = []
    for data in readings:
        _collect_named_values(data, named)
        _collect_vault_texts(data, vaulted)
    return named, set(vaulted)


def _reads_as_ansible_does(text: str) -> None:
    """What secret collection reads from a file (scrub._readings) against Ansible's own
    loader (from_yaml, which reads vars files and playbooks). When Ansible reads the file,
    everything collection would take from Ansible's reading is taken here too (one of the
    readings here is Ansible's, value for value), so the file never counts as empty; or the
    file is refused (a limit: the run stops). Reading more than Ansible is fine: it only
    hides more."""
    from ansible.parsing.utils.yaml import from_yaml

    try:
        theirs = from_yaml(text)
    except Exception:  # noqa: BLE001 - any error: Ansible can't read the file
        return
    try:
        ours = _readings(text, "f", YamlValues())
    except FileRefused:
        return  # the run stops: never empty
    assert ours, f"Ansible reads {text!r}, which counts as empty here"
    assert _plain_value(theirs) in [_plain_value(data) for data in ours]
    if any(_too_big_for_text(data) for data in ours):
        return  # looking through it may fail turning a number into text: the run stops
    named, vaulted = _taken([_as_collected(theirs)])
    named_here, vaulted_here = _taken(ours)
    assert named <= named_here
    assert vaulted <= vaulted_here


# A small alphabet of what JSON and YAML read specially, so many texts parse.
_SYNTAX = st.lists(
    st.sampled_from(
        [
            *"{}[]:,\"'\t\n -?!&*#|>\\/%@`~.+",
            *"uxnN0123456789abcdeflstruAIy_L P",
            "\r",
            *("\ufeff", "\U0001f600", "\U0010dcff", "\x00", "\x85", "\u2028", "\ud83d", "\ude00"),
            *("__ansible_vault", "__ansible_unsafe", "__ansible_type", "!unsafe ", "!vault "),
            *("NaN", "Infinity", "null", "true", "<<", "---\n", "...\n", "&a ", "*a", "!!str "),
        ]
    ),
    max_size=30,
).map("".join)
_FORM = st.sampled_from(["__ansible_vault", "__ansible_unsafe", "__ansible_type"])


def _json_texts() -> st.SearchStrategy[str]:
    """JSON documents, some holding Ansible's forms, written with tabs, a byte-order mark,
    non-ASCII text or escapes, and trailing text."""
    leaves = st.none() | st.booleans() | st.integers() | st.floats() | _SYNTAX
    forms = st.dictionaries(_FORM, leaves | st.lists(leaves, max_size=2), min_size=1, max_size=2)
    values = st.recursive(
        leaves | forms,
        lambda c: st.lists(c, max_size=3) | st.dictionaries(_SYNTAX | _FORM, c, max_size=3),
        max_leaves=10,
    )
    return st.builds(
        lambda value, indent, ascii_only, before, after: (
            before + json.dumps(value, indent=indent, ensure_ascii=ascii_only) + after
        ),
        values,
        st.sampled_from([None, "\t", 2, " \t", "\t\t"]),
        st.booleans(),
        st.sampled_from(["", "\ufeff", " \t\n", "\ufeff\t"]),
        st.sampled_from(["", "\n", "\t\n", "\n}", " # c\n", "\n---\n", "\n...\n"]),
    )


def _yaml_texts() -> st.SearchStrategy[str]:
    """YAML documents, block or flow, some of their spaces made tabs."""
    values = json_values(_SYNTAX)
    return st.builds(
        lambda value, flow, tabs: functools.reduce(
            lambda text, at: (
                text[:at] + "\t" + text[at + 1 :] if text[at : at + 1] == " " else text
            ),
            tabs,
            yaml.safe_dump(value, default_flow_style=flow, allow_unicode=True),
        ),
        values,
        st.sampled_from([None, True, False]),
        st.lists(st.integers(0, 200), max_size=3),
    )


# Hand-picked: tabs, the byte-order mark, flow mappings, duplicate keys, anchors and merges,
# more than one document, escapes JSON and YAML read differently, Ansible's forms and tags.
_PICKED = [
    '{\n\t"api_token": "x"\n}',
    '\ufeff{\n\t"api_token": "x"\n}',
    "\ufeffa: 1\n",
    "a: {\tb: 1, c: [\t2]}\n",
    "a:\n\tb: 1\n",
    "{a: 1, a: 2}",
    '{"a": 1, "a": 2}',
    "a: 1\na: 2\n",
    "a: &x {b: 1}\nc: *x\n",
    "a: &x 1\nb: &x 2\n",
    "base: &b {k: 1}\nm: {<<: *b, j: 2}\n",
    "---\na: 1\n---\nb: 2\n",
    "---\na: 1\n...\n",
    "a: 1\n...\n---\n",
    '{"a": "\\ud83d\\ude00"}',
    '{"a": "\\ud800"}',
    '"\\ud800"',
    'a: "\\ud83d\\ude00"\n',
    '{"a": "\\u0041\\/\\b\\f"}',
    'a: "\\x41\\N\\_\\L\\P\\e\\0\\ "\n',
    '{"a": "\\x41"}',
    '{"a": NaN, "b": Infinity, "c": -Infinity}',
    "a: NaN\nb: .nan\nc: .inf\nd: -.Inf\n",
    "1e5",
    "[1e5, 1.0e5, 0x1f, 0o17, 017, 1_000, +1, .5]",
    '{"__ansible_vault": "abc", "k": 1}',
    '{"__ansible_unsafe": "u", "__ansible_vault": 1}',
    '{"__ansible_vault": 1}',
    '{"__ansible_unsafe": [1]}',
    '{"__ansible_type": "x"}',
    '{"__ansible_vault": {"__ansible_unsafe": "x"}}',
    '{"__ansible_unsafe": {"__ansible_vault": "x"}}',
    '[{"__ansible_unsafe": "x"}, {"__ansible_vault": "y"}]',
    "a: !unsafe x\nb: !unsafe {c: [1, d]}\nc: !unsafe '1'\n",
    "a: !vault x\nb: !vault-encrypted y\n",
    "a: !vault 12\n",
    "? !vault x\n: 1\n",
    "a: !vault [x]\n",
    "a: !!python/dict {b: 1}\nc: !!python/unicode d\n",
    "a: !!python/str x\n",
    "a: !foo x\n",
    "a: !!set {b, c}\nd: !!omap [{e: 1}]\nf: !!binary aGk=\n",
    "a: 2026-12-01\nb: 2026-12-01 10:00:00\n",
    "%YAML 1.1\n---\na: 1\n",
    "? [a, b]\n: c\n",
    "? {a: 1}\n: c\n",
    "a: \U0010dcff\n",
    '{"a": "\U0010dcff"}',
    "a: \x00\n",
    '{"a": "\x00"}',
    "a: x\x85y\n",
    "a: x\u2028y\n",
    "",
    " \t\n",
    "# only a comment\n",
    "~",
    "null",
    "a: |\n\tb\n",
    "a: 'it''s'\n",
    '{"a": 1}\n{"b": 2}',
    '{"a": 1} # c',
    "[1, 2,]",
    '{"a": 1,}',
    "1" * 30,
    "- " * 50 + "x\n",
    # Ansible's JSON reader stops a few hundred levels deep; it then reads the file as YAML.
    '{"api_token": 12345678901234567890e5, "unused": ' + "[" * 300 + "0" + "]" * 300 + "}",
    # A lone surrogate: Ansible's JSON reader refuses it, PyYAML's own reader doesn't.
    '{"__ansible_unsafe":"ordinary","api_token":"audit-canary-7ca2","unused":"\\ud800"}',
    # Entries beside a form, which Ansible's JSON reader drops.
    '{"x": {"__ansible_unsafe": "y", "db_password": "tokentoken1"}}',
]


@pytest.mark.parametrize("text", _PICKED)
def test_a_picked_file_is_read_as_ansible_reads_it(text: str) -> None:
    _reads_as_ansible_does(text)


@given(st.one_of(_SYNTAX, _json_texts(), _yaml_texts()))
@settings(max_examples=1500, deadline=None)
def test_a_generated_file_is_read_as_ansible_reads_it(text: str) -> None:
    _reads_as_ansible_does(text)


# Values Ansible's YAML reader may fail to turn into a date or a number (a month 13, an hour
# 25, a number past Python's 4,300-digit limit), and numbers it reads that are too big to turn
# into text (hex, octal, binary, sexagesimal), in YAML and JSON-looking files.
_DIGITS = st.integers(4290, 4310)
_ODD_VALUES = st.one_of(
    st.builds(
        "{:04d}-{:02d}-{:02d}".format, st.integers(1, 9999), st.integers(0, 19), st.integers(0, 39)
    ),
    st.builds(
        "2001-01-01 {:02d}:{:02d}:{:02d}".format,
        st.integers(0, 30),
        st.integers(0, 70),
        st.integers(0, 70),
    ),
    _DIGITS.map(lambda n: "1" * n),
    _DIGITS.map(lambda n: "-" + "9" * n),
    st.integers(3500, 3700).map(lambda n: "0x" + "f" * n),
    st.integers(4900, 5200).map(lambda n: "0" + "7" * n),
    st.integers(14000, 15000).map(lambda n: "0b" + "1" * n),
    st.integers(2350, 2450).map(lambda n: "1" + ":30" * n),
)
_ODD_FILES = st.builds(
    lambda shape, key, value: shape.format(key=key, value=value),
    st.sampled_from(
        [
            "{key}: {value}\n",
            '{{"{key}": {value}}}',
            "- {{{key}: [{value}]}}\n",
            "- hosts: all\n  vars:\n    {key}: {value}\n",
            "? {value}\n: {key}\n",
        ]
    ),
    st.sampled_from(["count", "db_password"]),
    _ODD_VALUES,
)


def _too_big_for_text(value) -> bool:
    if isinstance(value, dict):
        return any(_too_big_for_text(v) for v in [*value.keys(), *value.values()])
    if isinstance(value, list):
        return any(_too_big_for_text(v) for v in value)
    if isinstance(value, int) and not isinstance(value, bool):
        try:
            str(value)
        except ValueError:
            return True
    return False


# An integer in YAML's own base-60 form with more parts than scrub._int allows: 2,420 or more
# (the fewest ':' that make one sure to pass 4,300 digits).
_TOO_MANY_BASE_60_PARTS = re.compile(
    rf"[1-9][0-9_]*(?::[0-5]?[0-9]){{{math.ceil(4300 / math.log10(60))},}}"
)


@given(_ODD_FILES)
@example("a: 2001-13-45\n")
@example('{"a": ' + "1" * 4301 + "}")
@example("a: " + "1" * 4300 + "\n")
@settings(max_examples=300, deadline=None)
def test_a_file_is_refused_as_unreadable_only_when_ansible_cant_read_it(text: str) -> None:
    """A file refused because a value can't be read (scrub.UNREADABLE) is one Ansible's own
    loader can't read either, or one holding a base-60 integer with too many parts, refused as
    it is read; or, when only looking through it fails, one holding a number too big to turn
    into text. Ansible's readings are still taken where it reads the file."""
    from ansible.parsing.utils.yaml import from_yaml

    _reads_as_ansible_does(text)
    try:
        from_yaml(text)
    except Exception:  # noqa: BLE001 - any error: Ansible can't read the file
        ansible_reads = False
    else:
        ansible_reads = True
    unreadable = f"f can't be read: {UNREADABLE}"
    try:
        readings = _readings(text, "f", YamlValues())
    except FileRefused as exc:
        refused = str(exc)
    else:
        refused = None
    if refused is not None:
        assert refused == unreadable
        # Ansible reads a base-60 integer with more parts than scrub._int allows, which is
        # refused before it is built; every other file refused here Ansible can't read.
        assert not ansible_reads or _TOO_MANY_BASE_60_PARTS.search(text)
        return
    try:
        collect_secrets(
            ssh_key_pem=None,
            vault_password=None,
            playbook_text="",
            extra_vars=None,
            host_vars=[],
            repo_vars_texts=[("f", text)],
        )
    except FileRefused as exc:
        refused = str(exc)
    if refused is not None:
        assert refused == unreadable
        assert any(_too_big_for_text(data) for data in readings)


def test_files_are_read_as_ansible_reads_them_without_libyaml() -> None:
    """Where PyYAML has no libyaml, Ansible reads YAML with PyYAML's own reader, and so does
    secret collection: the same comparison, in a process where libyaml can't be loaded."""
    code = (
        "import sys\n"
        "sys.modules['yaml._yaml'] = None\n"  # PyYAML's libyaml binding: an ImportError
        "import yaml\n"
        "from ansible.module_utils.common.yaml import HAS_LIBYAML\n"
        "from app.yaml_limits import BoundedLoader, CBoundedLoader\n"
        "assert not yaml.__with_libyaml__ and not HAS_LIBYAML\n"
        "assert CBoundedLoader is BoundedLoader\n"
        "from tests import test_properties as t\n"
        "for text in t._PICKED:\n"
        "    t._reads_as_ansible_does(text)\n"
        "t.test_a_generated_file_is_read_as_ansible_reads_it()\n"
        "t.test_a_file_is_refused_as_unreadable_only_when_ansible_cant_read_it()\n"
    )
    backend = Path(__file__).resolve().parents[1]
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=backend, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr[-3000:]


# --- inventory renderer -----------------------------------------------------------


class _UnsafeAwareLoader(yaml.SafeLoader):
    pass


_UnsafeAwareLoader.add_constructor("!unsafe", lambda loader, node: loader.construct_scalar(node))


def _plain(value):
    """The merged inventory as plain data (Unsafe strings as str)."""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return str(value) if isinstance(value, str) else value


def _expected_tree(graph: dict, target: str | None) -> dict:
    keep = target_hosts(graph, target) if target is not None else None
    block: dict = {}
    if graph["vars"]:
        block["vars"] = _plain(graph["vars"])
    hosts = {h: (_plain(v) or None) for h, v in graph["hosts"].items() if keep is None or h in keep}
    if hosts:
        block["hosts"] = hosts
    children = {}
    for name, group in graph["groups"].items():
        entry: dict = {}
        members = {h: None for h in group["hosts"] if keep is None or h in keep}
        if members:
            entry["hosts"] = members
        if group["children"]:
            entry["children"] = dict.fromkeys(group["children"])
        if group["vars"]:
            entry["vars"] = _plain(group["vars"])
        children[name] = entry or None
    if children:
        block["children"] = children
    return {"all": block or None}


_ANY_NAME = st.text()
_ANY_VALUE = json_values()


@st.composite
def inventories(draw, names=_ANY_NAME, values=_ANY_VALUE):
    """(static data, a source snapshot or None, a target group or None)."""
    host_names = draw(st.lists(names, max_size=4, unique=True))
    static_hosts = {h: draw(st.dictionaries(names, values, max_size=2)) for h in host_names}
    group_names = draw(st.lists(names, max_size=3, unique=True))
    static_groups = {
        g: draw(st.lists(st.sampled_from(host_names), unique=True)) if host_names else []
        for g in group_names
    }
    static = {"hosts": static_hosts, "groups": static_groups}
    snapshot = None
    if draw(st.booleans()):
        source_hosts = {
            h: draw(st.dictionaries(names, values, max_size=2))
            for h in draw(st.lists(names, max_size=4, unique=True))
        }
        source_group_names = draw(st.lists(names, max_size=3, unique=True))
        all_hosts = list(source_hosts)
        snapshot = {
            "vars": draw(st.dictionaries(names, values, max_size=2)),
            "static_hosts": draw(st.lists(st.sampled_from(host_names), unique=True))
            if host_names
            else [],
            "hosts": source_hosts,
            "groups": {
                g: {
                    "hosts": draw(st.lists(st.sampled_from(all_hosts), unique=True))
                    if all_hosts
                    else [],
                    # earlier groups only: no cycles
                    "children": draw(st.lists(st.sampled_from(source_group_names[:i]), unique=True))
                    if i
                    else [],
                    "vars": draw(st.dictionaries(names, values, max_size=2)),
                }
                for i, g in enumerate(source_group_names)
            },
        }
    graph = merge(static, snapshot)
    target = draw(st.none() | st.sampled_from(sorted(graph["groups"]))) if graph["groups"] else None
    return static, snapshot, target


@given(inventories())
def test_rendered_inventory_parses_back_to_exactly_the_merged_inventory(case) -> None:
    """Whatever the names and values (even ones the API refuses), the YAML holds exactly the
    merged inventory: nothing can inject keys or structure, for PyYAML or Ansible's loader."""
    static, snapshot, target = case
    graph = merge(static, snapshot)
    rendered = render(graph, target)
    expected = _expected_tree(graph, target)
    assert yaml.load(rendered, Loader=_UnsafeAwareLoader) == expected  # noqa: S506
    assert _plain(AnsibleLoader(rendered).get_single_data()) == expected


_HOST = st.from_regex(r"[a-z][a-z0-9]{0,6}", fullmatch=True).filter(lambda n: n != "all")
_SCALARS = st.none() | st.booleans() | st.integers() | st.text(max_size=12)


@settings(max_examples=40, deadline=None)
@given(case=inventories(names=_HOST.filter(lambda n: n != "ungrouped"), values=_SCALARS))
def test_ansible_sees_the_merged_inventory_and_never_templates_source_strings(
    case, tmp_path_factory
) -> None:
    from ansible._internal._datatag._tags import TrustedAsTemplate
    from ansible.inventory.manager import InventoryManager
    from ansible.parsing.dataloader import DataLoader

    static, snapshot, target = case
    graph = merge(static, snapshot)
    path = tmp_path_factory.mktemp("inv") / "hosts.yml"
    path.write_text(render(graph, target))
    inventory = InventoryManager(loader=DataLoader(), sources=[str(path)])
    keep = target_hosts(graph, target) if target is not None else set(graph["hosts"])

    assert {h.name for h in inventory.get_hosts()} == keep
    for name, group in graph["groups"].items():
        assert {h.name for h in inventory.groups[name].hosts} == set(group["hosts"]) & keep
    for name in keep:
        seen = inventory.get_host(name).vars
        for key, value in graph["hosts"][name].items():
            assert seen[key] == value
            if not isinstance(value, str):
                continue
            trusted = TrustedAsTemplate.is_tagged_on(seen[key])
            if key in static["hosts"].get(name, {}):
                assert trusted  # a static string stays a template
            elif "{" in value or value.startswith("#jinja2:"):
                assert not trusted  # a source string that could be one never is


@given(st.text(max_size=40) | st.from_regex(r"[a-z0-9.:\[\]%_-]{1,20}", fullmatch=True))
def test_an_accepted_hostname_is_exactly_one_host_to_ansible(name: str) -> None:
    from ansible.plugins.inventory import BaseInventoryPlugin

    if hostname_problem(name) is None:
        assert BaseInventoryPlugin()._expand_hostpattern(name) == ([name], None)


_PATH_PIECES = st.sampled_from(
    ["a", "web", "..", ".", "", "%2e", "-x", "_k", "ö", "a.b", "\x00", " "]
)


@given(
    st.one_of(
        st.text(max_size=120),
        st.lists(_PATH_PIECES, max_size=20).map("/".join),
    )
)
@example("../8/x")
@example("a/../../8")
@example("a//b")
def test_store_references_never_leave_their_project(path: str) -> None:
    """Any reference path is either refused, or read from under the project's own subtree
    with no dot or empty segments (which the store or httpx would collapse)."""
    from app import secret_store
    from app.secret_store import SecretStoreError

    try:
        segments = secret_store.check_path(path)
    except SecretStoreError:
        return
    built = secret_store._api_path("secret", "data", "steerhouse", "7", *segments)
    assert built.startswith("/v1/secret/data/steerhouse/7/")
    assert all(part not in ("", ".", "..") for part in built.split("/")[1:])
    assert "%" not in built  # nothing needed encoding: no way to smuggle a separator


# --- JSON nesting (untrusted inventory output) --------------------------------------


def _depth(value) -> int:
    if isinstance(value, dict):
        return 1 + max((_depth(v) for v in value.values()), default=0)
    if isinstance(value, list):
        return 1 + max((_depth(v) for v in value), default=0)
    return 0


@given(json_values(any_text.filter(lambda t: not any(0xD800 <= ord(c) <= 0xDFFF for c in t))))
def test_the_nesting_scan_agrees_with_the_parsed_depth(value) -> None:
    """A linear scan, before json.loads ever recurses: brackets inside strings and escaped
    quotes never fool it."""
    from app.json_limits import nesting_depth

    for indent in (None, 2):
        assert nesting_depth(json.dumps(value, indent=indent).encode()) == _depth(value)


def _reference_depth(raw: bytes) -> int:
    """JSON's own lexing, one byte at a time: a string opens at a quote, a backslash escapes
    the next byte, and a string that never closes runs to the end."""
    depth = deepest = 0
    in_string = escaped = False
    for byte in raw:
        if in_string:
            if escaped:
                escaped = False
            elif byte == ord("\\"):
                escaped = True
            elif byte == ord('"'):
                in_string = False
        elif byte == ord('"'):
            in_string = True
        elif byte in b"[{":
            depth += 1
            deepest = max(deepest, depth)
        elif byte in b"]}":
            depth -= 1
    return deepest


@given(st.binary().map(lambda b: bytes(b'[]{}"\\ a'[x % 8] for x in b)))
@example(b'"' + b'\\"' * 10 + b"[[")
@example(b'"[\\')
@example(b'["\\"]"[[')
def test_the_nesting_scan_lexes_any_input_like_json(raw: bytes) -> None:
    """Also invalid input, which a worker (or a plugin in its slot) could send."""
    from app.json_limits import nesting_depth

    assert nesting_depth(raw) == _reference_depth(raw)


@pytest.mark.parametrize(
    "raw",
    [
        b'"' + b'\\"' * 1_000_000,  # a string that never closes, full of escaped quotes
        b'"' + b'\\"' * 1_000_000 + b"\\",  # ... ending in a lone backslash
        b'["' + b"a" * 2_000_000,
    ],
    ids=["escaped-quotes", "trailing-backslash", "unterminated"],
)
def test_the_nesting_scan_stays_linear_on_hostile_input(raw: bytes) -> None:
    """2 MB of these took the old scan hours (quadratic, holding the GIL: the API froze)."""
    from app.json_limits import nesting_depth

    started = time.perf_counter()
    nesting_depth(raw)
    assert time.perf_counter() - started < 2


# ------------------------------------------------------------------ SSH host keys

_KEY_TYPES = sorted(KEY_TYPES)


@st.composite
def known_hosts_text(draw) -> str:
    """Lines that look like known_hosts (names, a type, a blob) mixed with anything at all."""
    lines = []
    for _ in range(draw(st.integers(0, 6))):
        if draw(st.booleans()):
            lines.append(draw(any_text))
            continue
        key_type = draw(st.sampled_from([*_KEY_TYPES, "ssh-dss", draw(st.text(max_size=20))]))
        body = draw(st.binary(max_size=80))
        claimed = draw(st.sampled_from([key_type, "ssh-rsa"])).encode()
        blob = base64.b64encode(len(claimed).to_bytes(4, "big") + claimed + body).decode()
        names = draw(st.lists(st.text(max_size=30) | st.sampled_from(["web1", "[h]:2222", "*"]),
                              min_size=1, max_size=3))  # fmt: skip
        marker = draw(st.sampled_from(["", "@cert-authority ", "@revoked ", "|1|"]))
        lines.append(f"{marker}{','.join(names)} {key_type} {blob} {draw(st.text(max_size=10))}")
    return draw(st.sampled_from(["\n", "\r\n"])).join(lines)


@given(known_hosts_text())
@example(f"web1,*,|1|a=|b=,[h]:22 ssh-ed25519 {base64.b64encode(b'x').decode()}")
def test_known_hosts_parsing_keeps_only_plain_names_with_checked_keys(text: str) -> None:
    keys, warnings = parse_known_hosts(text)
    assert all(isinstance(w, str) for w in warnings)
    for key in keys:
        # Exactly one plain name: what a run's known_hosts gets can't match other hosts.
        assert normalise_name(key.name) == key.name
        assert not set(key.name) & set("*?!,| \t@")
        assert check_key(key.key_type, key.key_b64) == key.fingerprint
        assert key.line.split(" ") == [key.name, key.key_type, key.key_b64]
    assert len({(k.name, k.key_type) for k in keys}) == len(keys)


@given(json_values(any_text))
def test_refused_host_key_detection_never_raises_and_keeps_safe_text(data) -> None:
    for message in (data, "Host key verification failed." + str(data)):
        event = {
            "event": "runner_on_unreachable",
            "event_data": {"host": data, "res": {"msg": message}},
        }
        problem = host_key_problem(event)
        if problem is not None:
            for value in (problem["host"], problem["name"] or "", problem["key_type"] or ""):
                assert re.fullmatch(r"[A-Za-z0-9_.:%\[\]@-]*", value)


# ------------------------------------------------------------------ passkeys

_PASSKEY_RP = ("localhost", "http://localhost")
_CHALLENGE = b"c" * 32


@functools.cache
def _passkey_holder() -> tuple[SoftAuthenticator, User]:
    auth = SoftAuthenticator()
    user = User(username="u", password_hash="x", role="viewer")
    user.passkeys.append(
        WebAuthnCredential(
            name="k", credential_id=b64u(auth.cred_id), public_key=b64u(auth._cose()), sign_count=0
        )
    )
    return auth, user


def _signed(credential: dict) -> tuple:
    response = credential.get("response")
    if not isinstance(response, dict):
        return ()
    return tuple(response.get(k) for k in ("clientDataJSON", "authenticatorData", "signature"))


@st.composite
def passkey_assertions(draw) -> tuple[dict, dict]:
    """(a valid assertion for _CHALLENGE, it with one part replaced by anything)."""
    auth, _ = _passkey_holder()
    valid = auth.get({"challenge": b64u(_CHALLENGE), "rpId": "localhost"}, "http://localhost")
    mutated = json.loads(json.dumps(valid))
    junk = json_values(any_text) | st.binary(max_size=200).map(b64u)
    if draw(st.booleans()):
        mutated[draw(st.sampled_from([*valid, "extra"]))] = draw(junk)
    else:
        mutated["response"][draw(st.sampled_from([*valid["response"], "extra"]))] = draw(junk)
    return valid, mutated


@given(passkey_assertions())
@settings(deadline=None)
def test_a_passkey_response_is_accepted_only_with_its_signed_parts_intact(pair) -> None:
    valid, mutated = pair
    _, user = _passkey_holder()
    with patch.object(passkeys, "relying_party", lambda: _PASSKEY_RP):
        passkeys._store_challenge(user, _CHALLENGE, "login")
        try:
            passkeys.verify_assertion(user, mutated, "login")
        except passkeys.PasskeyError:
            return
    assert _signed(mutated) == _signed(valid)
    assert mutated.get("rawId") == valid["rawId"] or mutated.get("id") == valid["id"]


@given(json_values(any_text))
@settings(deadline=None)
def test_a_passkey_registration_raises_only_passkey_error(data) -> None:
    _, user = _passkey_holder()
    with patch.object(passkeys, "relying_party", lambda: _PASSKEY_RP):
        for credential in (data, {"id": "x", "rawId": "x", "type": "public-key", "response": data}):
            if not isinstance(credential, dict):
                continue
            passkeys._store_challenge(user, _CHALLENGE, "register")
            with pytest.raises(passkeys.PasskeyError):
                passkeys.verify_registration(user, credential)
