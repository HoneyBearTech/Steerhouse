"""A dynamic inventory source's output with a NUL character or half of a two-part character (a
lone surrogate) in a variable's name or value, at any depth, on a host, a group or "all": that
variable is dropped with a warning naming the host or group but not the variable, and the rest
of the refresh is stored. Host and group names holding either are skipped, as any name Ansible
would read differently is. Nothing stored holds either character."""

import json

import pytest
from fastapi.testclient import TestClient

from app.db import get_sessionmaker
from app.inventory_sources import UNSTORABLE_VAR, normalise
from app.models import InventorySnapshot
from app.storable_text import holds_unstorable
from tests.test_inventory_refresh_protocol import ClaimedRefresh, _output, _setup

pytestmark = pytest.mark.no_worker  # these tests play the worker themselves

HALF = "\ud800"


def _legacy(hosts: dict, groups: dict, all_vars: dict) -> bytes:
    data = {"_meta": {"profile": "inventory_legacy", "hostvars": hosts}, "all": {"vars": all_vars}}
    data.update(groups)
    return json.dumps(data).encode()  # ASCII escapes: "\u0000", "\ud800"


@pytest.mark.parametrize("bad", ["\x00", HALF, "\udcff\udcfe"])
def test_variables_holding_either_are_dropped_with_a_warning(bad: str) -> None:
    raw = _legacy(
        hosts={
            "web1": {
                "kept": "fine",
                "value": f"a{bad}b",
                f"name{bad}": "fine",
                "nested": {"list": [1, {"deep": [f"x{bad}"]}]},
                "nested_key": {"ok": {f"k{bad}": 1}},
                "unsafe": {"__ansible_unsafe": f"u{bad}"},
            },
            "web2": {"also_kept": [1, 2]},
        },
        groups={"g": {"hosts": ["web1"], "vars": {"gv": bad, "gkept": "g"}}},
        all_vars={"av": [bad], "akept": True},
    )
    snapshot, warnings = normalise(raw, [])
    assert snapshot["hosts"] == {"web1": {"kept": "fine"}, "web2": {"also_kept": [1, 2]}}
    assert snapshot["groups"]["g"]["vars"] == {"gkept": "g"}
    assert snapshot["vars"] == {"akept": True}
    assert warnings == [
        *[f"host web1: {UNSTORABLE_VAR}"] * 5,
        f"group all: {UNSTORABLE_VAR}",
        f"group g: {UNSTORABLE_VAR}",
    ]
    assert not holds_unstorable([snapshot, warnings])


def test_raw_bytes_of_half_a_character_are_dropped_too() -> None:
    """ED A0 80 is half a character written as UTF-8: Python's JSON reader lets it through."""
    raw = b'{"_meta": {"profile": "inventory_legacy", "hostvars": {"h": {"v": "\xed\xa0\x80"}}}}'
    snapshot, warnings = normalise(raw, [])
    assert snapshot["hosts"] == {"h": {}}
    assert warnings == [f"host h: {UNSTORABLE_VAR}"]


@pytest.mark.parametrize("bad", ["\x00", HALF])
def test_host_and_group_names_holding_either_are_skipped(bad: str) -> None:
    raw = _legacy(
        hosts={f"web{bad}1": {"v": 1}, "ok": {}},
        groups={f"g{bad}": {"hosts": ["ok"]}, "fine": {"hosts": [f"db{bad}"]}},
        all_vars={},
    )
    snapshot, warnings = normalise(raw, [])
    assert list(snapshot["hosts"]) == ["ok"]
    assert list(snapshot["groups"]) == ["fine"]
    assert snapshot["groups"]["fine"]["hosts"] == []
    assert len(warnings) == 3
    assert not holds_unstorable(warnings)  # the names are shown escaped (repr)


def test_the_rest_of_the_refresh_is_stored_and_reads_back(client: TestClient) -> None:
    inventory_id = _setup(client)
    claimed = ClaimedRefresh()
    claimed.job()
    data = _output(
        {"web1": {"role": "web", "tag": f"cloud{HALF}", "k\x00": 1}, "web2": {"role": "db"}},
        {"web": {"hosts": ["web1"], "vars": {"gv": "\x00"}}},
    )
    assert claimed.finish(data).status_code == 200
    assert claimed.row().status == "success", claimed.row().error
    db = get_sessionmaker()()
    try:
        snapshot = db.get(InventorySnapshot, claimed.row().snapshot_id)
        assert snapshot.data["hosts"]["web1"] == {"role": "web"}
        assert snapshot.data["hosts"]["web2"] == {"role": "db"}
        assert snapshot.data["groups"]["web"]["vars"] == {}
        assert not holds_unstorable([snapshot.data, snapshot.warnings])
        assert f"source 'gen': host web1: {UNSTORABLE_VAR}" in snapshot.warnings
    finally:
        db.close()
    response = client.get(f"/api/inventories/{inventory_id}")
    assert response.status_code == 200, response.text
