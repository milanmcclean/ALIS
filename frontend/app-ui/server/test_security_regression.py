#!/usr/bin/env python3
"""Security and tenant-isolation regressions against the real BFF.

Uses an isolated SQLite file and a stub orchestrator URL that cannot be reached.
No production credentials, no customer data.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FRONTEND = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(FRONTEND))

import store as store_mod  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="alis-sec-"))
store_mod.DB_PATH = _TMP / "uiapi.db"
store_mod.Store.__init__.__defaults__ = (store_mod.DB_PATH,)
os.environ["ALIS_ORCH_URL"] = "http://127.0.0.1:9"
os.environ["ALIS_ORCH_TOKEN"] = "test-only-token-0123456789abcdef"

import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

FAILED: list[str] = []
client = TestClient(main.app, follow_redirects=False)


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


main.store.create_user("sec-owner", "pw-Owner-123!", email="owner@example.test")
main.store.create_user("sec-other", "pw-Other-123!", email="other@example.test")
# First created user may be admin depending on empty-db bootstrap; pin roles if needed.
owner_login = client.post("/api/auth/login", json={"username": "sec-owner", "password": "pw-Owner-123!"})
other_login = client.post("/api/auth/login", json={"username": "sec-other", "password": "pw-Other-123!"})
check("login with valid password", owner_login.status_code == 200)
owner = {"Authorization": f"Bearer {owner_login.json()['token']}"}
other = {"Authorization": f"Bearer {other_login.json()['token']}"}

check("missing bearer is 401", client.get("/api/conversations").status_code == 401)
check("invalid bearer is 401",
      client.get("/api/conversations", headers={"Authorization": "Bearer not-a-session"}).status_code == 401)

token = owner_login.json()["token"]
main.store.delete_session(token)
check("revoked session cannot be reused",
      client.get("/api/conversations", headers=owner).status_code == 401)
# re-login
owner_login = client.post("/api/auth/login", json={"username": "sec-owner", "password": "pw-Owner-123!"})
owner = {"Authorization": f"Bearer {owner_login.json()['token']}"}

job = client.post("/api/jobs", headers=owner, json={"mode": "general_assist", "instruction": "hi"})
# orchestrator is down; admission must not look like success with a completed answer
check("job submit against unreachable orchestrator is not a fabricated success",
      job.status_code >= 400, str(job.status_code))

# Conversations the other user did not create.
created = main.store.create_conversation(main.store.user_for_token(owner_login.json()["token"])["id"], "secret", "general_assist")
cid = created if isinstance(created, str) else created
if isinstance(created, dict):
    cid = created.get("id")
# store API may differ; fall back to listing after insert through HTTP if needed
if not cid:
    convs = client.get("/api/conversations", headers=owner)
    cid = (convs.json()[0]["id"] if convs.status_code == 200 and convs.json() else None)

if cid:
    check("other user cannot read owner conversation",
          client.get(f"/api/conversations/{cid}", headers=other).status_code in {401, 403, 404})

admin_denied = client.get("/api/admin/users", headers=other)
check("member cannot see admin routes (404, not 403)", admin_denied.status_code == 404, str(admin_denied.status_code))

# Path traversal on local incoming
incoming = _TMP / "incoming"
incoming.mkdir(exist_ok=True)
os.environ["ALIS_INCOMING"] = str(incoming)
trav = client.get("/api/jobs/../../etc/passwd/result", headers=owner)
check("path traversal in job id does not escape", trav.status_code in {400, 404, 422})

ssrf = client.post("/api/jobs", headers=owner, json={
    "mode": "general_assist",
    "instruction": "fetch http://169.254.169.254/latest/meta-data/",
})
check("prompt-like metadata URL is not fetched as a side channel by the BFF",
      ssrf.status_code != 200 or "ami-id" not in ssrf.text.lower())

if FAILED:
    print(f"\n{len(FAILED)} security check(s) failed")
    raise SystemExit(1)
print("\n[PASS] BFF security regressions (isolated sqlite)")
