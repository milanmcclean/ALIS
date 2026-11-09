"""Account requests, password change, and recovery against the real BFF.

Approvals persist in SQLite. Passwords never appear on request payloads.
No mail is claimed. Run from the repository root with ./build.sh.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

import store  # noqa: E402

store.DB_PATH = Path(tempfile.mkdtemp(prefix="account-req-test-")) / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

os.environ.setdefault("ALIS_ORCH_TOKEN", "test-only-token")

import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app)

ann = S.create_user("ann", "correct-horse-battery", email="ann@example.com", display_name="Ann")
ben = S.create_user("ben", "correct-horse-battery", email="ben@example.com", display_name="Ben")
admin = S.create_user("ops", "correct-horse-battery", email="ops@example.com", display_name="Ops", role="admin")
ANN = S.create_session(ann)
BEN = S.create_session(ben)
ADMIN = S.create_session(admin)
PASSED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


def auth(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


def test_member_name_request_and_admin_approve() -> None:
    cid = S.create_conversation(ann, title="owned work", mode="knowledge_qa")
    r = client.post("/api/me/account-requests", headers=auth(ANN),
                    json={"kind": "display_name", "proposed": "Ann Marie"})
    check("member can request a name change", r.status_code == 200, r.text)
    req_id = r.json()["request"]["id"]
    check("request is pending", r.json()["request"]["state"] == "pending")
    check("password is not on the payload", "password" not in r.text.lower() or "password_recovery" in r.text)
    denied = client.post(f"/api/admin/account-requests/{req_id}/resolve", headers=auth(ANN),
                         json={"state": "approved"})
    check("member cannot approve", denied.status_code == 404, str(denied.status_code))
    listed = client.get("/api/admin/account-requests", headers=auth(ADMIN))
    check("admin sees the pending request", listed.status_code == 200 and any(x["id"] == req_id for x in listed.json()["requests"]), listed.text[:200])
    approved = client.post(f"/api/admin/account-requests/{req_id}/resolve", headers=auth(ADMIN),
                           json={"state": "approved", "note": "ok"})
    check("admin can approve", approved.status_code == 200, approved.text)
    check("approved name applied", S.user_for_id(ann)["display_name"] == "Ann Marie")
    check("conversation ownership stays with the user", S.get_conversation(ann, cid) is not None)
    me = client.get("/api/auth/me", headers=auth(ANN))
    check("session still names the same account", me.json()["user"]["display_name"] == "Ann Marie")


def test_email_request_isolation_and_reject() -> None:
    r = client.post("/api/me/account-requests", headers=auth(ANN),
                    json={"kind": "email", "proposed": "ann.marie@example.com"})
    req_id = r.json()["request"]["id"]
    mine = client.get("/api/me/account-requests", headers=auth(BEN))
    check("ben does not see ann's request", all(x["id"] != req_id for x in mine.json()["requests"]))
    taken = client.post("/api/me/account-requests", headers=auth(ANN),
                        json={"kind": "email", "proposed": "ben@example.com"})
    check("taken email is refused", taken.status_code == 400, taken.text)
    rejected = client.post(f"/api/admin/account-requests/{req_id}/resolve", headers=auth(ADMIN),
                           json={"state": "rejected", "note": "use the organization domain"})
    check("admin can reject", rejected.status_code == 200 and rejected.json()["request"]["state"] == "rejected")
    check("email unchanged after reject", S.user_for_id(ann)["email"] == "ann@example.com")
    check("reject note is stored", rejected.json()["request"]["admin_note"] == "use the organization domain")


def test_password_change_revokes_other_sessions() -> None:
    other = S.create_session(ann)
    bad = client.post("/api/me/password", headers=auth(ANN), json={"current": "wrong-password-value", "new_password": "new-horse-battery"})
    check("wrong current password is refused", bad.status_code == 400, bad.text)
    ok = client.post("/api/me/password", headers=auth(ANN), json={"current": "correct-horse-battery", "new_password": "new-horse-battery"})
    check("authenticated password change succeeds", ok.status_code == 200, ok.text)
    check("other sessions ended", client.get("/api/auth/me", headers=auth(other)).status_code == 401)
    check("current session remains", client.get("/api/auth/me", headers=auth(ANN)).status_code == 200)
    reverted = client.post("/api/me/password", headers=auth(ANN), json={"current": "new-horse-battery", "new_password": "correct-horse-battery"})
    check("password can be changed back", reverted.status_code == 200, reverted.text)


def test_recovery_does_not_enumerate_or_claim_email() -> None:
    unknown = client.post("/api/auth/recovery-request", json={"identifier": "nobody@example.com"})
    known = client.post("/api/auth/recovery-request", json={"identifier": "ann@example.com"})
    check("unknown recovery is 200", unknown.status_code == 200)
    check("known recovery is 200", known.status_code == 200)
    check("copy is identical", unknown.json()["message"] == known.json()["message"])
    check("no email-sent claim", "email" not in unknown.json()["message"].lower() or "no email" in unknown.json()["message"].lower())
    pending = [r for r in S.list_account_requests(ann, "pending") if r["kind"] == "password_recovery"]
    check("known account creates a recovery request", len(pending) == 1)
    check("recovery payload has no password", all("password" not in (p.get("proposed") or "").lower() for p in pending))
    req_id = pending[0]["id"]
    approved = client.post(f"/api/admin/account-requests/{req_id}/resolve", headers=auth(ADMIN), json={"state": "approved"})
    check("recovery approval does not mint a password", approved.status_code == 200, approved.text)
    check("admin payload still has no password value", "correct-horse" not in approved.text)
    still = client.post("/api/auth/login", json={"username": "ann", "password": "correct-horse-battery"})
    check("password unchanged until out-of-band reset", still.status_code == 200, still.text[:200])


def test_expired_request_cannot_be_approved() -> None:
    r = client.post("/api/me/account-requests", headers=auth(BEN),
                    json={"kind": "display_name", "proposed": "Benjamin"})
    req_id = r.json()["request"]["id"]
    S.db.execute("UPDATE account_requests SET expires_at = 1 WHERE id = ?", (req_id,))
    S.db.commit()
    expired = client.post(f"/api/admin/account-requests/{req_id}/resolve", headers=auth(ADMIN),
                          json={"state": "approved"})
    check("expired request is refused", expired.status_code == 400, expired.text)
    check("expired copy says to submit again", "expired" in expired.text.lower())
    listed = client.get("/api/admin/account-requests?state=expired", headers=auth(ADMIN))
    check("expired requests are listed", any(x["id"] == req_id for x in listed.json()["requests"]))


def test_ben_cannot_read_admin_queue() -> None:
    r = client.get("/api/admin/account-requests", headers=auth(BEN))
    check("member admin queue is 404", r.status_code == 404)
    check("member admin queue has no traceback", "Traceback" not in r.text)


if __name__ == "__main__":
    test_member_name_request_and_admin_approve()
    test_email_request_isolation_and_reject()
    test_password_change_revokes_other_sessions()
    test_recovery_does_not_enumerate_or_claim_email()
    test_expired_request_cannot_be_approved()
    test_ben_cannot_read_admin_queue()
    print(f"{len(PASSED)} checks passed")
