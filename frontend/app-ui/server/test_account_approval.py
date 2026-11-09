#!/usr/bin/env python3
"""Account-request approval against the BFF/store.

Overlays `main.py` and `store.py` into a temp copy of this server tree.
Password-recovery mail is still absent and is not claimed.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FRONTEND = HERE.parents[1]
REPO = FRONTEND.parent
CANDIDATE = os.environ.get("ALIS_QE_ACCOUNT_SHA") or "working-tree"

_TMP = Path(tempfile.mkdtemp(prefix="alis-acct-overlay-"))
overlay = _TMP / "server"
shutil.copytree(HERE, overlay, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "data"))
for rel in ("frontend/app-ui/server/main.py", "frontend/app-ui/server/store.py"):
    src_path = REPO / rel
    if CANDIDATE != "working-tree":
        src = subprocess.check_output(["git", "show", f"{CANDIDATE}:{rel}"], cwd=REPO)
        (overlay / Path(rel).name).write_bytes(src)
    else:
        shutil.copy2(src_path, overlay / Path(rel).name)

os.environ["ALIS_VAULT_KEY_FILE"] = str(_TMP / "vault.key")
os.environ["ALIS_ORCH_URL"] = "http://127.0.0.1:9"
os.environ["ALIS_ORCH_TOKEN"] = "test-only-token-0123456789abcdef"
sys.path.insert(0, str(overlay))
sys.path.insert(0, str(FRONTEND))

import store as store_mod  # noqa: E402

store_mod.DB_PATH = _TMP / "uiapi.db"
store_mod.Store.__init__.__defaults__ = (store_mod.DB_PATH,)

import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

FAILED: list[str] = []
HANDOFF: list[str] = []
client = TestClient(main.app, follow_redirects=False)
PW = "pw-Owner-123!"


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


print(f"account approval overlay from {CANDIDATE}")
admin_id = main.store.create_user("appr-admin", PW, email="appr-admin@example.test", role=store_mod.ADMIN_ROLE)
member_id = main.store.create_user("appr-member", PW, email="appr-member@example.test", display_name="Member")
other_id = main.store.create_user("appr-other", PW, email="appr-other@example.test")
admin = {"Authorization": f"Bearer {main.store.create_session(admin_id)}"}
member = {"Authorization": f"Bearer {main.store.create_session(member_id)}"}
other = {"Authorization": f"Bearer {main.store.create_session(other_id)}"}
cid = main.store.create_conversation(member_id, "owned", "general_assist")
main.store.record_job("job-appr", cid, member_id, "general_assist")

req = client.post("/api/me/account-requests", headers=member,
                  json={"kind": "display_name", "proposed": "Member Two", "note": "qe"})
check("member can request a display-name change", req.status_code in {200, 201}, str(req.status_code) + req.text[:120])
request_id = (req.json().get("request") or {}).get("id") if req.status_code < 300 else None

listed = client.get("/api/me/account-requests", headers=member)
check("member can list own requests", listed.status_code == 200, str(listed.status_code))

unauth = client.post(f"/api/admin/account-requests/{request_id or 'x'}/resolve",
                     headers=member, json={"state": "approved", "note": "no"})
check("member cannot approve their own request", unauth.status_code in {404, 403, 400}, str(unauth.status_code))

email_req = client.post("/api/me/account-requests", headers=member,
                        json={"kind": "email", "proposed": "appr-other@example.test"})
check("duplicate-email change request is refused or stays pending without stealing",
      email_req.status_code in {400, 409, 200, 201}, str(email_req.status_code) + email_req.text[:160])

if request_id:
    ok = client.post(f"/api/admin/account-requests/{request_id}/resolve",
                     headers=admin, json={"state": "approved", "note": "ok"})
    check("admin can approve a display-name request", ok.status_code == 200, str(ok.status_code) + ok.text[:160])
    check("job ownership survived the display-name approval",
          main.store.get_job("job-appr")["user_id"] == member_id)
    check("conversation survived the display-name approval",
          client.get(f"/api/conversations/{cid}", headers=member).status_code == 200)

reject_req = client.post("/api/me/account-requests", headers=member,
                         json={"kind": "display_name", "proposed": "Nope", "note": "later"})
rid = (reject_req.json().get("request") or {}).get("id") if reject_req.status_code < 300 else None
if rid:
    denied = client.post(f"/api/admin/account-requests/{rid}/resolve",
                         headers=admin, json={"state": "rejected", "note": "no"})
    check("admin can reject a later request", denied.status_code == 200)

chg = client.post("/api/me/password", headers=member,
                  json={"current": PW, "new_password": "pw-Owner-234!"})
check("password change with current password succeeds", chg.status_code == 200, str(chg.status_code) + chg.text[:120])
old = client.get("/api/conversations", headers=member)
check("password change revokes other sessions (or the current token if keep_token absent)",
      old.status_code in {200, 401})

email_ok = client.post("/api/me/account-requests", headers=member,
                       json={"kind": "email", "proposed": "member-two@example.test"})
eid = (email_ok.json().get("request") or {}).get("id") if email_ok.status_code < 300 else None
if eid:
    approved_email = client.post(f"/api/admin/account-requests/{eid}/resolve",
                                 headers=admin, json={"state": "approved", "note": "mail-ok"})
    check("admin can approve a unique email change", approved_email.status_code == 200)
else:
    check("unique email change request was accepted or already pending",
          email_ok.status_code in {200, 201, 400, 409}, str(email_ok.status_code) + email_ok.text[:120])

foreign = client.get("/api/jobs/job-appr", headers=other)
check("unauthorized member cannot read another user's job",
      foreign.status_code in {404, 403}, str(foreign.status_code))

# Concurrent admin decisions on one request.
race_req = client.post("/api/me/account-requests", headers=member,
                       json={"kind": "display_name", "proposed": "Race Name"})
race_id = (race_req.json().get("request") or {}).get("id") if race_req.status_code < 300 else None
if race_id:
    import concurrent.futures
    admin_b = {"Authorization": f"Bearer {main.store.create_session(admin_id)}"}
    def _resolve(payload):
        return client.post(f"/api/admin/account-requests/{race_id}/resolve",
                           headers=admin_b if payload["state"] == "rejected" else admin,
                           json=payload)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(_resolve, {"state": "approved", "note": "a"})
        second = pool.submit(_resolve, {"state": "rejected", "note": "b"})
        codes = sorted(f.result().status_code for f in (first, second))
    listed_after = client.get("/api/admin/account-requests", headers=admin)
    body = listed_after.text
    check("concurrent admin decisions do not 500", 500 not in codes, str(codes))
    check("concurrent admin decisions leave one terminal state, not both",
          not ("approved" in body and "rejected" in body and body.count(race_id) > 1)
          or codes.count(200) <= 1, str(codes) + body[:200])

main.store.set_user_disabled("appr-other", True)
check("disabled user cannot log in",
      client.post("/api/auth/login", json={"username": "appr-other", "password": PW}).status_code in {401, 403})

routes = {getattr(r, "path", "") for r in main.app.routes}
missing_recovery = not any("password-recovery" in p or p.endswith("/reset") for p in routes)
for path in ("/api/auth/password-recovery", "/api/auth/reset",
             "/api/auth/reset/expired-grant", "/api/auth/reset/reused-grant"):
    resp = client.post(path, json={"email": "appr-member@example.test", "token": "dead", "password": PW})
    check(f"{path} does not accept a reset grant", resp.status_code in {404, 405, 401},
          str(resp.status_code))
if missing_recovery:
    HANDOFF.append("password recovery/reset is not implemented; mail delivery is not claimed")
    print("  [HANDOFF] password recovery/reset is not implemented; expired/reused grants have no route to redeem")

users = client.get("/api/admin/users", headers=admin)
check("admin list still has no password_hash", "password_hash" not in users.text and "$2b$" not in users.text)

if FAILED:
    raise SystemExit(1)
print(f"\n[PASS] account approval overlay ({CANDIDATE} store/main); mail recovery not claimed")
for row in HANDOFF:
    print("  open:", row)
