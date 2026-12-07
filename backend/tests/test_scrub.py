import json
import math
import re
import sys
import time

import pytest
import yaml

from app import scrub, yaml_limits
from app.scrub import (
    MAX_JSON_DEPTH,
    REDACTED,
    FileRefused,
    Scrubber,
    YamlValues,
    _load_yaml,
    _readings,
    _secrets_loader,
    build_scrubber,
    collect_secrets,
    decode_vars,
    is_secret_key,
    mask_secret_keys,
)
from app.vault import encrypt_to_vault_envelope, to_yaml_block
from app.worker.client import deliverable
from app.yaml_limits import BoundedLoader


@pytest.mark.parametrize(
    "name",
    [
        "password",
        "db_password",
        "ansible_password",
        "ansible_become_pass",
        "ansible_ssh_pass",
        "api_key",
        "apiKey",
        "client-secret",
        "auth_token",
        "private_key",
        "credentials",
        # One-word names.
        "pwd",
        "MYSQL_PWD",
        "apikey",
        "authtoken",
        "privatekey",
        "aws_secretkey",
        "passcode",
        "snmp_community",
    ],
)
def test_is_secret_key_true(name: str) -> None:
    assert is_secret_key(name)


@pytest.mark.parametrize(
    "name",
    [
        "keyboard_layout",
        "bypass_cache",
        "monkey",
        "hostname",
        "marker_path",
        "ssh_key_file",
        "ansible_ssh_private_key_file",
        "key_id",
        "token_name",
        "community_name",
        "pwd_file",
        "",
    ],
)
def test_is_secret_key_false(name: str) -> None:
    assert not is_secret_key(name)


def test_mask_secret_keys_masks_leaves_under_secret_keys_only() -> None:
    masked = mask_secret_keys(
        {
            "db_password": "hunter2hunter2",
            "nested": {"api_key": ["a-long-key-1", "a-long-key-2"], "region": "us-east-1"},
            "greeting": "hello",
            "secret_flag": True,
            "count": 5,
            "empty_token": None,
            "ssh_key_path": "/home/u/.ssh/id",
        }
    )
    assert masked == {
        "db_password": REDACTED,
        "nested": {"api_key": [REDACTED, REDACTED], "region": "us-east-1"},
        "greeting": "hello",
        "secret_flag": True,
        "count": 5,
        "empty_token": None,
        "ssh_key_path": "/home/u/.ssh/id",
    }


def test_exact_secret_is_redacted() -> None:
    scrubber = Scrubber({"correct-horse-battery"})
    assert scrubber.scrub_text("pw is correct-horse-battery ok") == f"pw is {REDACTED} ok"


def test_longest_secret_wins_over_overlapping_shorter_one() -> None:
    scrubber = Scrubber({"hunter2hunter2", "hunter2h"})
    assert scrubber.scrub_text("x hunter2hunter2 y") == f"x {REDACTED} y"


def test_multiline_secret_lines_are_redacted_individually() -> None:
    scrubber = Scrubber({"first-line-secret\nsecond-line-secret"})
    out = scrubber.scrub_text("only second-line-secret leaked here")
    assert "second-line-secret" not in out
    assert REDACTED in out


def test_json_escaped_form_is_redacted() -> None:
    secret = 'pa"ss\nword-long'
    scrubber = Scrubber({secret})
    escaped = json.dumps(secret)[1:-1]
    assert secret not in scrubber.scrub_text(f"raw: {secret}")
    assert escaped not in scrubber.scrub_text(f"json: {escaped}")


def test_non_ascii_json_form_is_redacted() -> None:
    # Ansible prints JSON without escaping non-ASCII text, but still escapes quotes.
    secret = 'pässwörd"with-quote'
    printed = json.dumps({"msg": secret}, ensure_ascii=False)
    assert secret.split('"')[0] in printed and json.dumps(secret)[1:-1] not in printed
    out = Scrubber({secret}).scrub_text(printed)
    assert out == json.dumps({"msg": REDACTED})


def test_a_byte_that_isnt_utf8_is_redacted_as_ansible_prints_it() -> None:
    """Read from a vars file as a character of its own (decode_vars); Ansible, when it lets
    the byte through (module_strict_utf8_response off), prints it as "?"."""
    secret = decode_vars(b"bad-byte-secret\xfftail-9q")
    assert secret == "bad-byte-secret\U0010dcfftail-9q"
    scrubber = Scrubber({secret})
    assert scrubber.scrub_text('"msg": "shown bad-byte-secret?tail-9q"') == (
        f'"msg": "shown {REDACTED}"'
    )
    assert scrubber.scrub_text(f"shown {secret}") == f"shown {REDACTED}"


@pytest.mark.parametrize("bad", [b"\xe2\x82", b"\xff\xfe", b"\x80\x80\x80"])
def test_a_run_of_bad_bytes_is_redacted_as_one_question_mark_or_one_for_each(bad) -> None:
    """ansible-core 2.21 prints a run of them as one "?" (checked with real runs)."""
    secret = decode_vars(b"cut-secret" + bad + b"tail-4f")
    assert Scrubber({secret}).scrub_text("shown cut-secret?tail-4f") == f"shown {REDACTED}"
    each = "?" * len(bad)
    assert Scrubber({secret}).scrub_text(f"shown cut-secret{each}tail-4f") == f"shown {REDACTED}"


def test_a_byte_that_isnt_utf8_is_redacted_as_ansible_keeps_it_in_event_data() -> None:
    """In a task's result (event_data) Ansible keeps the byte as a lone surrogate."""
    secret = decode_vars(b"kept-byte-secret\xff\xfetail-5c")
    event = {"event_data": {"res": {"msg": "shown kept-byte-secret\udcff\udcfetail-5c"}}}
    assert build_scrubber({secret})(event) == {"event_data": {"res": {"msg": f"shown {REDACTED}"}}}
    escaped = json.dumps("kept-byte-secret\udcff\udcfetail-5c")[1:-1]
    assert Scrubber({secret}).scrub_text(f"shown {escaped}") == f"shown {REDACTED}"


def test_yaml_single_quoted_form_is_redacted() -> None:
    secret = "it's: a-long-secret"  # ": " makes YAML quote it
    printed = yaml.safe_dump({"msg": secret}).strip()
    assert printed == "msg: 'it''s: a-long-secret'"
    assert Scrubber({secret}).scrub_text(printed) == f"msg: '{REDACTED}'"


def test_short_secrets_do_not_shred_output() -> None:
    scrubber = Scrubber({"abc", "yes"})
    text = "abc yes abcdef yesterday"
    assert scrubber.scrub_text(text) == text


def test_four_to_seven_char_secrets_only_match_whole_words() -> None:
    scrubber = Scrubber({"abcd"})
    assert scrubber.scrub_text("abcd abcde xabcd (abcd)") == f"{REDACTED} abcde xabcd ({REDACTED})"


def test_eight_plus_char_secret_matches_inside_words() -> None:
    scrubber = Scrubber({"12345678"})
    assert scrubber.scrub_text("id=x12345678y") == f"id=x{REDACTED}y"


def test_event_structure_is_preserved_and_all_string_fields_scrubbed() -> None:
    scrub = build_scrubber({"super-secret-value"})
    event = {
        "uuid": "u1",
        "counter": 7,
        "event": "runner_on_ok",
        "stdout": "ok => super-secret-value",
        "event_data": {
            "task": "t",
            "res": {
                "changed": False,
                "msg": "super-secret-value here",
                "cmd": ["echo", "super-secret-value"],
                "stdout_lines": ["fine", "super-secret-value"],
            },
        },
    }
    out = scrub(event)
    assert "super-secret-value" not in json.dumps(out)
    assert out["uuid"] == "u1" and out["counter"] == 7 and out["event"] == "runner_on_ok"
    assert out["event_data"]["res"]["changed"] is False
    assert out["event_data"]["res"]["stdout_lines"][0] == "fine"
    assert event["stdout"] == "ok => super-secret-value"  # input not mutated


def test_numbers_that_are_secrets_are_replaced_in_structured_events() -> None:
    # A numeric secret stays a number in a task's result, where text matching can't see it.
    scrub = build_scrubber({"20251231", "4711.5", " 98765 "})
    event = {
        "counter": 3,
        "event_data": {
            "res": {"pin": 20251231, "ratio": 4711.5, "code": 98765, "rc": 0, "port": 2025},
            "items": [20251231, 7],
            "changed": True,
        },
    }
    out = scrub(event)
    assert out == {
        "counter": 3,
        "event_data": {
            "res": {"pin": REDACTED, "ratio": REDACTED, "code": REDACTED, "rc": 0, "port": 2025},
            "items": [REDACTED, 7],
            "changed": True,
        },
    }


def test_short_numbers_and_booleans_are_never_replaced() -> None:
    scrub = build_scrubber({"123", "1", "True"})
    event = {"res": {"a": 123, "b": 1, "c": True}}
    assert scrub(event) == event


def test_secret_dict_keys_are_redacted_without_dropping_values() -> None:
    scrub = build_scrubber({"tokentokentoken"})
    out = scrub({"res": {"tokentokentoken": 1, "[REDACTED]": 2, "other": 3, "[REDACTED]#2": 4}})
    assert out == {"res": {"[REDACTED]#3": 1, "[REDACTED]": 2, "other": 3, "[REDACTED]#2": 4}}


def test_secret_split_across_stdout_lines_is_caught() -> None:
    scrub = build_scrubber({"first-line-secret\nsecond-line-secret"})
    out = scrub({"res": {"stdout_lines": ["first-line-secret", "second-line-secret"]}})
    assert "first-line-secret" not in json.dumps(out)
    assert "second-line-secret" not in json.dumps(out)


def test_untouched_lists_are_left_alone() -> None:
    scrub = build_scrubber({"super-secret-value"})
    event = {"res": {"stdout_lines": ["a", "b"], "items": [1, 2, "c"]}}
    assert scrub(event) == event


@pytest.mark.parametrize(
    ("text", "leaked"),
    [
        (
            (
                "-----BEGIN RSA PRIVATE KEY-----\nMIIEfakefakefake\nabcdefghij\n"
                "-----END RSA PRIVATE KEY-----"
            ),
            "MIIEfakefakefake",
        ),
        ("-----BEGIN OPENSSH PRIVATE KEY-----\ntruncatedbody", "truncatedbody"),
        ("Authorization: Bearer abcDEF123.tok-en_x", "abcDEF123"),
        ("authorization=basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
        ("fetching https://deploy:s3cr3tpw@example.com/repo.git", "s3cr3tpw"),
        ("key AKIAABCDEFGHIJKLMNOP found", "AKIAABCDEFGHIJKLMNOP"),
        ("tok ghp_abcdefghijklmnopqrstuvwxyz0123 x", "ghp_abcdefghijklmnopqrstuvwxyz0123"),
        ("connect password=hunter2 now", "hunter2"),
        ('{"password": "hunter2 spaced"}', "hunter2"),
        ("API_KEY: abc123def", "abc123def"),
        ("secret='quoted value'", "quoted value"),
        # Prefixed and suffixed names.
        ("export DB_PASSWORD=hunter2 &&", "hunter2"),
        ("PGPASSWORD=pgpw123 psql", "pgpw123"),
        ("mysql_root_password: rootpw99", "rootpw99"),
        ('"client_secret": "cs-123abc"', "cs-123abc"),
        ("github-token=abc-xyz-123", "abc-xyz-123"),
        ("X_API_KEY_VALUE: k3yk3y", "k3yk3y"),
    ],
)
def test_patterns_catch_unknown_secrets(text: str, leaked: str) -> None:
    out = Scrubber(set()).scrub_text(text)
    assert leaked not in out
    assert REDACTED in out


def test_assignment_pattern_keeps_key_and_quotes() -> None:
    scrubber = Scrubber(set())
    assert scrubber.scrub_text("password=hunter2 next") == f"password={REDACTED} next"
    assert scrubber.scrub_text('"token": "abc123"') == f'"token": "{REDACTED}"'


@pytest.mark.parametrize(
    "text",
    [
        "tokens: 5",
        "keyboard_layout: us",
        "the passwords are stored elsewhere",
        "TASK [Gather facts] ***",
        "ok: [host] => changed=false",
        "$ANSIBLE_VAULT;1.1;AES256\n6162636465666768",
        "https://example.com/path",
        "user@example.com",
        # Names of where a secret lives, not the secret itself.
        "vault_password_file=/etc/ansible/vault.txt",
        "client_secret_path: /run/secrets/client",
        "token_name: deploy-bot",
        "api_key_id: 42",
        "max_tokens: 1000",
    ],
)
def test_patterns_leave_benign_text_alone(text: str) -> None:
    assert Scrubber(set()).scrub_text(text) == text


def test_already_redacted_assignment_is_not_double_processed() -> None:
    scrubber = Scrubber({"hunter2hunter2"})
    assert scrubber.scrub_text("password=hunter2hunter2") == f"password={REDACTED}"


def test_scrubber_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    scrubber = Scrubber({"super-secret-value"})

    def boom(*_args, **_kwargs):
        raise RuntimeError("scrubber broke")

    monkeypatch.setattr(scrubber, "_scrub_value", boom)
    out = scrubber.scrub_event({"uuid": "u9", "counter": 3, "stdout": "super-secret-value"})

    assert out["event"] == "redaction_error"
    assert out["uuid"] == "u9" and out["counter"] == 3
    assert "super-secret-value" not in json.dumps(out)


def test_no_secrets_is_a_passthrough_for_plain_events() -> None:
    event = {"event": "playbook_on_start", "stdout": "PLAY [all] ***", "counter": 1}
    assert build_scrubber(set())(event) == event


def test_collect_secrets_gathers_all_sources() -> None:
    vault_password = "vault-pw-for-test"
    block = to_yaml_block(
        encrypt_to_vault_envelope("playbook-vaulted-plaintext", vault_password), "vaulted"
    )
    playbook = "- hosts: all\n  vars:\n" + "\n".join("    " + line for line in block.splitlines())
    playbook += "\n  tasks: []\n"
    envelope = encrypt_to_vault_envelope("extra-vars-vaulted-plaintext", vault_password)

    secrets = collect_secrets(
        ssh_key_pem="-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----\n",
        vault_password=vault_password,
        playbook_text=playbook,
        extra_vars={
            "db_password": "extra-var-password",
            "nested": {"api_key": ["k-one-long", 12345678]},
            "sealed": envelope,
            "harmless": "not-a-secret-value",
            "flag_token": True,
        },
        host_vars=[{"ansible_password": "host-var-password", "marker_path": "/tmp/m"}],
    )

    assert vault_password in secrets
    assert "playbook-vaulted-plaintext" in secrets
    assert "extra-vars-vaulted-plaintext" in secrets
    assert "extra-var-password" in secrets
    assert "k-one-long" in secrets and "12345678" in secrets
    assert "host-var-password" in secrets
    assert any(s.startswith("-----BEGIN OPENSSH PRIVATE KEY-----") for s in secrets)
    assert "not-a-secret-value" not in secrets
    assert "/tmp/m" not in secrets
    assert "True" not in secrets


def test_collect_secrets_tolerates_bad_playbook_and_wrong_vault_password() -> None:
    envelope = encrypt_to_vault_envelope("whatever-plaintext", "right-password")
    secrets = collect_secrets(
        ssh_key_pem="key",
        vault_password="wrong-password",
        playbook_text="{ this: is: not: valid yaml",
        extra_vars={"sealed": envelope},
        host_vars=[],
    )
    assert "whatever-plaintext" not in secrets
    assert "wrong-password" in secrets


def test_collect_secrets_refuses_files_past_the_yaml_merge_limit() -> None:
    from tests.test_yaml_limits import SELF_MERGE, SLOW_PLAYBOOK, SLOW_VARS

    def collect(playbook: str = "", vars_files=(), vault_password=None) -> set[str]:
        return collect_secrets(
            ssh_key_pem=None,
            vault_password=vault_password,
            playbook_text=playbook,
            extra_vars=None,
            host_vars=[],
            repo_vars_texts=vars_files,
        )

    for playbook in (SLOW_PLAYBOOK, SELF_MERGE):  # with and without a vault password
        for password in (None, "pw"):
            with pytest.raises(FileRefused) as refused:
                collect(playbook, vault_password=password)
            assert str(refused.value) == "the playbook can't be read: too many YAML merge keys"
    with pytest.raises(FileRefused) as refused:
        collect(vars_files=[("group_vars/all.yml", "a: 1\n"), ("vars/slow.yml", SLOW_VARS)])
    assert str(refused.value) == "vars/slow.yml can't be read: too many YAML merge keys"

    whole = encrypt_to_vault_envelope("db_password: sealed-secret-77aa\n" + SLOW_VARS, "pw")
    with pytest.raises(FileRefused) as refused:
        collect(vars_files=[("group_vars/all/vault.yml", whole)], vault_password="pw")
    assert str(refused.value) == "group_vars/all/vault.yml can't be read: too many YAML merge keys"
    assert refused.value.__cause__ is None and refused.value.__suppress_context__

    long_path = "roles/" + "x" * 300 + "/vars/main.yml"
    with pytest.raises(FileRefused) as refused:
        collect(vars_files=[(long_path, SLOW_VARS)])
    assert str(refused.value) == f"{long_path[:60]}… can't be read: too many YAML merge keys"

    # Ordinary broken YAML still counts as empty, and the rest is still collected.
    secrets = collect(
        "{ broken: [", [("group_vars/all.yml", "x: [\n"), ("vars/ok.yml", "api_token: tok-123\n")]
    )
    assert secrets == {"tok-123"}


def test_collect_secrets_reads_a_whole_file_vault_playbook_with_the_limit() -> None:
    from tests.test_yaml_limits import SLOW_PLAYBOOK

    def collect(playbook: str, vault_password: str | None = "pw") -> set[str]:
        return collect_secrets(
            ssh_key_pem=None,
            vault_password=vault_password,
            playbook_text=playbook,
            extra_vars=None,
            host_vars=[],
        )

    plain = "- hosts: all\n  vars:\n    greeting: hello-vaulted-world\n  tasks: []\n"
    vaulted = encrypt_to_vault_envelope(plain, "pw")
    # What is hidden is as before this check: nothing from the playbook (the string it parses
    # as, its lines folded, doesn't decrypt), so neither its text nor its values.
    assert collect(vaulted) == {"pw"}
    assert collect(vaulted, vault_password="wrong") == {"wrong"}  # can't decrypt: as before
    assert collect(vaulted, vault_password=None) == set()  # nothing to decrypt with

    sealed = encrypt_to_vault_envelope(
        "- hosts: all\n  vars:\n    m: secret-marker-42\n" + SLOW_PLAYBOOK, "pw"
    )
    with pytest.raises(FileRefused) as refused:
        collect(sealed)
    assert str(refused.value) == "the playbook can't be read: too many YAML merge keys"
    assert collect(sealed, vault_password=None) == set()  # Ansible can't read it either


def _collect_from_deep_in_the_stack(frames: int = 300, **kwargs) -> set[str]:
    """collect_secrets as build_job calls it: with part of the stack already in use."""
    if frames:
        return _collect_from_deep_in_the_stack(frames - 1, **kwargs)
    return collect_secrets(
        ssh_key_pem=None, extra_vars=None, host_vars=[], **{"vault_password": None, **kwargs}
    )


def _merge_chain_file(links: int, own: str) -> str:
    """Mappings that each merge the one before, merged at the end: a long chain, not a wide
    one."""
    lines = ["a0: &a0 {}"]
    lines += [f"a{i}: &a{i} {{<<: *a{i - 1}{own}}}" for i in range(1, links + 1)]
    lines += [f"<<: *a{links}", "api_token: synthetic-example-token"]
    return "\n".join(lines) + "\n"


def test_a_long_merge_chain_is_read_without_python_stack_from_deep_in_the_stack() -> None:
    # Each link copies one entry: 988 links stay far under the limit, and the token is found.
    found = _collect_from_deep_in_the_stack(
        playbook_text="- hosts: all\n",
        repo_vars_texts=[("group_vars/all.yml", _merge_chain_file(988, own=""))],
    )
    assert found == {"synthetic-example-token"}
    # Each link adds an entry, so each copies all the ones before: about 488,000 in all.
    with pytest.raises(FileRefused) as refused:
        _collect_from_deep_in_the_stack(
            playbook_text="- hosts: all\n",
            repo_vars_texts=[("group_vars/all.yml", _merge_chain_file(988, own=", x: 1"))],
        )
    assert str(refused.value) == "group_vars/all.yml can't be read: too many YAML merge keys"


# Lists nested thousands deep through aliases, in a few KB of YAML; the merge puts the deepest
# one first, so looking through it for secrets goes all the way down.
ALIAS_DEEP = (
    "defs: [&a0 [x], "
    + ", ".join(f"&a{i} [*a{i - 1}]" for i in range(1, 3000))
    + "]\n<<: {top: *a2999}\ndb_password: s3cr3t-value\n"
)


def test_collect_secrets_refuses_files_nested_too_deeply() -> None:
    from tests.test_yaml_limits import DEEP

    nested = "the playbook can't be read: nested too deeply"
    for case, reason in [
        ({"playbook_text": DEEP}, nested),  # too deep to parse
        ({"playbook_text": ALIAS_DEEP, "vault_password": "pw"}, nested),  # to look through
        (
            {"playbook_text": "", "repo_vars_texts": [("group_vars/all.yml", DEEP)]},
            "group_vars/all.yml can't be read: nested too deeply",
        ),
        (
            {"playbook_text": "", "repo_vars_texts": [("vars/x.yml", ALIAS_DEEP)]},
            "vars/x.yml can't be read: nested too deeply",
        ),
        (
            {
                "playbook_text": "",
                "vault_password": "pw",
                "repo_vars_texts": [
                    ("group_vars/all/vault.yml", encrypt_to_vault_envelope(ALIAS_DEEP, "pw"))
                ],
            },
            "group_vars/all/vault.yml can't be read: nested too deeply",
        ),
    ]:
        with pytest.raises(FileRefused) as refused:
            _collect_from_deep_in_the_stack(**case)
        assert str(refused.value) == reason
        assert "s3cr3t" not in str(refused.value)
    # Ordinary broken YAML still counts as empty.
    found = _collect_from_deep_in_the_stack(
        playbook_text="{ broken: [",
        repo_vars_texts=[("group_vars/all.yml", "x: [\n"), ("vars/x.yml", "api_token: tok-456\n")],
    )
    assert found == {"tok-456"}


# ------------------------------------------- files read as Ansible reads them: JSON first

JSON_TOKEN = "json-tab-token-6a1f"


def _read(text: str, name: str = "f") -> list:
    """scrub._readings, with a count of its own."""
    return _readings(text, name, YamlValues())


def _collect(vars_text: str, vault_password: str | None = None, path: str = "vars/x.json"):
    return collect_secrets(
        ssh_key_pem=None,
        vault_password=vault_password,
        playbook_text="- hosts: all\n",
        extra_vars=None,
        host_vars=[],
        repo_vars_texts=[(path, vars_text)],
    )


def test_a_json_vars_file_indented_with_tabs_is_read() -> None:
    """YAML refuses the tabs; Ansible reads the file as JSON first."""
    text = f'{{\n\t"api_token": "{JSON_TOKEN}",\n\t"region": "eu-west-1"\n}}\n'
    with pytest.raises(yaml.YAMLError):
        yaml.safe_load(text)
    assert _collect(text) == {JSON_TOKEN}


def test_a_json_vars_file_with_a_byte_order_mark_is_read_with_libyaml() -> None:
    """JSON refuses the byte-order mark, and PyYAML's own parser the tabs inside the braces;
    Ansible reads it with libyaml, which accepts both."""
    text = f'﻿{{\n\t"api_token": "{JSON_TOKEN}"\n}}\n'
    with pytest.raises(json.JSONDecodeError):
        json.loads(text)
    with pytest.raises(yaml.YAMLError):
        yaml.safe_load(text)
    assert _collect(text) == {JSON_TOKEN}


def test_a_whole_file_vault_holding_json_indented_with_tabs_is_read() -> None:
    plain = f'{{\n\t"region": "eu-west-1",\n\t"nested": {{\n\t\t"value": "{JSON_TOKEN}"\n\t}}\n}}'
    envelope = encrypt_to_vault_envelope(plain, "vault-pw-for-test")
    found = _collect(envelope, "vault-pw-for-test", path="group_vars/all/vault.json")
    assert JSON_TOKEN in found  # every value of a whole-file vault counts


def test_ansibles_json_form_of_a_vaulted_value_is_decrypted() -> None:
    envelope = encrypt_to_vault_envelope("json-vaulted-secret-0c4e", "vault-pw-for-test")
    text = json.dumps({"db": {"conn": {"__ansible_vault": envelope}}}, indent="\t")
    assert "json-vaulted-secret-0c4e" in _collect(text, "vault-pw-for-test")
    # The playbook's too.
    found = collect_secrets(
        ssh_key_pem=None,
        vault_password="vault-pw-for-test",
        playbook_text=json.dumps([{"hosts": "all", "vars": {"x": {"__ansible_vault": envelope}}}]),
        extra_vars=None,
        host_vars=[],
    )
    assert "json-vaulted-secret-0c4e" in found


def test_ansibles_json_form_of_an_unsafe_value_is_its_text() -> None:
    text = '{\n\t"api_token": {"__ansible_unsafe": "json-unsafe-secret-8d2a"}\n}'
    assert _collect(text) == {"json-unsafe-secret-8d2a"}


@pytest.mark.parametrize(
    "form",
    [
        '{"__ansible_vault": 1}',
        '{"__ansible_unsafe": ["x"]}',
        '{"__ansible_type": "EncryptedString", "ciphertext": "x"}',
        '{"__ansible_vault": {"__ansible_unsafe": "x"}}',  # not a str either, for Ansible
    ],
)
def test_json_forms_ansible_refuses_send_the_file_to_yaml(form: str) -> None:
    """Ansible's JSON reader raises on them and Ansible reads the file as YAML: this one as a
    flow mapping, which holds the form as a plain mapping."""
    text = f'{{"wrapped": {form}, "db_password": "{JSON_TOKEN}"}}'
    [data] = _read(text)  # YAML's reading only
    assert data["wrapped"] == yaml.safe_load(form)
    assert _collect(text) == {JSON_TOKEN}
    # Broken for YAML too: empty, as for Ansible, and no error.
    assert _collect(text + "\n}") == set()


def test_nan_and_infinity_read_as_ansible_reads_them() -> None:
    [data, as_yaml] = _read('{"a": NaN, "b": Infinity, "c": -Infinity}')
    assert math.isnan(data["a"]) and data["b"] == math.inf and data["c"] == -math.inf
    assert as_yaml == {"a": "NaN", "b": "Infinity", "c": "-Infinity"}  # read as YAML too
    assert _read("a: NaN\nb: .inf\n") == [{"a": "NaN", "b": math.inf}]  # YAML's own
    assert _collect('{"api_token": Infinity, "db_password": "' + JSON_TOKEN + '"}') == {
        "inf",
        "Infinity",
        JSON_TOKEN,
    }


def test_an_escaped_emoji_in_a_json_secret_is_hidden_as_ansible_prints_it() -> None:
    """JSON reads the escaped pair as one emoji, as Ansible does (PyYAML's own reader as two
    lone surrogates); the output shows the emoji itself or JSON's escaped form."""
    found = _collect('{\n\t"api_token": "emoji-\\ud83d\\ude00-secret"\n}')
    assert found == {"emoji-\U0001f600-secret"}
    scrubber = Scrubber(found)
    for shown in ("emoji-\U0001f600-secret", json.dumps("emoji-\U0001f600-secret")[1:-1]):
        assert scrubber.scrub_text(f"msg: shown {shown}") == f"msg: shown {REDACTED}"


def test_ansibles_yaml_tags_are_read() -> None:
    """`!unsafe`, `!vault-encrypted` and the two Python tags Ansible's loader reads: the safe
    loader refuses them, which made the whole file count as empty."""
    password = "vault-pw-for-test"
    envelope = encrypt_to_vault_envelope("yaml-vaulted-secret-2b9c", password)
    vaulted = "\n".join("  " + line for line in envelope.splitlines())
    text = (
        "api_token: !unsafe yaml-unsafe-secret-41fd\n"
        "db: !!python/dict {password: !!python/unicode yaml-dict-secret-7e3a}\n"
        f"conn: !vault-encrypted |\n{vaulted}\n"
    )
    with pytest.raises(yaml.YAMLError):
        yaml.safe_load(text)
    assert {
        "yaml-unsafe-secret-41fd",
        "yaml-dict-secret-7e3a",
        "yaml-vaulted-secret-2b9c",
    } <= _collect(text, password, path="vars/x.yml")
    assert _read("a: !unsafe {b: [1, c]}\n") == [{"a": {"b": [1, "c"]}}]
    # A vaulted value must be text, as for Ansible: a file that can't be read.
    with pytest.raises(yaml.YAMLError, match="requires a string value"):
        _load_yaml("a: !vault 12\n", YamlValues())
    assert _read("a: !vault 12\n") == []


def _deep_json(levels: int) -> str:
    """Mappings and, innermost, a list: `levels` levels of lists and mappings in all."""
    return '{"a": ' * (levels - 1) + '["' + JSON_TOKEN + '"]' + "}" * (levels - 1)


def test_a_json_file_too_deep_to_look_through_is_refused() -> None:
    assert MAX_JSON_DEPTH == 400
    expected = json.loads(_deep_json(MAX_JSON_DEPTH))
    assert _read(_deep_json(MAX_JSON_DEPTH)) == [expected, expected]  # JSON and YAML
    for levels in (MAX_JSON_DEPTH + 1, 50_000):  # 50,000: past what json.loads reads
        with pytest.raises(FileRefused) as refused:
            _collect(_deep_json(levels))
        assert str(refused.value) == "vars/x.json can't be read: nested too deeply"


def test_a_json_file_the_yaml_reader_refuses_is_refused() -> None:
    """Read as JSON, but too deep for the YAML reader from a deep stack: Ansible may read it
    either way, so it is refused rather than read one way only."""
    with pytest.raises(FileRefused) as refused:
        _collect_from_deep_in_the_stack(
            playbook_text="", repo_vars_texts=[("vars/x.json", _deep_json(MAX_JSON_DEPTH))]
        )
    assert str(refused.value) == "vars/x.json can't be read: nested too deeply"


def test_a_file_whose_json_reading_ansible_gives_up_on_is_read_as_yaml_too() -> None:
    """Ansible's JSON reader stops a few hundred levels deep (where depends on its stack) and
    Ansible reads the file as YAML, where an unquoted number written like this is text."""
    text = '{"api_token": 12345678901234567890e5, "unused": ' + "[" * 300 + "0" + "]" * 300 + "}"
    assert "12345678901234567890e5" in _collect(text)


def test_a_json_file_with_a_lone_surrogate_is_read_as_yaml_too(monkeypatch) -> None:
    """Ansible's JSON reader refuses a lone surrogate (module_strict_utf8_response, on by
    default). Where PyYAML has no libyaml, Ansible then reads the file with PyYAML's own
    reader, which accepts it: the whole mapping, not the `__ansible_unsafe` form."""
    text = '{"__ansible_unsafe":"ordinary","api_token":"audit-canary-7ca2","unused":"\\ud800"}'
    assert _collect(text) == set()  # with libyaml: only the form ("ordinary", no secret)
    monkeypatch.setattr(scrub, "_SecretsLoader", _secrets_loader(BoundedLoader))
    assert _collect(text) == {"audit-canary-7ca2"}


def test_entries_beside_an_ansible_json_form_are_read_too() -> None:
    """Ansible's JSON reader drops them, but a playbook can read the file other ways (a
    `file` lookup with `from_json`) that show them."""
    text = '{"x": {"__ansible_unsafe": "y", "db_password": "tokentoken1"}}'
    assert _collect(text) == {"tokentoken1"}


def test_a_yaml_file_too_deep_to_read_is_refused() -> None:
    """Not JSON, so libyaml reads it: the Composer stops at Python's recursion limit."""
    for text in ("a: " + "{a: " * 3000 + "}" * 3000, "- " * 100_000 + "x\n"):
        with pytest.raises(FileRefused) as refused:
            _collect(text, path="vars/x.yml")
        assert str(refused.value) == "vars/x.yml can't be read: nested too deeply"


def test_a_lone_surrogate_in_yaml_counts_as_empty() -> None:
    """libyaml can't be given one (nor can Ansible give it one); JSON reads it."""
    assert _collect("api_token: x\ud800y\n") == set()
    assert _collect('{"api_token": "x\ud800y"}') == {"x\ud800y"}


def test_running_out_of_memory_reading_json_is_not_an_empty_file(monkeypatch) -> None:
    def no_memory(*args, **kwargs):
        raise MemoryError

    monkeypatch.setattr(json, "loads", no_memory)
    with pytest.raises(MemoryError):
        _collect(f'{{"api_token": "{JSON_TOKEN}"}}')


# --- vaulted texts, decrypted and decoded as Ansible does -----------------------------------


def _secrets_of(
    playbook: str = "",
    vars_files=(),
    extra_vars: dict | None = None,
    host_vars=(),
    vault_password: str | None = "pw",
) -> set[str]:
    return collect_secrets(
        ssh_key_pem=None,
        vault_password=vault_password,
        playbook_text=playbook,
        extra_vars=extra_vars,
        host_vars=host_vars,
        repo_vars_texts=vars_files,
    )


def _odd_header(plaintext: str, field: str, password: str = "pw") -> str:
    """A vaulted text whose first line has `field` after its own fields."""
    header, rest = encrypt_to_vault_envelope(plaintext, password).split("\n", 1)
    return f"{header}{field}\n{rest}"


def _indented(block: str, by: int) -> str:
    return "\n".join(" " * by + line for line in block.splitlines())


# Fields Ansible ignores in a vaulted text's first line: it splits that line on ";" alone, and
# lines on line breaks of bytes alone (not a form feed, a vertical tab or \x1c).
ODD_FIELDS = [";!vault", ";id;!vault", ";a\x0cb", ";a\x0bb", ";a\x1cb"]


@pytest.mark.parametrize("field", ODD_FIELDS)
def test_a_vaulted_text_with_an_odd_first_line_is_decrypted_from_every_source(field) -> None:
    def odd(name: str) -> str:
        return _odd_header(f"odd-header-{name}-secret", field)

    vars_files = [
        ("group_vars/all/vault.yml", odd("whole-file")),
        ("vars/json.json", json.dumps({"v": {"__ansible_vault": odd("json")}})),
    ]
    playbook = ""
    if field.isprintable():  # YAML refuses the control characters, so Ansible can't read it
        vars_files.append(("vars/inline.yml", to_yaml_block(odd("yaml"), "v")))
        playbook = "- hosts: all\n  vars:\n" + _indented(to_yaml_block(odd("playbook"), "v"), 4)
    secrets = _secrets_of(
        playbook + "\n",
        vars_files,
        extra_vars={"v": odd("extra-vars")},
        host_vars=[{"v": odd("host-vars")}],
    )
    names = ["whole-file", "json", "extra-vars", "host-vars"]
    if field.isprintable():
        names += ["yaml", "playbook"]
    assert {f"odd-header-{name}-secret" for name in names} <= secrets


@pytest.mark.parametrize(
    "field", [";a\N{LINE SEPARATOR}b", ";a\x85b", ";a\N{PARAGRAPH SEPARATOR}b"]
)
def test_a_vaulted_text_ansible_refuses_is_still_not_decrypted(field) -> None:
    """A character that isn't ASCII: Ansible refuses the text. Tidied (split on Python's line
    breaks, these among them), the first line is cut in two: it fails too, as before."""
    text = _odd_header("refused-header-secret", field)
    secrets = _secrets_of(
        "",
        [("group_vars/all/vault.yml", text), ("vars/json.json", json.dumps({"v": text}))],
        extra_vars={"v": text},
        host_vars=[{"v": text}],
    )
    assert secrets == {"pw"}


def _encrypt_with_id(plaintext: str, password: str, vault_id: str) -> str:
    from ansible.parsing.vault import VaultLib, VaultSecret

    secret = VaultSecret(password.encode())
    return VaultLib().encrypt(plaintext, secret=secret, vault_id=vault_id).decode()


def test_vaulted_texts_that_decrypted_before_still_do() -> None:
    def block(name: str, indicator: str, trailing: str = "") -> str:
        envelope = encrypt_to_vault_envelope(f"{name}-secret", "pw")
        return f"{name}: !vault {indicator}\n{_indented(envelope, 6)}\n{trailing}"

    named = _encrypt_with_id("named-id-secret", "pw", "prod")
    assert named.startswith("$ANSIBLE_VAULT;1.2;AES256;prod\n")
    vars_text = (
        block("literal", "|")
        + block("keep", "|+", "\n\n")
        + block("strip", "|-")
        + f"named: !vault |\n{_indented(named, 6)}\n"
    )
    pasted = to_yaml_block(encrypt_to_vault_envelope("pasted-block-secret", "pw"))
    spaced = _indented(encrypt_to_vault_envelope("indented-envelope-secret", "pw"), 3) + "\n  "
    crlf = encrypt_to_vault_envelope("crlf: crlf-whole-file-secret\n", "pw").replace("\n", "\r\n")
    secrets = _secrets_of(
        "",
        [("vars/blocks.yml", vars_text), ("group_vars/all/vault.yml", crlf)],
        # Tidied by runs before Ansible gets them (app.vault.vault_envelope): a pasted
        # `!vault |` block, an indented envelope.
        extra_vars={"p": pasted, "s": spaced},
        host_vars=[{"p": to_yaml_block(encrypt_to_vault_envelope("host-block-secret", "pw"))}],
    )
    assert {
        "literal-secret",
        "keep-secret",
        "strip-secret",
        "named-id-secret",
        "pasted-block-secret",
        "indented-envelope-secret",
        "crlf-whole-file-secret",
        "host-block-secret",
    } <= secrets


def test_a_file_with_several_vaulted_values_where_one_fails_gives_the_others() -> None:
    wrong = encrypt_to_vault_envelope("wrong-password-secret", "other")
    good = encrypt_to_vault_envelope("still-collected-secret", "pw")
    broken = "$ANSIBLE_VAULT;1.1;AES256\nnot-hex\n"
    text = "\n".join(to_yaml_block(e, f"v{i}") for i, e in enumerate([wrong, broken, good, good]))
    assert _secrets_of("", [("vars/many.yml", text + "\n")]) == {"pw", "still-collected-secret"}


def test_decrypting_tries_each_envelope_once(monkeypatch) -> None:
    """Each try is a deliberately slow password check: the tidied form is tried only when it
    comes to another envelope than the text as it is."""
    from ansible.parsing.vault import VaultAES256

    from app.vault import VaultError, decrypt_like_ansible

    real = VaultAES256._gen_key_initctr.__func__
    calls = []

    def counted(cls, b_password, b_salt):
        calls.append(b_salt)
        return real(cls, b_password, b_salt)

    monkeypatch.setattr(VaultAES256, "_gen_key_initctr", classmethod(counted))
    envelope = encrypt_to_vault_envelope("tried-once-secret", "other")
    for text, tries in [
        (envelope, 1),
        (envelope + "\n\n", 1),  # a block ending in line breaks: the same envelope tidied
        ("  " + envelope.replace("\n", "\n  "), 1),  # not vault text for Ansible
        (_odd_header("x", ";!vault", "other"), 1),  # tidied, the first line goes
        (_odd_header("x", ";a\x0cb", "other"), 1),  # tidied, cut in two
        (_odd_header("x", "; spaced ", "other"), 1),  # tidied, the same: Ansible strips fields
    ]:
        calls.clear()
        with pytest.raises(VaultError):
            decrypt_like_ansible(text, "pw")
        assert len(calls) == tries, text
    calls.clear()
    assert decrypt_like_ansible("  " + envelope, "other") == b"tried-once-secret"
    assert len(calls) == 1


@pytest.mark.parametrize(
    "text",
    [
        " $ANSIBLE_VAULT;1.1;AES256: 1\n api_token: spaced-header-token-81\n",
        "\n$ANSIBLE_VAULT;1.1;AES256: 1\napi_token: spaced-header-token-81\n",
        "$ANSIBLE_VAULT;1.1;AES256: é\napi_token: spaced-header-token-81\n",  # not ASCII
    ],
    ids=["space", "blank-line", "not-ascii"],
)
def test_a_file_that_doesnt_start_with_a_vault_header_exactly_is_read_as_yaml(text) -> None:
    """Ansible reads a file as a whole-file vault only when it is ASCII and starts with
    $ANSIBLE_VAULT exactly (is_encrypted); this one it reads as YAML, and api_token loads."""
    for password in ("pw", None):
        secrets = _secrets_of("", [("roles/web/defaults/main.yml", text)], vault_password=password)
        assert "spaced-header-token-81" in secrets


# Decrypts to bytes that aren't UTF-8 (0xFF): given here as Ansible keeps them, lone surrogates.
BAD_BYTE_PLAIN = "vaulted-bad-\udcff-byte-91"
BAD_BYTE_READ = "vaulted-bad-\U0010dcff-byte-91"  # as decode_vars reads it
# Also holds the character 0xFF is read as: can't be told apart.
MIXED_PLAIN = "mixed-\udcff-and-\U0010dcff-91"


def _vaulted_in_each_source(plaintext: str, source: str) -> dict:
    envelope = encrypt_to_vault_envelope(plaintext, "pw")
    block = to_yaml_block(envelope, "v")
    return {
        "group_vars/all.yml": {"vars_files": [("group_vars/all.yml", block + "\n")]},
        "vars/v.json": {
            "vars_files": [("vars/v.json", json.dumps({"v": {"__ansible_vault": envelope}}))]
        },
        "the playbook": {"playbook": "- hosts: all\n  vars:\n" + _indented(block, 4) + "\n"},
        "extra vars": {"extra_vars": {"v": {"__ansible_vault": envelope}}},
        "host vars": {"host_vars": [{"v": envelope}]},
    }[source]


SOURCES = ["group_vars/all.yml", "vars/v.json", "the playbook", "extra vars", "host vars"]


@pytest.mark.parametrize("source", SOURCES)
def test_a_vaulted_value_that_isnt_utf8_is_collected_as_ansible_decodes_it(source) -> None:
    """Ansible keeps each byte that isn't UTF-8 as an escape and prints it as "?"; read as
    decode_vars reads a file, the value is collected and hidden in every form."""
    secrets = _secrets_of(**_vaulted_in_each_source(BAD_BYTE_PLAIN, source))
    assert secrets == {"pw", BAD_BYTE_READ}
    scrubber = Scrubber(secrets)
    for shown in ("vaulted-bad-?-byte-91", BAD_BYTE_PLAIN, json.dumps(BAD_BYTE_PLAIN)[1:-1]):
        assert scrubber.scrub_text(f"shown {shown}") == f"shown {REDACTED}"


@pytest.mark.parametrize("source", SOURCES)
def test_a_vaulted_value_mixing_bad_bytes_and_their_characters_stops_the_run(source) -> None:
    with pytest.raises(FileRefused) as refused:
        _secrets_of(**_vaulted_in_each_source(MIXED_PLAIN, source))
    assert str(refused.value) == f"{source} can't be read: {scrub.VAULTED_MIXED}"
    assert _secrets_of(**_vaulted_in_each_source(MIXED_PLAIN, source), vault_password="no") == {
        "no"  # doesn't decrypt: skipped, as before
    }


def test_a_whole_file_vault_playbook_that_isnt_utf8_is_read_with_the_limit() -> None:
    from tests.test_yaml_limits import SLOW_PLAYBOOK

    plain = "- hosts: all\n  vars:\n    m: bad-\udcff-byte\n" + SLOW_PLAYBOOK
    with pytest.raises(FileRefused) as refused:
        _secrets_of(encrypt_to_vault_envelope(plain, "pw"))
    assert str(refused.value) == "the playbook can't be read: too many YAML merge keys"

    mixed = encrypt_to_vault_envelope("- hosts: all\n  vars:\n    m: " + MIXED_PLAIN + "\n", "pw")
    with pytest.raises(FileRefused) as refused:
        _secrets_of(mixed)
    assert str(refused.value) == f"the playbook can't be read: {scrub.MIXED}"
    ok = encrypt_to_vault_envelope("- hosts: all\n  vars:\n    m: bad-\udcff-byte\n", "pw")
    assert _secrets_of(ok) == {"pw"}  # read for the limit only, as before


def _event_with(value: str) -> dict:
    """A debug task's event as a real run gives it (ansible-core 2.21, with its strict UTF-8
    check on or off): the printed line with each run of bad bytes as "?", the result with
    each as a lone surrogate."""
    printed = re.sub("[\udc80-\udcff]+", "?", value)
    return {
        "uuid": "3802646b-58db-4e76-a76b-d53f102c1d9b",
        "counter": 8,
        "event": "runner_on_ok",
        "stdout": f'ok: [localhost] => {{\r\n    "msg": "shown {printed}"\r\n}}',
        "event_data": {
            "task": "ansible.builtin.debug",
            "host": "localhost",
            "res": {"changed": False, "msg": f"shown {value}", "_ansible_verbose_always": True},
        },
    }


def test_a_value_that_isnt_utf8_is_hidden_in_a_real_events_shapes_and_the_event_can_be_sent():
    secrets = _secrets_of(**_vaulted_in_each_source(BAD_BYTE_PLAIN, "group_vars/all.yml"))
    sent = deliverable(build_scrubber(secrets)(_event_with(BAD_BYTE_PLAIN)))
    assert sent["stdout"] == f'ok: [localhost] => {{\r\n    "msg": "shown {REDACTED}"\r\n}}'
    assert sent["event_data"]["res"]["msg"] == f"shown {REDACTED}"
    body = json.dumps(sent, ensure_ascii=False).encode()  # as the worker sends it: strict
    assert b"byte-91" not in body


def test_a_lone_surrogate_left_after_hiding_is_sent_as_a_question_mark() -> None:
    """Text that isn't a secret: what Ansible prints for it, and nothing else changes."""
    sent = deliverable(build_scrubber({"unrelated-secret"})(_event_with("x-\udcff\udcfe-y")))
    assert sent["stdout"] == 'ok: [localhost] => {\r\n    "msg": "shown x-?-y"\r\n}'
    assert sent["event_data"]["res"] == {
        "changed": False,
        "msg": "shown x-?-y",
        "_ansible_verbose_always": True,
    }
    json.dumps(sent, ensure_ascii=False).encode()


def test_deliverable_turns_each_run_of_lone_surrogates_and_each_nul_into_a_question_mark() -> None:
    event = {
        "stdout": "a\udcffb\ud800c",  # a high one too
        "list": ["\udcff", 1, None, True, 1.5],
        "\udcff": 1,
        "\udcfe": 2,  # noqa: F601 - not the key above (ruff reads the two as one)
        "?": 3,
        "\x00": 4,
        "nul": "a\x00\x00b\x00\udcffc",  # each NUL on its own, a run of halves as one
        "plain ünïcode 😀": "kept",
    }
    assert deliverable(event) == {
        "stdout": "a?b?c",
        "list": ["?", 1, None, True, 1.5],
        "?#2": 1,
        "?#3": 2,
        "?": 3,
        "?#4": 4,
        "nul": "a??b??c",
        "plain ünïcode 😀": "kept",
    }
    plain = {"stdout": "PLAY [all] ***", "n": [1, {"k": "v"}]}
    assert deliverable(plain) == plain


def test_a_vaulted_value_inside_a_whole_file_vault_is_decrypted() -> None:
    """Ansible decrypts the file, then the vaulted values inside it, and can print them: in a
    vars file and in the playbook alike (whose other values stay read for the limit only)."""

    def sealed(plaintext: str) -> str:
        return encrypt_to_vault_envelope(plaintext, "pw")

    inner_yaml = to_yaml_block(sealed("inner-yaml-secret"), "inline") + "\n"
    inner_json = json.dumps({"j": {"__ansible_vault": sealed("inner-json-secret")}})
    playbook = (
        "- hosts: all\n  vars:\n    greeting: not-collected-greeting\n"
        + _indented(to_yaml_block(sealed("inner-playbook-secret"), "v"), 4)
        + "\n  tasks: []\n"
    )
    secrets = _secrets_of(
        sealed(playbook),
        [("group_vars/all/vault.yml", sealed(inner_yaml)), ("vars/v.json", sealed(inner_json))],
    )
    assert {"inner-yaml-secret", "inner-json-secret", "inner-playbook-secret"} <= secrets
    assert "not-collected-greeting" not in secrets
    assert _secrets_of(sealed(playbook), vault_password="other") == {"other"}


@pytest.mark.parametrize("source", ["group_vars/all/vault.yml", "the playbook"])
def test_a_mixed_vaulted_value_inside_a_whole_file_vault_stops_the_run(source) -> None:
    inner = to_yaml_block(encrypt_to_vault_envelope(MIXED_PLAIN, "pw"), "v")
    if source == "the playbook":
        whole = encrypt_to_vault_envelope(f"- hosts: all\n  vars:\n{_indented(inner, 4)}\n", "pw")
        kwargs = {"playbook": whole}
    else:
        kwargs = {"vars_files": [(source, encrypt_to_vault_envelope(inner + "\n", "pw"))]}
    with pytest.raises(FileRefused) as refused:
        _secrets_of(**kwargs)
    assert str(refused.value) == f"{source} can't be read: {scrub.VAULTED_MIXED}"


@pytest.mark.parametrize(
    "shape",
    [
        "? !vault |\n{block}\n: v\n",  # a mapping's key
        "s: !!set\n  ? !vault |\n{block}\n",
        "o: !!omap\n  - k: !vault |\n{block}\n",
        "p: !!pairs\n  - k: !vault |\n{block}\n",
        "m:\n  ? !vault |\n{block}\n  : v\n",
    ],
    ids=["key", "set", "omap", "pairs", "nested-key"],
)
def test_a_vaulted_value_ansible_decrypts_in_any_yaml_shape_is_collected(shape) -> None:
    """ansible-core 2.21 builds a vaulted value in each of these and decrypts it when used
    (checked with real runs: `as_key | list | first`, `as_set | list | first`, and an omap or
    pairs value printed)."""
    envelope = encrypt_to_vault_envelope("odd-shape-secret", "pw")
    text = shape.format(block=_indented(envelope, 10))
    assert "odd-shape-secret" in _secrets_of("", [("vars/shapes.yml", text)])


def test_every_form_of_a_vaulted_text_in_extra_vars_or_host_vars_counts(monkeypatch) -> None:
    """Runs hand Ansible the tidied form there (app.vault.vault_envelope): both forms are
    tried and each that decrypts counts. In a repository's files, Ansible gets the text as it
    is: the tidied form is tried only when that fails. (A real text whose two forms decrypt
    to different contents couldn't be made: the stand-in decrypts each form to its own.)"""
    from ansible.parsing.vault import VaultLib

    def decrypt(self, b_text):
        return (
            b"raw-form-secret"
            if b_text.startswith(b"$ANSIBLE_VAULT;1.1;AES256;a\x0b")
            else (b"tidied-form-secret")
        )

    monkeypatch.setattr(VaultLib, "decrypt", decrypt)
    text = _odd_header("x", ";a\x0bb")
    assert _secrets_of(extra_vars={"v": text}) == {"pw", "raw-form-secret", "tidied-form-secret"}
    assert _secrets_of(host_vars=[{"v": text}]) == {"pw", "raw-form-secret", "tidied-form-secret"}
    in_file = json.dumps({"v": {"__ansible_vault": text}})
    assert _secrets_of(vars_files=[("vars/v.json", in_file)]) == {"pw", "raw-form-secret"}


def test_decrypt_every_form_tries_each_envelope_once() -> None:
    from app.vault import VaultError, decrypt_every_form

    envelope = encrypt_to_vault_envelope("every-form-secret", "pw")
    assert decrypt_every_form(envelope + "\n\n", "pw") == [b"every-form-secret"]  # one envelope
    assert decrypt_every_form("  " + envelope, "pw") == [b"every-form-secret"]  # tidied only
    assert decrypt_every_form(_odd_header("every-form-secret", ";!vault"), "pw") == [
        b"every-form-secret"  # as it is only
    ]
    with pytest.raises(VaultError):
        decrypt_every_form(envelope, "other")


def test_each_vaulted_text_is_decrypted_once(monkeypatch) -> None:
    """A file read as JSON and as YAML, and the same value in several places: one try. A
    value that is refused is named by where it was found first."""
    from app import vault

    tries = []
    real = vault._decryptions

    def counted(text, password, every, checks):
        tries.append(text)
        return real(text, password, every, checks)

    monkeypatch.setattr(vault, "_decryptions", counted)
    envelope = encrypt_to_vault_envelope("decrypted-once-secret", "pw")
    as_json = json.dumps({"a": {"__ansible_vault": envelope}, "b": {"__ansible_vault": envelope}})
    secrets = _secrets_of(
        "",
        [("vars/v.json", as_json), ("vars/w.yml", to_yaml_block(envelope, "c") + "\n")],
        extra_vars={"d": envelope},
        host_vars=[{"e": envelope}],
    )
    assert "decrypted-once-secret" in secrets
    assert tries == [envelope]

    mixed = encrypt_to_vault_envelope(MIXED_PLAIN, "pw")
    with pytest.raises(FileRefused) as refused:
        _secrets_of("", [("vars/v.yml", to_yaml_block(mixed, "v"))], extra_vars={"v": mixed})
    assert str(refused.value) == f"extra vars can't be read: {scrub.VAULTED_MIXED}"


# --- vault password checks (VAULT_CHECK_LIMIT) and the keys Ansible keeps ------------------


def _key_cache_size() -> int:
    from ansible.parsing.vault import VaultAES256

    return VaultAES256._gen_key_initctr.cache_info().currsize


def _checked(
    monkeypatch,
    playbook: str = "",
    vars_files=(),
    extra_vars: dict | None = None,
    host_vars=(),
    vault_password: str = "pw",
    limit: int = 1000,
) -> tuple[int, set[str]]:
    """How many password checks collecting these secrets made (its own VaultChecks), and
    the secrets."""
    from app.vault import VaultChecks

    made: list[VaultChecks] = []

    class Recorded(VaultChecks):
        def __init__(self, limit: int | None, deadline: float | None = None) -> None:
            super().__init__(limit, deadline)
            made.append(self)

    monkeypatch.setattr(scrub, "VaultChecks", Recorded)
    secrets = collect_secrets(
        ssh_key_pem=None,
        vault_password=vault_password,
        playbook_text=playbook,
        extra_vars=extra_vars,
        host_vars=host_vars,
        repo_vars_texts=vars_files,
        vault_check_limit=limit,
    )
    [checks] = made
    return checks.count, secrets


def _with_salt(plaintext: str, salt: bytes, password: str = "pw") -> str:
    """A vaulted text encrypted with `salt` (Ansible picks a new random one each time)."""
    from ansible.parsing.vault import VaultAES256, VaultSecret, format_vaulttext_envelope

    body = VaultAES256.encrypt(plaintext.encode(), VaultSecret(password.encode()), salt=salt)
    return format_vaulttext_envelope(body, "AES256").decode()


def _two_envelopes(plaintext: str, password: str = "pw") -> str:
    """A vaulted text that reads as two envelopes with different salts: as written, a vertical
    tab is part of its first line (the 4th field), while tidied it breaks the line there and
    `3030` (hex "00") starts the body, so the salt gets "00" in front. Each costs a check."""
    header, body = encrypt_to_vault_envelope(plaintext, password).split("\n", 1)
    return f"{header};x\x0b3030\n{body}"


def _vars_file(name: str, values: dict[str, str]) -> tuple[str, str]:
    return name, "\n".join(to_yaml_block(text, key) for key, text in values.items()) + "\n"


def test_the_limit_allows_exactly_its_number_of_checks(monkeypatch) -> None:
    from app.vault import VaultCheckLimit

    values = {f"v{i}": encrypt_to_vault_envelope(f"limit-secret-{i}", "pw") for i in range(3)}
    files = [_vars_file("group_vars/all.yml", values)]
    count, secrets = _checked(monkeypatch, vars_files=files, limit=3)
    assert count == 3
    assert {"limit-secret-0", "limit-secret-1", "limit-secret-2"} <= secrets
    with pytest.raises(VaultCheckLimit) as refused:
        _checked(monkeypatch, vars_files=files, limit=2)
    # One reason for the run: no file named, no total guessed.
    assert str(refused.value) == (
        "more than 2 vault password checks would be needed to find this run's secrets;"
        " the limit is the VAULT_CHECK_LIMIT setting"
    )
    # Without a limit (playbook checks, which have no password anyway): no refusal.
    assert "limit-secret-2" in _secrets_of("", files)


def test_whole_file_vaults_and_the_values_inside_them_are_counted(monkeypatch) -> None:
    inner = to_yaml_block(encrypt_to_vault_envelope("inside-playbook", "pw"), "x")
    playbook = encrypt_to_vault_envelope(f"- hosts: all\n  vars:\n    {inner}\n", "pw")
    vars_vault = encrypt_to_vault_envelope(
        "\n".join(
            to_yaml_block(encrypt_to_vault_envelope(f"inside-vars-{i}", "pw"), f"v{i}")
            for i in range(2)
        )
        + "\n",
        "pw",
    )
    files = [("group_vars/all/vault.yml", vars_vault)]
    count, secrets = _checked(monkeypatch, playbook=playbook, vars_files=files)
    # The playbook and its value; the vars file and its two values.
    assert count == 5
    assert {"inside-playbook", "inside-vars-0", "inside-vars-1"} <= secrets
    # One that doesn't unlock: one check, nothing inside it to try.
    assert _checked(monkeypatch, vars_files=files, vault_password="wrong")[0] == 1


def test_a_value_read_as_two_envelopes_costs_two_checks(monkeypatch) -> None:
    from app.vault import VaultCheckLimit

    text = _two_envelopes("two-envelopes-secret")
    files = [("vars/main.json", json.dumps({"v": {"__ansible_vault": text}}))]  # "\u000b"
    # In a file: as written (it doesn't unlock), then tidied.
    assert _checked(monkeypatch, vars_files=files, vault_password="wrong")[0] == 2
    assert _checked(monkeypatch, vars_files=files)[0] == 1  # unlocks as written
    # In extra vars, each form is tried, even after one unlocks.
    count, secrets = _checked(monkeypatch, extra_vars={"v": text})
    assert (count, "two-envelopes-secret" in secrets) == (2, True)
    with pytest.raises(VaultCheckLimit):
        _checked(monkeypatch, extra_vars={"v": text}, limit=1)


def test_values_and_whole_file_vaults_found_again_cost_nothing(monkeypatch) -> None:
    envelope = encrypt_to_vault_envelope("found-again-secret", "pw")
    files = [
        _vars_file("group_vars/all.yml", {"a": envelope, "b": envelope}),
        ("host_vars/web.json", json.dumps({"c": {"__ansible_vault": envelope}})),
    ]
    count, secrets = _checked(
        monkeypatch, vars_files=files, extra_vars={"d": envelope}, host_vars=[{"e": envelope}]
    )
    assert (count, "found-again-secret" in secrets) == (1, True)

    # A whole-file vault in two files, and as the playbook too: decrypted once.
    whole = encrypt_to_vault_envelope("token: found-again-whole\n", "pw")
    files = [("group_vars/a/vault.yml", whole), ("group_vars/b/vault.yml", whole)]
    count, secrets = _checked(monkeypatch, playbook=whole, vars_files=files)
    assert (count, "found-again-whole" in secrets) == (1, True)


def _derivations(monkeypatch) -> list[bytes]:
    """The salts Ansible really works a key out for from now on: its key derivation, uncached
    (as when another request has just cleared the cache), recording each."""
    from ansible.parsing.vault import VaultAES256

    derived: list[bytes] = []
    uncached = VaultAES256._gen_key_initctr.__func__.__wrapped__

    def recorded(cls, b_password, b_salt):
        derived.append(b_salt)
        return uncached(cls, b_password, b_salt)

    monkeypatch.setattr(VaultAES256, "_gen_key_initctr", classmethod(recorded))
    return derived


def test_each_value_tried_is_a_check_even_with_a_salt_tried_before(monkeypatch) -> None:
    """Ansible's cache of keys is shared by every request, and any collection clears it, so a
    salt tried before may be worked out again: each value tried counts, whatever its salt."""
    salt = b"s" * 32
    same_salt = {f"v{i}": _with_salt(f"salt-{i}", salt) for i in range(4)}
    derived = _derivations(monkeypatch)
    count, secrets = _checked(monkeypatch, vars_files=[_vars_file("vars/v.yml", same_salt)])
    assert (count, {f"salt-{i}" for i in range(4)} <= secrets) == (4, True)
    assert len(derived) == count  # never fewer checks counted than keys worked out


@pytest.mark.parametrize(
    "text",
    [
        encrypt_to_vault_envelope("counted-plain", "pw"),
        _two_envelopes("counted-two"),
        "  " + encrypt_to_vault_envelope("counted-indented", "pw"),
        encrypt_to_vault_envelope("counted-id", "pw").replace(
            "$ANSIBLE_VAULT;1.1;AES256", "$ANSIBLE_VAULT;1.2;AES256;other", 1
        ),
        "$ANSIBLE_VAULT;1.1;AES128\n" + "61" * 40,
    ],
)
@pytest.mark.parametrize("match", [False, True], ids=["any-id", "id-must-match"])
@pytest.mark.parametrize("password", ["pw", "wrong"])
def test_the_checks_counted_are_the_keys_ansible_works_out(
    monkeypatch, text, match, password
) -> None:
    """Whatever the text, the vault id setting and the password: as many checks are counted
    as Ansible works keys out (in extra vars, where every form is tried)."""
    from ansible import constants

    monkeypatch.setattr(constants, "DEFAULT_VAULT_ID_MATCH", match)
    derived = _derivations(monkeypatch)
    count, _ = _checked(monkeypatch, extra_vars={"v": text}, vault_password=password)
    assert count == len(derived)


def test_a_text_whose_vault_id_ansible_wont_try_costs_nothing(monkeypatch) -> None:
    """With ANSIBLE_VAULT_ID_MATCH on, Ansible tries a password only on texts with its vault
    id: the one password here is "default"'s."""
    from ansible import constants

    from app.vault import VaultCheckLimit

    def with_id(plaintext: str, vault_id: str) -> str:
        return encrypt_to_vault_envelope(plaintext, "pw").replace(
            "$ANSIBLE_VAULT;1.1;AES256", f"$ANSIBLE_VAULT;1.2;AES256;{vault_id}", 1
        )

    values = {"a": with_id("other-id", "other"), "b": with_id("other-id", "other")}
    files = [_vars_file("vars/v.yml", {**values, "c": with_id("default-id", "default")})]
    monkeypatch.setattr(constants, "DEFAULT_VAULT_ID_MATCH", True)
    count, secrets = _checked(monkeypatch, vars_files=files, limit=1)
    assert (count, "default-id" in secrets, "other-id" in secrets) == (1, True, False)
    monkeypatch.setattr(constants, "DEFAULT_VAULT_ID_MATCH", False)
    count, secrets = _checked(monkeypatch, vars_files=files)
    assert (count, {"default-id", "other-id"} <= secrets) == (3, True)
    with pytest.raises(VaultCheckLimit):
        _checked(monkeypatch, vars_files=files, limit=2)


@pytest.mark.parametrize(
    "text",
    [
        "$ANSIBLE_VAULT;1.1;AES\n6162",  # a cipher Ansible doesn't know
        "$ANSIBLE_VAULT;1.1;AES128\n" + "61" * 40,
        "$ANSIBLE_VAULT;1.1\n" + "61" * 40,  # no cipher
        "$ANSIBLE_VAULT;1.1;AES256\nnot hex",
        "$ANSIBLE_VAULT;1.1;AES256\n" + "61" * 40,  # hex, but no salt, HMAC and ciphertext
        "$ANSIBLE_VAULT;1.1;AES256\n" + "zz".join(["3132", "0a3334", "0a3536"]),
        "$ANSIBLE_VAULT;1.1;AES256",
        "$ANSIBLE_VAULT",
        "$ANSIBLE_VAULT;1.1;AES256\né",  # not ASCII
        "  $ANSIBLE_VAULT;1.1;AES128\n6162",
    ],
)
def test_texts_that_fail_before_the_slow_check_cost_nothing(monkeypatch, text) -> None:
    files = [_vars_file("vars/main.yml", {"v": text}), ("vars/whole.yml", text)]
    count, _ = _checked(
        monkeypatch, playbook=text, vars_files=files, extra_vars={"v": text}, limit=1
    )
    assert count == 0


def test_a_check_with_a_bad_salt_hmac_or_ciphertext_is_counted_as_ansible_makes_it() -> None:
    """Ansible works the key out once it has read the salt and the ciphertext, whatever the
    HMAC: so one that unlocks nothing (a wrong HMAC) is still a check."""
    from app.vault import VaultChecks, VaultError, _as_ansible_parses, decrypt_like_ansible

    header, body = encrypt_to_vault_envelope("bad-hmac", "pw").split("\n", 1)
    outer = bytes.fromhex(body.replace("\n", ""))
    salt, _hmac, ciphertext = outer.split(b"\n", 2)
    tampered = f"{header}\n" + (salt + b"\n" + b"00" * 32 + b"\n" + ciphertext).hex()
    checks = VaultChecks(5)
    with pytest.raises(VaultError):
        decrypt_like_ansible(tampered, "pw", checks)
    assert checks.count == 1
    checks.charge(_as_ansible_parses(tampered.encode()))  # tried again: a check again
    assert checks.count == 2


def test_counting_doesnt_rely_on_the_keys_ansible_keeps(monkeypatch) -> None:
    """Each collection counts its own checks, even when Ansible already keeps the keys (a
    cache another request shares, and may clear at any time)."""
    from app.vault import VaultChecks, decrypt_like_ansible

    values = {f"v{i}": encrypt_to_vault_envelope(f"kept-key-{i}", "pw") for i in range(3)}
    for text in values.values():
        decrypt_like_ansible(text, "pw")
    assert _key_cache_size() >= 3
    files = [_vars_file("vars/main.yml", values)]
    assert _checked(monkeypatch, vars_files=files)[0] == 3
    assert _checked(monkeypatch, vars_files=files)[0] == 3  # a new collection, a new count
    one, other = VaultChecks(1), VaultChecks(1)
    one.charge(None)
    assert (one.count, other.count) == (0, 0)


def test_the_keys_ansible_keeps_are_dropped_after_collection(monkeypatch) -> None:
    from app.vault import VaultCheckLimit, encrypt_to_vault_envelope
    from tests.test_yaml_limits import SELF_MERGE

    values = {f"v{i}": encrypt_to_vault_envelope(f"dropped-key-{i}", "pw") for i in range(3)}
    files = [_vars_file("vars/main.yml", values)]
    assert _key_cache_size() > 0  # encrypting keeps one too
    first = _checked(monkeypatch, vars_files=files)[1]
    assert _key_cache_size() == 0
    # Values that unlock still give the same secrets, the keys worked out again.
    again = _checked(monkeypatch, vars_files=files)[1]
    assert first == again and {f"dropped-key-{i}" for i in range(3)} <= again
    assert _key_cache_size() == 0

    encrypt_to_vault_envelope("refill", "pw")
    with pytest.raises(VaultCheckLimit):
        _checked(monkeypatch, vars_files=files, limit=2)
    assert _key_cache_size() == 0

    whole = encrypt_to_vault_envelope("token: whole-then-refused\n", "pw")
    with pytest.raises(FileRefused):
        _checked(monkeypatch, vars_files=[("vars/a.yml", whole), ("vars/b.yml", SELF_MERGE)])
    assert _key_cache_size() == 0


def test_dropping_the_kept_keys_does_nothing_where_ansible_keeps_none(monkeypatch) -> None:
    from ansible.parsing.vault import VaultAES256

    from app.vault import forget_keys

    uncached = VaultAES256._gen_key_initctr.__func__.__wrapped__
    monkeypatch.setattr(VaultAES256, "_gen_key_initctr", classmethod(uncached))
    assert not hasattr(VaultAES256._gen_key_initctr, "cache_clear")
    forget_keys()  # no error
    assert "uncached-key" in _secrets_of(
        "", [_vars_file("vars/v.yml", {"v": encrypt_to_vault_envelope("uncached-key", "pw")})]
    )


def test_the_vault_check_limit_setting_has_bounds() -> None:
    from pydantic import ValidationError

    from app.config import DEFAULT_VAULT_CHECK_LIMIT, MAX_VAULT_CHECK_LIMIT, Settings

    assert Settings(_env_file=None).vault_check_limit == DEFAULT_VAULT_CHECK_LIMIT
    assert 1 <= DEFAULT_VAULT_CHECK_LIMIT <= MAX_VAULT_CHECK_LIMIT
    for limit in (1, MAX_VAULT_CHECK_LIMIT):
        assert Settings(_env_file=None, vault_check_limit=limit).vault_check_limit == limit
    for limit in (0, -1, MAX_VAULT_CHECK_LIMIT + 1):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, vault_check_limit=limit)


# --- files Ansible can't read: a bad date, a number too big ---------------------------------

_BIG = "1" * 4400  # over Python's 4,300-digit limit for turning a number into text
_UNREADABLE_YAML = {
    "a bad date": "db_password: 2001-13-45\n",
    "a bad time": "when: 2001-01-01 25:00:00\n",
    "a number too big": f"count: {_BIG}\n",
    "a number too big as JSON": f'{{"count": {_BIG}}}',
}
_NOT_TEXT = {  # read, but too big to turn into text where a secret-looking key holds it
    "hex": "db_password: 0x" + "f" * 4000 + "\n",
    "octal": "db_password: 0" + "7" * 5000 + "\n",
    "binary": "db_password: 0b" + "1" * 15000 + "\n",
    # Long parts: few enough ':' to be read (scrub._int), still over 4,300 digits.
    "sexagesimal": "db_password: " + "9" * 4000 + ":30" * 300 + "\n",
}


def _refused_reason(**kwargs) -> str:
    with pytest.raises(FileRefused) as refused:
        _secrets_of(**kwargs)
    return str(refused.value)


@pytest.mark.parametrize("text", _UNREADABLE_YAML.values(), ids=_UNREADABLE_YAML)
def test_a_file_with_a_value_that_cant_be_read_is_refused_by_name(text) -> None:
    from ansible.parsing.utils.yaml import from_yaml

    with pytest.raises(Exception):  # noqa: B017, PT011 - Ansible can't read it either
        from_yaml(text)
    why = f"can't be read: {scrub.UNREADABLE}"
    assert _refused_reason(playbook=text) == f"the playbook {why}"
    assert _refused_reason(vars_files=[("group_vars/all.yml", text)]) == (
        f"group_vars/all.yml {why}"
    )
    whole = encrypt_to_vault_envelope(text, "pw")
    assert _refused_reason(vars_files=[("vars/vault.yml", whole)]) == f"vars/vault.yml {why}"
    playbook = encrypt_to_vault_envelope(text, "pw")
    assert _refused_reason(playbook=playbook) == f"the playbook {why}"
    # Without the password a whole-file vault is never read: nothing to refuse.
    assert _secrets_of("", [("vars/vault.yml", whole)], vault_password=None) == set()


@pytest.mark.parametrize("text", _NOT_TEXT.values(), ids=_NOT_TEXT)
def test_a_number_too_big_to_turn_into_text_is_refused_by_name(text) -> None:
    why = f"can't be read: {scrub.UNREADABLE}"
    assert _refused_reason(vars_files=[("group_vars/all.yml", text)]) == (
        f"group_vars/all.yml {why}"
    )
    whole = encrypt_to_vault_envelope(text, "pw")
    assert _refused_reason(vars_files=[("vars/vault.yml", whole)]) == f"vars/vault.yml {why}"
    # A playbook's values are only looked through for vaulted texts: never turned into text.
    assert _secrets_of(text) == {"pw"}


def test_a_key_too_big_to_turn_into_text_is_refused_by_name() -> None:
    text = "? 0x" + "f" * 4000 + "\n: 1\n"
    assert _refused_reason(vars_files=[("vars/main.yml", text)]) == (
        f"vars/main.yml can't be read: {scrub.UNREADABLE}"
    )
    # In a whole-file vault every value counts, whatever its key: the key isn't turned into
    # text, so nothing stops it.
    assert "1" in _secrets_of("", [("vars/vault.yml", encrypt_to_vault_envelope(text, "pw"))])


@pytest.mark.parametrize("error", [ValueError, OverflowError, KeyError, IndexError, AttributeError])
def test_each_error_ansible_refuses_a_file_for_is_a_refusal_naming_it(monkeypatch, error) -> None:
    def failing(text, values):
        raise error("the-files-contents-quoted")

    monkeypatch.setattr(scrub, "_load_yaml", failing)
    with pytest.raises(FileRefused) as refused:
        _readings("a: 1\n", "vars/x.yml", YamlValues())
    assert str(refused.value) == f"vars/x.yml can't be read: {scrub.UNREADABLE}"
    assert "quoted" not in str(refused.value)
    assert refused.value.__cause__ is None and refused.value.__suppress_context__


def test_a_walker_error_other_than_a_number_too_big_isnt_a_refusal() -> None:
    def broken(data) -> None:
        raise ValueError("a bug, not the file")

    with pytest.raises(ValueError, match="a bug, not the file") as raised:
        scrub._walk("vars/x.yml", broken, {})
    assert not isinstance(raised.value, FileRefused)
    with pytest.raises(FileRefused):
        scrub._walk("vars/x.yml", scrub._collect_named_values, {"db_password": 16**4000}, set())


# --- a base-60 integer too big, a timestamp tagged mapping ---------------------------------


def _base_60(size: int) -> str:
    """`db_password: 1:59:...:59` of about `size` bytes: one value."""
    return "db_password: 1" + ":59" * ((size - 20) // 3) + "\n"


def test_a_base_60_integer_too_big_is_refused_by_name_quickly() -> None:
    """PyYAML builds one in time growing with the square of its parts (480 KiB took about 9.5
    seconds, 1 MiB about 47), though it is one value: refused before it is
    built (scrub._int), as a decimal number over Python's digit limit is."""
    why = f"can't be read: {scrub.UNREADABLE}"
    start = time.monotonic()
    assert _refused_reason(playbook=_base_60(1024 * 1024)) == f"the playbook {why}"
    vars_file = _base_60(250 * 1024)  # under the 256 KiB a vars file may be
    assert _refused_reason(vars_files=[("group_vars/all.yml", vars_file)]) == (
        f"group_vars/all.yml {why}"
    )
    whole = encrypt_to_vault_envelope(vars_file, "pw")
    assert _refused_reason(vars_files=[("vars/vault.yml", whole)]) == f"vars/vault.yml {why}"
    assert time.monotonic() - start < 10


def test_an_ordinary_base_60_integer_is_still_collected() -> None:
    assert _secrets_of("", [("group_vars/all.yml", "db_password: 1:30:00\n")]) == {"pw", "5400"}
    whole = encrypt_to_vault_envelope("token: -1:30\n", "pw")
    assert _secrets_of("", [("vars/vault.yml", whole)]) == {"pw", "-90"}


@pytest.mark.parametrize(
    ("max_digits", "colons"), [(0, 2419), (640, 360), (4300, 2419), (5000, 2419), (100_000, 2419)]
)
def test_a_base_60_integer_is_refused_past_a_limit_on_its_parts(
    monkeypatch, max_digits: int, colons: int
) -> None:
    """Refused from `colons` ':' on: the fewest that make an integer in YAML's own form sure to
    pass min(sys.get_int_max_str_digits(), 4,300) digits (4,300 when it is 0, no limit); with
    one fewer it is read. A limit higher than 4,300 doesn't raise it."""
    assert colons == math.ceil(min(max_digits or 4300, 4300) / math.log10(60))
    monkeypatch.setattr(sys, "get_int_max_str_digits", lambda: max_digits)
    assert _read("a: 1" + ":0" * (colons - 1) + "\n") == [{"a": 60 ** (colons - 1)}]
    with pytest.raises(FileRefused) as refused:
        _read("a: 1" + ":0" * colons + "\n", "vars/x.yml")
    assert str(refused.value) == f"vars/x.yml can't be read: {scrub.UNREADABLE}"


def test_a_high_interpreter_digit_limit_doesnt_let_a_long_base_60_integer_in() -> None:
    """With the interpreter's own limit set far higher (PYTHONINTMAXSTRDIGITS), a 1 MiB base-60
    integer is still refused quickly. 1,000,000 digits: more than 1 MiB of parts would make,
    so a limit that followed the interpreter's would read it (in about 47 seconds)."""
    before = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(1_000_000)
    try:
        start = time.monotonic()
        assert _refused_reason(playbook=_base_60(1024 * 1024)) == (
            f"the playbook can't be read: {scrub.UNREADABLE}"
        )
        assert time.monotonic() - start < 10
    finally:
        sys.set_int_max_str_digits(before)


def test_a_tagged_integer_with_too_many_base_60_parts_is_refused_whatever_its_value() -> None:
    """`!!int` allows parts YAML's own form doesn't: `1:-59:-59:...` is 1, and Ansible reads it.
    The limit is on the parts, so with 2,420 parts it is refused all the same (no real file
    holds one); with 2,419 it is read."""
    from ansible.parsing.utils.yaml import from_yaml

    text = "db_password: !!int 1" + ":-59" * 2419 + "\n"
    assert from_yaml(text) == {"db_password": 1}
    assert _refused_reason(vars_files=[("vars/x.yml", text)]) == (
        f"vars/x.yml can't be read: {scrub.UNREADABLE}"
    )
    fewer = "db_password: !!int 1" + ":-59" * 2418 + "\n"
    assert _secrets_of("", [("vars/x.yml", fewer)]) == {"pw", "1"}


def test_a_long_base_60_float_is_refused_by_name_quickly() -> None:
    """A float has no such cost: it overflows (OverflowError) and is refused, as before."""
    start = time.monotonic()
    text = "db_password: 1" + ":1" * (1024 * 1024 // 2 - 20) + ".5\n"
    assert _refused_reason(playbook=text) == f"the playbook can't be read: {scrub.UNREADABLE}"
    assert time.monotonic() - start < 10


@pytest.mark.parametrize(
    "text",
    ["when: !!timestamp {=: 2001-01-01}\n", "- hosts: all\n  vars:\n    t: !!timestamp {=: 12}\n"],
)
def test_a_timestamp_tagged_mapping_is_refused_by_name(text: str) -> None:
    """PyYAML raises TypeError reading it; Ansible can't read it either."""
    from ansible.parsing.utils.yaml import from_yaml

    with pytest.raises(Exception):  # noqa: B017, PT011
        from_yaml(text)
    why = f"can't be read: {scrub.UNREADABLE}"
    assert _refused_reason(playbook=text) == f"the playbook {why}"
    assert _refused_reason(vars_files=[("group_vars/all.yml", text)]) == (
        f"group_vars/all.yml {why}"
    )
    whole = encrypt_to_vault_envelope(text, "pw")
    assert _refused_reason(vars_files=[("vars/vault.yml", whole)]) == f"vars/vault.yml {why}"


# --- the deadline for finding a job's secrets ------------------------------------------------


def _clock(monkeypatch, *times: float) -> list[float]:
    """app.vault.clock() returns each of `times` in turn, then the last for ever; returns the
    times it was read at."""
    from app import vault

    read: list[float] = []
    queue = list(times)

    def fake() -> float:
        value = queue.pop(0) if len(queue) > 1 else queue[0]
        read.append(value)
        return value

    monkeypatch.setattr(vault, "clock", fake)
    return read


def _collect_by(deadline: float, **kwargs) -> set[str]:
    return collect_secrets(
        ssh_key_pem=None,
        vault_password=kwargs.pop("vault_password", "pw"),
        playbook_text=kwargs.pop("playbook", "- hosts: all\n"),
        extra_vars=None,
        host_vars=[],
        repo_vars_texts=kwargs.pop("vars_files", ()),
        deadline=deadline,
        **kwargs,
    )


def test_a_collection_past_its_deadline_is_refused(monkeypatch) -> None:
    from app.vault import JOB_TOO_SLOW, PreparationTooSlow

    values = {f"v{i}": encrypt_to_vault_envelope(f"deadline-{i}", "pw") for i in range(3)}
    files = [_vars_file("vars/a.yml", values), ("vars/b.yml", "db_password: plain-b\n")]
    _clock(monkeypatch, 100.0)
    for password in ("pw", None):  # a check has no vault password: its reading is bounded too
        with pytest.raises(PreparationTooSlow) as late:
            _collect_by(50.0, vars_files=files, vault_password=password)
        assert str(late.value) == JOB_TOO_SLOW
    assert _key_cache_size() == 0

    # Time running out between files, or before a check: checked at each.
    for elapsed in range(1, 12):
        read = _clock(monkeypatch, *[0.0] * elapsed, 100.0)
        with pytest.raises(PreparationTooSlow):
            _collect_by(50.0, vars_files=files, vault_check_limit=10)
        assert len(read) == elapsed + 1  # nothing more once it was late


def test_a_collection_inside_its_deadline_is_unaffected(monkeypatch) -> None:
    values = {f"v{i}": encrypt_to_vault_envelope(f"in-time-{i}", "pw") for i in range(3)}
    files = [_vars_file("vars/a.yml", values), ("vars/b.yml", "db_password: plain-b\n")]
    expected = _collect_by(None, vars_files=files)
    read = _clock(monkeypatch, 50.0)
    assert _collect_by(50.0, vars_files=files, vault_check_limit=10) == expected
    assert {"in-time-0", "in-time-1", "in-time-2", "plain-b"} <= expected
    assert len(read) >= 3 + 2  # each check, and each file read and looked through


# The steps a collection may end on: reading a file, looking through a reading, decrypting.
_STEPS = {"parse": "_readings", "walk": "_walk", "decryption": "decrypt"}


def expire_during_last(monkeypatch, step: str) -> dict:
    """The clock (app.vault.clock) passes the 30 s during the last call of `step` (the last
    file read, the last reading looked through, or the last decryption) a collection makes,
    and at no other time. collect_secrets (also as app.jobs and app.lint call it) runs each
    collection twice for that: once with no deadline, counting the step's calls, then as
    asked, with the clock moved past the deadline as the last of those calls ends."""
    from ansible.parsing.vault import VaultLib

    from app import jobs, lint, vault

    now = [0.0]
    state = {"calls": 0, "last": None, "expired": False}
    monkeypatch.setattr(vault, "clock", lambda: now[0])
    owner = VaultLib if step == "decryption" else scrub
    real = getattr(owner, _STEPS[step])

    def counted(*args, **kwargs):
        try:
            return real(*args, **kwargs)
        finally:
            state["calls"] += 1
            if state["calls"] == state["last"]:
                now[0] = 31.0
                state["expired"] = True

    monkeypatch.setattr(owner, _STEPS[step], counted)
    collect = scrub.collect_secrets

    def twice(**kwargs) -> set[str]:
        state["calls"], state["last"] = 0, None
        collect(**{**kwargs, "deadline": None})
        assert state["calls"] > 0, f"no {step} to expire during"
        state["calls"], state["last"] = 0, state["calls"]
        return collect(**kwargs)

    for module in (scrub, jobs, lint):
        monkeypatch.setattr(module, "collect_secrets", twice)
    return state


@pytest.mark.parametrize("step", list(_STEPS))
def test_a_collection_whose_last_step_passes_the_deadline_is_refused(monkeypatch, step) -> None:
    """Time running out during the last step, with no read, walk or check after it to notice:
    refused all the same, before returning, and Ansible's kept keys still dropped."""
    from app.vault import PreparationTooSlow

    state = expire_during_last(monkeypatch, step)
    files = {
        "parse": [],  # the playbook's reading is all there is to do
        "walk": [("vars/a.yml", "db_password: plain-a\n")],
        "decryption": [_vars_file("vars/a.yml", {"v": encrypt_to_vault_envelope("dec", "pw")})],
    }[step]
    with pytest.raises(PreparationTooSlow):
        scrub.collect_secrets(
            ssh_key_pem=None,
            vault_password=None if step == "parse" else "pw",
            playbook_text="- hosts: all\n",
            extra_vars=None,
            host_vars=[],
            repo_vars_texts=files,
            deadline=30.0,
        )
    assert state["expired"] and state["calls"] == state["last"]  # expired during the last
    assert _key_cache_size() == 0


# --- the limit on YAML values one collection reads (MAX_YAML_VALUES) ------------------------


def _too_many(name: str, limit: int) -> str:
    return (
        f"{name} can't be read: too many YAML values (more than {limit:,} across the playbook"
        " and vars files)"
    )


def _list_of(count: int) -> str:
    """A YAML list holding `count` short values: count + 1 values (the list too)."""
    return "- 1\n" * count


def _with_limit(request, monkeypatch, limit: int) -> int:
    """MAX_YAML_VALUES set to `limit`, read with libyaml's parser or with PyYAML's own (where
    PyYAML has no libyaml), as `request.param` says."""
    monkeypatch.setattr(yaml_limits, "MAX_YAML_VALUES", limit)
    if request.param == "pure-python":
        monkeypatch.setattr(scrub, "_SecretsLoader", _secrets_loader(BoundedLoader))
    else:
        assert yaml.__with_libyaml__
        assert issubclass(scrub._SecretsLoader, yaml.cyaml.CParser)
    return limit


@pytest.fixture(params=["libyaml", "pure-python"])
def small_limit(request, monkeypatch) -> int:
    """A limit of 10, with each reader: both count the same."""
    return _with_limit(request, monkeypatch, 10)


@pytest.fixture(params=["libyaml", "pure-python"])
def limit_1000(request, monkeypatch) -> int:
    """A limit of 1,000, with each reader, for files the YAML reader gives up on: libyaml
    reads a short input's tokens ahead before handing out any value, so a failure in a file
    of a few hundred bytes may come before anything is counted; in longer ones the values
    before it are counted as they are read."""
    return _with_limit(request, monkeypatch, 1000)


def test_the_real_limit_and_its_reason() -> None:
    assert yaml_limits.MAX_YAML_VALUES == 250_000
    assert YamlValues().limit == 250_000
    assert scrub.too_many_values(yaml_limits.MAX_YAML_VALUES) == (
        "too many YAML values (more than 250,000 across the playbook and vars files)"
    )


def test_the_refusal_is_no_error_the_reader_treats_otherwise() -> None:
    """Not YAML's own error (a file that isn't YAML counts as empty), nor one of the errors of
    a value that can't be read: caught first, and a refusal of its own."""
    refusal = yaml_limits.TooManyValues
    assert not issubclass(refusal, (yaml.YAMLError, UnicodeEncodeError, ValueError))
    assert not issubclass(refusal, (OverflowError, KeyError, IndexError, AttributeError))
    assert not issubclass(refusal, (RecursionError, scrub._NumberTooBig))


def test_just_under_and_just_over_the_limit(small_limit) -> None:
    assert _secrets_of("", [("vars/x.yml", _list_of(9))]) == {"pw"}  # 10 values
    reason = _refused_reason(vars_files=[("vars/x.yml", _list_of(10))])  # 11
    assert reason == _too_many("vars/x.yml", small_limit)


def test_a_check_counts_the_same(small_limit) -> None:
    """A check has no vault password: its reading is counted all the same."""
    assert _secrets_of("", [("vars/x.yml", _list_of(9))], vault_password=None) == set()
    reason = _refused_reason(vars_files=[("vars/x.yml", _list_of(10))], vault_password=None)
    assert reason == _too_many("vars/x.yml", small_limit)


def test_the_count_runs_across_files_and_names_the_file_it_passed_in(small_limit) -> None:
    files = [("vars/a.yml", _list_of(5)), ("vars/b.yml", _list_of(5))]  # 6 each
    assert _refused_reason(vars_files=files) == _too_many("vars/b.yml", small_limit)
    files = [("vars/a.yml", _list_of(5)), ("vars/b.yml", _list_of(3))]  # 6 and 4
    assert _secrets_of("", files) == {"pw"}


def test_the_playbook_counts(small_limit) -> None:
    assert _refused_reason(playbook=_list_of(10)) == _too_many("the playbook", small_limit)
    files = [("vars/a.yml", _list_of(4))]  # 5
    assert _refused_reason(playbook=_list_of(5), vars_files=files) == (  # 6, then 5
        _too_many("vars/a.yml", small_limit)
    )
    assert _secrets_of(_list_of(4), files) == {"pw"}  # 5 and 5


def test_a_json_looking_file_counts_as_it_is_read_as_yaml_too(small_limit) -> None:
    # The mapping, 2 keys, the text, the list and its values: 11 in YAML.
    text = json.dumps({"db_password": "json-secret-1", "n": list(range(6))})
    assert _refused_reason(vars_files=[("vars/x.json", text)]) == (
        _too_many("vars/x.json", small_limit)
    )
    text = json.dumps({"db_password": "json-secret-1", "n": list(range(5))})  # 10
    assert "json-secret-1" in _secrets_of("", [("vars/x.json", text)])


def test_a_whole_file_vault_counts_once_decrypted(small_limit) -> None:
    vaulted = encrypt_to_vault_envelope(_list_of(10), "pw")  # one value as it is stored
    files = [("vars/vault.yml", vaulted)]
    assert _refused_reason(vars_files=files) == _too_many("vars/vault.yml", small_limit)
    # Without the vault password (a check) it isn't read: nothing in it is counted.
    assert _secrets_of("", files, vault_password=None) == set()
    small = encrypt_to_vault_envelope(_list_of(9), "pw")
    assert "1" in _secrets_of("", [("vars/vault.yml", small)])  # every value of it counts


def test_a_whole_file_vault_playbook_counts_once_decrypted(small_limit) -> None:
    playbook = encrypt_to_vault_envelope(_list_of(10), "pw")
    assert _refused_reason(playbook=playbook) == _too_many("the playbook", small_limit)
    assert _secrets_of(playbook, vault_password=None) == set()


def test_aliases_count_each_time(small_limit) -> None:
    # The mapping, 2 keys, the anchored list, its value, the second list: 6; and 4 aliases.
    text = "a: &x [1]\nb: [*x, *x, *x, *x]\n"
    assert _secrets_of("", [("vars/x.yml", text)]) == {"pw"}  # 10
    reason = _refused_reason(vars_files=[("vars/x.yml", text.replace("]\n", ", *x]\n"))])
    assert reason == _too_many("vars/x.yml", small_limit)


def test_keys_and_maps_count(small_limit) -> None:
    text = "a: {b: 1, c: 2}\nd: 3\n"  # 2 mappings, 4 keys, 3 values: 9
    assert _secrets_of("", [("vars/x.yml", text)]) == {"pw"}
    text = "a: {b: 1, c: 2}\nd: [3]\n"  # 10
    assert _secrets_of("", [("vars/x.yml", text)]) == {"pw"}
    text = "a: {b: 1, c: 2}\nd: [3]\ne: \n"  # 12
    assert _refused_reason(vars_files=[("vars/x.yml", text)]) == (
        _too_many("vars/x.yml", small_limit)
    )


def test_reading_stops_at_the_limit(small_limit) -> None:
    """Refused as soon as the count passes the limit: what follows in the file is never read,
    so a value there that can't be read, or broken YAML, doesn't change the reason."""
    for after in ("- 2001-13-45\n", "- [unclosed\n", "- 0x" + "f" * 4400 + "\n"):
        values = YamlValues()
        with pytest.raises(FileRefused) as refused:
            _readings(_list_of(12) + after, "vars/x.yml", values)
        assert str(refused.value) == _too_many("vars/x.yml", small_limit)
        assert values.count == small_limit + 1  # not one value more
        assert refused.value.__cause__ is None and refused.value.__suppress_context__


def test_the_refusal_quotes_nothing_from_the_file(small_limit) -> None:
    text = "db_password: file-secret-77ab\n" + "x: [" + ", ".join(["sec-ret"] * 20) + "]\n"
    reason = _refused_reason(vars_files=[("vars/x.yml", text)])
    assert reason == _too_many("vars/x.yml", small_limit)
    assert "secret-77ab" not in reason and "sec-ret" not in reason


def test_one_collections_count_doesnt_carry_into_the_next(small_limit) -> None:
    files = [("vars/a.yml", _list_of(7))]  # 8 values of 10
    for _ in range(3):
        assert _secrets_of("", files) == {"pw"}
    # Nor does a refused one's.
    with pytest.raises(FileRefused):
        _secrets_of("", [("vars/a.yml", _list_of(20))])
    assert _secrets_of("", files) == {"pw"}


def test_each_collection_counts_on_its_own(monkeypatch) -> None:
    made: list[YamlValues] = []
    real = scrub.YamlValues

    def recorded(*args, **kwargs) -> YamlValues:
        made.append(real(*args, **kwargs))
        return made[-1]

    monkeypatch.setattr(scrub, "YamlValues", recorded)
    _secrets_of("- hosts: all\n", [("vars/a.yml", _list_of(3))])
    _secrets_of("", [("vars/a.yml", _list_of(1))])
    assert [values.count for values in made] == [4 + 4, 2]  # the playbook's 4 too
    assert made[0] is not made[1]


def test_values_that_arent_read_as_yaml_dont_count(small_limit) -> None:
    """Extra vars and host vars arrive already read, and an inline vaulted value is only
    decrypted (where it sits in the file was counted)."""
    many = {f"k{i}": i for i in range(50)}
    assert _secrets_of("", extra_vars={"db_password": "ev-secret", **many}, host_vars=[many]) >= {
        "ev-secret"
    }
    inline = _vars_file("vars/a.yml", {"v": encrypt_to_vault_envelope(_list_of(50), "pw")})
    assert _list_of(50) in _secrets_of("", [inline])


def test_a_json_only_file_the_yaml_reader_gives_up_on_early_counts_next_to_nothing(
    monkeypatch,
) -> None:
    """libyaml refuses the lone surrogate before reading on: the file is read as JSON alone,
    and reading JSON is fast."""
    monkeypatch.setattr(yaml_limits, "MAX_YAML_VALUES", 10)
    text = json.dumps({"db_password": "json-only-secret", "x": "\ud800", "n": list(range(50))})
    assert _read(text) == [json.loads(text)]  # JSON's reading only
    assert "json-only-secret" in _secrets_of("", [("vars/x.json", text)])


# A key longer than YAML allows a simple key (1,024 characters): JSON reads it, neither YAML
# reader does, and both give up only when they reach it.
_LONG_KEY = '"' + "k" * 2000 + '": 1'


def _json_numbers(count: int, before: str = "", after: str = "") -> str:
    """A JSON object with a secret and a list of `count` numbers, `before` and `after` other
    entries."""
    numbers = ", ".join(["1"] * count)
    return f'{{{before}"db_password": "json-secret-6e0f", "n": [{numbers}]{after}}}'


def test_values_read_before_yaml_gives_up_on_a_json_file_count(limit_1000) -> None:
    """The time was spent all the same: the values the YAML reader read before it gave up
    count, so a long JSON-only file can reach the limit."""
    late = _json_numbers(3000, after=f", {_LONG_KEY}")
    assert json.loads(late)["n"] == [1] * 3000
    assert _refused_reason(vars_files=[("vars/x.json", late)]) == (
        _too_many("vars/x.json", limit_1000)
    )
    values = YamlValues()
    with pytest.raises(FileRefused):
        _readings(late, "vars/x.json", values)
    assert values.count == limit_1000 + 1  # stopped there, as for any file

    # Under the limit: read as JSON alone, and what YAML read before giving up still counts
    # toward the next file.
    partial = _json_numbers(600, after=f", {_LONG_KEY}")
    values = YamlValues()
    assert _readings(partial, "vars/x.json", values) == [json.loads(partial)]
    assert 600 <= values.count < 700
    assert "json-secret-6e0f" in _secrets_of("", [("vars/x.json", partial)])
    files = [("vars/a.json", partial), ("vars/b.yml", _list_of(500))]
    assert _refused_reason(vars_files=files) == _too_many("vars/b.yml", limit_1000)

    # Given up on at once: next to nothing counts.
    early = _json_numbers(3000, before=f"{_LONG_KEY}, ")
    values = YamlValues()
    assert _readings(early, "vars/x.json", values) == [json.loads(early)]
    assert values.count < 10
    assert "json-secret-6e0f" in _secrets_of("", [("vars/x.json", early)])


def test_values_read_before_a_late_lone_surrogate_count(limit_1000) -> None:
    """libyaml gives up on the lone surrogate when it reaches it, after the values before it;
    PyYAML's own reader reads the file to the end. Either way it is refused."""
    numbers = ", ".join(["1"] * 3000)
    text = f'{{"db_password": "x", "n": [{numbers}], "y": "\\ud800"}}'
    assert _refused_reason(vars_files=[("vars/x.json", text)]) == (
        _too_many("vars/x.json", limit_1000)
    )


def test_values_read_before_broken_yaml_count(limit_1000) -> None:
    """A broken file counts as empty, but the values read before the reader gave up count."""
    late = _list_of(3000) + "- [unclosed\n"
    assert _refused_reason(vars_files=[("vars/x.yml", late)]) == (
        _too_many("vars/x.yml", limit_1000)
    )
    partial = _list_of(600) + "- [unclosed\n"
    values = YamlValues()
    assert _readings(partial, "vars/x.yml", values) == []  # not YAML: empty
    assert values.count == 603  # the list, its 600 entries, the unclosed list and its entry
    files = [("vars/a.yml", partial), ("vars/b.yml", _list_of(500))]
    assert _refused_reason(vars_files=files) == _too_many("vars/b.yml", limit_1000)

    early = "a: b: c\n" + _list_of(3000)
    values = YamlValues()
    assert _readings(early, "vars/x.yml", values) == []
    assert values.count < 10
    assert _secrets_of("", [("vars/x.yml", early)]) == {"pw"}


def test_a_file_with_more_documents_counts_as_before(small_limit) -> None:
    """As yaml.load: one document only; a second makes the file not YAML (it counts as empty
    unless it reads as JSON), as before the limit."""
    assert _secrets_of("", [("vars/x.yml", "---\ndb_password: d1-secret\n---\na: 1\n")]) == {"pw"}


def test_other_readers_dont_count(monkeypatch) -> None:
    """Only secret collection and saving a playbook count: the repository sync and the other
    readers use the merge-limited loaders, unchanged."""
    from app.yaml_limits import CBoundedLoader, safe_load

    monkeypatch.setattr(yaml_limits, "MAX_YAML_VALUES", 10)
    text = _list_of(50)
    assert safe_load(text) == [1] * 50
    assert safe_load(text, CBoundedLoader) == [1] * 50
    assert yaml.load(text, Loader=scrub._PlaybookLoader) == [1] * 50  # noqa: S506
    assert not hasattr(BoundedLoader, "_yaml_values")
    with pytest.raises(TypeError):
        scrub._SecretsLoader(text)  # a count must be given: never one of its own


def test_a_secret_under_the_limit_is_still_found(small_limit) -> None:
    text = "db_password: under-limit-secret\nx: [1, 2]\n"
    assert "under-limit-secret" in _secrets_of("", [("vars/x.yml", text)])


def _timed_collection(files: list[tuple[str, str]]) -> tuple[float, Exception | None]:
    import time

    start = time.monotonic()
    try:
        collect_secrets(
            ssh_key_pem=None,
            vault_password=None,
            playbook_text="- hosts: all\n",
            extra_vars=None,
            host_vars=[],
            repo_vars_texts=files,
        )
    except FileRefused as exc:
        return time.monotonic() - start, exc
    return time.monotonic() - start, None


def test_four_mib_of_short_values_is_refused_well_inside_the_preparation_time(capsys) -> None:
    """16 vars files of 256 KiB (the byte limits' most) of the shortest list entries, with the
    real limit: about 1.1 million values, which took most of the 30 s a job's preparation may
    take (app.vault.PREPARE_SECONDS). Refused once 250,000 have been read."""
    from app.git_sync import MAX_VARS_FILE_BYTES, MAX_VARS_TOTAL_BYTES
    from app.vault import PREPARE_SECONDS

    text = _list_of(MAX_VARS_FILE_BYTES // 4)
    files = [(f"vars/f{i:02}.yml", text) for i in range(MAX_VARS_TOTAL_BYTES // len(text))]
    assert len(files) == 16 and sum(len(t) for _, t in files) == MAX_VARS_TOTAL_BYTES
    refused_in, refused = _timed_collection(files)
    assert refused is not None
    assert str(refused) == _too_many("vars/f03.yml", yaml_limits.MAX_YAML_VALUES)  # 65,537 a file

    # Just under the limit (with the playbook's 4 values): read in full.
    under = [(f"vars/f{i}.yml", _list_of(62_498)) for i in range(3)]
    under.append(("vars/f3.yml", _list_of(250_000 - 4 - 3 * 62_499 - 1)))
    collected_in, refused = _timed_collection(under)
    assert refused is None
    with capsys.disabled():
        sys.stdout.write(
            f"\n4 MiB of short values refused in {refused_in:.2f} s;"
            f" 250,000 values collected in {collected_in:.2f} s\n"
        )
    assert refused_in < PREPARE_SECONDS / 2
