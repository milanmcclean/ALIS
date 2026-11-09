"""Proof that what's one user's stays theirs: settings, secrets, connectors, conversations, jobs, and reviews.

Two real users on real routes. A second user sees none of the first's, and can't reach it by naming it. Run with ./build.sh.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
TMP = Path(tempfile.mkdtemp(prefix="isolation-"))
os.environ["ALIS_VAULT_KEY_FILE"] = str(TMP / "keys" / "vault.key")

import store  # noqa: E402

store.DB_PATH = TMP / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import main  # noqa: E402
import vault  # noqa: E402
import connectors  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app)
PASSED: list[str] = []
PW = "correct-horse-battery"
SECRET = "sk-very-personal-0123456789"


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


def head(uid):
    return {"Authorization": f"Bearer {S.create_session(uid)}"}


admin_id = S.create_user("admin", PW, email="owner@example.com", role=store.ADMIN_ROLE)
ann_id, ben_id = S.create_user("ann", PW, email="ann@example.com"), S.create_user("ben", PW, email="ben@example.com")
ADMIN, ANN, BEN = head(admin_id), head(ann_id), head(ben_id)

# --- settings ---
check("a user's setting saves", client.put("/api/me/settings/sidebar_collapsed", headers=ANN, json={"value": True}).json()["settings"] == {"sidebar_collapsed": True})
check("another user doesn't have it", client.get("/api/me/settings", headers=BEN).json()["settings"] == {})
client.put("/api/me/settings/sidebar_collapsed", headers=BEN, json={"value": False})
check("and each keeps their own", client.get("/api/me/settings", headers=ANN).json()["settings"]["sidebar_collapsed"] is True)
check("an unknown setting is refused", client.put("/api/me/settings/role", headers=ANN, json={"value": "admin"}).status_code == 400)
check("so is a wrong type", client.put("/api/me/settings/sidebar_collapsed", headers=ANN, json={"value": "yes"}).status_code == 400)
check("settings need a session", client.get("/api/me/settings").status_code == 401)

# --- secrets ---
res = client.put("/api/me/secrets/provider-key", headers=ANN, json={"value": SECRET})
check("a secret saves, and the answer doesn't echo it", res.status_code == 200 and SECRET not in res.text and res.json()["secrets"][0]["name"] == "provider-key", res.text)
raw = S.db.execute("SELECT blob FROM user_secrets WHERE name = 'provider-key'").fetchone()["blob"]
check("it's encrypted in the database", SECRET.encode() not in raw and SECRET.encode() not in store.DB_PATH.read_bytes())
check("the code acting for its owner can read it", S.read_secret(ann_id, "provider-key") == SECRET)
listing = client.get("/api/me/secrets", headers=ANN)
check("its owner sees the name, not the value", SECRET not in listing.text and listing.json()["secrets"][0]["name"] == "provider-key")
check("no route returns a value", not any(r.path.startswith("/api/me/secrets/") and "GET" in getattr(r, "methods", ()) for r in main.app.routes if hasattr(r, "path")))
check("another user sees none of it", client.get("/api/me/secrets", headers=BEN).json()["secrets"] == [])
check("another user reads nothing under that name", S.read_secret(ben_id, "provider-key") is None)
check("and can't remove it", client.delete("/api/me/secrets/provider-key", headers=BEN).status_code == 404 and S.read_secret(ann_id, "provider-key") == SECRET)
client.put("/api/me/secrets/provider-key", headers=BEN, json={"value": "bens-own-key-value"})
check("the same name is a separate secret for each", S.read_secret(ann_id, "provider-key") == SECRET and S.read_secret(ben_id, "provider-key") == "bens-own-key-value")
S.db.execute("INSERT INTO user_secrets (user_id, name, blob, created_at, updated_at) VALUES (?, 'stolen', ?, 0, 0)", (ben_id, raw))
try:
    S.read_secret(ben_id, "stolen")
    moved = True
except vault.VaultError:
    moved = False
check("a row copied to another user won't decrypt", not moved)
S.db.execute("DELETE FROM user_secrets WHERE name = 'stolen'")
S.db.execute("INSERT INTO user_secrets (user_id, name, blob, created_at, updated_at) VALUES (?, 'renamed', ?, 0, 0)", (ann_id, raw))
try:
    S.read_secret(ann_id, "renamed")
    renamed = True
except vault.VaultError:
    renamed = False
check("nor one renamed", not renamed)
S.db.execute("DELETE FROM user_secrets WHERE name = 'renamed'")
tampered = bytes(raw[:-1]) + bytes([raw[-1] ^ 1])
try:
    vault.unseal(ann_id, "provider-key", tampered)
    changed = True
except vault.VaultError:
    changed = False
check("nor one changed", not changed)
key = vault.key_path()
check("the key is the owner's alone, and away from the database", oct(key.stat().st_mode)[-3:] == "600" and key.parent != store.DB_PATH.parent)
for name, value, why in (("bad name!", "x", "a bad name"), ("ok", "", "an empty value"), ("ok", "x" * 20000, "an oversized value")):
    check(f"{why} is refused", client.put(f"/api/me/secrets/{name}", headers=ANN, json={"value": value}).status_code in (400, 404))
audit = json.dumps([dict(r) for r in S.db.execute("SELECT * FROM audit")])
check("the audit log has the name and never the value", "secret.saved" in audit and SECRET not in audit)
check("the admin has no route to a user's secrets", not any("secret" in r.path for r in main.app.routes if hasattr(r, "path") and r.path.startswith("/api/admin")))

# --- connectors ---
res = client.post("/api/me/connectors", headers=ANN, json={"type": "revit", "name": "Mine", "config": {"url": "http://ann-pc:9000"}})
check("a type the admin hasn't approved is refused", res.status_code == 400 and "approved" in res.text, res.text)
check("users are offered only approved types", client.get("/api/me/connectors", headers=ANN).json()["types"] == [])
check("the admin approves types", client.post("/api/admin/connector-types/revit/approved", headers=ADMIN, json={"enabled": True}).status_code == 200)
check("a user can't", client.post("/api/admin/connector-types/mcp/approved", headers=ANN, json={"enabled": True}).status_code == 404)
res = client.post("/api/me/connectors", headers=ANN, json={"type": "revit", "name": "Mine", "config": {"url": "http://ann-pc:9000"}})
cid = res.json()["connector"]["id"]
check("now it saves", res.status_code == 201 and res.json()["connector"]["enabled"] is True, res.text)
connector_db = json.dumps([dict(r) for r in S.db.execute("SELECT * FROM connectors")])
check("connector configuration is encrypted at rest", "ann-pc" not in connector_db and "9000" not in connector_db)
for bad in (
    {"url": "http://ann-pc:9000", "token": "x"},
    {"url": "http://ann-pc:9000", "nested": {"password": "x"}},
    {"url": "http://user:pass@ann-pc:9000"},
    {"url": "http://127.0.0.1:9000"},
):
    check("credential-like or unsafe connector config is refused", client.post("/api/me/connectors", headers=ANN,
          json={"type": "revit", "name": "bad", "config": bad}).status_code == 400)
check("another user sees none of it", client.get("/api/me/connectors", headers=BEN).json()["connectors"] == [])
check("and can't remove it by naming it", client.delete(f"/api/me/connectors/{cid}", headers=BEN).status_code == 404 and S.get_connector(ann_id, cid))
check("nor read it through the store", S.get_connector(ben_id, cid) is None)
seen = client.get("/api/admin/connectors", headers=ADMIN).json()["connectors"]
check("the admin sees who has what, without its configuration", seen[0]["username"] == "ann" and seen[0]["name"] == "Mine" and "config" not in seen[0] and "ann-pc" not in json.dumps(seen), str(seen))
check("a user doesn't", client.get("/api/admin/connectors", headers=ANN).status_code == 404)
check("the admin can disable it", client.post(f"/api/admin/connectors/{cid}/enabled", headers=ADMIN, json={"enabled": False}).status_code == 200
      and client.get("/api/me/connectors", headers=ANN).json()["connectors"][0]["enabled"] is False)
check("and it shows who did", client.get("/api/me/connectors", headers=ANN).json()["connectors"][0]["disabled_by"] == "admin")
check("no user route turns it back on", not any("connectors" in r.path and r.path.startswith("/api/me") and "PATCH" in getattr(r, "methods", ()) for r in main.app.routes if hasattr(r, "path")))
client.post(f"/api/admin/connectors/{cid}/enabled", headers=ADMIN, json={"enabled": True})
client.post("/api/admin/connector-types/revit/approved", headers=ADMIN, json={"enabled": False})
check("withdrawing a type turns its connectors off", client.get("/api/me/connectors", headers=ANN).json()["connectors"][0]["enabled"] is False)

# Existing plaintext connector rows migrate to public metadata plus an encrypted, operator-only
# legacy blob; no credential-like field is returned after reopening the database.
legacy_db = TMP / "legacy.db"
legacy = store.Store(legacy_db)
legacy_user = legacy.create_user("legacy", PW, email="legacy@example.com")
legacy.set_connector_type("revit", True, "admin")
legacy.db.execute("INSERT INTO connectors (id, user_id, type_id, name, config, created_at) VALUES (?,?,?,?,?,?)",
                  ("conn-legacy", legacy_user, "revit", "Old", json.dumps({"url": "http://old-pc:9000", "token": "old-secret"}), 0))
legacy.db.commit()
reopened = store.Store(legacy_db)
migrated = reopened.get_connector(legacy_user, "conn-legacy")
legacy_raw = legacy_db.read_bytes()
check("legacy connector rows migrate without exposing credentials", migrated["config"] == {"url": "http://old-pc:9000"}
      and "old-secret" not in json.dumps(migrated) and b"old-secret" not in legacy_raw)
legacy_blob = reopened.read_secret(legacy_user, "connector-legacy:conn-legacy")
check("legacy connector data remains reversibly encrypted", json.loads(legacy_blob)["token"] == "old-secret")

# An unreadable encrypted row remains an owned, removable metadata stub rather than JSON null.
S.db.execute("UPDATE connectors SET config = 'v1:not-valid-base64' WHERE id = ?", (cid,))
S.db.commit()
unreadable = client.get("/api/me/connectors", headers=ANN).json()["connectors"]
stub = next(c for c in unreadable if c["id"] == cid)
check("unreadable connector is an explicit metadata stub", stub["config"] is None and stub["status"] == "unreadable"
      and stub["enabled"] is False and "ciphertext" not in json.dumps(stub).lower())
check("unreadable connector remains removable by its owner", client.delete(f"/api/me/connectors/{cid}", headers=ANN).status_code == 200)

# --- conversations, jobs, reviews ---
conv = S.create_conversation(ann_id, "Ann's private question", "knowledge_qa")
S.add_message(conv, "user", "private words")
flagged = S.add_message(conv, "assistant", "flagged answer", meta={"requires_human_review": True, "status": "needs_review", "job_id": "job-a"})
S.record_job("job-a", conv, ann_id, "knowledge_qa")
check("another user's list doesn't have it", client.get("/api/conversations", headers=BEN).json()["conversations"] == [])
check("nor can they open it", client.get(f"/api/conversations/{conv}", headers=BEN).status_code == 404)
check("nor delete it", client.delete(f"/api/conversations/{conv}", headers=BEN).status_code == 404)
found = client.get("/api/search?q=private", headers=BEN).text
check("nor find it by search", conv not in found and "Ann's private question" not in found and "private words" not in found, found[:200])
check("while its owner can", conv in client.get("/api/search?q=private", headers=ANN).text)
check("nor post into it", client.post("/api/jobs", headers=BEN, json={"mode": "knowledge_qa", "instruction": "x", "conversation_id": conv}).status_code == 404)
check("nor read its job", client.get("/api/jobs/job-a/result", headers=BEN).status_code == 404 and client.get("/api/jobs/job-a/status", headers=BEN).status_code == 404)
check("nor its image", client.get("/api/jobs/job-a/image", headers=BEN).status_code == 404)
check("the admin can't read a user's job either", client.get("/api/jobs/job-a/result", headers=ADMIN).status_code == 404)
queue = client.get("/api/review/queue", headers=ANN).json()["queue"]
check("a user sees their own flagged results", len(queue) == 1 and queue[0]["message_id"] == flagged["id"], str(queue)[:200])
check("another user's queue is empty", client.get("/api/review/queue", headers=BEN).json()["queue"] == [])
check("and they can't open the item", client.get(f"/api/review/{flagged['id']}", headers=BEN).status_code == 404)
check("nor sign it off", client.post(f"/api/review/{flagged['id']}/signoff", headers=BEN, json={"decision": "approved", "artifact_hash": queue[0]["artifact_hash"]}).status_code == 404)
check("the admin sees everyone's flagged results, to review them", len(client.get("/api/review/queue", headers=ADMIN).json()["queue"]) == 1)

# --- deleting a user takes what's theirs ---
client.post("/api/admin/connector-types/revit/approved", headers=ADMIN, json={"enabled": True})
check("delete user", client.delete("/api/admin/users/ann", headers=ADMIN).status_code == 200)
for table in ("user_secrets", "user_settings", "connectors", "conversations", "sessions"):
    check(f"their {table} go too", S.db.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE user_id = ?", (ann_id,)).fetchone()["n"] == 0)
check("another user's stay", S.read_secret(ben_id, "provider-key") == "bens-own-key-value" and S.get_settings(ben_id)["sidebar_collapsed"] is False)

print(f"=== test_isolation: PASS ({len(PASSED)} checks) ===")
