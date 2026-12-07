"""The workers' API never refuses a report for its text: each NUL and each run of lone
surrogates (half of a two-part character) is stored as "?" (app.internal_api.WorkerReport), so
a run, a check or its events keep their real result. The worker replaces them itself before
sending (app.worker.client.deliverable); these tests send JSON written by hand, as an older
worker that doesn't replace NUL would, or one whose JSON carries "\\ud800" escapes. A worker
request refused for another reason gets a 422 that doesn't echo what was sent."""

import json
import time

import pytest

from app.db import get_sessionmaker
from app.models import LintJob, Worker
from tests.test_internal_api import Claimed, _log_counters
from tests.test_lint_protocol import FINDING, ClaimedLint, _check
from tests.test_runs import _login

pytestmark = pytest.mark.no_worker  # these tests play the worker themselves

NUL_AND_HALVES = "a\x00b\udfff\ud800c"  # two halves that make no pair: one run
STORED = "a?b?c"


def _raw(http, url: str, body, claim_token: str | None = None):
    """JSON written by hand, with ASCII escapes ("\\u0000", "\\ud800")."""
    headers = {"Content-Type": "application/json"}
    if claim_token:
        headers["X-Claim-Token"] = claim_token
    return http.post(url, content=json.dumps(body, ensure_ascii=True).encode(), headers=headers)


def _no_echo(response) -> None:
    assert response.status_code == 422, response.text
    for error in response.json()["detail"]:
        assert set(error) == {"type", "loc", "msg"}
    for sent in ("\\u0000", "\\ud800", "\\udfff", "secret-ish"):
        assert sent not in response.text


def test_a_run_end_with_both_is_stored_with_question_marks(client, tmp_path) -> None:
    claimed = Claimed(client)
    url = f"/internal/runs/{claimed.run_id}"
    events = [{"stdout": NUL_AND_HALVES, "counter": 1, NUL_AND_HALVES: {"k\x00": ["\x00"]}}]
    response = _raw(
        claimed.http, f"{url}/events", {"first_seq": 1, "events": events}, claimed.claim_token
    )
    assert response.status_code == 200, response.text
    assert _log_counters(tmp_path, claimed.run_id) == [1]
    (logged,) = [
        json.loads(line)
        for line in (tmp_path / "runs" / f"{claimed.run_id}.jsonl").read_text().splitlines()
    ]
    assert logged["stdout"] == STORED
    assert logged[STORED] == {"k?": ["?"]}

    body = {
        "last_seq": 1,
        "status": "failed",
        "return_code": 2,
        "reason": f"ansible-playbook failed: {NUL_AND_HALVES}",
        "host_counts": {"hosts_total": 1, "hosts_failed": 1, "x\x00": 3},
        "artifacts": {"error": f"the artifacts couldn't be read: {NUL_AND_HALVES}"},
    }
    response = _raw(claimed.http, f"{url}/complete", body, claimed.claim_token)
    assert response.status_code == 200, response.text
    row = claimed.row()
    assert (row.status, row.return_code, row.hosts_total, row.hosts_failed) == ("failed", 2, 1, 1)
    assert row.status_reason == f"ansible-playbook failed: {STORED}"
    assert row.artifacts_error == f"the artifacts couldn't be read: {STORED}"
    # The run list and the run's page read it back.
    _login(client)
    assert client.get("/api/runs").status_code == 200
    run = client.get(f"/api/runs/{claimed.run_id}").json()
    assert (run["status"], run["status_reason"]) == ("failed", row.status_reason)


def test_a_worker_id_with_both_is_stored_with_question_marks(client) -> None:
    claimed = Claimed(client)
    body = {"worker_id": f"w-{NUL_AND_HALVES}", "runs": []}
    response = _raw(claimed.http, "/internal/heartbeat", body)
    assert response.status_code == 200, response.text
    db = get_sessionmaker()()
    try:
        assert f"w-{STORED}" in {w.id for w in db.query(Worker).all()}
    finally:
        db.close()


def test_a_lint_finding_and_error_with_both_are_stored_with_question_marks(client) -> None:
    _login(client)
    for body, check in [
        (
            {
                "findings": [
                    {**FINDING, "message": NUL_AND_HALVES, "path": f"x{NUL_AND_HALVES}.yml"}
                ]
            },
            lambda result: (
                (result["findings"][0]["message"], result["findings"][0]["path"])
                == (STORED, f"x{STORED}.yml")
            ),
        ),
        (
            {"status": "failed", "error": f"ansible-lint failed: {NUL_AND_HALVES}"},
            lambda result: result["error"] == f"ansible-lint failed: {STORED}",
        ),
    ]:
        queued = _check(client)
        claimed = ClaimedLint()
        claimed.job()
        complete = {"status": "success", "total": 1, "truncated": False, "external": 0, **body}
        url = f"/internal/lints/{claimed.id}/complete"
        response = _raw(claimed.http, url, complete, claimed.claim_token)
        assert response.status_code == 200, response.text
        result = client.get(f"/api/lint-jobs/{queued['id']}").json()
        assert result["status"] == body.get("status", "success"), result
        assert check(result), result


def test_a_refused_report_doesnt_echo_what_was_sent_even_with_a_bad_key(client) -> None:
    """A wrong type under a key that held half a character: refused (422) naming where, the
    key as it was stored ("?"), never the value; never a 500."""
    claimed = Claimed(client)
    url = f"/internal/runs/{claimed.run_id}/complete"
    body = {"last_seq": 0, "status": "success", "host_counts": {"k\ud800": "secret-ish"}}
    response = _raw(claimed.http, url, body, claimed.claim_token)
    _no_echo(response)
    assert [e["loc"] for e in response.json()["detail"]] == [["body", "host_counts", "k?"]]
    # Not even an object, or not JSON at all.
    _no_echo(_raw(claimed.http, url, ["secret-ish\x00"], claimed.claim_token))
    response = claimed.http.post(
        url,
        content=b'{"last_seq": "secret-ish\\ud800"',
        headers={"Content-Type": "application/json", "X-Claim-Token": claimed.claim_token},
    )
    _no_echo(response)
    # A wrong path value.
    _no_echo(claimed.http.post("/internal/runs/secret-ish/complete", json={}))
    assert claimed.row().status == "running"


def test_every_lint_job_with_both_ends(client) -> None:
    """Nothing is left half-done by the replacement: the check's row is finished."""
    _login(client)
    queued = _check(client)
    claimed = ClaimedLint()
    claimed.job()
    url = f"/internal/lints/{claimed.id}/complete"
    response = _raw(
        claimed.http, url, {"status": "timed_out", "error": "\x00"}, claimed.claim_token
    )
    assert response.status_code == 200, response.text
    db = get_sessionmaker()()
    try:
        row = db.get(LintJob, queued["id"])
        assert (row.status, row.error) == ("timed_out", "?")
    finally:
        db.close()


MARKER = "marker-7f3a"  # what was sent; must not come back


@pytest.mark.parametrize(
    ("action", "body", "where"),
    [
        (
            "egress",
            {"hosts": [{"address": "a", "addresses": [f"10.0.0.0/8{MARKER}"]}]},
            ["body", "hosts", 0, "addresses"],
        ),
        (
            "egress",
            {"extras": [{"target": "t", "addresses": [MARKER]}]},
            ["body", "extras", 0, "addresses"],
        ),
        (
            "complete",
            {
                "last_seq": 0,
                "status": "success",
                "egress_refused": [{"address": MARKER, "protocol": "tcp", "port": 1}],
            },
            ["body", "egress_refused", 0, "address"],
        ),
        (
            "complete",
            {
                "last_seq": 0,
                "status": "success",
                "host_key_problems": [{"host": "h", "problem": "changed", "presented": MARKER}],
            },
            ["body", "host_key_problems", 0, "presented"],
        ),
        (
            "complete",
            {"last_seq": 0, "status": MARKER},
            ["body", "status"],
        ),
    ],
)
def test_a_refused_field_isnt_repeated_in_the_answer(client, action, body, where) -> None:
    """Every worker form field with a check of its own (an address, a network, a pattern, a
    fixed choice): the refusal names where, never the value."""
    claimed = Claimed(client)
    response = claimed.post(action, body)
    _no_echo(response)
    assert MARKER not in response.text
    assert where in [e["loc"] for e in response.json()["detail"]]


def test_a_refused_lint_finding_url_isnt_repeated_in_the_answer(client) -> None:
    _login(client)
    _check(client)
    claimed = ClaimedLint()
    claimed.job()
    response = claimed.complete(findings=[{**FINDING, "url": f"http://{MARKER}"}])
    _no_echo(response)
    assert MARKER not in response.text


def test_a_full_size_report_is_replaced_in_linear_time() -> None:
    """A report as it arrives (JSON text just under the API's 4 MiB limit, ASCII escapes) with
    NULs and halves everywhere, 5,000 keys coming to one name and one event nested 8,000 deep:
    decoded as the API decodes it, then replaced and checked in one walk, well within time."""
    from app.internal_api import MAX_BODY_BYTES, EventsIn

    # Two low halves: never a pair, so each key decodes to two lone surrogates (a high half
    # followed by a low one would decode to one ordinary character).
    keys = {chr(0xDC00 + i % 1024) + chr(0xDC00 + i // 1024): i for i in range(5_000)}
    deep: object = "\x00"
    for _ in range(8_000):
        deep = [deep]
    res = {
        "k\ud800": 0,
        "k\udfff": 0,  # noqa: F601 - not the key above (ruff reads the two as one)
    }
    events: list[dict] = [{"counter": n, "stdout": "x\x00" * 42, "res": res} for n in range(9_999)]
    events.append({"counter": 9_999, "event_data": {**keys, "deep": deep}})
    raw = json.dumps({"first_seq": 1, "events": events}).encode()  # "\u0000", "\udc00"
    assert 3 * 1024 * 1024 < len(raw) <= MAX_BODY_BYTES, len(raw)
    body = json.loads(raw)
    sent_keys = [k for k in body["events"][-1]["event_data"] if k != "deep"]
    assert len(sent_keys) == 5_000
    assert all(len(k) == 2 and all(0xD800 <= ord(c) <= 0xDFFF for c in k) for k in sent_keys)

    start = time.monotonic()
    parsed = EventsIn.model_validate(body)
    assert time.monotonic() - start < 2
    assert parsed.events[0]["stdout"] == "x?" * 42
    assert parsed.events[0]["res"] == {"k?": 0, "k?#2": 0}
    names = set(parsed.events[-1]["event_data"])
    assert names == {"deep", "?", *(f"?#{n}" for n in range(2, 5_001))}  # all came to "?"
