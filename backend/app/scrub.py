"""Best-effort secret redaction for run output.

Defense-in-depth only: `no_log: true` and Ansible Vault remain the primary
controls. Never import ansible.cli here (blocking-IO crash); ansible.parsing
via app.vault is safe.
"""

import contextlib
import json
import re
from collections.abc import Callable, Iterable
from typing import Any

import yaml

from app.vault import VaultError, decrypt_vault_bytes, decrypt_vault_text
from app.yaml_limits import REFUSED, BoundedLoader, TooMuchMerging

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
            _collect_named_values(v, out, under_secret or is_secret_key(str(k)), seen)
    elif isinstance(obj, list):
        for v in obj:
            _collect_named_values(v, out, under_secret, seen)
    elif under_secret and obj is not None and not isinstance(obj, bool):
        out.add(str(obj))


class _VaultText(str):
    pass


class _PlaybookLoader(BoundedLoader):
    """The merge-limited loader (app.yaml_limits), tolerating Ansible's `!vault` tag."""


_PlaybookLoader.add_constructor(
    "!vault", lambda loader, node: _VaultText(loader.construct_scalar(node))
)


def _collect_vault_texts(obj: Any, out: list[str], seen: set[int] | None = None) -> None:
    # YAML aliases share containers; visiting each once keeps an alias bomb
    # ("billion laughs") linear instead of exponential.
    if seen is None:
        seen = set()
    if isinstance(obj, str):
        if isinstance(obj, _VaultText) or obj.lstrip().startswith(_VAULT_PREFIX):
            out.append(str(obj))
    elif isinstance(obj, (dict, list)):
        if id(obj) in seen:
            return
        seen.add(id(obj))
        for v in obj.values() if isinstance(obj, dict) else obj:
            _collect_vault_texts(v, out, seen)


NESTED = "nested too deeply"


class FileRefused(ValueError):
    """A file secret collection must read is refused: by the YAML merge limit, or nested too
    deeply to read or look through. Its message is safe to show: fixed text and the file's
    name, never anything the file holds."""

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
) -> set[str]:
    """`repo_vars_texts`: (repository path, text) of a git run's variable files (every file
    below a group_vars, host_vars, vars or defaults folder, a role's own included). Their
    values under secret-looking keys count, their vaulted values too, and every value of a
    whole-file vault (its decrypted content read as decode_vars reads a file: Ansible reads
    it whatever its encoding).

    A whole-file vault playbook is decrypted (with the vault password) and read for the limit
    only: what it adds to the secrets stays as it was.

    FileRefused when the playbook or one of those files (a whole-file vault one once decrypted)
    is refused by the YAML merge limit, or is nested too deeply to read or to look through
    here (Python's recursion limit, which aliases can reach in a short file), or a whole-file
    vault's content holds both bytes that aren't UTF-8 and the characters they are read as
    (decode_vars): Ansible may still read it, so treating it as empty would leave its secrets
    unhidden. YAML that can't
    be read at all counts as empty (Ansible can't read it either)."""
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
    playbook = _load_yaml(playbook_text, "the playbook")
    if vault_password and playbook_text.lstrip().startswith(_VAULT_PREFIX):
        # A whole-file vault playbook: Ansible decrypts it and reads that, so that is read with
        # the limit too. Only for the limit: the playbook stays the vaulted string it parses as,
        # so what it adds to the secrets below is as before.
        with contextlib.suppress(VaultError):
            _load_yaml(decrypt_vault_text(playbook_text, vault_password), "the playbook")
    repo_vars: list[tuple[str, Any]] = []
    for path, text in repo_vars_texts:
        if text.lstrip().startswith(_VAULT_PREFIX):
            if vault_password:
                try:
                    plain = decode_vars(decrypt_vault_bytes(text, vault_password))
                except VaultError:
                    continue
                if plain is None:
                    raise FileRefused(path, MIXED)
                data = _load_yaml(plain, path)
                _walk(path, _collect_named_values, data, secrets, under_secret=True)
            continue
        repo_vars.append((path, _load_yaml(text, path)))
    for path, data in repo_vars:
        _walk(path, _collect_named_values, data, secrets)

    if vault_password:
        vaulted: list[str] = []
        _walk("the playbook", _collect_vault_texts, playbook, vaulted)
        _collect_vault_texts(extra_vars, vaulted)
        for hv in host_vars:
            _collect_vault_texts(hv, vaulted)
        for path, data in repo_vars:
            _walk(path, _collect_vault_texts, data, vaulted)
        for text in vaulted:
            with contextlib.suppress(VaultError):
                secrets.add(decrypt_vault_text(text, vault_password))
    return secrets


def _load_yaml(text: str, name: str) -> Any:
    try:
        return yaml.load(text, Loader=_PlaybookLoader)  # noqa: S506 - SafeLoader subclass
    except TooMuchMerging:
        raise FileRefused(name) from None  # never the YAML error: it may quote the file
    except RecursionError:
        raise FileRefused(name, NESTED) from None
    except yaml.YAMLError:  # Ansible can't read it either
        return None


def _walk(name: str, walk: Callable[..., None], data: Any, *args: Any, **kwargs: Any) -> None:
    """Looks through a file's data; aliases can nest it deeper than Python's recursion limit
    in a short file."""
    try:
        walk(data, *args, **kwargs)
    except RecursionError:
        raise FileRefused(name, NESTED) from None


def _variants(secret: str) -> set[str]:
    secret = secret.strip("\r\n")
    variants: set[str] = set()
    # A byte that isn't UTF-8 in a repository's vars file is read as a character of its own
    # (_BAD_BYTES). When such a value reaches the output (module_strict_utf8_response off:
    # otherwise Ansible refuses it), ansible-core 2.21 prints each run of them as one "?"
    # (`\xe2\x82` and `\xff\xfe` alike); one "?" for each byte is hidden too.
    forms = {secret, _BAD_BYTE_RUN.sub("?", secret), _BAD_BYTE_CHAR.sub("?", secret)}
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
