"""Text longer than its column is refused before anything is written: a 422 naming the field (an
inventory source's plugin name and a passkey's ID: a 400), never a database error and a 500.
The longest allowed value saves, also with characters outside the basic range (both Python and
the database count each character once), and a refused request leaves the stored row as it was.
A refused value is never echoed back."""

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from fastapi.testclient import TestClient
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_sessionmaker
from app.inventory_sources import MAX_PLUGIN_NAME, SourceError, check_config
from app.models import Credential, Inventory, Playbook, Run, VaultPassword, WebAuthnCredential
from app.passkeys import MAX_CREDENTIAL_ID_BYTES
from app.storage import playbook_path
from tests.soft_authenticator import SoftAuthenticator

CONTENT = "- hosts: all\n  tasks: []\n"
EMOJI = "\N{ROCKET}"  # one character, four bytes of UTF-8


def _login(client: TestClient) -> None:
    response = client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
    assert response.status_code == 200


def _refused(response, field: str, value: str, limit: int | None = None) -> None:
    """A 422 naming `field`, without the refused value."""
    assert response.status_code == 422, response.text
    errors = response.json()["detail"]
    assert [e["loc"][-1] for e in errors] == [field]
    if limit is not None:
        assert errors[0]["type"] == "string_too_long"
        assert f"at most {limit} characters" in errors[0]["msg"]
    _not_echoed(response, value)


def _strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        value = [*value.keys(), *value.values()]
    if isinstance(value, list):
        return [s for item in value for s in _strings(item)]
    return []


def _not_echoed(response, value: str) -> None:
    """Neither the value nor any longer line of it (a PEM's base64 lines) is in the answer: in
    its raw text, where JSON escapes a newline, nor in its decoded strings."""
    pieces = [value, *(line for line in value.splitlines() if len(line) >= 8)]
    strings = _strings(response.json())
    for piece in pieces:
        assert piece not in response.text
        assert not any(piece in s for s in strings)


def _count(model) -> int:
    with get_sessionmaker()() as db:
        return db.query(model).count()


def _key() -> str:
    return (
        ed25519.Ed25519PrivateKey.generate()
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode()
    )


# ------------------------------------------------------------------ playbooks


def test_a_playbook_name_of_255_characters_saves_and_256_is_refused(client: TestClient) -> None:
    _login(client)
    for name in ("p" * 255, EMOJI * 255):
        response = client.post("/api/playbooks", json={"name": name, "content": CONTENT})
        assert response.status_code == 201, response.text
        assert response.json()["name"] == name
    for name in ("p" * 256, EMOJI * 256):
        response = client.post("/api/playbooks", json={"name": name, "content": CONTENT})
        _refused(response, "name", name, 255)
    _refused(client.post("/api/playbooks", json={"name": "", "content": CONTENT}), "name", "x")
    assert _count(Playbook) == 2
    # A name of only spaces is still accepted.
    assert client.post("/api/playbooks", json={"name": " ", "content": CONTENT}).status_code == 201


def test_a_refused_playbook_update_changes_neither_the_name_nor_the_file(
    client: TestClient,
) -> None:
    _login(client)
    playbook_id = client.post(
        "/api/playbooks", json={"name": "keep.yml", "content": CONTENT}
    ).json()["id"]
    new_content = "- hosts: all\n  tasks:\n    - debug:\n        msg: changed\n"
    for name in ("p" * 256, EMOJI * 256, ""):
        response = client.put(
            f"/api/playbooks/{playbook_id}", json={"name": name, "content": new_content}
        )
        _refused(response, "name", name or "x")
    assert playbook_path(playbook_id).read_text() == CONTENT
    playbook = client.get(f"/api/playbooks/{playbook_id}").json()
    assert (playbook["name"], playbook["content"]) == ("keep.yml", CONTENT)

    response = client.put(
        f"/api/playbooks/{playbook_id}", json={"name": EMOJI * 255, "content": new_content}
    )
    assert response.status_code == 200, response.text
    assert (response.json()["name"], playbook_path(playbook_id).read_text()) == (
        EMOJI * 255,
        new_content,
    )


def test_a_name_the_database_refuses_leaves_the_playbook_file_as_it_was(
    client: TestClient, monkeypatch
) -> None:
    """The name reaches the database (a flush) before the file is written: a refusal there, which
    the request check above now catches first, leaves the content as it was. Simulated by a
    flush that refuses the name as Postgres refuses a value too long for its column."""
    _login(client)
    playbook_id = client.post(
        "/api/playbooks", json={"name": "keep.yml", "content": CONTENT}
    ).json()["id"]
    flush = Session.flush

    def refusing_flush(self, *args, **kwargs):
        if any(isinstance(o, Playbook) and o.name == "refused.yml" for o in self.dirty):
            raise DataError("UPDATE playbooks", {}, Exception("value too long"))
        return flush(self, *args, **kwargs)

    monkeypatch.setattr(Session, "flush", refusing_flush)
    with pytest.raises(DataError):
        client.put(
            f"/api/playbooks/{playbook_id}",
            json={"name": "refused.yml", "content": "- hosts: all\n  tasks:\n    - ping:\n"},
        )
    monkeypatch.setattr(Session, "flush", flush)
    assert playbook_path(playbook_id).read_text() == CONTENT
    with get_sessionmaker()() as db:
        assert db.get(Playbook, playbook_id).name == "keep.yml"


# ------------------------------------------------------------------ inventories


def test_inventory_name_and_description_limits(client: TestClient) -> None:
    _login(client)
    for name, description in (("i" * 255, "d" * 500), (EMOJI * 255, EMOJI * 500)):
        response = client.post("/api/inventories", json={"name": name, "description": description})
        assert response.status_code == 201, response.text
        assert (response.json()["name"], response.json()["description"]) == (name, description)
    for field, value, limit in (
        ("name", "i" * 256, 255),
        ("name", EMOJI * 256, 255),
        ("description", "d" * 501, 500),
        ("description", EMOJI * 501, 500),
    ):
        payload = {"name": "fits", field: value}
        _refused(client.post("/api/inventories", json=payload), field, value, limit)
    _refused(client.post("/api/inventories", json={"name": ""}), "name", "x")
    assert _count(Inventory) == 2

    inventory_id = client.post(
        "/api/inventories", json={"name": "keep", "description": "as it was"}
    ).json()["id"]
    for field, value in (
        ("name", "i" * 256),
        ("name", ""),
        ("description", EMOJI * 501),
    ):
        response = client.put(f"/api/inventories/{inventory_id}", json={field: value})
        _refused(response, field, value or "x")
    inventory = client.get(f"/api/inventories/{inventory_id}").json()
    assert (inventory["name"], inventory["description"]) == ("keep", "as it was")
    # The longest name and description save on update too (names are unique: another emoji).
    other = "\N{GRINNING FACE}"  # also outside the basic range
    for name, description in (("u" * 255, "e" * 500), (other * 255, other * 500)):
        response = client.put(
            f"/api/inventories/{inventory_id}", json={"name": name, "description": description}
        )
        assert response.status_code == 200, response.text
        with get_sessionmaker()() as db:
            stored = db.get(Inventory, inventory_id)
            assert (stored.name, stored.description) == (name, description)
    # An empty description still clears it.
    response = client.put(f"/api/inventories/{inventory_id}", json={"description": ""})
    assert response.status_code == 200
    assert response.json()["description"] == ""


# ------------------------------------------------------------------ secrets


def test_credential_name_and_description_limits(client: TestClient) -> None:
    _login(client)
    for name, description in (("c" * 150, "d" * 500), (EMOJI * 150, EMOJI * 500)):
        response = client.post(
            "/api/credentials",
            json={"name": name, "description": description, "private_key": _key()},
        )
        assert response.status_code == 201, response.text
        assert (response.json()["name"], response.json()["description"]) == (name, description)
    for field, value, limit in (
        ("name", "c" * 151, 150),
        ("name", EMOJI * 151, 150),
        ("description", "d" * 501, 500),
        ("description", EMOJI * 501, 500),
    ):
        payload = {"name": "fits", "private_key": _key(), field: value}
        _refused(client.post("/api/credentials", json=payload), field, value, limit)
    key = _key()
    response = client.post("/api/credentials", json={"name": "", "private_key": key})
    _refused(response, "name", key)
    assert _count(Credential) == 2


def test_vault_password_name_and_description_limits(client: TestClient) -> None:
    _login(client)
    for name, description in (("v" * 150, "d" * 500), (EMOJI * 150, EMOJI * 500)):
        response = client.post(
            "/api/vault-passwords",
            json={"name": name, "description": description, "password": "hunter2"},
        )
        assert response.status_code == 201, response.text
        assert (response.json()["name"], response.json()["description"]) == (name, description)
    password = "a-vault-password-never-echoed"
    for field, value, limit in (
        ("name", "v" * 151, 150),
        ("name", EMOJI * 151, 150),
        ("description", "d" * 501, 500),
        ("description", EMOJI * 501, 500),
    ):
        payload = {"name": "fits", "password": password, field: value}
        response = client.post("/api/vault-passwords", json=payload)
        _refused(response, field, value, limit)
        _not_echoed(response, password)
    _refused(
        client.post("/api/vault-passwords", json={"name": "", "password": password}),
        "name",
        password,
    )
    assert _count(VaultPassword) == 2


# ------------------------------------------------------------------ runs


@pytest.mark.no_worker
def test_a_run_host_limit_of_500_characters_starts_and_501_is_refused(client: TestClient) -> None:
    _login(client)
    playbook_id = client.post("/api/playbooks", json={"name": "p.yml", "content": CONTENT}).json()[
        "id"
    ]
    inventory_id = client.post("/api/inventories", json={"name": "inv"}).json()["id"]
    credential_id = client.post(
        "/api/credentials", json={"name": "c", "private_key": _key()}
    ).json()["id"]
    run = {"playbook_id": playbook_id, "inventory_id": inventory_id, "credential_id": credential_id}
    for limit in ("h" * 500, EMOJI * 500):
        response = client.post("/api/runs", json={**run, "limit": limit})
        assert response.status_code == 201, response.text
        assert response.json()["limit"] == limit
    # Spaces around the pattern are trimmed before the length is checked, and a blank limit
    # (however long) means no limit, as before.
    response = client.post("/api/runs", json={**run, "limit": f"  {'h' * 500}  "})
    assert response.status_code == 201, response.text
    assert response.json()["limit"] == "h" * 500
    response = client.post("/api/runs", json={**run, "limit": " " * 501})
    assert response.status_code == 201, response.text
    assert response.json()["limit"] is None
    for limit in ("h" * 501, EMOJI * 501, f" {'h' * 501} "):
        _refused(client.post("/api/runs", json={**run, "limit": limit}), "limit", limit, 500)
    assert _count(Run) == 4


# ------------------------------------------------------------------ inventory sources


def test_a_plugin_name_over_200_characters_is_a_config_problem() -> None:
    assert check_config(f"plugin: {'a' * MAX_PLUGIN_NAME}\n") == "a" * MAX_PLUGIN_NAME
    too_long = "a" * (MAX_PLUGIN_NAME + 1)
    with pytest.raises(SourceError) as refused:
        check_config(f"plugin: {too_long}\n")
    assert str(refused.value) == f"'plugin' must be at most {MAX_PLUGIN_NAME} characters"
    # Before the name's pattern: a long name that also doesn't match gets the same answer.
    with pytest.raises(SourceError, match="at most"):
        check_config(f"plugin: {EMOJI * (MAX_PLUGIN_NAME + 1)}\n")


def test_a_source_with_a_plugin_name_over_200_characters_is_refused(client: TestClient) -> None:
    _login(client)
    inventory_id = client.post("/api/inventories", json={"name": "dyn"}).json()["id"]
    sources = f"/api/inventories/{inventory_id}/sources"
    longest = "a" * (MAX_PLUGIN_NAME - len("a.b.")) + ".b.c"
    response = client.post(sources, json={"name": "s", "config": f"plugin: {longest}\n"})
    assert response.status_code == 201, response.text
    source = response.json()
    assert source["plugin"] == longest

    too_long = "a" * (MAX_PLUGIN_NAME + 1)
    response = client.post(sources, json={"name": "t", "config": f"plugin: {too_long}\n"})
    assert response.status_code == 400
    assert (
        response.json()["detail"]
        == f"Config: 'plugin' must be at most {MAX_PLUGIN_NAME} characters"
    )
    _not_echoed(response, too_long)

    response = client.patch(f"{sources}/{source['id']}", json={"config": f"plugin: {too_long}\n"})
    assert response.status_code == 400
    _not_echoed(response, too_long)
    assert [(s["name"], s["plugin"]) for s in client.get(sources).json()] == [("s", longest)]


# ------------------------------------------------------------------ passkeys


def _add_passkey(client: TestClient, auth: SoftAuthenticator, name: str):
    options = client.post(
        "/api/auth/passkeys/registration/options", json={"current_password": "admin"}
    )
    assert options.status_code == 200, options.text
    credential = auth.create(options.json()["options"], "http://localhost")
    return client.post("/api/auth/passkeys", json={"name": name, "credential": credential})


def test_a_passkey_id_longer_than_the_standard_allows_is_refused(
    client: TestClient, monkeypatch
) -> None:
    """A made-up authenticator's attestation with a credential ID of 1,024 bytes (the library
    reads up to 65,535): refused with the usual reason before anything is stored; 1,023 bytes,
    the WebAuthn standard's longest, is stored (1,364 base64url characters)."""
    monkeypatch.setenv("PUBLIC_URL", "http://localhost")
    get_settings.cache_clear()
    _login(client)
    too_long = SoftAuthenticator()
    too_long.cred_id = b"\x01" * (MAX_CREDENTIAL_ID_BYTES + 1)
    response = _add_passkey(client, too_long, "too long")
    assert response.status_code == 400
    assert response.json()["detail"] == "The passkey couldn't be checked: try again"
    assert _count(WebAuthnCredential) == 0

    longest = SoftAuthenticator()
    longest.cred_id = b"\x02" * MAX_CREDENTIAL_ID_BYTES
    response = _add_passkey(client, longest, "longest")
    assert response.status_code == 201, response.text
    with get_sessionmaker()() as db:
        (stored,) = db.query(WebAuthnCredential).all()
        assert len(stored.credential_id) == 1364
