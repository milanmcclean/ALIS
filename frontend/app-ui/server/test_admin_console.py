"""Proof for the admin console's server side: every control does what it says, and leaves a record.

Real routes, a real database, and a real archive on disk. Run with ./build.sh.
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

import store  # noqa: E402

store.DB_PATH = Path(tempfile.mkdtemp(prefix="console-test-")) / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app, client=("127.0.0.1", 50000))
PASSED: list[str] = []
PW = "correct-horse-battery"


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


admin_id = S.create_user("admin", PW, email="owner@example.com", display_name="Owner", role=store.ADMIN_ROLE)
A = {"Authorization": f"Bearer {S.create_session(admin_id)}"}
last_action = lambda: S.db.execute("SELECT * FROM audit ORDER BY ts DESC LIMIT 1").fetchone()  # noqa: E731
dropped, deleted_renders = [], []
main.uploads.drop_session = lambda url, cid: dropped.append(cid)
main.uploads.delete_render = lambda url, job: deleted_renders.append(job)

# --- create ---
res = client.post("/api/admin/users", headers=A, json={"username": "a.person", "password": PW, "email": "Person@Example.com", "display_name": "A Person"})
check("create makes a real account", res.status_code == 201 and res.json()["user"]["role"] == "member", res.text)
check("it can sign in, by either name", client.post("/api/auth/login", json={"username": "A.PERSON", "password": PW}).status_code == 200
      and client.post("/api/auth/login", json={"username": "person@example.com", "password": PW}).status_code == 200)
check("and is in the log", last_action()["action"] == "auth.login" and S.db.execute("SELECT 1 FROM audit WHERE action = 'admin.user_create' AND target = 'a.person'").fetchone() is not None)
for body, why in (({"username": "x", "password": PW}, "a too-short username"), ({"username": "two words", "password": PW}, "a username with a space"),
                  ({"username": "ok.name", "password": "short"}, "a weak password"), ({"username": "ok.name", "password": PW, "email": "nope"}, "a bad email"),
                  ({"username": "A.Person", "password": PW}, "a username already taken, in another case"), ({"username": "ok.name", "password": PW, "email": "PERSON@example.com"}, "an email already taken")):
    res = client.post("/api/admin/users", headers=A, json=body)
    check(f"{why} is refused, plainly", res.status_code == 400 and res.json()["detail"], f"{res.status_code} {res.text}")
res = client.post("/api/admin/users", headers=A, json={"username": "sneaky", "password": PW, "role": "admin"})
check("a role in the request is ignored: it's a user", res.status_code == 201 and res.json()["user"]["role"] == "member", res.text)
S.delete_user("sneaky")

# --- edit ---
res = client.patch("/api/admin/users/a.person", headers=A, json={"username": "b.person", "email": "new@example.com", "display_name": "B Person"})
check("edit changes username, email, and name", res.status_code == 200 and res.json()["user"]["username"] == "b.person" and res.json()["user"]["email"] == "new@example.com", res.text)
check("it records old and new", "a.person -> b.person" in last_action()["detail"] and "new@example.com" in last_action()["detail"], last_action()["detail"])
check("the new names sign in, the old ones don't", client.post("/api/auth/login", json={"username": "new@example.com", "password": PW}).status_code == 200
      and client.post("/api/auth/login", json={"username": "a.person", "password": PW}).status_code == 401)
res = client.patch("/api/admin/users/b.person", headers=A, json={"email": "owner@example.com"})
check("an email another account holds is refused", res.status_code == 400 and "another account" in res.text, res.text)
check("editing no one is refused", client.patch("/api/admin/users/ghost", headers=A, json={"display_name": "x"}).status_code == 400)

# --- disable, reset, sign out, lockout ---
session = S.create_session(S._find_user("b.person")["id"])
U = {"Authorization": f"Bearer {session}"}
check("disable works", client.post("/api/admin/users/disable", headers=A, json={"identifier": "b.person", "disabled": True}).status_code == 200)
check("and ends their session", client.get("/api/conversations", headers=U).status_code == 401)
check("and they can't sign in", client.post("/api/auth/login", json={"username": "b.person", "password": PW}).status_code == 401)
check("enable brings them back", client.post("/api/admin/users/disable", headers=A, json={"identifier": "b.person", "disabled": False}).status_code == 200
      and client.post("/api/auth/login", json={"username": "b.person", "password": PW}).status_code == 200)
check("the admin can't disable themselves", client.post("/api/admin/users/disable", headers=A, json={"identifier": "admin", "disabled": True}).status_code == 400)
session = S.create_session(S._find_user("b.person")["id"])
U = {"Authorization": f"Bearer {session}"}
res = client.post("/api/auth/admin/reset", headers=A, json={"identifier": "b.person", "new_password": "another-good-password"})
check("reset sets the password and ends sessions", res.status_code == 200 and client.get("/api/conversations", headers=U).status_code == 401
      and client.post("/api/auth/login", json={"username": "b.person", "password": "another-good-password"}).status_code == 200)
check("a weak reset is refused", client.post("/api/auth/admin/reset", headers=A, json={"identifier": "b.person", "new_password": "short"}).status_code == 400)
session = S.create_session(S._find_user("b.person")["id"])
res = client.post("/api/admin/users/b.person/sign-out", headers=A)
check("sign out everywhere ends their sessions", res.status_code == 200 and res.json()["sessions_ended"] >= 1
      and client.get("/api/conversations", headers={"Authorization": f"Bearer {session}"}).status_code == 401, res.text)
for n in range(6):
    client.post("/api/auth/login", json={"username": "b.person", "password": "wrong-wrong-wrong"}, headers={"X-Forwarded-For": "192.0.2.9"})
for n in range(20):
    client.post("/api/auth/login", json={"username": "b.person", "password": "wrong-wrong-wrong"}, headers={"X-Forwarded-For": f"198.51.100.{n}"})
check("the list shows a locked-out account", any(u["username"] == "b.person" and u["locked"] for u in client.get("/api/admin/users", headers=A).json()["users"]))
check("clear lockout lets them back in", client.post("/api/admin/users/b.person/unlock", headers=A).status_code == 200
      and client.post("/api/auth/login", json={"username": "b.person", "password": "another-good-password"}, headers={"X-Forwarded-For": "192.0.2.9"}).status_code == 200)

# --- lockouts in general ---
for n in range(6):
    client.post("/api/auth/login", json={"username": "someone", "password": "wrong-wrong-wrong"}, headers={"X-Forwarded-For": "192.0.2.123"})
shown = client.get("/api/admin/ops/lockouts", headers=A).json()["lockouts"]
check("lockouts are listed in readable words", any("192.0.2.123" in l["who"] and "someone" in l["who"] and l["wait"] > 0 for l in shown), str(shown))
check("a user can't see them", client.get("/api/admin/ops/lockouts", headers={"Authorization": f"Bearer {S.create_session(S._find_user('b.person')['id'])}"}).status_code == 404)
check("clear all works, and is recorded", client.post("/api/admin/ops/lockouts/clear", headers=A).status_code == 200
      and client.get("/api/admin/ops/lockouts", headers=A).json()["lockouts"] == [] and last_action()["action"] == "admin.lockouts_cleared")

# --- activity ---
res = client.get("/api/admin/users/b.person/activity", headers=A).json()
actions = {a["action"] for a in res["audit"]}
check("activity shows what they did, and what was done to them", {"auth.login", "auth.login_failed", "admin.user_sign_out"} <= actions, str(actions))
S.record_job("job-x", S.create_conversation(S._find_user("b.person")["id"], "A title", "research"), S._find_user("b.person")["id"], "research")
res = client.get("/api/admin/users/b.person/activity?limit=2", headers=A).json()
check("with their jobs and conversations", res["jobs"] == {"research": 1} and res["conversations"][0]["title"] == "A title", str(res)[:200])
page2 = client.get(f"/api/admin/users/b.person/activity?limit=2&before={res['next']}", headers=A).json()
check("and pages back", res["next"] and page2["audit"] and page2["audit"][0]["ts"] < res["audit"][-1]["ts"])

# --- delete ---
uid = S._find_user("b.person")["id"]
cid = S.create_conversation(uid, "Upload", "document_read")
S.seed_roster([{"email": "new@example.com"}])
res = client.delete("/api/admin/users/admin", headers=A)
check("the admin can't be deleted", res.status_code == 400 and S._find_user("admin") is not None, res.text)
res = client.delete("/api/admin/users/b.person", headers=A)
check("delete removes the account", res.status_code == 200 and S._find_user("b.person") is None, res.text)
check("and what's its own", S.db.execute("SELECT COUNT(*) AS n FROM conversations WHERE user_id = ?", (uid,)).fetchone()["n"] == 0
      and S.db.execute("SELECT COUNT(*) AS n FROM jobs WHERE user_id = ?", (uid,)).fetchone()["n"] == 0)
check("and its roster entry, so it can't simply sign up again", client.post("/api/auth/register", json={"email": "new@example.com", "password": PW}).status_code == 403)
check("the audit trail stays", S.db.execute("SELECT COUNT(*) AS n FROM audit WHERE lower(actor) = 'b.person'").fetchone()["n"] > 0)
check("the delete is recorded, and stands out", last_action()["action"] != "" and S.db.execute("SELECT level FROM audit WHERE action = 'admin.user_delete'").fetchone()["level"] == "warn")

# --- the audit log ---
S.db.execute("DELETE FROM audit")
S.db.commit()
for n in range(120):
    S.db.execute("INSERT INTO audit (id, ts, actor, action, target, detail, level) VALUES (?,?,?,?,?,?,?)",
                 (f"aud-{n:03d}", 1000.0 + n, "alice" if n % 2 else "Bob", "auth.login" if n % 3 else "admin.restart", f"t{n}", f"detail {n}", "warn" if n % 5 == 0 else "info"))
S.db.commit()
page = client.get("/api/admin/audit?limit=50", headers=A).json()
check("a page is the newest, with a total", len(page["audit"]) == 50 and page["audit"][0]["id"] == "aud-119" and page["total"] == 120)
seen, before = [], None
while True:
    p = client.get(f"/api/admin/audit?limit=50{f'&before={before}' if before else ''}", headers=A).json()
    seen += [e["id"] for e in p["audit"]]
    before = p["next"]
    if not before:
        break
check("paging reaches every entry once", len(seen) == 120 and len(set(seen)) == 120, str(len(seen)))
check("filter by type family", {e["action"] for e in client.get("/api/admin/audit?action=admin&limit=500", headers=A).json()["audit"]} == {"admin.restart"})
check("filter by exact type", client.get("/api/admin/audit?action=auth.login&limit=500", headers=A).json()["total"] == 80)
check("filter by user, in any case", client.get("/api/admin/audit?user=BOB", headers=A).json()["total"] == 60)
check("filter by level", client.get("/api/admin/audit?level=warn", headers=A).json()["total"] == 24)
check("filter by date range", client.get("/api/admin/audit?start=1010&end=1019.5", headers=A).json()["total"] == 10)
check("filter by text", client.get("/api/admin/audit?text=detail%2042", headers=A).json()["total"] == 1)
check("filters combine", client.get("/api/admin/audit?user=alice&level=warn&action=auth", headers=A).json()["total"] > 0)
check("the page offers what's filterable", page["facets"]["families"] == ["admin", "auth"] and "alice" in page["facets"]["actors"], str(page["facets"]))
one = client.get("/api/admin/audit?text=detail%2042", headers=A).json()["audit"][0]
check("an entry carries its whole detail", one["detail"] == "detail 42" and one["target"] == "t42" and one["id"] == "aud-042")
S.db.execute("INSERT INTO audit (id, ts, actor, action, target, detail, level) VALUES ('aud-x', 2000, '=HYPERLINK(1)', 'auth.login_failed', '+cmd', '@sum', 'warn')")
S.db.commit()
res = client.get("/api/admin/audit/export?format=csv", headers=A)
parsed = list(csv.DictReader(io.StringIO(res.text)))
check("CSV export holds every entry", res.status_code == 200 and len(parsed) == 121 and "attachment" in res.headers["content-disposition"], str(len(parsed)))
hostile = [r for r in parsed if r["id"] == "aud-x"][0]
check("a name that would run as a spreadsheet formula can't", hostile["actor"].startswith("'=") and hostile["target"].startswith("'+") and hostile["detail"].startswith("'@"), str(hostile))
res = client.get("/api/admin/audit/export?format=jsonl&user=alice", headers=A)
check("JSONL export honours the filters", all(json.loads(l)["actor"] == "alice" for l in res.text.splitlines()) and len(res.text.splitlines()) == 60)
check("an export is recorded", last_action()["action"] == "admin.audit_export")
check("a bad format is refused", client.get("/api/admin/audit/export?format=xml", headers=A).status_code == 400)

# --- clearing ---
before_clear = S.db.execute("SELECT COUNT(*) AS n FROM audit").fetchone()["n"]
for word in ("", "clear", "yes"):
    check(f"clearing with {word!r} is refused", client.post("/api/admin/audit/clear", headers=A, json={"confirm": word}).status_code == 400)
check("and nothing was lost", S.db.execute("SELECT COUNT(*) AS n FROM audit").fetchone()["n"] == before_clear)
res = client.post("/api/admin/audit/clear", headers=A, json={"confirm": "CLEAR"})
info = res.json()
check("clear answers with its archive", res.status_code == 200 and info["entries"] == before_clear and len(info["sha256"]) == 64, res.text)
rows = S.db.execute("SELECT * FROM audit").fetchall()
check("the log holds one entry: who cleared it, and the archive's checksum", len(rows) == 1 and rows[0]["action"] == "admin.audit_cleared"
      and rows[0]["actor"] == "admin" and info["sha256"] in rows[0]["detail"] and rows[0]["level"] == "warn", str([dict(r) for r in rows]))
path = store.DB_PATH.parent / "audit-archives" / info["archive"]
with gzip.open(path, "rt") as f:
    archived = [json.loads(l) for l in f]
check("the archive holds every entry that was cleared", len(archived) == before_clear and any(a["id"] == "aud-042" for a in archived))
check("readable by its owner only", oct(path.stat().st_mode)[-3:] == "600", oct(path.stat().st_mode))
listed = client.get("/api/admin/audit/archives", headers=A).json()["archives"]
check("archives are listed, with who, when, and that they're intact", listed[0]["name"] == info["archive"] and listed[0]["cleared_by"] == "admin" and listed[0]["intact"] is True, str(listed))
res = client.get(f"/api/admin/audit/archives/{info['archive']}", headers=A)
check("an archive downloads", res.status_code == 200 and res.content == path.read_bytes())
check("nothing else can be fetched that way", client.get("/api/admin/audit/archives/..%2F..%2Fuiapi.db", headers=A).status_code == 404)
check("no route removes an archive", not any("archives" in getattr(r, "path", "") and "DELETE" in getattr(r, "methods", ()) for r in main.app.routes))
path.write_bytes(path.read_bytes() + b"tampered")
check("a changed archive shows as changed", client.get("/api/admin/audit/archives", headers=A).json()["archives"][0]["intact"] is False)
second = client.post("/api/admin/audit/clear", headers=A, json={"confirm": "CLEAR"}).json()
check("a later clear archives the earlier clear's record too", second["entries"] >= 1 and len(client.get("/api/admin/audit/archives", headers=A).json()["archives"]) == 2)

# --- no email ---
check("there's no reset by email: resets stay with the admin, out of band",
      client.post("/api/auth/forgot", json={"identifier": "admin"}).status_code in (404, 405))

print(f"=== test_admin_console: PASS ({len(PASSED)} checks) ===")
