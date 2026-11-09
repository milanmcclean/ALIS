#!/usr/bin/env python3
"""Expanded security boundaries: ownership, sessions, admin, connectors, diagnostics.

Isolated SQLite + vault key. Unreachable orchestrator. No production credentials.
Does not change the locked UI.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FRONTEND = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(FRONTEND))

_TMP = Path(tempfile.mkdtemp(prefix="alis-sec-hard-"))
ORCH_TOKEN = "test-only-token-DO-NOT-LEAK"
os.environ["ALIS_VAULT_KEY_FILE"] = str(_TMP / "vault.key")
os.environ["ALIS_ORCH_URL"] = "http://127.0.0.1:9"
os.environ["ALIS_ORCH_TOKEN"] = ORCH_TOKEN

import store as store_mod  # noqa: E402

store_mod.DB_PATH = _TMP / "uiapi.db"
store_mod.Store.__init__.__defaults__ = (store_mod.DB_PATH,)

import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

FAILED: list[str] = []
client = TestClient(main.app, follow_redirects=False)
PW = "pw-Owner-123!"


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


admin_id = main.store.create_user("hard-admin", PW, email="admin@example.test", role=store_mod.ADMIN_ROLE)
owner_id = main.store.create_user("hard-owner", PW, email="owner@example.test")
other_id = main.store.create_user("hard-other", PW, email="other@example.test")
admin = bearer(main.store.create_session(admin_id))
owner = bearer(main.store.create_session(owner_id))
other = bearer(main.store.create_session(other_id))

cid = main.store.create_conversation(owner_id, "secret-plan", "plan_review")
main.store.record_job("job-owned", cid, owner_id, "plan_review")

ann = client.get("/api/jobs/job-owned/annotated", headers=other)
check("other user cannot fetch owner's annotated PDF (404, not 200)",
      ann.status_code in {401, 403, 404}, str(ann.status_code))
check("annotated miss does not leak the owner token", ORCH_TOKEN not in ann.text)

res = client.get("/api/jobs/job-owned/result", headers=other)
check("other user cannot fetch owner's job result", res.status_code in {401, 403, 404})

own_status = client.get("/api/jobs/job-owned/status", headers=owner)
check("owner status against unreachable orchestrator is HTTP 502, not an uncaught exception",
      own_status.status_code == 502, str(own_status.status_code))
check("outage status is not a fabricated completion",
      "completed" not in own_status.text.lower() or own_status.status_code >= 400)

# Session invalidation: disable the owner; existing bearer must die.
main.store.set_user_disabled("hard-owner", True)
check("disabled user's existing session is rejected",
      client.get("/api/conversations", headers=owner).status_code == 401)
check("disabled user cannot log in",
      client.post("/api/auth/login", json={"username": "hard-owner", "password": PW}).status_code in {401, 403})
main.store.set_user_disabled("hard-owner", False)
owner = bearer(main.store.create_session(owner_id))
check("re-enabled user can obtain a new session",
      client.get("/api/conversations", headers=owner).status_code == 200)

# Admin vs member
check("member cannot list users", client.get("/api/admin/users", headers=other).status_code == 404)
users = client.get("/api/admin/users", headers=admin)
check("admin can list users", users.status_code == 200)
check("admin user list does not include password hashes", "password_hash" not in users.text)
check("admin user list does not include the orch token", ORCH_TOKEN not in users.text)

# Connector credentials: unapproved type, loopback, and token-like fields.
unapproved = client.post("/api/me/connectors", headers=owner,
                         json={"type": "revit", "name": "Mine", "config": {"url": "http://owner-pc:9000"}})
check("unapproved connector type is refused", unapproved.status_code == 400)
client.post("/api/admin/connector-types/revit/approved", headers=admin, json={"enabled": True})
loopback = client.post("/api/me/connectors", headers=owner,
                       json={"type": "revit", "name": "loop", "config": {"url": "http://127.0.0.1:9000"}})
check("loopback connector URL is refused (restricted local networking)",
      loopback.status_code == 400, loopback.text[:200])
secretish = client.post("/api/me/connectors", headers=owner,
                        json={"type": "revit", "name": "tok", "config": {"url": "http://owner-pc:9000", "token": "sk-live"}})
check("connector config with a token field is refused", secretish.status_code == 400)
created = client.post("/api/me/connectors", headers=owner,
                      json={"type": "revit", "name": "ok", "config": {"url": "http://owner-pc:9000"}})
check("benign connector saves", created.status_code in {200, 201}, str(created.status_code))
listing = client.get("/api/me/connectors", headers=other)
check("other user does not see owner's connectors",
      listing.status_code == 200 and listing.json().get("connectors") == [])
admin_seen = client.get("/api/admin/connectors", headers=admin)
admin_blob = json.dumps(admin_seen.json()) if admin_seen.status_code == 200 else admin_seen.text
check("admin connector inventory has no host or token",
      "owner-pc" not in admin_blob and "sk-live" not in admin_blob, admin_blob[:240])

# Diagnostics / health must not echo the service token or document bytes.
health = client.get("/api/health")
check("unauthenticated health does not include the orch token",
      ORCH_TOKEN not in health.text)
check("unauthenticated health does not include conversation titles",
      "secret-plan" not in health.text)

# Model-service exposure: BFF must not proxy an arbitrary URL supplied by a client.
ssrf = client.post("/api/jobs", headers=owner, json={
    "mode": "general_assist",
    "instruction": "What models are loaded?",
    "endpoint": "http://127.0.0.1:11434",
})
check("client cannot redirect the job at a local model port",
      ssrf.status_code != 200 or "11434" not in ssrf.text)

if FAILED:
    print(f"\n{len(FAILED)} hardening check(s) failed")
    raise SystemExit(1)
print("\n[PASS] security hardening (isolated sqlite, locked UI untouched)")
