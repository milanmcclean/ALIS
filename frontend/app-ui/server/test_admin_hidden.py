"""Proof that the admin surface doesn't exist for anyone but the one admin.

Every route under the admin prefixes is called with every method, as nobody, as a bad token, as a user and as
a disabled admin. Each answer has to match an unknown path byte for byte, apart from the date. A 401, 403, 405
or redirect would each give the route away, so none of them is accepted. It also proves that nothing runs, and
that nothing can make a second admin.

Run from the repository root with ./build.sh.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

import store  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="admin-hidden-"))
store.DB_PATH = _TMP / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)  # the default is bound at def time; rebind it

import add_user  # noqa: E402
import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app, follow_redirects=False)
PASSED: list[str] = []
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD")
UNKNOWN = "/api/no-such-route-here"


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


def answer(res) -> tuple:
    headers = {k.lower(): v for k, v in res.headers.items() if k.lower() != "date"}
    return res.status_code, res.content, headers


def auth(token: str | None) -> dict:
    return {"Authorization": f"Bearer {token}"} if token else {}


# --- the accounts ---
admin_id = S.create_user("the-admin", "pw-Admin-123!", email="admin@example.com", display_name="The Admin",
                         role=store.ADMIN_ROLE)
user_id = S.create_user("a-user", "pw-User-1234!", email="user@example.com", display_name="A User")
ADMIN, USER = S.create_session(admin_id), S.create_session(user_id)

# --- what's refused is identical to what doesn't exist ---
routes = sorted({r.path for r in main.app.routes if hasattr(r, "path") and main._is_admin_path(r.path)})
check("the admin routes were found to test", len(routes) >= 12, str(routes))
paths = ["/api/admin", "/api/admin/", "/api/admin/anything", "/api/auth/admin", "/api/auth/admin/anything"]
for route in routes:
    paths += [route, route + "/", route.replace("/admin", "%2Fadmin", 1), route.replace("/api/", "/api%2F", 1)]
callers = {"no token": None, "a bad token": "not-a-real-token", "a user's token": USER}
for name, token in callers.items():
    wrong = []
    for path in paths:
        for method in METHODS:
            base = answer(client.request(method, UNKNOWN, headers=auth(token)))
            got = answer(client.request(method, path, headers=auth(token)))
            if got != base:
                wrong.append((method, path, got[0]))
    check(f"to {name}, all {len(paths)} paths × {len(METHODS)} methods answer as an unknown path", not wrong,
          str(wrong[:5]))
check("that answer is a plain 404", client.get(routes[0]).status_code == 404 and client.get(routes[0]).json()
      == {"detail": "Not Found"})
for scheme in (f"bearer {USER}", f"Bearer  {USER}", f"Basic {USER}", USER):
    check(f"a user's token as {scheme.split(USER)[0]!r} is refused the same way",
          answer(client.get(routes[0], headers={"Authorization": scheme})) == answer(client.get(UNKNOWN)))

# --- nothing runs ---
ran: list[str] = []
main.adminsvc.restart_service = lambda service: ran.append(service) or {"ok": True, "unit": "x", "detail": ""}
main.adminsvc.tail_log = lambda service, lines: ran.append(service) or {"lines": []}
audit_before = S.db.execute("SELECT COUNT(*) AS n FROM audit").fetchone()["n"]
hash_before = S.user_for_id(user_id)["password_hash"]
S.seed_roster([{"email": "kept@example.com"}])
for token in (None, "not-a-real-token", USER):
    head = auth(token)
    client.post("/api/admin/debug/restart", json={"service": "bff"}, headers=head)
    client.get("/api/admin/debug/logs?service=bff", headers=head)
    client.post("/api/auth/admin/reset", json={"identifier": "a-user", "new_password": "pw-Changed-99!"}, headers=head)
    client.post("/api/admin/users/disable", json={"identifier": "the-admin", "disabled": True}, headers=head)
    client.post("/api/admin/roster", json={"email": "sneaked@example.com"}, headers=head)
    client.post("/api/admin/roster/remove", json={"email": "kept@example.com"}, headers=head)
check("no restart or log read ran", ran == [], str(ran))
check("no password changed", S.user_for_id(user_id)["password_hash"] == hash_before)
check("no account was disabled", not S.user_for_id(admin_id)["disabled"])
emails = {r["email"] for r in S.list_roster()}
check("the roster didn't change", "kept@example.com" in emails and "sneaked@example.com" not in emails, str(emails))
check("the audit log gained nothing", S.db.execute("SELECT COUNT(*) AS n FROM audit").fetchone()["n"] == audit_before)

# --- the admin does get them, and only the admin is told about the console ---
main.CONSOLE_FILE = _TMP / "console.js"
main.CONSOLE_FILE.write_text("export function mount() {}\n")
check("the admin reaches a route", client.get("/api/admin/users", headers=auth(ADMIN)).status_code == 200)
res = client.get(main.CONSOLE_MODULE, headers=auth(ADMIN))
check("the admin gets the console's code, uncached", res.status_code == 200 and "mount" in res.text
      and res.headers["cache-control"] == "no-store")
check("nobody else gets it", answer(client.get(main.CONSOLE_MODULE, headers=auth(USER))) == answer(client.get(UNKNOWN)))
me = client.get("/api/auth/me", headers=auth(ADMIN)).json()
check("the admin's session names the console", (me.get("user") or me).get("console") == main.CONSOLE_MODULE, str(me))
me = client.get("/api/auth/me", headers=auth(USER))
check("a user's session doesn't", "console" not in me.text and "/admin" not in me.text, me.text)

# --- a disabled admin is nobody ---
S.db.execute("UPDATE users SET disabled = 1 WHERE id = ?", (admin_id,))
S.db.commit()
check("a disabled admin's token gets the same 404",
      answer(client.get("/api/admin/users", headers=auth(ADMIN))) == answer(client.get(UNKNOWN)))
S.db.execute("UPDATE users SET disabled = 0 WHERE id = ?", (admin_id,))
S.db.commit()

# --- nothing else tells on it ---
for path in ("/docs", "/redoc", "/openapi.json"):
    check(f"{path} doesn't exist", client.get(path).status_code == 404)
real_health = main.gateway.health
main.gateway.health = lambda: {"status": "ok", "services": {"model": {"state": "active", "detail": "secret:1"}}}
res = client.get("/api/health")
check("the open health route says up or down and no more",
      res.json() == {"ui_api": "ok", "orchestrator": {"status": "ok"}}, res.text)
main.gateway.health = real_health

# --- nobody can become the admin ---
S.seed_roster([{"email": "new@example.com", "role": "admin"}])
check("a roster import can't grant it", S.db.execute("SELECT role FROM roster WHERE email = 'new@example.com'")
      .fetchone()["role"] == store.MEMBER_ROLE)
res = client.post("/api/admin/roster", json={"email": "added@example.com", "role": "admin"}, headers=auth(ADMIN))
check("neither can the console's roster form", res.status_code == 200 and S.db.execute(
    "SELECT role FROM roster WHERE email = 'added@example.com'").fetchone()["role"] == store.MEMBER_ROLE, res.text)
res = client.post("/api/auth/register", json={"email": "new@example.com", "password": "pw-Sign-Up-77!", "role": "admin",
                                              "is_admin": True})
check("asking for it at sign-up gets a user", res.status_code == 200 and res.json()["user"]["role"] == store.MEMBER_ROLE
      and "console" not in res.json()["user"], res.text)
S.db.execute("INSERT INTO roster (email, display_name, role, added_at) VALUES ('old@example.com', '', 'admin', 0)")
S.db.commit()
res = client.post("/api/auth/register", json={"email": "old@example.com", "password": "pw-Sign-Up-77!"})
check("even a roster row that says admin gets a user", res.json()["user"]["role"] == store.MEMBER_ROLE, res.text)
res = client.post("/api/auth/register", json={"email": "stranger@example.com", "password": "pw-Sign-Up-77!"})
check("an email not on the roster can't register", res.status_code == 403, res.text)
try:
    S.create_user("second", "pw-Second-123!", email="second@example.com", role=store.ADMIN_ROLE)
    second = True
except sqlite3.IntegrityError:
    second = False
check("the database refuses a second admin", not second)
try:
    S.db.execute("UPDATE users SET role = 'admin' WHERE id = ?", (user_id,))
    promoted = True
except sqlite3.IntegrityError:
    promoted = False
S.db.rollback()
check("and refuses promoting a user", not promoted)
sys.argv = ["add_user.py", "cli-admin", "pw-Cli-Admin-1!", "CLI", "cli@example.com", "--admin"]
try:
    add_user.main()
    code = 0
except SystemExit as e:
    code = e.code
check("add_user.py --admin refuses when there's already an admin", code == 3, str(code))

# --- an old database is brought into line ---
old = _TMP / "old.db"
first = store.Store(old)
first.db.execute("INSERT INTO roster (email, display_name, role, added_at) VALUES ('was@example.com', '', 'admin', 0)")
first.create_user("only", "pw-Only-1234!", role=store.ADMIN_ROLE)
first.db.commit()
again = store.Store(old)
check("startup clears the role from the roster", again.db.execute(
    "SELECT role FROM roster WHERE email = 'was@example.com'").fetchone()["role"] == store.MEMBER_ROLE)
check("the existing admin stays the admin", again.db.execute(
    "SELECT COUNT(*) AS n FROM users WHERE role = 'admin'").fetchone()["n"] == 1)
again.db.execute("DROP INDEX one_admin")
again.db.execute("INSERT INTO users (id, username, email, display_name, password_hash, role, created_at) "
                 "VALUES ('u2', 'two', 'two', 'two', 'x', 'admin', 0)")
again.db.commit()
try:
    store.Store(old)
    started = True
except RuntimeError:
    started = False
check("a database with two admins refuses to start", not started)

print(json.dumps({"checks": len(PASSED)}))
print(f"=== test_admin_hidden: PASS ({len(PASSED)} checks) ===")
