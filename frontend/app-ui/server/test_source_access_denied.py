"""Regression: a permanent 'source access denied' / review-required refusal must NOT be served as a
transient HTTP 503 'retry', and must never disclose a protected filesystem path.

The orchestrator legitimately refuses a document_read outside its read-only source_root with a TERMINAL
result: status needs_review, output=None, requires_human_review=True, detail='source_access_denied',
provenance beginning 'SOURCE ACCESS DENIED: ...'. The BFF job-result handler used to see output==None and
raise 503 'output unavailable — retry', which (a) tells the user to retry a request that can never succeed,
and (b) would, once surfaced, echo the raw source_root / file path from the provenance.

Desired behavior (green):
  * NOT 503 — a permanent access-denied refusal is a real terminal result (returned 200, review-required).
  * A safe, actionable, structured message is persisted (conversation persistence preserved).
  * No protected filesystem path (the denied path or the source_root) appears in the response or the
    persisted message.
  * A genuinely missing artifact (output=None, no terminal detail, not review-required) STILL returns 503.
  * Ownership/authorization is still enforced (another user's job reads as 404).
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import store  # noqa: E402
store.DB_PATH = Path(tempfile.mkdtemp(prefix="source-access-test-")) / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

client = TestClient(main.app)
S = store.Store()

_ENVELOPES: dict = {}
_N = {"n": 0}
def _fake_submit(*_a, **_k) -> str:
    _N["n"] += 1
    return f"job-{_N['n']:04d}"
def _fake_result(job_id: str) -> dict: return _ENVELOPES[job_id]
def _fake_status(job_id: str) -> dict:
    env = _ENVELOPES.get(job_id) or {}
    return {"job_id": job_id, "status": env.get("status", "queued"), "requires_human_review": False}
main.gateway.submit_job = _fake_submit
main.gateway.result = _fake_result
main.gateway.status = _fake_status

ann = S.create_user("ann", "correct-horse-battery", email="ann@example.com", display_name="Ann")
ben = S.create_user("ben", "correct-horse-battery", email="ben@example.com", display_name="Ben")
ANN, BEN = S.create_session(ann), S.create_session(ben)
def auth(tok): return {"Authorization": f"Bearer {tok}"}

PASSED, FAILED = [], []
def check(name, ok, detail=""):
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {detail}"))

# Protected paths that MUST NOT reach the client.
DENIED_PATH = "/srv/alis/corpus-private/budget-2026-confidential.pdf"
SOURCE_ROOT = "/srv/alis/read-only-source-root"
_PROV = (f"SOURCE ACCESS DENIED: source path {DENIED_PATH} could not be resolved under read-only "
         f"source_root {SOURCE_ROOT} (tried as-given and re-anchored by name) — refused.")
ACCESS_DENIED = {
    "status": "needs_review",
    "requires_human_review": True,
    "provenance_summary": _PROV,
    "result": {"output": None, "detail": "source_access_denied", "provenance_summary": _PROV,
               "log": [f"source_access_denied: {_PROV}"]},
}

def _submit():
    r = client.post("/api/jobs", headers=auth(ANN), json={"mode": "knowledge_qa", "instruction": "read that doc"})
    assert r.status_code == 200, r.text
    return r.json()["job_id"], r.json()["conversation_id"]

# ---- 1) the access-denied refusal ----
job_id, cid = _submit()
_ENVELOPES[job_id] = ACCESS_DENIED
r = client.get(f"/api/jobs/{job_id}/result", headers=auth(ANN))
check("access-denied refusal is NOT served as 503", r.status_code != 503, f"got {r.status_code}: {r.text[:200]}")
check("access-denied refusal returns a terminal result (200)", r.status_code == 200, f"got {r.status_code}")
body = r.text
check("response does not disclose the denied path", DENIED_PATH not in body, "path leaked in response")
check("response does not disclose the source_root", SOURCE_ROOT not in body, "source_root leaked in response")

# durable conversation persistence + safe, review-required message
msgs = [m for m in S.list_messages(cid) if m["role"] == "assistant"]
check("a terminal assistant message was persisted", len(msgs) >= 1, "nothing persisted")
if msgs:
    content = msgs[-1]["content"] or ""
    meta = msgs[-1].get("meta") or {}
    blob = content + " " + str(meta)
    check("persisted message discloses no protected path", DENIED_PATH not in blob and SOURCE_ROOT not in blob, blob[:200])
    check("persisted message is a non-empty, actionable string", len(content.strip()) > 0 and content.strip() != "(no output)", repr(content))
    check("persisted message conveys review-required", bool(meta.get("requires_human_review")) is True, str(meta))

# ---- 2) negative control: a genuinely missing artifact is STILL 503 ----
job2, _ = _submit()
_ENVELOPES[job2] = {"status": "completed", "requires_human_review": False, "result": None}
r2 = client.get(f"/api/jobs/{job2}/result", headers=auth(ANN))
check("genuinely missing artifact is still 503", r2.status_code == 503, f"got {r2.status_code}")

# ---- 3) authorization still enforced ----
r3 = client.get(f"/api/jobs/{job_id}/result", headers=auth(BEN))
check("another user's job reads as 404", r3.status_code == 404, f"got {r3.status_code}")

print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
if FAILED:
    import sys
    print("FAILED:", "; ".join(FAILED)); sys.exit(1)
print("[PASS] permanent access-denied refusal is structured, persisted, path-safe; transient stays 503")
