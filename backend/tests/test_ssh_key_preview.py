"""Finding the keys a run's authorized_key tasks would install (app.ssh_key_preview), with the
network stubbed: where tasks are found, how `key:` is filled in, and everything that is
refused rather than guessed."""

import base64
import json
import os
import struct
import time

import pytest
from jinja2.exceptions import SecurityError

from app import safe_fetch
from app.ssh_key_preview import (
    MAX_LOOP_ITEMS,
    MAX_PLAYS,
    MAX_TASKS_VISITED,
    MAX_TEMPLATE_CHARS,
    MAX_URL_CHARS,
    MAX_URLS,
    MAX_VALUE_CHARS,
    NOT_TEXT,
    Source,
    _extra_var_urls,
    _NotText,
    _plain_name,
    _string,
    parse_key_line,
    preview,
    read_key_lines,
)


def make_key(key_type: str = "ssh-ed25519") -> str:
    """A made-up public key blob of `key_type` (random bytes, nobody's key)."""
    blob = struct.pack(">I", len(key_type)) + key_type.encode()
    blob += struct.pack(">I", 32) + os.urandom(32)
    return base64.b64encode(blob).decode()


KEY_A = f"ssh-ed25519 {make_key()} alice@example.com"
KEY_B = f"ssh-rsa {make_key('ssh-rsa')} bob@example.org"


class FakeNet:
    """Stands in for app.safe_fetch.get_text: pages by URL, and every URL asked for."""

    def __init__(self, pages: dict[str, str | Exception] | None = None) -> None:
        self.pages = pages or {}
        self.asked: list[str] = []

    def __call__(
        self, url: str, *, deadline: float, contacted: list[str] | None = None
    ) -> safe_fetch.Page:
        self.asked.append(url)
        host = url.split("/")[2]
        if contacted is not None and host not in contacted:
            contacted.append(host)
        page = self.pages.get(url, safe_fetch.FetchFailed("not found (the server answered 404)"))
        if isinstance(page, Exception):
            raise page
        return safe_fetch.Page(page, False)


def _play(tasks: str, extra: str = "") -> str:
    return f"- hosts: all\n{extra}  tasks:\n{tasks}"


def _task(key: str = "{{ k }}", module: str = "ansible.posix.authorized_key", **args) -> str:
    lines = [f"    - name: add\n      {module}:\n        user: deploy\n        key: '{key}'\n"]
    lines += [f"        {name}: {value}\n" for name, value in args.items()]
    return "".join(lines)


def run(text: str, extra_vars: dict | None = None, net: FakeNet | None = None):
    return preview(text, extra_vars or {}, fetch=net or FakeNet())


def only(text: str, extra_vars: dict | None = None, net: FakeNet | None = None) -> Source:
    result = run(text, extra_vars, net)
    assert len(result.sources) == 1, result
    return result.sources[0]


# ------------------------------------------------------------------ where tasks are found


@pytest.mark.parametrize(
    "module",
    [
        "authorized_key",
        "ansible.posix.authorized_key",
        "ansible.builtin.authorized_key",
        "ansible.legacy.authorized_key",
    ],
)
def test_every_name_of_the_module_is_found(module: str) -> None:
    source = only(_play(_task(module=module)), {"k": KEY_A})
    assert source.status == "ok"
    assert [k.comment for k in source.keys] == ["alice@example.com"]


@pytest.mark.parametrize("section", ["pre_tasks", "tasks", "post_tasks", "handlers"])
def test_tasks_are_found_in_every_task_list_of_a_play(section: str) -> None:
    text = f"- hosts: all\n  {section}:\n" + _task()
    source = only(text, {"k": KEY_A})
    assert source.status == "ok" and len(source.keys) == 1


def test_tasks_inside_blocks_rescue_and_always_are_found_nested() -> None:
    text = """
- hosts: all
  tasks:
    - block:
        - block:
            - authorized_key: {user: a, key: "{{ k }}"}
          rescue:
            - authorized_key: {user: b, key: "{{ k }}"}
      always:
        - authorized_key: {user: c, key: "{{ k }}"}
"""
    result = run(text, {"k": KEY_A})
    assert [s.status for s in result.sources] == ["ok", "ok", "ok"]


def test_action_and_key_value_forms_are_read() -> None:
    text = f"""
- hosts: all
  tasks:
    - action: authorized_key user=deploy key="{KEY_A}"
    - local_action: {{module: ansible.posix.authorized_key, user: deploy, key: "{KEY_B}"}}
    - authorized_key:
      args: {{user: deploy, key: "{KEY_A}"}}
"""
    result = run(text)
    assert [len(s.keys) for s in result.sources] == [1, 1, 1]


def test_other_modules_and_odd_shapes_are_ignored() -> None:
    text = """
- hosts: all
  tasks:
    - debug: {msg: hello}
    - "not a task"
    - authorized_key: [not, a, dict]
- just a string
"""
    result = run(text)
    assert [(s.status, s.reason) for s in result.sources] == [
        ("depends", "its arguments can't be read")
    ]


@pytest.mark.parametrize(
    "text",
    ["", "# only a comment\n", "- hosts: all\n  tasks: []\n", "- hosts: all\n", "[]\n"],
)
def test_a_playbook_with_no_tasks_has_nothing_to_show(text: str) -> None:
    result = run(text)
    assert result.sources == [] and result.notes == []


def test_broken_yaml_is_reported() -> None:
    result = run("- hosts: all\n  tasks: [\n")
    assert result.sources == []
    assert result.notes == ["The playbook couldn't be read as YAML."]
    assert run("hosts: all\n").notes == ["The playbook isn't a list of plays."]


def test_roles_included_files_and_imported_playbooks_are_noted_not_read() -> None:
    text = """
- import_playbook: other.yml
- hosts: all
  roles: [users]
  tasks:
    - include_tasks: keys.yml
"""
    result = run(text)
    assert result.sources == []
    assert result.notes == [
        "Playbooks it imports aren't read.",
        "Tasks in roles and included files aren't read.",
    ]


@pytest.mark.parametrize(
    ("levels", "width", "note"),
    [
        (9, 2, "Only the first 50 are shown."),
        (9, 4, "The playbook is too large to preview fully."),
    ],
)
def test_an_alias_bomb_of_task_lists_stays_bounded(levels: int, width: int, note: str) -> None:
    lines = ["- hosts: all", "  vars:", "    l0: &l0 [{authorized_key: {user: a, key: x}}]"]
    for level in range(1, levels + 1):
        blocks = ", ".join([f"{{block: *l{level - 1}}}"] * width)
        lines.append(f"    l{level}: &l{level} [{blocks}]")
    lines.append(f"  tasks: *l{levels}")
    result = run("\n".join(lines) + "\n")
    assert len(result.sources) <= 50
    assert note in result.notes


def test_blocks_nested_too_deeply_are_not_read() -> None:
    task = "{authorized_key: {user: a, key: x}}"
    for _ in range(12):
        task = f"{{block: [{task}]}}"
    assert run(f"- hosts: all\n  tasks: [{task}]\n").sources == []


# ------------------------------------------------------------------ filling in key:


def test_a_url_built_from_an_extra_var_is_fetched() -> None:
    net = FakeNet({"https://keys.example.com/jdoe-example.keys": f"{KEY_A}\n{KEY_B}\n"})
    text = _play(_task("https://keys.example.com/{{ github_user | lower | trim }}.keys"))
    source = only(text, {"github_user": " JDoe-Example "}, net)
    assert source.url == "https://keys.example.com/jdoe-example.keys"
    assert net.asked == ["https://keys.example.com/jdoe-example.keys"]
    assert [(k.type, k.comment) for k in source.keys] == [
        ("ssh-ed25519", "alice@example.com"),
        ("ssh-rsa", "bob@example.org"),
    ]
    assert all(k.fingerprint.startswith("SHA256:") for k in source.keys)


def test_play_vars_built_from_extra_vars_and_task_vars_outranking_them() -> None:
    text = """
- hosts: all
  vars:
    keys_url: "https://keys.example.com/{{ who }}.keys"
    who: nobody
  tasks:
    - authorized_key: {user: a, key: "{{ keys_url }}"}
    - authorized_key: {user: b, key: "{{ keys_url }}"}
      vars: {who: from-task}
    - block:
        - authorized_key: {user: c, key: "{{ keys_url }}"}
      vars: {who: from-block}
"""
    urls = [s.url for s in run(text).sources]
    assert urls == [
        "https://keys.example.com/nobody.keys",
        "https://keys.example.com/from-task.keys",
        "https://keys.example.com/from-block.keys",
    ]
    # Extra vars outrank everything the playbook sets.
    urls = [s.url for s in run(text, {"who": "jdoe-example"}).sources]
    assert urls == ["https://keys.example.com/jdoe-example.keys"] * 3


def test_a_loop_is_filled_in_once_per_item() -> None:
    text = """
- hosts: all
  tasks:
    - authorized_key: {user: "{{ item.user }}", key: "https://keys.example.com/{{ item.gh }}.keys"}
      loop: "{{ people }}"
    - authorized_key: {user: x, key: "https://keys.example.com/{{ who }}.keys"}
      with_items: [[a, b], c]
      loop_control: {loop_var: who}
"""
    people = [{"user": "u1", "gh": "one"}, {"user": "u2", "gh": "two"}]
    result = run(text, {"people": people})
    assert [(s.item, s.url) for s in result.sources] == [
        (1, "https://keys.example.com/one.keys"),
        (2, "https://keys.example.com/two.keys"),
        (1, "https://keys.example.com/a.keys"),
        (2, "https://keys.example.com/b.keys"),
        (3, "https://keys.example.com/c.keys"),
    ]


def test_long_loops_are_cut_and_other_loops_are_not_guessed() -> None:
    text = """
- hosts: all
  tasks:
    - authorized_key: {user: x, key: "{{ item }}"}
      loop: "{{ many }}"
    - authorized_key: {user: x, key: "{{ item }}"}
      with_fileglob: ["keys/*.pub"]
    - authorized_key: {user: x, key: "{{ item }}"}
      loop: "{{ many | join(',') }}"
    - authorized_key: {user: x, key: "{{ item }}"}
      loop: "{{ text }}"
"""
    result = run(text, {"many": [KEY_A] * 30, "text": "not a list"})
    assert sum(1 for s in result.sources if s.status == "ok") == MAX_LOOP_ITEMS
    assert f"Only the first {MAX_LOOP_ITEMS} items of a loop are shown." in result.notes
    reasons = [s.reason for s in result.sources if s.status != "ok"]
    assert reasons == [
        "uses with_fileglob",
        "its loop is built by a template the preview doesn't run",
        "its loop isn't a list",
    ]


def test_state_absent_lists_keys_that_are_removed() -> None:
    source = only(_play(_task(state="absent")), {"k": KEY_A})
    assert source.removes is True and len(source.keys) == 1
    templated = only(_play(_task(state="'{{ how }}'")), {"k": KEY_A, "how": "present"})
    assert templated.removes is False
    odd = only(_play(_task(state="latest")), {"k": KEY_A})
    assert (odd.status, odd.reason) == ("depends", "its state isn't present or absent")


def test_literal_key_lines_are_read_on_the_spot() -> None:
    text = f"""
- hosts: all
  tasks:
    - authorized_key:
        user: deploy
        key: |
          # the team
          {KEY_A}

          {KEY_B}
          not a key at all
"""
    net = FakeNet()
    source = only(text, net=net)
    assert net.asked == []
    assert [k.comment for k in source.keys] == ["alice@example.com", "bob@example.org"]
    assert source.other_lines == 1


def test_a_task_without_a_key_or_with_a_non_text_key() -> None:
    text = """
- hosts: all
  tasks:
    - authorized_key: {user: deploy}
    - authorized_key: {user: deploy, key: [a, b]}
"""
    assert [(s.status, s.reason) for s in run(text).sources] == [
        ("depends", "it has no key"),
        ("refused", NOT_TEXT),
    ]


# ------------------------------------------------------------------ refused, not guessed


@pytest.mark.parametrize(
    ("key", "reason"),
    [
        ("{{ lookup('file', '/etc/passwd') }}", "depends on a lookup, which only the run can do"),
        ("{{ query('env', 'HOME') }}", "depends on a lookup, which only the run can do"),
        ("{{ q }}", "depends on a lookup, which only the run can do"),
        ("{{ k | b64decode }}", "depends on the filter b64decode, which the preview doesn't run"),
        ("{{ k is file }}", "depends on the test file, which the preview doesn't run"),
        ("{{ github_user }}", "depends on github_user"),
        ("{{ inventory_hostname }}", "depends on inventory_hostname"),
        ("{{ k.upper() }}", "calls a function, which the preview doesn't run"),
        ("{{ range(10) }}", "calls a function, which the preview doesn't run"),
        ("{% for x in k %}{{ x }}{% endfor %}", "uses a template statement ({% %}), which the"),
        ("{{ k.__class__ }}", "can't be filled in before the run"),
        ("{{ k.missing }}", "can't be filled in before the run"),
        ("{{ 9 ** 9 }}", "can't be filled in before the run"),
        ('{{ "%999999s" % k }}', "can't be filled in before the run"),
        ("{{ k * 100000 }}", "the filled-in text would be too long"),
        ("{{ n * n * n * n * n * n * n * n * n * n }}", "the filled-in text would be too long"),
        ('{{ k | replace("a", k * 100, -1) }}', "the filled-in text would be too long"),
        ('{{ k | replace("", k) | replace("", k) }}', "the filled-in text would be too long"),
        ("{{ k | join(k * 200) }}", "the filled-in text would be too long"),
        ("{{ unclosed", "can't be filled in before the run"),
        ('{{ "{{" }} k }}', "can't be filled in before the run: it still holds a template"),
    ],
)
def test_what_cant_be_filled_in_safely_is_refused(key: str, reason: str) -> None:
    source = only(_play(_task(key.replace("'", "''"))), {"k": "abcdefghij" * 10, "n": 10**60})
    assert source.status == "depends"
    assert source.reason.startswith(reason)
    assert source.keys == []


def test_an_over_long_template_is_refused() -> None:
    key = "{{ k }}" + " " * MAX_TEMPLATE_CHARS
    source = only(_play(_task(key)), {"k": KEY_A})
    assert (source.status, source.reason) == ("depends", "its template is too long to fill in")
    long_value = only(_play(_task()), {"k": "x" * 20000})
    assert long_value.reason == "k is too long to preview"


def test_masked_values_are_reported_as_hidden() -> None:
    text = _play(_task("https://keys.example.com/{{ who }}.keys"))
    for mask in ("[REDACTED]", "[HIDDEN]"):
        source = only(text, {"who": mask})
        assert source.status == "hidden"
        assert source.reason == "who is hidden: retype it to preview"
    built = only(_play(_task("{{ a ~ b }}")), {"a": "[REDA", "b": "CTED]"})
    assert built.status == "hidden"


def test_vault_values_are_not_decrypted() -> None:
    text = """
- hosts: all
  vars:
    secret_key: !vault |
      $ANSIBLE_VAULT;1.1;AES256
      6162636465
  tasks:
    - authorized_key: {user: a, key: "{{ secret_key }}"}
    - authorized_key: {user: b, key: "{{ from_form }}"}
"""
    result = run(text, {"from_form": "$ANSIBLE_VAULT;1.1;AES256\n6162"})
    assert [(s.status, s.reason) for s in result.sources] == [
        ("depends", "secret_key is encrypted with Ansible Vault"),
        ("depends", "from_form is encrypted with Ansible Vault"),
    ]


def test_variables_something_else_may_set_are_not_trusted() -> None:
    text = """
- hosts: all
  vars: {who: from-play}
  tasks:
    - set_fact: {who: changed-at-run-time}
    - command: echo
      register: picked
    - authorized_key: {user: a, key: "https://keys.example.com/{{ who }}.keys"}
    - authorized_key: {user: b, key: "https://keys.example.com/{{ picked }}.keys"}
- hosts: all
  vars_files: [vars.yml]
  vars: {who: from-play}
  tasks:
    - authorized_key: {user: c, key: "https://keys.example.com/{{ who }}.keys"}
- hosts: all
  vars: {who: from-play}
  tasks:
    - include_vars: more.yml
    - authorized_key: {user: d, key: "https://keys.example.com/{{ who }}.keys"}
"""
    result = run(text)
    assert [s.reason for s in result.sources] == [
        "depends on who",
        "depends on picked",
        "depends on who",
        "depends on who",
    ]
    # Extra vars still win over all of them.
    urls = [s.url for s in run(text, {"who": "x", "picked": "y"}).sources]
    assert (
        urls
        == ["https://keys.example.com/x.keys", "https://keys.example.com/y.keys"]
        + ["https://keys.example.com/x.keys"] * 2
    )


def test_variables_built_from_themselves_or_too_deeply_are_refused() -> None:
    text = """
- hosts: all
  vars:
    a: "{{ b }}"
    b: "{{ a }}"
    v1: "{{ v2 }}"
    v2: "{{ v3 }}"
    v3: "{{ v4 }}"
    v4: "{{ v5 }}"
    v5: "{{ v6 }}"
    v6: end
  tasks:
    - authorized_key: {user: a, key: "{{ a }}"}
    - authorized_key: {user: b, key: "{{ v1 }}"}
"""
    reasons = [s.reason for s in run(text).sources]
    assert reasons == ["a refers to itself", "v6 is built from too many other variables"]


def test_deeply_nested_extra_vars_are_refused() -> None:
    nested: list = ["x"]
    for _ in range(50):
        nested = [nested]
    source = only(_play(_task()), {"k": nested})
    assert source.reason == "k is nested too deeply to preview"


def test_too_much_filling_in_runs_out_of_budget() -> None:
    # v0 uses five variables, each of those five more, and so on: 156 renders per task.
    def refs(level: int) -> str:
        return "".join(f"{{{{ l{level}_{i} }}}}" for i in range(5))

    play_vars = [f'    v0: "{refs(1)}"']
    for level in range(1, 4):
        play_vars += [f'    l{level}_{i}: "{refs(level + 1)}"' for i in range(5)]
    play_vars += [f"    l4_{i}: x" for i in range(5)]
    text = "- hosts: all\n  vars:\n" + "\n".join(play_vars) + "\n  tasks:\n"
    reasons = [s.reason for s in run(text + _task("{{ v0 }}") * 3).sources]
    assert reasons[0] is None
    assert "the playbook needs too much filling in to preview" in reasons


# ------------------------------------------------------------------ URLs and extra vars


def test_key_urls_named_in_the_extra_vars_are_checked_once() -> None:
    url = "https://keys.example.com/jdoe-example.keys"
    net = FakeNet({url: KEY_A, "https://example.com/team.keys": KEY_B})
    text = _play(_task("{{ k }}"))
    result = run(
        text,
        {"k": url, "same": url, "more": ["https://example.com/team.keys", 3], "x": "https://a"},
        net,
    )
    assert [(s.origin, s.variable, s.url) for s in result.sources] == [
        ("task", None, url),
        ("extra_vars", "more", "https://example.com/team.keys"),
    ]
    assert net.asked == [url, "https://example.com/team.keys"]


def test_the_same_url_is_fetched_once_and_at_most_five_per_preview() -> None:
    urls = [f"https://example.com/u{i}.keys" for i in range(MAX_URLS + 2)]
    net = FakeNet(dict.fromkeys(urls, KEY_A))
    tasks = _task("{{ item }}").rstrip("\n") + "\n      loop: '{{ urls }}'\n" + _task(urls[0])
    result = run(_play(tasks), {"urls": urls}, net)
    assert net.asked == urls[:MAX_URLS]
    statuses = [s.status for s in result.sources]
    assert statuses == ["ok"] * MAX_URLS + ["refused", "refused", "ok"]
    assert result.sources[MAX_URLS].reason == "not fetched: at most 5 addresses per preview"
    assert result.hosts == ["example.com"]


def test_fetch_failures_and_refusals_are_reported() -> None:
    net = FakeNet(
        {
            "https://example.com/gone.keys": safe_fetch.FetchFailed(
                "not found (the server answered 404)"
            ),
            "https://example.com/lan.keys": safe_fetch.DestinationError(safe_fetch.NOT_REACHABLE),
        }
    )
    text = """
- hosts: all
  tasks:
    - authorized_key: {user: a, key: "https://example.com/gone.keys"}
    - authorized_key: {user: b, key: "https://example.com/lan.keys"}
    - authorized_key: {user: c, key: "http://example.com/plain.keys"}
"""
    result = run(text, net=net)
    assert [(s.status, s.reason) for s in result.sources[:2]] == [
        ("failed", "not found (the server answered 404)"),
        ("refused", safe_fetch.NOT_REACHABLE),
    ]
    # The real fetcher refuses plain http before any lookup or request.
    plain = preview(_play(_task("http://example.com/plain.keys")), {}).sources[0]
    assert (plain.status, plain.reason) == ("refused", safe_fetch.ONLY_HTTPS)


def test_the_preview_deadline_stops_further_fetches() -> None:
    now = [0.0]

    def slow(url: str, *, deadline: float, contacted: list[str]) -> safe_fetch.Page:
        assert deadline <= 20.0
        now[0] += 15.0
        return safe_fetch.Page(KEY_A, False)

    urls = [f"https://example.com/{i}.keys" for i in range(3)]
    text = _play(_task("{{ item }}").rstrip("\n") + "\n      loop: '{{ urls }}'\n")
    result = preview(text, {"urls": urls}, fetch=slow, clock=lambda: now[0])
    assert [s.status for s in result.sources] == ["ok", "ok", "failed"]
    assert result.sources[2].reason == "took too long"


# ------------------------------------------------------------------ key lines


def test_key_lines_with_options_and_quoted_spaces() -> None:
    line = f'command="echo hi there",from="10.0.0.0/8,192.0.2.1" {KEY_A}'
    key = parse_key_line(line)
    assert key is not None and key.type == "ssh-ed25519" and key.comment == "alice@example.com"
    assert parse_key_line(f'no-pty,environment="A=b c\\" d" {KEY_B}').comment == "bob@example.org"
    assert parse_key_line(f"ssh-ed25519 {make_key()}").comment is None


@pytest.mark.parametrize(
    ("line", "note"),
    [
        (f"ssh-dss {make_key('ssh-dss')} old@example.com", "DSA keys aren't supported"),
        (
            f"ssh-ed25519-cert-v01@openssh.com {make_key('x')} c@example.com",
            "certificates aren't supported",
        ),
        (f'cert-authority,principals="a b" {KEY_A}', "cert-authority lines aren't supported"),
    ],
)
def test_unsupported_lines_are_shown_as_not_supported(line: str, note: str) -> None:
    key = parse_key_line(line)
    assert key is not None and key.supported is False and key.note == note
    assert key.fingerprint is None


@pytest.mark.parametrize(
    "line",
    [
        "<html><body>secret page</body></html>",
        "ssh-ed25519",
        "ssh-ed25519 not-base64!!",
        f"ssh-rsa {make_key()}",  # the blob says ed25519
        "ssh-ed25519 AAAA",
        "options-only",
        "unknown-type AAAAC3",
    ],
)
def test_lines_that_arent_keys_are_counted_never_echoed(line: str) -> None:
    assert parse_key_line(line) is None
    source = Source(origin="task")
    read_key_lines(f"{line}\n#comment\n\n{KEY_A}\n", source)
    assert source.other_lines == 1 and len(source.keys) == 1


def test_comments_are_cleaned_and_cut_and_long_lists_are_cut_off() -> None:
    key = parse_key_line(f"ssh-ed25519 {make_key()} a\x1b[31m{'x' * 500}")
    assert key is not None and "\x1b" not in key.comment and len(key.comment) == 200
    source = Source(origin="task")
    read_key_lines("\n".join([KEY_A] * 120), source)
    assert len(source.keys) == 100 and source.truncated is True


# ------------------------------------------------------------------ fix round


@pytest.mark.parametrize(
    ("key", "extra"),
    [
        ("{{ ('x',) * 1000000000 }}", {}),
        ("{{ t * 1000000000 }}", {}),
        ("{{ 1000000000 * b }}", {}),
        ("{{ d * 3 }}", {"d": {"a": 1}}),
        ("{{ none * 3 }}", {"none": None}),
    ],
)
def test_products_of_anything_but_numbers_text_and_lists_are_refused(key: str, extra) -> None:
    text = f"""
- hosts: all
  vars:
    b: !!binary aGVsbG8=
    t: [x]
  tasks:
    - authorized_key: {{user: a, key: "{key}"}}
"""
    source = only(text, extra)
    assert source.status == "depends"
    assert source.reason in (
        "can't be filled in before the run",
        "the filled-in text would be too long",
    )


def test_products_within_the_limits_still_work() -> None:
    text = _play(_task("{{ k * 1 }}{{ (2 * 3) | string }}{{ 1.5 * 2 }}"))
    source = only(text, {"k": KEY_A})
    assert source.status == "ok" and source.keys and source.keys[0].comment.endswith("63.0")


def test_an_alias_bomb_under_play_vars_runs_out_of_budget() -> None:
    lines = ["- hosts: all", "  vars:", "    l0: &l0 [x, x, x, x, x, x, x, x, x, x]"]
    for level in range(1, 5):
        refs = ", ".join([f"*l{level - 1}"] * 10)
        lines.append(f"    l{level}: &l{level} [{refs}]")  # 111,111 values by level 4
    lines += ["  tasks:", _task("{{ l4 }}").rstrip("\n")]
    source = only("\n".join(lines) + "\n")
    assert (source.status, source.reason) == ("depends", "l4 is too large to preview")


def test_the_value_budget_is_shared_across_tasks() -> None:
    lines = ["- hosts: all", "  vars:", "    l0: &l0 [x, x, x, x, x, x, x, x, x, x]"]
    for level in range(1, 3):
        refs = ", ".join([f"*l{level - 1}"] * 10)
        lines.append(f"    l{level}: &l{level} [{refs}]")  # 1111 values each time
    tasks = "".join(_task("{{ l2[0][0][0] }}") for _ in range(12))
    reasons = [s.reason for s in run("\n".join(lines) + "\n  tasks:\n" + tasks).sources]
    assert reasons[:8] == [None] * 8
    assert "l2 is too large to preview" in reasons


def test_default_and_is_defined_stand_in_for_unknown_variables() -> None:
    text = """
- hosts: all
  tasks:
    - authorized_key:
        user: a
        key: "https://keys.example.com/{{ who | default('alice') }}.keys"
    - authorized_key:
        user: b
        key: "https://keys.example.com/{{ who if who is defined else 'bob' }}.keys"
    - authorized_key:
        user: c
        key: "https://keys.example.com/{{ who | d(fallback) }}.keys"
    - authorized_key:
        user: d
        key: "https://keys.example.com/{{ who }}-{{ other | default('x') }}.keys"
    - authorized_key:
        user: e
        key: "https://keys.example.com/{{ who.name | default('carol') }}.keys"
"""
    result = run(text, {"fallback": "dave"})
    assert [(s.url, s.defaults, s.reason) for s in result.sources] == [
        ("https://keys.example.com/alice.keys", ["who"], "not found (the server answered 404)"),
        ("https://keys.example.com/bob.keys", ["who"], "not found (the server answered 404)"),
        ("https://keys.example.com/dave.keys", ["who"], "not found (the server answered 404)"),
        (None, [], "depends on who"),
        ("https://keys.example.com/carol.keys", ["who"], "not found (the server answered 404)"),
    ]
    # Known values win over the default, and nothing is noted.
    known = run(text, {"who": "erin", "other": "y", "fallback": "dave"}).sources
    assert [s.url.rsplit("/", 1)[1] for s in known] == [
        "erin.keys",
        "erin.keys",
        "erin.keys",
        "erin-y.keys",
        "carol.keys",  # erin has no .name
    ]
    assert [s.defaults for s in known][:4] == [[], [], [], []]


def test_names_something_else_may_set_still_ignore_the_default() -> None:
    text = """
- hosts: all
  tasks:
    - set_fact: {who: later}
    - authorized_key: {user: a, key: "https://keys.example.com/{{ who | default('alice') }}.keys"}
"""
    assert only(text).reason == "depends on who"


@pytest.mark.parametrize(
    "key",
    ["https://[", "https://[::1", "https://example.com:99999/a.keys", "https://exa\x01mple.com/k"],
)
def test_malformed_key_urls_are_refused_for_that_task_only(key: str) -> None:
    text = f"""
- hosts: all
  tasks:
    - authorized_key: {{user: a, key: "{key.replace(chr(1), "\\x01")}"}}
    - authorized_key: {{user: b, key: "{KEY_A}"}}
"""
    result = preview(text, {})  # the real fetcher: refused before any lookup
    assert [(s.status, s.reason) for s in result.sources] == [
        ("refused", safe_fetch.NOT_REACHABLE),
        ("ok", None),
    ]
    assert result.hosts == []


def test_only_hosts_actually_contacted_are_recorded() -> None:
    def redirecting(url: str, *, deadline: float, contacted: list[str]) -> safe_fetch.Page:
        if url.startswith("http://"):  # refused before any connection
            raise safe_fetch.DestinationError(safe_fetch.ONLY_HTTPS)
        contacted.extend(["example.com", "cdn.example.org"])  # a redirect to another host
        return safe_fetch.Page(KEY_A, False)

    urls = ["https://example.com/a.keys", "http://example.net/b.keys"]
    text = _play(_task("{{ item }}").rstrip("\n") + "\n      loop: '{{ urls }}'\n")
    result = preview(text, {"urls": urls}, fetch=redirecting)
    assert result.hosts == ["example.com", "cdn.example.org"]


# ------------------------------------------------------------------ text only, and the filters


def _key_play(key: str) -> str:
    """One task with `key` as a YAML double-quoted string (any quotes in the template kept)."""
    return _play(f"    - authorized_key: {{user: a, key: {json.dumps(key)}}}\n")


@pytest.mark.parametrize(
    "key",
    [
        "https://ok.example.com/{{ names }}.keys",
        "https://ok.example.com/{{ team }}.keys",
        "https://ok.example.com/{{ names | default('x') }}.keys",
        "https://ok.example.com/{{ missing | default(names) }}.keys",
        "https://ok.example.com/{{ 'u-' ~ names }}.keys",
        "https://ok.example.com/{{ names ~ '' }}.keys",
        "https://ok.example.com/{{ names | string }}.keys",
        "https://ok.example.com/{{ names | lower }}.keys",
        "https://ok.example.com/{{ team | upper }}.keys",
        "https://ok.example.com/{{ names | trim }}.keys",
        "https://ok.example.com/{{ names | replace('a', 'b') }}.keys",
        "https://ok.example.com/{{ nested | join(',') }}.keys",
        "https://ok.example.com/{{ blob }}.keys",
        "{{ names }}",
        "{{ team }}",
    ],
)
def test_a_list_or_mapping_where_text_is_expected_is_refused(key: str) -> None:
    text = f"""
- hosts: all
  vars:
    blob: !!binary aGVsbG8=
  tasks:
    - authorized_key: {{user: a, key: {json.dumps(key)}}}
"""
    extra = {"names": ["a", "b"], "team": {"lead": "a"}, "nested": [["a"], ["b"]]}
    net = FakeNet({})
    result = preview(text, extra, fetch=net)
    (source,) = result.sources
    assert (source.status, source.reason, source.url) == ("refused", NOT_TEXT, None)
    assert net.asked == [] and result.hosts == []


def test_parts_of_lists_and_mappings_are_still_text() -> None:
    key = "https://keys.example.com/{{ names[1] }}-{{ team.lead }}-{{ names | join('+') }}.keys"
    net = FakeNet({})
    (source,) = preview(
        _key_play(key), {"names": ["a", "b"], "team": {"lead": "c"}}, fetch=net
    ).sources
    assert source.url == "https://keys.example.com/b-c-a+b.keys"
    assert net.asked == [source.url]


@pytest.mark.parametrize(
    ("template", "extra", "expected"),
    [
        ("{{ who | replace('-', '_') }}", {"who": "j-doe-x"}, "j_doe_x"),
        ("{{ who | replace('-', '_', 1) }}", {"who": "j-doe-x"}, "j_doe-x"),
        ("{{ who | replace('-', '_', -1) }}", {"who": "j-doe-x"}, "j_doe_x"),
        ("{{ who | replace('o', '') }}", {"who": "foo"}, "f"),
        ("{{ names | join }}", {"names": ["a", "b"]}, "ab"),
        ("{{ names | join('-') }}", {"names": ["a", "b", "c"]}, "a-b-c"),
        ("{{ names | join('-') }}", {"names": []}, ""),
        ("{{ n | join('.') }}", {"n": "ab"}, "a.b"),
        ("{{ n | string }}", {"n": 42}, "42"),
        ("{{ n | string }}", {"n": True}, "True"),
        ("{{ who | default('alice') }}", {"who": "bob"}, "bob"),
        ("{{ who | default('alice') }}", {}, "alice"),
        ("{{ who | d('alice') }}", {}, "alice"),
        ("{{ who | default('alice', true) }}", {"who": ""}, "alice"),
        ("{{ who | default('alice') }}", {"who": ""}, ""),
        ("{{ who | default(n | string) }}", {"n": 7}, "7"),
        ("{{ who | lower | trim }}", {"who": "  JDoe "}, "jdoe"),
        ("{{ who | upper }}", {"who": "jdoe"}, "JDOE"),
        ("{{ who | trim('x') }}", {"who": "xjdoex"}, "jdoe"),
    ],
)
def test_the_text_filters(template: str, extra: dict, expected: str) -> None:
    net = FakeNet({})
    key = f"https://keys.example.com/u{template}.keys"
    (source,) = preview(_key_play(key), extra, fetch=net).sources
    assert source.url == f"https://keys.example.com/u{expected}.keys", source.reason


@pytest.mark.parametrize(
    ("template", "extra"),
    [
        # replace: the result is checked before it is built
        ("{{ who | replace('a', big) }}", {"who": "a" * 200, "big": "b" * 100}),
        ("{{ who | replace('', big) }}", {"who": "a" * 200, "big": "b" * 100}),
        # join: every item and separator counted
        ("{{ names | join(big) }}", {"names": ["a"] * 100, "big": "b" * 200}),
        ("{{ names | join }}", {"names": ["b" * 200] * 100}),
        # string: the text written out
        ("{{ (big * 100) | string }}", {"big": "b" * 200}),
        # default: the value it stands in with is checked like any other
        ("{{ who | default(big * 200) }}", {"big": "b" * 100}),
    ],
)
def test_the_text_filters_stop_at_the_size_limit(template: str, extra: dict) -> None:
    assert MAX_VALUE_CHARS < 100 * 200
    source = only(_key_play(template), extra)
    assert (source.status, source.reason) == ("depends", "the filled-in text would be too long")


def test_the_filters_just_within_the_size_limit_are_allowed() -> None:
    half = MAX_VALUE_CHARS // 2 - 100
    # Key text written in the task (not a URL): about 16,000 characters, filled in whole.
    template = f"{KEY_A} {{{{ who | replace('a', 'bb') }}}}{{{{ names | join }}}}"
    extra = {"who": "a" * (half // 2), "names": ["c" * 100] * (half // 100)}
    source = only(_key_play(template), extra)
    assert source.status == "ok", source.reason
    comment = source.keys[0].comment
    assert len(comment) == 200 and comment.endswith("bbbb")  # comments are cut at 200


def test_a_key_url_too_long_to_fetch_whole_is_refused() -> None:
    net = FakeNet({})
    extra = {"who": "a" * MAX_URL_CHARS}
    (source,) = preview(
        _key_play("https://keys.example.com/{{ who }}.keys"), extra, fetch=net
    ).sources
    assert (source.status, source.reason, source.url) == (
        "refused",
        f"its key URL is over {MAX_URL_CHARS} characters",
        None,
    )
    assert net.asked == []


def test_the_string_filter_has_its_own_size_limit() -> None:
    assert _string("x" * MAX_VALUE_CHARS) == "x" * MAX_VALUE_CHARS
    with pytest.raises(SecurityError, match="too long"):
        _string("x" * (MAX_VALUE_CHARS + 1))
    with pytest.raises(_NotText):
        _string(["a"])


@pytest.mark.parametrize(
    "value",
    [
        "https://keys.example.com/jdoe.keys",
        "HTTPS://keys.example.com/jdoe.KEYS",
        "  https://keys.example.com/jdoe.keys  ",
        "https://x.keys",
    ],
)
def test_key_urls_in_the_extra_vars_are_recognised_without_a_pattern(value: str) -> None:
    assert [u for _, u in _extra_var_urls({"u": value})] == [value.strip()]


@pytest.mark.parametrize(
    "value",
    [
        "https://.keys",
        "http://keys.example.com/jdoe.keys",
        "https://keys.example.com/j doe.keys",
        "https://keys.example.com/jdoe.keys\nx",
        "https://keys.example.com/jdoe.keyss",
        "https://keys.example.com/jdoe",
        "https://keys.example.com/" + "a" * 2000 + ".keys",
        "x" * 100_000 + ".keys",
        "https://" + " " * 100_000,
    ],
)
def test_other_extra_vars_are_not_key_urls(value: str) -> None:
    assert list(_extra_var_urls({"u": value, "l": [value]})) == []


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("{{ users }}", "users"),
        ("  {{users}} ", "users"),
        ("{{ _x9 }}", "_x9"),
        ("{{ 9x }}", None),
        ("{{ a.b }}", None),
        ("{{ a }} {{ b }}", None),
        ("{{ }}", None),
        ("{{ a | default([]) }}", None),
        ("{ { a } }", None),
        ("{{ " + " " * 100_000 + "a }}", None),
    ],
)
def test_a_plain_loop_name_is_recognised_without_a_pattern(text: str, name: str | None) -> None:
    assert _plain_name(text) == name


# ------------------------------------------------------------------ reading and walking, bounded


def _aliased_plays(tasks: int, copies: int) -> str:
    task = "{name: t, authorized_key: {user: a, key: '{{ k }}'}}"
    first = f"- &p {{hosts: all, tasks: [{', '.join([task] * tasks)}]}}\n"
    return first + "- *p\n" * copies


@pytest.mark.parametrize(("tasks", "copies"), [(2000, 4000), (1, 500), (0, 4000), (3, 20)])
def test_aliased_plays_share_one_walking_budget(tasks: int, copies: int) -> None:
    start = time.monotonic()
    result = run(_aliased_plays(tasks, copies), {"k": KEY_A})
    assert time.monotonic() - start < 5  # about 1 s here, mostly reading the YAML; was 22 s
    assert len(result.sources) <= 50
    if tasks * (copies + 1) > 50 or copies + 1 > MAX_PLAYS:
        assert result.notes and set(result.notes) <= {
            "Only the first 50 are shown.",
            "The playbook is too large to preview fully.",
        }
    else:
        assert result.notes == [] and len(result.sources) == tasks * (copies + 1)


def test_more_plays_than_the_limit_stop_the_walk() -> None:
    plays = "".join(f"- {{hosts: all, name: p{n}, tasks: []}}\n" for n in range(MAX_PLAYS))
    assert run(plays).notes == []
    extra = "- {hosts: all, tasks: [{authorized_key: {user: a, key: x}}]}\n"
    result = run(plays + extra)
    assert result.sources == []
    assert result.notes == ["The playbook is too large to preview fully."]


def test_a_play_whose_tasks_were_not_all_walked_is_not_read() -> None:
    """Its set_facts weren't all seen, so none of its tasks are trusted."""
    tasks = "".join("    - debug: {msg: x}\n" for _ in range(MAX_TASKS_VISITED))
    text = (
        "- hosts: all\n  vars: {who: alice}\n  tasks:\n"
        "    - authorized_key: {user: a, key: '{{ who }}'}\n" + tasks + "    - set_fact: {who: b}\n"
    )
    result = run(text)
    assert result.sources == []
    assert result.notes == ["The playbook is too large to preview fully."]


def test_the_preview_deadline_covers_walking_the_playbook() -> None:
    now = [0.0]

    def clock() -> float:
        now[0] += 1.0  # every look at the clock: a second later
        return now[0]

    text = "".join(
        "- {hosts: all, tasks: [{authorized_key: {user: a, key: x}}]}\n" for _ in range(30)
    )
    result = preview(text, {}, fetch=FakeNet(), clock=clock)
    assert 0 < len(result.sources) < 30
    assert "The playbook is too large to preview fully." in result.notes


def _merge_bomb(levels: int, width: int = 5) -> str:
    lines = ["- hosts: all", "  vars:", "    a0: &a0 {x: hi}"]
    for level in range(1, levels + 1):
        refs = ", ".join([f"*a{level - 1}"] * width)
        lines.append(f"    a{level}: &a{level} {{<<: [{refs}], y{level}: v}}")
    lines += ["  tasks:", "    - authorized_key: {user: a, key: x}"]
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize("levels", [9, 12, 30])
def test_merge_keys_that_repeat_are_bounded_while_reading(levels: int) -> None:
    text = _merge_bomb(levels)
    assert len(text) < 2000
    start = time.monotonic()
    result = run(text)
    assert time.monotonic() - start < 2  # milliseconds here; 9 levels took 2 s before
    assert result.sources == []
    assert result.notes == ["The playbook is too large to preview fully."]


def test_a_mapping_that_merges_itself_is_too_large_to_preview() -> None:
    text = (
        "- hosts: all\n  vars:\n    a: &a {<<: *a, x: 1}\n"
        "  tasks:\n    - authorized_key: {user: a, key: x}\n"
    )
    result = run(text)
    assert result.sources == []
    assert result.notes == ["The playbook is too large to preview fully."]


def test_ordinary_merge_keys_still_work() -> None:
    text = """
- hosts: all
  vars:
    base: &base {user: deploy, key: "{{ k }}"}
    one: &one {state: present}
  tasks:
    - authorized_key: {<<: [*base, *one]}
    - authorized_key: {<<: *base, user: other}
"""
    result = run(text, {"k": KEY_A})
    assert [(s.status, len(s.keys)) for s in result.sources] == [("ok", 1), ("ok", 1)]
    assert _merge_bomb(3) and run(_merge_bomb(3)).notes == []


def test_facts_and_unread_tasks_of_earlier_plays_count_for_later_ones() -> None:
    text = """
- hosts: all
  tasks:
    - set_fact: {who: later}
- hosts: all
  vars: {who: alice}
  tasks:
    - authorized_key: {user: a, key: "https://keys.example.com/{{ who }}.keys"}
"""
    assert only(text).reason == "depends on who"
    included = text.replace("set_fact: {who: later}", "include_tasks: more.yml")
    assert only(included).reason == "depends on who"
    # Extra vars still win over facts, so they are still trusted.
    assert only(text, {"who": "bob"}).url == "https://keys.example.com/bob.keys"
    # A play's own include_tasks makes its vars untrusted for the tasks too.
    same_play = """
- hosts: all
  vars: {who: alice}
  tasks:
    - include_tasks: more.yml
    - authorized_key: {user: a, key: "https://keys.example.com/{{ who }}.keys"}
"""
    assert only(same_play).reason == "depends on who"
