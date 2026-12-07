"""Saving a playbook (create or update) refuses one over 1 MiB of UTF-8 before reading it, and
reads the rest as a run reads it (libyaml with Ansible's tags, app.scrub._SecretsLoader),
counting its values: past app.yaml_limits.MAX_YAML_VALUES it is refused without reading on.
Every refusal is a reason (400 or 413; 422 for text the database can't store, refused before
anything else by app.request_text), never a server error, and nothing is saved."""

import json
import sys
import time

import pytest
import yaml
from fastapi.testclient import TestClient

from app import scrub, yaml_limits
from app.git_sync import MAX_PLAYBOOK_BYTES
from app.routers import playbooks as playbooks_router
from app.routers import runs
from app.scrub import UNREADABLE
from tests.test_playbooks import VALID_CONTENT, _login

TOO_LARGE = "The playbook is too large to save (over 1024 KiB)"
CANT_BE_READ = f"Invalid YAML: {UNREADABLE}"


def _too_many(limit: int) -> str:
    return f"The playbook has too many YAML values (more than {limit:,})"


def _create(client: TestClient, content: str, name: str = "p.yml"):
    return client.post("/api/playbooks", json={"name": name, "content": content})


def _saved(client: TestClient, content: str = VALID_CONTENT) -> int:
    response = _create(client, content, name="old.yml")
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _update(client: TestClient, playbook_id: int, content: str):
    return client.put(f"/api/playbooks/{playbook_id}", json={"content": content})


def _content(client: TestClient, playbook_id: int) -> str:
    return client.get(f"/api/playbooks/{playbook_id}").json()["content"]


def _raw(client: TestClient, method: str, url: str, body: dict):
    """`body` sent as JSON written by hand: a lone surrogate (`\\ud800`) as JSON allows it,
    which the test client's own JSON encoding can't send."""
    data = json.dumps(body, ensure_ascii=True).encode()
    return client.request(method, url, content=data, headers={"Content-Type": "application/json"})


def _refused(response, status: int, detail: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["detail"] == detail


# --- the size limit -------------------------------------------------------------------------


def _of_bytes(size: int, char: str = "é") -> str:
    """A one-entry playbook of exactly `size` bytes of UTF-8, mostly `char` (2 bytes or more:
    fewer characters than bytes, so a limit on characters would let it through)."""
    width = len(char.encode())
    count, rest = divmod(size - len("a: \n"), width)
    text = "a: " + char * count + "x" * rest + "\n"
    assert len(text.encode()) == size
    return text


def test_the_limit_is_the_one_of_runs_checks_and_git_sync() -> None:
    assert MAX_PLAYBOOK_BYTES == 1024 * 1024
    assert runs.MAX_PLAYBOOK_SNAPSHOT_BYTES == MAX_PLAYBOOK_BYTES


@pytest.mark.parametrize("char", ["é", "€", "😀"])
def test_a_playbook_of_the_limit_saves_and_one_byte_over_is_refused(
    client: TestClient, char: str
) -> None:
    _login(client)
    at_limit = _of_bytes(MAX_PLAYBOOK_BYTES, char)
    over = _of_bytes(MAX_PLAYBOOK_BYTES + 1, char)
    assert len(over) < MAX_PLAYBOOK_BYTES  # fewer characters than the limit: bytes count

    response = _create(client, at_limit)
    assert response.status_code == 201, response.text
    assert _content(client, response.json()["id"]) == at_limit
    _refused(_create(client, over, name="big.yml"), 413, TOO_LARGE)
    assert [p["name"] for p in client.get("/api/playbooks").json()] == ["p.yml"]

    playbook_id = _saved(client)
    _refused(_update(client, playbook_id, over), 413, TOO_LARGE)
    assert _content(client, playbook_id) == VALID_CONTENT
    assert _update(client, playbook_id, at_limit).status_code == 200
    assert _content(client, playbook_id) == at_limit


def test_the_size_is_checked_before_the_yaml_is_read(client: TestClient) -> None:
    """Too large and broken too: refused for its size, without reading it."""
    _login(client)
    _refused(_create(client, "a: [" + "x" * MAX_PLAYBOOK_BYTES), 413, TOO_LARGE)


def test_a_lone_surrogate_is_refused_by_the_shared_text_check(client: TestClient) -> None:
    """Half of a two-part character can't be stored: refused before the YAML is read
    (app.request_text), naming the field and not echoing the text."""
    _login(client)
    body = {"name": "s.yml", "content": "a: \ud800\n"}
    response = _raw(client, "POST", "/api/playbooks", body)
    _a_text_error(response)
    assert client.get("/api/playbooks").json() == []

    playbook_id = _saved(client)
    response = _raw(client, "PUT", f"/api/playbooks/{playbook_id}", {"content": "a: \ud800\n"})
    _a_text_error(response)
    assert _content(client, playbook_id) == VALID_CONTENT


def _a_text_error(response) -> None:
    """Refused as text the database can't store (app.request_text), not as YAML."""
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == [
        {
            "type": "unstorable_text",
            "loc": ["body", "content"],
            "msg": "Text can't contain half of a two-part character",
        }
    ]


def test_a_lone_surrogate_in_a_playbook_too_large_is_refused_by_the_shared_text_check(
    client: TestClient,
) -> None:
    """The shared text check comes first, so the size check never sees text that can't be
    turned into UTF-8: saving and checking it are refused alike."""
    _login(client)
    content = "a: \ud800" + "x" * MAX_PLAYBOOK_BYTES
    _a_text_error(_raw(client, "POST", "/api/playbooks", {"name": "s.yml", "content": content}))
    playbook_id = _saved(client)
    _a_text_error(_raw(client, "PUT", f"/api/playbooks/{playbook_id}", {"content": content}))
    _a_text_error(_raw(client, "POST", "/api/playbooks/lint", {"content": content}))
    assert _content(client, playbook_id) == VALID_CONTENT


# --- the limit on YAML values ---------------------------------------------------------------


@pytest.fixture
def limit_10(monkeypatch) -> int:
    monkeypatch.setattr(yaml_limits, "MAX_YAML_VALUES", 10)
    return 10


def test_just_under_and_just_over_the_value_limit(client: TestClient, limit_10: int) -> None:
    _login(client)
    assert _create(client, "- 1\n" * 9).status_code == 201  # the list and 9 entries: 10
    _refused(_create(client, "- 1\n" * 10), 400, _too_many(limit_10))  # 11
    playbook_id = _saved(client, "- 1\n")
    _refused(_update(client, playbook_id, "- 1\n" * 10), 400, _too_many(limit_10))
    assert _content(client, playbook_id) == "- 1\n"
    assert _update(client, playbook_id, "- 1\n" * 9).status_code == 200


def test_keys_and_aliases_count(client: TestClient, limit_10: int) -> None:
    _login(client)
    # The mapping, keys a and b, two lists, the 1 and the aliases: 6 and the aliases.
    assert _create(client, "a: &a [1]\nb: [*a, *a, *a, *a]\n").status_code == 201
    _refused(_create(client, "a: &a [1]\nb: [*a, *a, *a, *a, *a]\n"), 400, _too_many(limit_10))


def test_the_value_refusal_comes_before_the_files_other_errors(
    client: TestClient, limit_10: int
) -> None:
    """Past the limit, a file broken further on is refused for its values: reading stopped."""
    _login(client)
    _refused(_create(client, "- 1\n" * 20 + "- [unclosed\n"), 400, _too_many(limit_10))
    _refused(_create(client, "- 1\n" * 20 + "- 2001-13-45\n"), 400, _too_many(limit_10))


def test_each_save_counts_on_its_own(client: TestClient) -> None:
    """With the real limit (a count kept from one save to the next, made before a test could
    put in a small limit, would have it too): three saves of 100,000 values each, 300,000 in
    all, more than the limit, each save under it."""
    _login(client)
    content = "[" + "1," * 99_998 + "1]\n"  # the list and 99,999 entries
    for name in ("a.yml", "b.yml", "c.yml"):
        assert _create(client, content, name=name).status_code == 201
    playbook_id = _saved(client, "- 1\n")
    assert _update(client, playbook_id, content).status_code == 200


def test_saving_reads_with_the_runs_reader_and_a_count_of_its_own(
    client: TestClient, monkeypatch
) -> None:
    """Not timed, so it holds on any machine: each save reads with secret collection's reader
    (libyaml where PyYAML has it), on a new count with the real limit."""
    calls = []
    real = playbooks_router.safe_load

    def recording(text, loader, values=None):
        calls.append((loader, values, values.count if values is not None else None))
        return real(text, loader, values)

    monkeypatch.setattr(playbooks_router, "safe_load", recording)
    _login(client)
    playbook_id = _saved(client)
    assert _update(client, playbook_id, VALID_CONTENT).status_code == 200
    assert len(calls) == 2
    for loader, values, count_at_start in calls:
        assert loader is scrub._SecretsLoader
        if yaml.__with_libyaml__:
            assert issubclass(loader, yaml.cyaml.CParser)
        assert isinstance(values, yaml_limits.YamlValues)
        assert (values.limit, count_at_start) == (yaml_limits.MAX_YAML_VALUES, 0)
        assert values.count > 0
    assert calls[0][1] is not calls[1][1]


def _timed(client: TestClient, content: str):
    start = time.monotonic()
    response = _create(client, content)
    return time.monotonic() - start, response


def test_a_mib_of_the_slowest_shapes_is_refused_within_seconds(client: TestClient, capsys) -> None:
    """With the real limit: a flow list of small numbers and a block list, the most values a
    MiB holds, took about 15 to 28 seconds to save with the reader written in Python. Refused once
    250,000 values have been read, in a few seconds (more under coverage); one of 250,000
    values saves, read in full and kept. The times are printed; the bounds are loose enough
    for a slow test runner, too loose to tell the two readers apart: which reader saving uses
    is checked by test_saving_reads_with_the_runs_reader_and_a_count_of_its_own."""
    _login(client)
    flow = "[" + "1," * ((MAX_PLAYBOOK_BYTES - 4) // 2) + "1]\n"
    block = "- 1\n" * (MAX_PLAYBOOK_BYTES // 4)
    assert len(flow.encode()) == len(block.encode()) == MAX_PLAYBOOK_BYTES
    times, responses = {}, {}
    for name, content in (("flow", flow), ("block", block), ("250,000 values", "- 1\n" * 249_999)):
        times[name], responses[name] = _timed(client, content)
    with capsys.disabled():
        sys.stdout.write(
            "\nsaving 1 MiB: " + "; ".join(f"{k} {v:.2f} s" for k, v in times.items()) + "\n"
        )
    for name in ("flow", "block"):
        _refused(responses[name], 400, _too_many(250_000))
        assert times[name] < 15
    assert responses["250,000 values"].status_code == 201, responses["250,000 values"].text
    assert times["250,000 values"] < 30


# --- reasons for files that can't be read ---------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("a: 2001-13-45\n", id="bad-date"),
        pytest.param("a: " + "9" * 5000 + "\n", id="number-too-big"),
        # 2,419 ':': at least 60 ** 2419, more than Python's 4,300 digits (scrub._int).
        pytest.param("a: 1" + ":0" * 2419 + "\n", id="base-60-number-too-big"),
        pytest.param("a: !!int 1" + ":0" * 2419 + "\n", id="base-60-number-too-big-tagged"),
        # More parts than the limit, though it is 1 (scrub._int).
        pytest.param("a: !!int 1" + ":-59" * 2419 + "\n", id="base-60-too-many-parts-tagged"),
        # PyYAML raises TypeError for these.
        pytest.param("a: !!timestamp {=: 2001-01-01}\n", id="timestamp-mapping"),
        pytest.param("- hosts: all\n  vars:\n    t: !!timestamp {=: 12}\n", id="timestamp-12"),
    ],
)
def test_a_value_that_cant_be_read_is_a_reason_not_a_server_error(
    client: TestClient, content: str
) -> None:
    _login(client)
    _refused(_create(client, content), 400, CANT_BE_READ)
    playbook_id = _saved(client)
    _refused(_update(client, playbook_id, content), 400, CANT_BE_READ)
    assert _content(client, playbook_id) == VALID_CONTENT


def _base_60(size: int, last: str = "59") -> str:
    """One mapping entry `a: 1:59:...:<last>` of about `size` bytes: one value."""
    return "a: 1" + ":59" * ((size - 10) // 3) + f":{last}\n"


def test_a_mib_base_60_number_is_refused_within_seconds(client: TestClient, capsys) -> None:
    """One value, so the value limit doesn't stop it: PyYAML builds a base-60 integer in time
    growing with the square of its parts (480 KiB took about 9.5 seconds, 1 MiB about 47).
    Refused before it is built, as a decimal one over Python's digit limit is. The float form
    (`...:1.5`) is refused as fast: a float has no such cost and overflows."""
    _login(client)
    times = {}
    for name, content in (
        ("int", _base_60(MAX_PLAYBOOK_BYTES)),
        ("float", _base_60(MAX_PLAYBOOK_BYTES, "1.5")),
    ):
        assert MAX_PLAYBOOK_BYTES - 10 < len(content.encode()) <= MAX_PLAYBOOK_BYTES
        times[name], response = _timed(client, content)
        _refused(response, 400, CANT_BE_READ)
    with capsys.disabled():
        sys.stdout.write(
            "\nsaving 1 MiB base-60: "
            + "; ".join(f"{k} {v:.2f} s" for k, v in times.items())
            + "\n"
        )
    assert max(times.values()) < 10
    playbook_id = _saved(client)
    _refused(_update(client, playbook_id, _base_60(MAX_PLAYBOOK_BYTES)), 400, CANT_BE_READ)
    assert _content(client, playbook_id) == VALID_CONTENT
    assert [p["name"] for p in client.get("/api/playbooks").json()] == ["old.yml"]


@pytest.mark.parametrize(
    ("content", "value"),
    [
        ("a: 1:30:00\n", 5400),
        ("a: -1:30:00\n", -5400),
        ("a: !!int 1_0:30\n", 630),
        ("a: 1" + ":0" * 2418 + "\n", 60**2418),  # 4,300 digits: Python's limit, read
        ("a: 1:30:00.5\n", 5400.5),
    ],
)
def test_an_ordinary_base_60_number_saves_and_reads_as_its_value(
    client: TestClient, content: str, value: float
) -> None:
    _login(client)
    response = _create(client, content)
    assert response.status_code == 201, response.text
    assert _content(client, response.json()["id"]) == content
    read = yaml_limits.safe_load(content, scrub._SecretsLoader, yaml_limits.YamlValues())
    assert read == {"a": value}
    assert type(read["a"]) is type(value)


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("- hosts: all\n  vars:\n    x: !unsafe '{{ not templated }}'\n", id="unsafe"),
        pytest.param("- hosts: all\n  vars: {a: 1,\tb: 2}\n", id="tab-in-flow"),
    ],
)
def test_what_ansible_reads_now_saves(client: TestClient, content: str) -> None:
    """Ansible reads these (libyaml, its `!unsafe` tag); the reader written in Python refused
    them."""
    _login(client)
    response = _create(client, content)
    assert response.status_code == 201, response.text
    assert _content(client, response.json()["id"]) == content


def test_a_vault_tag_on_a_value_that_isnt_text_is_refused(client: TestClient) -> None:
    """As Ansible and a run refuse it."""
    _login(client)
    response = _create(client, "- hosts: all\n  vars:\n    x: !vault 12\n")
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail.startswith("Invalid YAML: the '!vault' tag requires a string value")


def test_other_yaml_errors_give_the_line_and_column(client: TestClient) -> None:
    """libyaml's wording, without the quoted line."""
    _login(client)
    response = _create(client, "key: [unclosed")
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail.startswith("Invalid YAML: while parsing a flow sequence")
    assert "line 1, column 6" in detail and "unclosed" not in detail


def test_more_than_one_document_is_refused_as_before(client: TestClient) -> None:
    _login(client)
    response = _create(client, "a: 1\n---\nb: 2\n")
    assert response.status_code == 400
    assert response.json()["detail"].startswith(
        "Invalid YAML: expected a single document in the stream"
    )
