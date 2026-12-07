"""The workers' API never refuses a report for its text: each NUL and each run of lone
surrogates (half of a two-part character) is stored as "?" (app.internal_api.WorkerReport), so
a run, a check or its events keep their real result. The worker replaces them itself before
sending (app.worker.client.deliverable); these tests send JSON written by hand, as an older
worker that doesn't replace NUL would, or one whose JSON carries "\\ud800" escapes. A worker
request refused for another reason gets a 422 that doesn't echo what was sent."""

import json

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
