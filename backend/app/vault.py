"""Ansible Vault encrypt/decrypt helpers.

Never import ansible.cli / ansible.cli.vault here — importing them crashes with
"Ansible requires blocking IO on stdin/stdout/stderr" outside a real terminal.
ansible.parsing.vault is safe; the YAML-block formatter is hand-rolled below.
"""

import json
import time
from typing import Any

from ansible import constants as ansible_constants
from ansible.errors import AnsibleError
from ansible.parsing.vault import (
    CIPHER_ALLOWLIST,
    VaultAES256,
    VaultLib,
    VaultSecret,
    is_encrypted,
    match_secrets,
    parse_vaulttext,
    parse_vaulttext_envelope,
)

_YAML_BLOCK_INDENT = 10
VAULT_PREFIX = "$ANSIBLE_VAULT;"
# Ansible's JSON encoding of a vaulted value: {"__ansible_vault": "$ANSIBLE_VAULT;..."}
VAULT_JSON_KEY = "__ansible_vault"
# The vault id of the one password secret collection decrypts with (_lib).
_OUR_VAULT_ID = "default"


class VaultError(Exception):
    pass


class VaultCheckLimit(Exception):
    """Secret collection would need more slow password checks than it may make (VaultChecks).
    Its message is safe to show: fixed text and the limit, never a file's name or a total."""

    def __init__(self, limit: int) -> None:
        super().__init__(
            f"more than {limit} vault password checks would be needed to find this run's"
            " secrets; the limit is the VAULT_CHECK_LIMIT setting"
        )


class PreparationTooSlow(Exception):
    """Finding a run's or check's secrets took longer than its job's preparation may
    (VaultChecks' deadline): the worker would stop waiting for the job. Its message is the
    worker's own reason for that (app.worker.runner)."""

    def __init__(self) -> None:
        super().__init__(JOB_TOO_SLOW)


# Why a run, refresh, check or scan ends when its job isn't ready in time: the API's own
# deadline (PreparationTooSlow) or the worker's wait for the job (app.worker.runner).
JOB_TOO_SLOW = "the job took too long to prepare"
# How long finding a job's secrets may take, from when the job's preparation began: inside the
# 40 s a worker waits for a job (app.worker.runner.JOB_WAIT_SECONDS), leaving time for the
# rest of the preparation (an SSH certificate from the store, after it) and the answer.
PREPARE_SECONDS = 30.0


def clock() -> float:
    """The clock deadlines are kept on (tests replace it)."""
    return time.monotonic()


def deadline_in(seconds: float) -> float:
    return clock() + seconds


class VaultChecks:
    """The slow password checks one secret collection makes, counted before each starts:
    VaultCheckLimit instead of the check past `limit` (None: no limit); and its deadline
    (a clock() value, or None), past which in_time raises PreparationTooSlow.

    A check is Ansible's key derivation (VaultAES256._gen_key_initctr, deliberately slow),
    which VaultLib.decrypt runs for a text that parses as vault text as Ansible parses it,
    with the AES256 cipher, a salt and ciphertext it can read, and the password's id among
    those Ansible tries for the text's vault id (_tried). Each such try counts, even with a
    salt tried before: Ansible keeps the key it worked out for a salt in a cache every request
    shares and any collection clears (forget_keys), so a salt tried before may cost a check
    again; counting never relies on it. One for each collection: never shared between
    requests."""

    def __init__(self, limit: int | None, deadline: float | None = None) -> None:
        self.limit = limit
        self.deadline = deadline
        self.count = 0

    def in_time(self) -> None:
        if self.deadline is not None and clock() > self.deadline:
            raise PreparationTooSlow

    def charge(self, parsed: tuple | None) -> None:
        """Counts the check decrypting a text whose envelope Ansible parses as `parsed`
        (_as_ansible_parses) would make, if any; first, that there is still time."""
        self.in_time()
        if parsed is None:
            return
        b_vaulttext, _version, cipher_name, vault_id = parsed
        if cipher_name not in CIPHER_ALLOWLIST:
            return  # Ansible refuses the cipher before any check
        if not _tried(vault_id):
            return  # nor tries a password whose id doesn't match the text's
        try:
            parse_vaulttext(b_vaulttext)
        except AnsibleError:
            return  # nor checks one whose salt or ciphertext it can't read
        if self.limit is not None and self.count >= self.limit:
            raise VaultCheckLimit(self.limit)
        self.count += 1


def _tried(vault_id: str | None) -> bool:
    """Whether VaultLib.decrypt tries the one password secret collection has (its id
    _OUR_VAULT_ID) on a text with this vault id, as it picks secrets: the text's vault id first,
    then, unless DEFAULT_VAULT_ID_MATCH (ANSIBLE_VAULT_ID_MATCH) is on, every other."""
    matchers = [vault_id] if vault_id else []
    if not ansible_constants.DEFAULT_VAULT_ID_MATCH:
        matchers.extend(v for v in (_OUR_VAULT_ID,) if v != vault_id)
    return bool(match_secrets([(_OUR_VAULT_ID, None)], matchers))


def forget_keys() -> None:
    """Drops every key Ansible keeps from its password checks (VaultAES256._gen_key_initctr is
    functools.cache'd: a new salt adds one for good, so texts with fresh salts would grow this
    process's memory run after run). Only costs time: a key dropped is worked out again."""
    cache_clear = getattr(VaultAES256._gen_key_initctr, "cache_clear", None)
    if cache_clear is not None:  # another ansible-core may not cache it
        cache_clear()


def _lib(password: str) -> tuple[VaultLib, VaultSecret]:
    try:
        secret = VaultSecret(password.encode())
    except UnicodeEncodeError as exc:
        raise VaultError("Vault password is not valid Unicode text") from exc
    return VaultLib(secrets=[(_OUR_VAULT_ID, secret)]), secret


def encrypt_to_vault_envelope(plaintext: str, password: str) -> str:
    vault, secret = _lib(password)
    try:
        return vault.encrypt(plaintext, secret=secret).decode()
    except AnsibleError as exc:
        raise VaultError(str(exc)) from exc
    except UnicodeEncodeError as exc:
        raise VaultError("Plaintext is not valid Unicode text") from exc


def to_json_value(envelope: str, var_name: str | None = None) -> str:
    """Ansible's JSON form of a vaulted value (extra vars, a host's vars): a value, or with a
    name a `"name": {...}` member to paste into an object."""
    value = json.dumps({VAULT_JSON_KEY: envelope})
    return f"{json.dumps(var_name)}: {value}" if var_name else value


def _envelope_text(vaulted_text: str) -> str:
    lines = [line.strip() for line in vaulted_text.strip().splitlines()]
    if lines and "!vault" in lines[0]:
        lines = lines[1:]
    return "\n".join(line for line in lines if line)


def vault_envelope(value: Any) -> str | None:
    """The Ansible Vault envelope a JSON var holds, or None: Ansible's JSON form
    {"__ansible_vault": "$ANSIBLE_VAULT;..."} or a plain `$ANSIBLE_VAULT;...` string (a pasted
    `!vault |` block too). Ansible decrypts the JSON form only where it parses JSON (extra vars)
    and a plain string nowhere, so runs re-encode both (app.jobs, app.inventory_render)."""
    if isinstance(value, dict) and len(value) == 1:
        value = value.get(VAULT_JSON_KEY)
    if not isinstance(value, str):
        return None
    envelope = _envelope_text(value)
    return envelope if envelope.startswith(VAULT_PREFIX) else None


def to_yaml_block(envelope: str, var_name: str | None = None) -> str:
    header = f"{var_name}: !vault |" if var_name else "!vault |"
    indent = " " * _YAML_BLOCK_INDENT
    return "\n".join([header, *(f"{indent}{line}" for line in envelope.splitlines())])


def decrypt_vault_bytes(vaulted_text: str, password: str) -> bytes:
    """The decrypted content as it is, before any decoding (Ansible decodes a vars file's
    with bytes that aren't UTF-8 escaped)."""
    envelope = _envelope_text(vaulted_text)
    vault, _ = _lib(password)
    try:
        return vault.decrypt(envelope.encode())
    except AnsibleError as exc:
        raise VaultError(str(exc)) from exc
    except UnicodeEncodeError as exc:
        raise VaultError("Vault text is not valid Unicode text") from exc


def _as_ansible_parses(b_text: bytes) -> tuple | None:
    """What Ansible's VaultLib.decrypt decrypts of `b_text` (its envelope's parts), or None
    when it doesn't get that far: not vault text, or an envelope it can't parse."""
    if not is_encrypted(b_text):
        return None
    try:
        return parse_vaulttext_envelope(b_text)
    except AnsibleError:
        return None


def _decryptions(
    vaulted_text: str, password: str, every: bool, checks: VaultChecks | None
) -> list[bytes]:
    """The decrypted contents of a vaulted text's two forms: as Ansible gets it from a file
    (the text's bytes, untouched: Ansible reads only ASCII, splits lines on line breaks of
    bytes only and ignores header fields past the fourth), then tidied as the vault page and
    runs' re-encoding read it (_envelope_text), unless that comes to the same envelope. Each
    try costs a deliberately slow password check, so none is made twice. Without `every`,
    the tidied form is tried only when the first fails. Each check is counted in `checks`
    first (VaultCheckLimit past its limit). VaultError, and nothing else, when neither
    decrypts."""
    vault, _ = _lib(password)
    found: list[bytes] = []
    tried: tuple | None = None
    why = "Vault text is not valid vault text"
    for text in (vaulted_text, _envelope_text(vaulted_text)):
        if found and not every:
            break
        try:
            b_text = text.encode("ascii")  # anything else isn't vault text for Ansible
        except UnicodeEncodeError:
            continue
        parsed = _as_ansible_parses(b_text)
        if parsed is not None and parsed == tried:
            continue
        if checks is not None:
            checks.charge(parsed)
        try:
            found.append(vault.decrypt(b_text))
        except (AnsibleError, ValueError, TypeError) as exc:  # a bad padding: ValueError
            why = str(exc)
        tried = parsed
    if not found:
        raise VaultError(why)
    return found


def decrypt_like_ansible(
    vaulted_text: str, password: str, checks: VaultChecks | None = None
) -> bytes:
    """The decrypted content of a vaulted text in a file, for secret collection: as Ansible
    gets it, or tidied when that fails (_decryptions)."""
    return _decryptions(vaulted_text, password, every=False, checks=checks)[0]


def decrypt_every_form(
    vaulted_text: str, password: str, checks: VaultChecks | None = None
) -> list[bytes]:
    """The decrypted content of each form of a vaulted text in extra vars or host vars that
    decrypts, for secret collection (_decryptions): runs hand Ansible the tidied form there
    (vault_envelope), which needn't decrypt to what the text as it is does."""
    return _decryptions(vaulted_text, password, every=True, checks=checks)


def decrypt_vault_text(vaulted_text: str, password: str) -> str:
    try:
        return decrypt_vault_bytes(vaulted_text, password).decode()
    except UnicodeDecodeError as exc:
        raise VaultError("Decrypted content is not valid UTF-8 text") from exc


def is_whole_file_vault(text: str) -> bool:
    """Whether Ansible reads a file holding `text` as a whole-file vault (its DataLoader, with
    is_encrypted): only when it is ASCII and starts with `$ANSIBLE_VAULT` exactly. Any other
    file, one starting with a space or a blank line too, it reads as YAML or JSON."""
    return is_encrypted(text)
