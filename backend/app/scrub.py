"""Best-effort secret redaction for run output.

Defense-in-depth only: `no_log: true` and Ansible Vault remain the primary
controls. Never import ansible.cli here (blocking-IO crash); ansible.parsing
via app.vault is safe.
"""

import copy
import json
import re
from collections.abc import Callable, Iterable
from typing import Any

import yaml

from app.vault import (
    VaultChecks,
    VaultError,
    decrypt_every_form,
    decrypt_like_ansible,
    forget_keys,
    is_whole_file_vault,
    vault_envelope,
)
from app.yaml_limits import REFUSED, BoundedLoader, CBoundedLoader, TooMuchMerging

REDACTED = "[REDACTED]"

_SECRET_TOKENS = {
    "password",
    "passwd",
    "pass",
    "passphrase",
    "secret",
    "secrets",
    "token",
    "tokens",
    "key",
    "credential",
    "credentials",
    "private",
    # Names written as one word, which the split above can't separate.
    "pwd",
    "apikey",
    "authtoken",
    "privatekey",
    "secretkey",
    "passcode",
    "community",
}
# A key ending in one of these names a location/identifier, not the secret itself.
_NON_SECRET_SUFFIXES = {"file", "path", "dir", "id", "name"}
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_KEY_SPLIT = re.compile(r"[_\-\s.]+")

_MIN_SECRET_LEN = 4
_PLAIN_SUBSTRING_LEN = 8
_MIN_LINE_LEN = 8
_VAULT_PREFIX = "$ANSIBLE_VAULT"

# Ansible decodes a vars file that isn't UTF-8 with each such byte (0x80 to 0xFF) escaped as a
# lone surrogate, U+DC80 to U+DCFF (surrogateescape), which the YAML reader here refuses. Here
# each is read as U+10DC80 to U+10DCFF instead (in Supplementary Private Use Area-B, the plane
# no standard or common font assigns, with the surrogate's low bits kept): one character for
# each byte, a different one for each byte value, so keys that differ for Ansible differ here
# too. How Ansible prints them, when they reach the output: _variants.
_BAD_BYTES = {s: s + 0x100000 for s in range(0xDC80, 0xDD00)}
_BAD_BYTE_CHAR = re.compile("[\U0010dc80-\U0010dcff]")
_BAD_BYTE_RUN = re.compile("[\U0010dc80-\U0010dcff]+")
MIXED = "it holds bytes that aren't UTF-8 and the characters U+10DC80 to U+10DCFF they are read as"
VAULTED_MIXED = (
    "a vaulted value in it holds, once decrypted, bytes that aren't UTF-8 and the characters"
    " U+10DC80 to U+10DCFF they are read as"
)
# How Ansible keeps those bytes in a run's structured output (event_data): the lone surrogates
# themselves. Any left there after hiding is sent as "?" (app.worker.client.deliverable).
_AS_SURROGATES = {c: s for s, c in _BAD_BYTES.items()}


def decode_vars(data: bytes) -> str | None:
    """A vars file's bytes as text, read as Ansible reads them but with each byte that isn't
    UTF-8 as its own character in U+10DC80 to U+10DCFF (_BAD_BYTES). None when the file also
    holds one of those characters as UTF-8: the two couldn't be told apart, and keys that
    differ for Ansible could then merge here and leave a value uncollected (in practice
    never: they are private-use characters of the last plane)."""
    text = data.decode("utf-8", errors="surrogateescape")
    read = text.translate(_BAD_BYTES)
    if read != text and _BAD_BYTE_CHAR.search(text):
        return None
    return read


def is_secret_key(name: str) -> bool:
    tokens = [t.lower() for t in _KEY_SPLIT.split(_CAMEL_BOUNDARY.sub("_", name)) if t]
    if not tokens or tokens[-1] in _NON_SECRET_SUFFIXES:
        return False
    return any(t in _SECRET_TOKENS for t in tokens)


def mask_secret_keys(obj: Any, under_secret: bool = False) -> Any:
    if isinstance(obj, dict):
        return {
            k: mask_secret_keys(v, under_secret or is_secret_key(str(k))) for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [mask_secret_keys(v, under_secret) for v in obj]
    if under_secret and obj is not None and not isinstance(obj, bool):
        return REDACTED
    return obj


def mask_for_display(obj: Any) -> Any:
    """Vars as shown to someone who mustn't read secrets: secret-looking keys masked (as
    mask_secret_keys) and any vault-encrypted string masked, whatever its key."""
    if isinstance(obj, dict):
        return {k: mask_for_display(v) for k, v in mask_secret_keys(obj).items()}
    if isinstance(obj, list):
        return [mask_for_display(v) for v in obj]
    if isinstance(obj, str) and obj.lstrip().startswith(_VAULT_PREFIX):
        return REDACTED
    return obj


class _NumberTooBig(Exception):
    """A number too big to turn into text (Python's 4,300-digit limit): a long hex, octal,
    binary or sexagesimal one, which YAML reads whatever its size."""


def _as_text(value: Any) -> str:
    try:
        return str(value)
    except ValueError:
        if isinstance(value, int):
            raise _NumberTooBig from None
        raise


def _collect_named_values(
    obj: Any, out: set[str], under_secret: bool = False, seen: set | None = None
) -> None:
    # Untrusted YAML can share containers through aliases: visiting each once (per secret
    # context) keeps an alias bomb linear.
    if seen is None:
        seen = set()
    if isinstance(obj, (dict, list)):
        if (id(obj), under_secret) in seen:
            return
        seen.add((id(obj), under_secret))
    if isinstance(obj, dict):
        for k, v in obj.items():
            _collect_named_values(v, out, under_secret or is_secret_key(_as_text(k)), seen)
    elif isinstance(obj, list):
        for v in obj:
            _collect_named_values(v, out, under_secret, seen)
    elif under_secret and obj is not None and not isinstance(obj, bool):
        out.add(_as_text(obj))


class _VaultText(str):
    pass


class _PlaybookLoader(BoundedLoader):
    """The merge-limited loader (app.yaml_limits), tolerating Ansible's `!vault` tag."""


_PlaybookLoader.add_constructor(
    "!vault", lambda loader, node: _VaultText(loader.construct_scalar(node))
)


class _UnsafeText(str):
    """A JSON `{"__ansible_unsafe": "..."}`: the text, which Ansible reads as a value it won't
    template. Its own type, as Ansible's (_Untrusted), so it isn't a text to `__ansible_vault`."""


def _json_object(pairs: dict[str, Any]) -> Any:
    """The object hook of Ansible's JSON reader for vars files and playbooks
    (ansible._internal._json._profiles._legacy.Decoder, ansible-core 2.21): its two forms, and
    a TypeError, as Ansible raises, which sends the file to YAML. The first of its keys an
    object has decides, in this order; the object's other entries are dropped. Every other
    `__ansible_type` is refused: the legacy profile allows none."""
    if "__ansible_unsafe" in pairs:
        value = pairs["__ansible_unsafe"]
        if type(value) is not str:  # a subclass (another form) neither
            raise TypeError("__ansible_unsafe is not a str")
        return _UnsafeText(value)
    if "__ansible_vault" in pairs:
        value = pairs["__ansible_vault"]
        if type(value) is not str:
            raise TypeError("__ansible_vault is not a str")
        return _VaultText(value)
    if "__ansible_type" in pairs:
        raise TypeError("__ansible_type is not deserializable")
    return pairs


def _resolved(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    """A node under Ansible's `!unsafe` or `!vault` tag read as it would be untagged, as
    Ansible's AnsibleConstructor._resolve_and_construct_object does."""
    copied = copy.copy(node)  # the node itself may still be read (an alias), untouched
    copied.tag = loader.resolve(type(node), node.value, (True, False))
    return loader.construct_object(copied, deep=True)


def _vault_tag(loader: yaml.SafeLoader, node: yaml.Node) -> _VaultText:
    text = _resolved(loader, node)
    if not isinstance(text, str):
        raise yaml.constructor.ConstructorError(
            None, None, f"the {node.tag!r} tag requires a string value", node.start_mark
        )
    return _VaultText(text)


def _with_ansible_tags(base: type[BoundedLoader]) -> type[BoundedLoader]:
    """`base` (a merge-limited loader, app.yaml_limits) with the tags Ansible's loader
    (AnsibleLoader) reads beyond the safe ones, read as it reads them: `!vault` and
    `!vault-encrypted` (a vaulted text), `!unsafe` (the value), `!!python/dict` and
    `!!python/unicode`. Any other is an error, as for Ansible."""
    loader = type(f"Ansible{base.__name__}", (base,), {})
    loader.add_constructor("!vault", _vault_tag)
    loader.add_constructor("!vault-encrypted", _vault_tag)
    loader.add_constructor("!unsafe", _resolved)
    loader.add_constructor(
        "tag:yaml.org,2002:python/dict", yaml.constructor.SafeConstructor.construct_yaml_map
    )
    loader.add_constructor(
        "tag:yaml.org,2002:python/unicode", yaml.constructor.SafeConstructor.construct_yaml_str
    )
    return loader


# The YAML values secret collection may read for one run or check, in all: each single value
# (a key too), list, key/value map and `*alias` reference, in the playbook, each vars file and
# each whole-file vault's content. Reading costs about 11-14 microseconds a short value (the
# number of values, more than the size, makes reading slow), and a file can hold one every two
# bytes: the byte limits on vars files (app.git_sync) alone let reading take most of the job's
# preparation time (app.vault.PREPARE_SECONDS). About
# one and a half times what the byte limits allow of ordinary content; real repositories hold
# a small fraction of it.
MAX_YAML_VALUES = 250_000


def too_many_values(limit: int) -> str:
    """The reason a file is refused for (FileRefused) when reading it passes `limit`."""
    return f"too many YAML values (more than {limit:,} across the playbook and vars files)"


class _TooManyValues(Exception):
    """Reading passed the collection's YAML value limit (YamlValues). Neither a yaml.YAMLError
    nor a ValueError: those mean a file that isn't YAML or holds a value that can't be read,
    and this one must never count as either."""


class YamlValues:
    """The YAML values one secret collection reads, counted as each is read (_SecretsLoader):
    _TooManyValues as soon as more than `limit` (MAX_YAML_VALUES when None) have been read, so
    reading stops there instead of finishing the file. One for each collection, like its
    app.vault.VaultChecks: never shared between runs, checks or requests."""

    def __init__(self, limit: int | None = None) -> None:
        self.limit = MAX_YAML_VALUES if limit is None else limit
        self.count = 0

    def add(self) -> None:
        self.count += 1
        if self.count > self.limit:
            raise _TooManyValues


# What each value read is to the reader: one of these events (an `*alias` reference too).
_VALUE_EVENTS = (
    yaml.ScalarEvent,
    yaml.SequenceStartEvent,
    yaml.MappingStartEvent,
    yaml.AliasEvent,
)


def _secrets_loader(base: type[BoundedLoader]) -> type[BoundedLoader]:
    """`base` with Ansible's tags (_with_ansible_tags), counting each value it reads on the
    YamlValues it is given (the collection's own): as the Composer takes each value's event,
    before the value is built, so a file stops being read once the count passes the limit.
    Counted in get_event, not in a wrapper of compose_node: that would add a Python frame for
    each level of nesting and lower how deep a file may nest before it is refused."""
    tagged = _with_ansible_tags(base)

    class Counting(tagged):  # type: ignore[valid-type,misc]
        def __init__(self, stream: Any, values: YamlValues) -> None:
            self._yaml_values = values
            super().__init__(stream)

        def get_event(self) -> Any:
            event = super().get_event()
            if isinstance(event, _VALUE_EVENTS):
                self._yaml_values.add()
            return event

    Counting.__name__ = Counting.__qualname__ = f"Counting{tagged.__name__}"
    return Counting


# Secret collection's YAML loader: libyaml's parser, as Ansible's (app.yaml_limits.
# CBoundedLoader; PyYAML's own where PyYAML has no libyaml, as for Ansible), with its tags,
# counting the values it reads (YamlValues).
_SecretsLoader = _secrets_loader(CBoundedLoader)


def _collect_vault_texts(obj: Any, out: list[str], seen: set[int] | None = None) -> None:
    # YAML aliases share containers; visiting each once keeps an alias bomb
    # ("billion laughs") linear instead of exponential.
    if seen is None:
        seen = set()
    if isinstance(obj, str):
        # A plain string too: runs hand Ansible one in extra vars or host vars as a vaulted
        # value when it holds one (app.vault.vault_envelope: a pasted `!vault |` block too).
        if (
            isinstance(obj, _VaultText)
            or obj.lstrip().startswith(_VAULT_PREFIX)
            or vault_envelope(obj) is not None
        ):
            out.append(str(obj))
    elif isinstance(obj, (dict, list, tuple, set, frozenset)):
        if id(obj) in seen:
            return
        seen.add(id(obj))
        # Keys and set members too, and the (key, value) tuples of `!!omap` and `!!pairs`:
        # Ansible decrypts a vaulted text in any of them when it is used.
        for v in [*obj.keys(), *obj.values()] if isinstance(obj, dict) else obj:
            _collect_vault_texts(v, out, seen)


NESTED = "nested too deeply"
# A file that reads as JSON is refused when its lists and mappings sit more than this many
# levels one inside another (the outermost is level 1), before it is read as YAML too.
# json.loads reads thousands of levels, deeper than this module can look through (Python's
# recursion limit), and the YAML reader stops at about 490 from an empty stack, fewer from a
# deep one: below that, this is the limit a JSON file meets, whatever the stack.
MAX_JSON_DEPTH = 400
# A file Ansible's YAML reader refuses while turning a value into a date, number or other type
# (a month 13, a number over Python's 4,300-digit limit), or with a number too big to turn
# into text while looking through it (a long hex, octal or binary one).
UNREADABLE = "a value in it can't be read (a bad date or a number too big, say)"


class FileRefused(ValueError):
    """A file secret collection must read is refused: by the YAML merge limit, by the limit on
    YAML values read (MAX_YAML_VALUES), or nested too deeply to read or look through. Its
    message is safe to show: fixed text and the file's name, never anything the file holds."""

    def __init__(self, name: str, why: str = REFUSED) -> None:
        if len(name) > 200:
            name = f"{name[:60]}…"
        super().__init__(f"{name} can't be read: {why}")


def collect_secrets(
    *,
    ssh_key_pem: str | None,
    vault_password: str | None,
    playbook_text: str,
    extra_vars: dict | None,
    host_vars: Iterable[dict],
    repo_vars_texts: Iterable[tuple[str, str]] = (),
    vault_check_limit: int | None = None,
    deadline: float | None = None,
) -> set[str]:
    """`repo_vars_texts`: (repository path, text) of a git run's variable files (every file
    below a group_vars, host_vars, vars or defaults folder, a role's own included). Their
    values under secret-looking keys count, their vaulted values too, and every value of a
    whole-file vault (its decrypted content read as decode_vars reads a file: Ansible reads
    it whatever its encoding).

    Each file (the playbook, a vars file, a whole-file vault's content) is read as Ansible
    reads it, as JSON and as YAML with libyaml, and what both readings hold counts
    (_readings).

    A file is a whole-file vault only when it starts with `$ANSIBLE_VAULT` exactly, as for
    Ansible (app.vault.is_whole_file_vault); any other is read as YAML or JSON. Vaulted texts
    are decrypted as Ansible decrypts them (app.vault.decrypt_like_ansible), and what they hold
    read as decode_vars reads a file: Ansible keeps each byte that isn't UTF-8 as an escape.
    One that doesn't decrypt is skipped.

    A whole-file vault playbook is decrypted (with the vault password) and read for the limit
    only: what it adds to the secrets stays as it was, but for the vaulted values inside it,
    which Ansible decrypts as any other (those inside a whole-file vault vars file too).

    FileRefused when the playbook or one of those files (a whole-file vault one once decrypted)
    is refused by the YAML merge limit, or is nested too deeply to read or to look through
    here (Python's recursion limit, which aliases can reach in a short file; MAX_JSON_DEPTH
    for one that reads as JSON), or a whole-file vault's content holds both bytes that aren't
    UTF-8 and the characters they are read as (decode_vars): Ansible may still read it, so
    treating it as empty would leave its secrets unhidden; so when a vaulted value's content
    does (VAULTED_MIXED, naming the file, "the playbook", "extra vars" or "host vars"). A file
    that can't be read at all, as JSON or YAML, counts as empty (Ansible can't read it
    either); one whose YAML holds a value that can't be read (a bad date, a number too big:
    UNREADABLE) is refused, naming it.

    Each YAML value read (in the playbook, the vars files and the whole-file vaults' content,
    _readings) is counted on this collection's own YamlValues: FileRefused (too_many_values,
    naming the file being read) as soon as more than MAX_YAML_VALUES have been read, without
    reading on; in a file the YAML reader gives up on (broken YAML, or a file only JSON reads),
    the values it read before giving up. Extra vars and host vars aren't counted (they aren't
    read as YAML here), nor are vaulted values once decrypted (only added to the secrets, not
    read).

    Each slow password check decrypting makes is counted (app.vault.VaultChecks, this
    collection's own): app.vault.VaultCheckLimit when more than `vault_check_limit` would be
    needed (None: no limit). Each vaulted text, and each whole-file vault's text, is decrypted
    once, so one found again costs nothing. app.vault.PreparationTooSlow once `deadline` (an
    app.vault.clock() value; None: none) has passed, checked before each file is read or
    looked through, before each check, and once more when done, so a last step that took it
    past the deadline doesn't go unnoticed. Ansible's kept keys are dropped once done
    (app.vault.forget_keys), whatever the outcome."""
    checks = VaultChecks(vault_check_limit, deadline)
    values = YamlValues()  # this collection's own, as `checks`
    try:
        secrets = _collect_secrets(
            ssh_key_pem=ssh_key_pem,
            vault_password=vault_password,
            playbook_text=playbook_text,
            extra_vars=extra_vars,
            host_vars=host_vars,
            repo_vars_texts=repo_vars_texts,
            checks=checks,
            values=values,
        )
        checks.in_time()  # the last read, walk or check may have taken it past the deadline
        return secrets
    finally:
        forget_keys()


def _collect_secrets(
    *,
    ssh_key_pem: str | None,
    vault_password: str | None,
    playbook_text: str,
    extra_vars: dict | None,
    host_vars: Iterable[dict],
    repo_vars_texts: Iterable[tuple[str, str]],
    checks: VaultChecks,
    values: YamlValues,
) -> set[str]:
    def read(text: str, name: str) -> list[Any]:
        checks.in_time()
        return _readings(text, name, values)

    def look(name: str, walk: Callable[..., None], data: Any, *args: Any, **kwargs: Any) -> None:
        checks.in_time()
        _walk(name, walk, data, *args, **kwargs)

    # Each whole-file vault's text decrypted once: its content, or None when it doesn't
    # decrypt (two files can hold the same text, and each try is a slow password check).
    opened: dict[str, bytes | None] = {}

    def open_whole(text: str) -> bytes | None:
        if text not in opened:
            try:
                opened[text] = decrypt_like_ansible(text, vault_password, checks)
            except VaultError:
                opened[text] = None
        return opened[text]

    secrets: set[str] = set()
    if ssh_key_pem:
        secrets.add(ssh_key_pem.strip())
    if vault_password:
        secrets.add(vault_password)

    host_vars = list(host_vars)
    _collect_named_values(extra_vars, secrets)
    for hv in host_vars:
        _collect_named_values(hv, secrets)

    # Read even without a vault password: only for the limit then.
    playbook = read(playbook_text, "the playbook")
    # (name, readings) of each whole-file vault's decrypted content: Ansible decrypts the
    # vaulted values inside it too.
    decrypted: list[tuple[str, list[Any]]] = []
    if vault_password and is_whole_file_vault(playbook_text):
        # A whole-file vault playbook: Ansible decrypts it and reads that, so that is read with
        # the limit too. Only for the limit: the playbook stays the vaulted string it parses as,
        # so what it adds to the secrets below is as before.
        content = open_whole(playbook_text)
        if content is not None:
            plain = decode_vars(content)
            if plain is None:
                raise FileRefused("the playbook", MIXED)
            decrypted.append(("the playbook", read(plain, "the playbook")))
    repo_vars: list[tuple[str, list[Any]]] = []
    for path, text in repo_vars_texts:
        if is_whole_file_vault(text):
            if vault_password:
                content = open_whole(text)
                if content is None:
                    continue
                plain = decode_vars(content)
                if plain is None:
                    raise FileRefused(path, MIXED)
                readings = read(plain, path)
                for data in readings:
                    look(path, _collect_named_values, data, secrets, under_secret=True)
                decrypted.append((path, readings))
            continue
        repo_vars.append((path, read(text, path)))
    for path, readings in repo_vars:
        for data in readings:
            look(path, _collect_named_values, data, secrets)

    if vault_password:
        # Each vaulted text once (a file read as JSON and as YAML gives the same ones twice,
        # and each try is a deliberately slow password check): where it was first found (the
        # run names that when it refuses the value), and whether a run hands it to Ansible
        # tidied anywhere.
        vaulted: dict[str, tuple[str, bool]] = {}

        def find(name: str, data: Any, tidied: bool = False) -> None:
            found: list[str] = []
            look(name, _collect_vault_texts, data, found)
            for text in found:
                first, anywhere = vaulted.get(text, (name, False))
                vaulted[text] = (first, anywhere or tidied)

        for data in playbook:
            find("the playbook", data)
        # Runs re-encode these tidied (app.jobs, app.inventory_render): each form that
        # decrypts counts.
        find("extra vars", extra_vars, tidied=True)
        for hv in host_vars:
            find("host vars", hv, tidied=True)
        for path, readings in [*repo_vars, *decrypted]:
            for data in readings:
                find(path, data)
        for text, (name, tidied) in vaulted.items():
            try:
                if tidied:
                    contents = decrypt_every_form(text, vault_password, checks)
                else:
                    contents = [decrypt_like_ansible(text, vault_password, checks)]
            except VaultError:
                continue
            for content in contents:
                plain = decode_vars(content)
                if plain is None:
                    raise FileRefused(name, VAULTED_MIXED)
                secrets.add(plain)
    return secrets


_NOT_JSON = object()


def _load_json(text: str, name: str) -> Any:
    """The file read as JSON as Ansible first reads it (ansible.parsing.utils.yaml.from_yaml,
    with its legacy JSON reader: _json_object), or _NOT_JSON when that fails and Ansible goes
    on to YAML. Two failures don't go on: RecursionError (too deep for json.loads: thousands
    of levels) refuses the file, as one too deep to read as YAML is, and MemoryError is
    raised; Ansible goes on to YAML for both, but here a file must never count as empty
    because this process ran short. A file whose lists and mappings nest more than
    MAX_JSON_DEPTH levels is refused too."""
    try:
        data = json.loads(text, object_hook=_json_object)
    except RecursionError:
        raise FileRefused(name, NESTED) from None
    except MemoryError:
        raise
    except Exception:  # noqa: BLE001 - as Ansible: whatever goes wrong, it reads YAML
        return _NOT_JSON
    if _deeper_than(data, MAX_JSON_DEPTH):
        raise FileRefused(name, NESTED)
    return data


def _deeper_than(data: Any, limit: int) -> bool:
    """Whether lists and dicts nest deeper than `limit` in JSON data (no shared containers;
    the outermost is level 1)."""
    stack = [(data, 1)] if isinstance(data, (dict, list)) else []
    while stack:
        value, depth = stack.pop()
        if depth > limit:
            return True
        items = value.values() if isinstance(value, dict) else value
        stack.extend((v, depth + 1) for v in items if isinstance(v, (dict, list)))
    return False


def _load_yaml(text: str, values: YamlValues) -> Any:
    """The file read as YAML as yaml.load reads it (one document), with _SecretsLoader
    counting its values on `values`."""
    loader = _SecretsLoader(text, values)  # type: ignore[call-arg]
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def _readings(text: str, name: str, values: YamlValues) -> list[Any]:
    """Every way Ansible may read a vars file or a playbook: as JSON (_load_json) and as YAML
    with libyaml (_SecretsLoader), each that succeeds; none when neither does (Ansible can't
    read it either). Ansible reads a file as JSON first and as YAML when that fails, but which
    one it takes can't always be known here: its JSON reader gives up where this one doesn't
    (on a lone surrogate while module_strict_utf8_response is on, the default; at a depth its
    stack allows, a few hundred levels), and a playbook can read a vars file other ways (a
    `file` lookup with `from_json`) that show the entries Ansible's JSON forms drop. So a file
    that reads as JSON is read as YAML too, and what both readings hold counts: reading more
    only hides more.

    The YAML reading counts each value it reads on `values` (the collection's own count):
    FileRefused naming this file (too_many_values) as soon as the count passes its limit,
    before the reader's other errors, which would make it a file that isn't YAML or can't be
    read. The values the YAML reader reads before it gives up on a file count too (the time
    was spent all the same), so a broken or JSON-only file that is long enough can reach the
    limit; one it gives up on early counts next to nothing.

    FileRefused when either reader refuses the file (the merge limit, nested too deeply):
    Ansible may still read it one way or the other; and when the YAML reader fails turning a
    value into a date, number or other type (UNREADABLE): Ansible refuses the file then too,
    but a playbook that can't be read must stop the run with a reason naming it, not a
    general error."""
    readings = []
    data = _load_json(text, name)
    if data is not _NOT_JSON:
        readings.append(data)
    try:
        readings.append(_load_yaml(text, values))
    except _TooManyValues:  # first: never a file that isn't YAML, nor an unreadable one
        raise FileRefused(name, too_many_values(values.limit)) from None
    except TooMuchMerging:
        raise FileRefused(name) from None  # never the YAML error: it may quote the file
    except RecursionError:
        raise FileRefused(name, NESTED) from None
    # Not YAML. UnicodeEncodeError: a lone surrogate, which libyaml can't be given (PyYAML
    # encodes the text to UTF-8 for it), nor can Ansible. (A ValueError: before the next.)
    except (yaml.YAMLError, UnicodeEncodeError):
        pass
    except (ValueError, OverflowError, KeyError, IndexError, AttributeError):
        raise FileRefused(name, UNREADABLE) from None  # never the error: it may quote the file
    return readings


def _walk(name: str, walk: Callable[..., None], data: Any, *args: Any, **kwargs: Any) -> None:
    """Looks through a file's data; aliases can nest it deeper than Python's recursion limit
    in a short file, and a hex, octal or binary number can be too big to turn into text
    (_NumberTooBig: Python's 4,300-digit limit)."""
    try:
        walk(data, *args, **kwargs)
    except RecursionError:
        raise FileRefused(name, NESTED) from None
    except _NumberTooBig:
        raise FileRefused(name, UNREADABLE) from None


def _variants(secret: str) -> set[str]:
    secret = secret.strip("\r\n")
    variants: set[str] = set()
    # A byte that isn't UTF-8 in a repository's vars file is read as a character of its own
    # (_BAD_BYTES). When such a value reaches the output (module_strict_utf8_response off:
    # otherwise Ansible refuses it), ansible-core 2.21 prints each run of them as one "?"
    # (`\xe2\x82` and `\xff\xfe` alike); one "?" for each byte is hidden too.
    # In the structured output (event_data) Ansible keeps each as the lone surrogate itself.
    forms = {
        secret,
        _BAD_BYTE_RUN.sub("?", secret),
        _BAD_BYTE_CHAR.sub("?", secret),
        secret.translate(_AS_SURROGATES),
    }
    for form in forms:
        # As written, as JSON escapes it (ASCII-only and not, as Ansible prints non-ASCII
        # text), and as YAML single-quotes it (a quote doubled).
        variants |= {
            form,
            json.dumps(form)[1:-1],
            json.dumps(form, ensure_ascii=False)[1:-1],
            form.replace("'", "''"),
        }
        if "\n" in form:
            for raw in form.splitlines():
                line = raw.strip()
                if len(line) >= _MIN_LINE_LEN:
                    variants.add(line)
                    variants.add(json.dumps(line)[1:-1])
    return {v for v in variants if len(v) >= _MIN_SECRET_LEN}


def _exact_regex(secrets: Iterable[str]) -> re.Pattern[str] | None:
    variants: set[str] = set()
    for secret in secrets:
        variants |= _variants(secret)
    if not variants:
        return None
    parts = []
    for v in sorted(variants, key=len, reverse=True):
        escaped = re.escape(v)
        parts.append(escaped if len(v) >= _PLAIN_SUBSTRING_LEN else rf"(?<!\w){escaped}(?!\w)")
    return re.compile("|".join(parts))


def _keep_prefix(m: re.Match[str]) -> str:
    return m.group("pre") + REDACTED


def _redact_assignment(m: re.Match[str]) -> str:
    value = m.group("val")
    if REDACTED in value:
        return m.group(0)
    quote = value[0] if value[0] in "\"'" else ""
    return m.group("pre") + quote + REDACTED + quote


# (pattern, replacement) — each pattern scopes its own inline flags; a global
# (?i) inside a combined alternation raises re.PatternError.
_PATTERNS: list[tuple[re.Pattern[str], Callable[[re.Match[str]], str] | str]] = [
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?"
            r"(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)"
        ),
        REDACTED,
    ),
    (
        re.compile(
            r"(?P<pre>(?i:\bauthorization\b)\s*[=:]\s*(?i:bearer|basic)\s+)[A-Za-z0-9._~+/=-]+"
        ),
        _keep_prefix,
    ),
    (re.compile(r"(?P<pre>://[^\s/:@]+:)[^\s/@]+(?=@)"), _keep_prefix),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), REDACTED),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), REDACTED),
    (
        re.compile(
            # Also prefixed or suffixed names: DB_PASSWORD=, mysql_root_password:, client_secret:.
            # Not a name ending in a location/identifier part (vault_password_file=), as
            # is_secret_key.
            r"""(?P<pre>(?i:(?<![A-Za-z0-9_-])[A-Za-z0-9_-]*(?:password|passwd|secret|token|"""
            r"""api[_-]?key)(?:[_-](?!(?:file|path|dir|id|name)(?![A-Za-z0-9]))[A-Za-z0-9]+)*"""
            r"""(?![A-Za-z0-9_-]))["']?\s*[=:]\s*)"""
            r"""(?P<val>"[^"\\]*"|'[^'\\]*'|[^\s"',}\\]+)"""
        ),
        _redact_assignment,
    ),
]


class Scrubber:
    def __init__(self, secrets: Iterable[str]) -> None:
        secrets = list(secrets)
        self._exact = _exact_regex(secrets)
        # Numbers stay numbers in structured results (event_data), where the text regex can't
        # reach: a number whose whole value is a secret is replaced.
        self._numbers = {s.strip() for s in secrets if len(s.strip()) >= _MIN_SECRET_LEN}

    def scrub_text(self, text: str) -> str:
        if self._exact is not None:
            text = self._exact.sub(REDACTED, text)
        for pattern, repl in _PATTERNS:
            text = pattern.sub(repl, text)
        return text

    def _scrub_value(self, value: Any, key: str | None = None) -> Any:
        if isinstance(value, str):
            return self.scrub_text(value)
        if isinstance(value, dict):
            return self._scrub_dict(value)
        if isinstance(value, list):
            if (
                key is not None
                and key.endswith("_lines")
                and all(isinstance(i, str) for i in value)
            ):
                joined = "\n".join(value)
                scrubbed = self.scrub_text(joined)
                return value if scrubbed == joined else scrubbed.split("\n")
            return [self._scrub_value(v) for v in value]
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return REDACTED if str(value) in self._numbers else value
        return value

    def _scrub_dict(self, value: dict) -> dict:
        # Keys can carry secrets too (e.g. a with_dict loop keyed by a token).
        # A redacted key gets a "#n" suffix when its new name is taken, so no
        # value is silently overwritten.
        out: dict = {}
        for k, v in value.items():
            new_k = self.scrub_text(k) if isinstance(k, str) else k
            if new_k != k:
                base, n = new_k, 2
                while new_k in out or new_k in value:
                    new_k, n = f"{base}#{n}", n + 1
            out[new_k] = self._scrub_value(v, k if isinstance(k, str) else None)
        return out

    def scrub_event(self, event: dict) -> dict:
        # Fail closed: a scrubbing error must never let the raw event through.
        try:
            return self._scrub_value(event)
        except Exception:  # noqa: BLE001
            return {
                "event": "redaction_error",
                "stdout": "[event withheld: output scrubber failed]",
                "uuid": event.get("uuid") if isinstance(event, dict) else None,
                "counter": event.get("counter") if isinstance(event, dict) else None,
            }


def scrub_exact(data: Any, secrets: Iterable[str]) -> tuple[Any, bool]:
    """`data` with every exact secret (and its variants) redacted in strings and keys, and
    whether anything was. No patterns: inventory data (URLs, assignments in descriptions)
    must stay as it is unless it holds one of the secrets themselves."""
    regex = _exact_regex(secrets)
    changed = False

    def text(value: str) -> str:
        nonlocal changed
        new = regex.sub(REDACTED, value)
        changed = changed or new != value
        return new

    def walk(value: Any) -> Any:
        if isinstance(value, str):
            return text(value)
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, dict):
            out: dict = {}
            for k, v in value.items():
                new_k = text(k) if isinstance(k, str) else k
                base, n = new_k, 2
                while new_k in out:
                    new_k, n = f"{base}#{n}", n + 1
                out[new_k] = walk(v)
            return out
        return value

    if regex is None:
        return data, False
    return walk(data), changed


def build_scrubber(secrets: Iterable[str]) -> Callable[[dict], dict]:
    return Scrubber(secrets).scrub_event
