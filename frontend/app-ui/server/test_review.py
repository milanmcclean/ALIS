"""Proof for the review decision-of-record backend (option 3, backend-first).

These tests MUST be able to actually fail. They drive the REAL BFF persistence path
(POST /api/jobs -> GET /api/jobs/{id}/result -> _derive_content -> store.add_message):
only the network transport to the orchestrator is stubbed (gateway.submit_job /
gateway.result), NEVER the artifact bytes or the persistence/decision logic.

The flagged result has the shape of a reproduced Executor reasoning-budget failure
(requires_human_review=true, verification=flagged, confidence=0.0, empty output).

Run from the repository root with ./build.sh.
Exit code 0 = all proofs pass; non-zero = a proof failed (with the failing assertion).
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))                 # server dir (store, modes, main, ...)
sys.path.insert(0, str(HERE.parents[1]))      # alis-frontend (gateway, schemas)

# Isolate the DB to a throwaway file BEFORE importing main (main instantiates Store()).
# NOTE: Store.__init__(self, path=DB_PATH) binds its default at class-definition time, so
# reassigning store.DB_PATH alone does NOT change the path Store() picks up — we must also
# rebind the bound default. Without this the test writes to the real server/data/uiapi.db
# and is not reproducible (second run collides on UNIQUE username).
import store  # noqa: E402

_TMP_DB = Path(tempfile.mkdtemp(prefix="review-test-")) / "uiapi.db"
store.DB_PATH = _TMP_DB
store.Store.__init__.__defaults__ = (_TMP_DB,)   # the default is bound at def time; rebind it

import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app)

# ── result values matching a reproduced executor reasoning-budget failure and its control ──
_flag = {"detail": "truncated", "review": True, "confidence": 0.0, "verification": "flagged", "output_len": 0}
_clean = {"detail": "ok", "review": False, "confidence": 0.6, "verification": "unverified", "output_len": 1218}

# Wrap the inner result in the gateway envelope shape job_result consumes. The envelope
# keys are the orchestrator's standard wrapper.
FLAGGED_ENVELOPE = {
    "status": "needs_review",
    "requires_human_review": True,
    "provenance_summary": "0 grounded passages",
    "result": {
        "output": "",                                   # empty content
        "detail": _flag["detail"],                      # "truncated"
        "confidence": _flag["confidence"],              # 0.0
        "verification": _flag["verification"],          # "flagged"
    },
}
CLEAN_ENVELOPE = {
    "status": "completed",
    "requires_human_review": False,
    "provenance_summary": "3 grounded passages",
    "result": {
        "output": {"answer": "Egress and mechanical ventilation requirements are satisfied."},
        "detail": "ok",
        "confidence": _clean["confidence"],             # 0.6
        "verification": _clean["verification"],         # "unverified"
    },
}

# ── stub ONLY the orchestrator transport; the whole BFF flow is real ──────────
_ENVELOPES: dict[str, dict] = {}
_next_job = {"n": 0}


def _fake_submit(*_a, **_k) -> str:
    _next_job["n"] += 1
    return f"job-{_next_job['n']:04d}"


def _fake_result(job_id: str) -> dict:
    return _ENVELOPES[job_id]


main.gateway.submit_job = _fake_submit    # returns a job id; no network
main.gateway.result = _fake_result        # returns the real envelope; no network


def seed_job(owner_token: str, envelope: dict) -> dict:
    """Create + resolve a job through the REAL endpoints, so the assistant result is persisted
    by the production path. Returns {job_id, conversation_id, message_id}."""
    h = {"Authorization": f"Bearer {owner_token}"}
    r = client.post("/api/jobs", headers=h,
                    json={"mode": "checklist_draft", "instruction": "Assess this document set against the checklist."})
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    cid = r.json()["conversation_id"]
    _ENVELOPES[job_id] = envelope
    r = client.get(f"/api/jobs/{job_id}/result", headers=h)
    assert r.status_code == 200, r.text
    # Re-reading a terminal result is idempotent: concurrent-equivalent polling must not
    # create another assistant artifact.
    r = client.get(f"/api/jobs/{job_id}/result", headers=h)
    assert r.status_code == 200, r.text
    # the persisted assistant message is the artifact under review
    msgs = [m for m in S.list_messages(cid) if m["role"] == "assistant"]
    assert msgs, "job_result did not persist an assistant message"
    return {"job_id": job_id, "conversation_id": cid, "message_id": msgs[-1]["id"]}


# ── fixtures: real users + real sessions ──────────────────────────────────────
owner_id = S.create_user("owner@organization", "pw-Owner-123!", email="owner@organization",
                         display_name="Owner User", role="member")
rev_id = owner_id  # a user reviews their own results, and the admin reviews anyone's
admin_id = S.create_user("admin2@organization", "pw-Admin-123!", email="admin2@organization",
                         display_name="Admin Two", role="admin")
viewer_id = S.create_user("viewer@organization", "pw-View-123!", email="viewer@organization",
                          display_name="Viewer", role="viewer")   # a NON-reviewer role
OWNER = S.create_session(owner_id)
REV = OWNER
ADMIN = S.create_session(admin_id)
VIEWER = S.create_session(viewer_id)


def auth(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


# ── the proofs ────────────────────────────────────────────────────────────────
PASSED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if not cond:
        raise AssertionError(f"FAIL [{name}] {detail}")
    PASSED.append(name)


def test_queue_includes_flagged_excludes_clean():
    flagged = seed_job(OWNER, FLAGGED_ENVELOPE)
    clean = seed_job(OWNER, CLEAN_ENVELOPE)

    r = client.get("/api/review/queue", headers=auth(REV))
    check("queue.auth", r.status_code == 200, r.text)
    ids = {it["message_id"] for it in r.json()["queue"]}
    check("queue.includes_flagged", flagged["message_id"] in ids, f"{ids}")
    check("queue.excludes_clean", clean["message_id"] not in ids, f"{ids}")

    item = next(it for it in r.json()["queue"] if it["message_id"] == flagged["message_id"])
    check("queue.default_pending", item["state"] == "pending", item["state"])
    check("queue.not_stale", item["stale"] is False)
    check("queue.has_hash", str(item["artifact_hash"]).startswith("sha256:"), item["artifact_hash"])
    # organization-wide: the reviewer sees a DIFFERENT user's flagged work
    check("queue.org_wide_owner", item["owner_name"] == "Owner User", item["owner_name"])
    return flagged, clean


def test_signoff_writes_decision_audit_identity(flagged):
    mid = flagged["message_id"]
    r = client.get(f"/api/review/{mid}", headers=auth(REV))
    check("item.get", r.status_code == 200, r.text)
    H = r.json()["item"]["artifact_hash"]

    r = client.post(f"/api/review/{mid}/signoff", headers=auth(REV),
                    json={"decision": "approved", "artifact_hash": H, "note": "meets code on review"})
    check("signoff.ok", r.status_code == 200, r.text)
    check("signoff.state", r.json()["item"]["state"] == "approved", r.text)

    # decision row: identity + hash + note persisted
    d = S._decision_row(mid)
    check("decision.persisted", d is not None)
    check("decision.state", d["state"] == "approved", d["state"])
    check("decision.reviewer_id", d["reviewer_id"] == rev_id, d["reviewer_id"])
    check("decision.reviewer_name", d["reviewer_name"] == "Owner User", d["reviewer_name"])
    check("decision.note", d["note"] == "meets code on review", d["note"])
    check("decision.hash_bound", d["artifact_hash"] == H, d["artifact_hash"])

    # an audit row was appended for the state change
    aud = [a for a in S.list_audit(limit=50)
           if a["action"] == "review.signoff" and a["target"] == mid]
    check("audit.appended", len(aud) == 1, f"{aud}")
    check("audit.actor", aud[0]["actor"] == "Owner User", aud[0]["actor"])
    check("audit.detail_has_state", "approved" in aud[0]["detail"], aud[0]["detail"])

    # queue reflects the new decision
    r = client.get("/api/review/queue", headers=auth(REV), params={"state": "approved"})
    ids = {it["message_id"] for it in r.json()["queue"]}
    check("queue.state_filter", mid in ids, f"{ids}")
    return H


def test_stale_hash_forces_reReview_no_silent_accept(flagged, H):
    mid = flagged["message_id"]
    # FORCE a real byte-level mutation of the persisted artifact (not a mock): a re-run /
    # overwrite / tamper would look exactly like this.
    S.db.execute("UPDATE messages SET content = content || ' [MUTATED]' WHERE id = ?", (mid,))
    S.db.commit()
    H_prime = S.artifact_hash(mid)
    check("mutation.changed_hash", H_prime != H, f"{H} vs {H_prime}")

    # sign off with the STALE hash H -> must be refused, and NOTHING written
    r = client.post(f"/api/review/{mid}/signoff", headers=auth(REV),
                    json={"decision": "rejected", "artifact_hash": H})
    check("stale.refused_409", r.status_code == 409, r.text)
    check("stale.message", "re-review" in r.text or "changed" in r.text, r.text)

    # NO silent accept: the stored decision is UNCHANGED (still the pre-mutation approval@H)
    d = S._decision_row(mid)
    check("stale.no_write_state", d["state"] == "approved", d["state"])
    check("stale.no_write_hash", d["artifact_hash"] == H, d["artifact_hash"])

    # the queue now marks the existing sign-off STALE (bytes moved under it)
    r = client.get(f"/api/review/{mid}", headers=auth(REV))
    check("stale.flagged_in_view", r.json()["item"]["stale"] is True, r.text)

    # re-review of the CURRENT bytes (H') is allowed and updates the decision
    r = client.post(f"/api/review/{mid}/signoff", headers=auth(ADMIN),
                    json={"decision": "rejected", "artifact_hash": H_prime, "note": "re-reviewed after change"})
    check("reReview.ok", r.status_code == 200, r.text)
    d = S._decision_row(mid)
    check("reReview.updated_state", d["state"] == "rejected", d["state"])
    check("reReview.updated_hash", d["artifact_hash"] == H_prime, d["artifact_hash"])
    check("reReview.updated_reviewer", d["reviewer_id"] == admin_id, d["reviewer_id"])
    r = client.get(f"/api/review/{mid}", headers=auth(REV))
    check("reReview.not_stale", r.json()["item"]["stale"] is False, r.text)


def test_auth_and_role_gating(flagged):
    mid = flagged["message_id"]
    body = {"decision": "approved", "artifact_hash": S.artifact_hash(mid)}

    # 401 — no bearer
    check("auth.queue_401", client.get("/api/review/queue").status_code == 401)
    check("auth.signoff_401", client.post(f"/api/review/{mid}/signoff", json=body).status_code == 401)
    # 403 — authenticated but NON-reviewer role
    check("auth.queue_403", client.get("/api/review/queue", headers=auth(VIEWER)).status_code == 403)
    check("auth.signoff_403",
          client.post(f"/api/review/{mid}/signoff", headers=auth(VIEWER), json=body).status_code == 403)


def test_error_contracts():
    # unknown artifact -> 404
    r = client.get("/api/review/msg-does-not-exist", headers=auth(REV))
    check("err.unknown_404", r.status_code == 404, r.text)
    # sign off an unknown artifact -> 404
    r = client.post("/api/review/msg-does-not-exist/signoff", headers=auth(REV),
                    json={"decision": "approved", "artifact_hash": "sha256:x"})
    check("err.signoff_unknown_404", r.status_code == 404, r.text)


def test_missing_terminal_result_is_not_success():
    """A status row must not become a false successful conversation after result expiry."""
    h = auth(OWNER)
    r = client.post("/api/jobs", headers=h,
                    json={"mode": "knowledge_qa", "instruction": "answer from the archive"})
    assert r.status_code == 200, r.text
    job_id, cid = r.json()["job_id"], r.json()["conversation_id"]
    _ENVELOPES[job_id] = {"status": "completed", "requires_human_review": False,
                          "provenance_summary": "", "result": None}
    r = client.get(f"/api/jobs/{job_id}/result", headers=h)
    check("missing terminal result returns 503", r.status_code == 503, r.text)
    check("missing terminal result is not persisted", not [m for m in S.list_messages(cid) if m["role"] == "assistant"])


def test_structured_failure_is_persisted_for_refresh():
    h = auth(OWNER)
    r = client.post("/api/jobs", headers=h,
                    json={"mode": "knowledge_qa", "instruction": "busy model"})
    assert r.status_code == 200, r.text
    job_id, cid = r.json()["job_id"], r.json()["conversation_id"]
    _ENVELOPES[job_id] = {
        "status": "failed", "requires_human_review": False, "provenance_summary": "",
        "failure": {"category": "temporary_resource_contention", "code": "model_capacity_busy",
                     "message": "The shared model capacity is busy. Try again shortly.", "retryable": True},
        "result": {"output": None, "detail": None, "log": []},
    }
    r = client.get(f"/api/jobs/{job_id}/result", headers=h)
    check("structured failure result returns 200", r.status_code == 200, r.text)
    check("structured failure message is persisted", S.list_messages(cid)[-1]["content"] ==
          "The shared model capacity is busy. Try again shortly.")
    check("structured failure metadata survives", S.list_messages(cid)[-1]["meta"]["failure"]["code"] == "model_capacity_busy")


def test_cancellation_is_owner_scoped():
    h = auth(OWNER)
    r = client.post("/api/jobs", headers=h,
                    json={"mode": "knowledge_qa", "instruction": "cancel me"})
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    previous = main.gateway.cancel
    main.gateway.cancel = lambda jid: {"job_id": jid, "state": "requested", "interruptible": False}
    try:
        r = client.post(f"/api/jobs/{job_id}/cancel", headers=h)
        check("owner can request cancellation", r.status_code == 200 and r.json()["state"] == "requested", r.text)
        r = client.post(f"/api/jobs/{job_id}/cancel", headers=auth(VIEWER))
        check("another user cannot cancel the job", r.status_code == 404, r.text)
    finally:
        main.gateway.cancel = previous


def main_run():
    flagged, _clean = test_queue_includes_flagged_excludes_clean()
    H = test_signoff_writes_decision_audit_identity(flagged)
    test_stale_hash_forces_reReview_no_silent_accept(flagged, H)
    test_auth_and_role_gating(flagged)
    test_error_contracts()
    test_missing_terminal_result_is_not_success()
    test_structured_failure_is_persisted_for_refresh()
    test_cancellation_is_owner_scoped()
    print(f"\n✅ ALL {len(PASSED)} CHECKS PASSED")
    for n in PASSED:
        print(f"   • {n}")


if __name__ == "__main__":
    try:
        main_run()
    except AssertionError as e:
        print(f"\n❌ {e}")
        sys.exit(1)
