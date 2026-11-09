"""Structured job-failure persistence against the real BFF (orchestrator transport stubbed).

Run from the repository root with ./build.sh.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

import store  # noqa: E402

store.DB_PATH = Path(tempfile.mkdtemp(prefix="job-fail-test-")) / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import os  # noqa: E402
os.environ.setdefault("ALIS_ORCH_TOKEN", "test-only-token")

import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app)
_ENVELOPES: dict[str, dict] = {}
_next = {"n": 0}


def _fake_submit(*_a, **_k) -> str:
    _next["n"] += 1
    return f"job-{_next['n']:04d}"


def _fake_result(job_id: str) -> dict:
    return _ENVELOPES[job_id]


def _fake_status(job_id: str) -> dict:
    env = _ENVELOPES.get(job_id) or {}
    return {"job_id": job_id, "status": env.get("status", "queued"), "requires_human_review": False}


main.gateway.submit_job = _fake_submit
main.gateway.result = _fake_result
main.gateway.status = _fake_status

ann = S.create_user("ann", "correct-horse-battery", email="ann@example.com", display_name="Ann")
ben = S.create_user("ben", "correct-horse-battery", email="ben@example.com", display_name="Ben")
ANN = S.create_session(ann)
BEN = S.create_session(ben)
PASSED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


def auth(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


BUSY = {
    "status": "failed",
    "requires_human_review": False,
    "provenance_summary": "",
    "failure": {
        "category": "temporary_resource_contention",
        "code": "model_capacity_busy",
        "message": "The shared model capacity is busy. Try again shortly.",
        "retryable": True,
    },
    "result": {"output": None, "detail": None, "log": []},
}


def test_structured_failure_persists() -> None:
    r = client.post("/api/jobs", headers=auth(ANN), json={"mode": "knowledge_qa", "instruction": "busy model"})
    check("submit accepted", r.status_code == 200, r.text)
    job_id, cid = r.json()["job_id"], r.json()["conversation_id"]
    _ENVELOPES[job_id] = BUSY
    r = client.get(f"/api/jobs/{job_id}/result", headers=auth(ANN))
    check("structured failure is 200", r.status_code == 200, r.text)
    msgs = [m for m in S.list_messages(cid) if m["role"] == "assistant"]
    check("failure message is persisted", msgs[-1]["content"] == BUSY["failure"]["message"], str(msgs[-1]))
    check("failure metadata survives", msgs[-1]["meta"]["failure"]["code"] == "model_capacity_busy", str(msgs[-1]["meta"]))
    r2 = client.get(f"/api/conversations/{cid}", headers=auth(ANN))
    check("reload still has one assistant message",
          len([m for m in r2.json()["messages"] if m["role"] == "assistant"]) == 1, r2.text)
    check("reload still has the structured copy",
          r2.json()["messages"][-1]["content"] == BUSY["failure"]["message"], r2.text)


def test_missing_output_is_503() -> None:
    r = client.post("/api/jobs", headers=auth(ANN), json={"mode": "knowledge_qa", "instruction": "gone"})
    job_id, cid = r.json()["job_id"], r.json()["conversation_id"]
    before = len([m for m in S.list_messages(cid) if m["role"] == "assistant"])
    _ENVELOPES[job_id] = {"status": "completed", "requires_human_review": False, "result": None}
    r = client.get(f"/api/jobs/{job_id}/result", headers=auth(ANN))
    check("missing result is 503", r.status_code == 503, r.text)
    after = len([m for m in S.list_messages(cid) if m["role"] == "assistant"])
    check("missing result is not persisted", after == before)


def test_cancel_persists_structured_failure() -> None:
    held: dict[str, dict] = {}

    def _submit(*_a, **_k) -> str:
        _next["n"] += 1
        job_id = f"job-{_next['n']:04d}"
        held[job_id] = {
            "job_id": job_id,
            "status": "running",
            "requires_human_review": False,
            "provenance_summary": "",
            "failure": None,
            "result": {"output": None, "detail": None, "log": []},
        }
        _ENVELOPES[job_id] = held[job_id]
        return job_id

    def _cancel(job_id: str) -> dict:
        job = held[job_id]
        job["status"] = "failed"
        job["failure"] = {
            "category": "job_cancelled",
            "code": "job_cancelled",
            "message": "The job was cancelled before it finished.",
            "retryable": False,
        }
        _ENVELOPES[job_id] = job
        return {"job_id": job_id, "state": "stopped", "failure": job["failure"]}

    main.gateway.submit_job = _submit
    main.gateway.cancel = _cancel
    r = client.post("/api/jobs", headers=auth(ANN), json={"mode": "knowledge_qa", "instruction": "HOLD cancel"})
    job_id = r.json()["job_id"]
    cid = r.json()["conversation_id"]
    listed = client.get(f"/api/conversations/{cid}", headers=auth(ANN)).json().get("active_jobs") or []
    check("unsaved job is listed for restore", any(j["job_id"] == job_id for j in listed), str(listed))
    r = client.post(f"/api/jobs/{job_id}/cancel", headers=auth(ANN))
    check("cancel acknowledges stop", r.status_code == 200 and r.json()["state"] == "stopped", r.text)
    r = client.get(f"/api/jobs/{job_id}/result", headers=auth(ANN))
    check("cancelled result is 200", r.status_code == 200, r.text)
    msgs = [m for m in S.list_messages(cid) if m["role"] == "assistant"]
    check("cancelled copy is persisted", msgs[-1]["content"] == "The job was cancelled before it finished.", str(msgs[-1]))
    check("cancelled metadata survives", msgs[-1]["meta"]["failure"]["category"] == "job_cancelled", str(msgs[-1]["meta"]))
    r = client.get(f"/api/conversations/{cid}", headers=auth(ANN))
    check("active_jobs empties after save", r.json().get("active_jobs") == [], str(r.json().get("active_jobs")))


def test_cancel_route_registered_once() -> None:
    posts = [
        route
        for route in main.app.routes
        if getattr(route, "path", None) == "/api/jobs/{job_id}/cancel"
        and "POST" in (getattr(route, "methods", None) or set())
    ]
    check("AUD-021: one POST cancel route", len(posts) == 1, str(posts))


def test_duplicate_job_conflict_is_relayed() -> None:
    class _Resp:
        status_code = 409

        def json(self) -> dict:
            return {"detail": "that job ID is already in use"}

    class _Conflict(Exception):
        def __init__(self) -> None:
            super().__init__("conflict")
            self.response = _Resp()

    def _conflict(*_a, **_k) -> str:
        raise _Conflict()

    previous = main.gateway.submit_job
    main.gateway.submit_job = _conflict
    r = client.post("/api/jobs", headers=auth(ANN), json={"mode": "knowledge_qa", "instruction": "duplicate id"})
    main.gateway.submit_job = previous
    check("409 conflict is relayed", r.status_code == 409 and "already in use" in r.text, r.text)
    check("409 is not an outage", "unavailable" not in r.text.lower(), r.text)


def test_submit_429_is_capacity_not_outage() -> None:
    class _Resp:
        status_code = 429

        def json(self) -> dict:
            return {"detail": "too many jobs — try again shortly"}

    class _Busy(Exception):
        def __init__(self) -> None:
            super().__init__("rate limited")
            self.response = _Resp()

    def _busy(*_a, **_k) -> str:
        raise _Busy()

    previous = main.gateway.submit_job
    main.gateway.submit_job = _busy
    r = client.post("/api/jobs", headers=auth(ANN), json={"mode": "knowledge_qa", "instruction": "burst"})
    main.gateway.submit_job = previous
    check("429 is relayed as 429", r.status_code == 429, str(r.status_code) + r.text[:200])
    check("429 keeps the capacity copy", "too many jobs" in r.text.lower(), r.text)
    check("429 is not an outage", "unavailable" not in r.text.lower(), r.text)


def test_status_outage_is_502_and_does_not_complete() -> None:
    r = client.post("/api/jobs", headers=auth(ANN), json={"mode": "knowledge_qa", "instruction": "HOLD outage"})
    job_id, cid = r.json()["job_id"], r.json()["conversation_id"]
    previous = main.gateway.status

    def _down(*_a, **_k):
        raise ConnectionError("orchestrator down")

    main.gateway.status = _down
    try:
        s = client.get(f"/api/jobs/{job_id}/status", headers=auth(ANN))
    finally:
        main.gateway.status = previous
    check("status outage is HTTP 502", s.status_code == 502, str(s.status_code) + s.text[:200])
    check("status outage copy is public", "unavailable" in s.text.lower(), s.text[:200])
    check("status outage has no traceback", "Traceback" not in s.text)
    check("status outage has no service token", "test-only-token" not in s.text)
    msgs = [m for m in S.list_messages(cid) if m["role"] == "assistant"]
    check("outage does not persist a completed result", all(m.get("meta", {}).get("status") != "completed" for m in msgs), str(msgs))
    job = S.get_job(job_id)
    check("persisted job is not marked saved/completed", not job or not job["saved"], str(job))


def test_status_recovers_after_outage() -> None:
    r = client.post("/api/jobs", headers=auth(ANN), json={"mode": "knowledge_qa", "instruction": "HOLD recover-status"})
    job_id = r.json()["job_id"]
    _ENVELOPES[job_id] = {"status": "running", "requires_human_review": False, "progress": {"stage": "executing", "note": "Running knowledge_qa."}}
    hits = {"n": 0}
    previous = main.gateway.status

    def _flaky(job_id: str) -> dict:
        hits["n"] += 1
        if hits["n"] == 1:
            raise ConnectionError("blip")
        return {"job_id": job_id, "status": "running", "requires_human_review": False,
                "progress": {"stage": "executing", "note": "Running knowledge_qa."}}

    main.gateway.status = _flaky
    try:
        first = client.get(f"/api/jobs/{job_id}/status", headers=auth(ANN))
        second = client.get(f"/api/jobs/{job_id}/status", headers=auth(ANN))
    finally:
        main.gateway.status = previous
    check("first poll during outage is 502", first.status_code == 502)
    check("second poll after recovery is running", second.status_code == 200 and second.json()["status"] == "running", second.text[:200])
    check("recovery is not a fabricated completion", second.json()["status"] != "completed")


def test_ben_cannot_read_ann() -> None:
    r = client.post("/api/jobs", headers=auth(ANN), json={"mode": "knowledge_qa", "instruction": "Ann only"})
    cid = r.json()["conversation_id"]
    r = client.get(f"/api/conversations/{cid}", headers=auth(BEN))
    check("second user cannot open the first user's conversation", r.status_code in (404, 403), r.text)
    r = client.get("/api/conversations", headers=auth(BEN))
    titles = [c["title"] for c in r.json()["conversations"]]
    check("second user does not list the first user's thread", "Ann only" not in titles and "busy model" not in titles, str(titles))


if __name__ == "__main__":
    test_structured_failure_persists()
    test_missing_output_is_503()
    test_cancel_persists_structured_failure()
    test_cancel_route_registered_once()
    test_duplicate_job_conflict_is_relayed()
    test_submit_429_is_capacity_not_outage()
    test_status_outage_is_502_and_does_not_complete()
    test_status_recovers_after_outage()
    test_ben_cannot_read_ann()
    print(f"\nALL {len(PASSED)} CHECKS PASSED")
