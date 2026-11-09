"""Proof for sign-in: either identifier in any case, generic failures, and limits that survive a restart.

Real routes with a real database. Run from the repository root with ./build.sh.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

import store  # noqa: E402

store.DB_PATH = Path(tempfile.mkdtemp(prefix="login-test-")) / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
PASSED: list[str] = []
PROXY = TestClient(main.app, client=("127.0.0.1", 50000))
PW = "correct-horse-battery"


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


def login(identifier: str, password: str = PW, source: str = "192.0.2.1", client=PROXY):
    return client.post("/api/auth/login", json={"username": identifier, "password": password},
                       headers={"X-Forwarded-For": source})


def wipe() -> None:
    S.db.execute("DELETE FROM login_failures")
    S.db.commit()


admin = S.create_user("Admin", PW, email="Owner@Example.com", display_name="The Owner", role=store.ADMIN_ROLE)
user = S.create_user("a.user", PW, email="user@example.com")

# --- either identifier, in any case ---
for name in ("Admin", "admin", "ADMIN", "aDmIn", "owner@example.com", "OWNER@EXAMPLE.COM", "Owner@Example.com", "  admin  "):
    res = login(name)
    check(f"{name!r} signs in to the account", res.status_code == 200 and res.json()["user"]["id"] == admin, res.text)
check("an email is stored in lowercase", S.user_for_id(admin)["email"] == "owner@example.com")

# --- exact match, no patterns ---
for name in ("adm", "admi", "admin1", "%", "_dmin", "admin%", "owner", "owner@example", "@example.com", "*", "' OR '1'='1", ""):
    wipe()
    res = login(name)
    check(f"{name!r} isn't an account", res.status_code == 401, f"{res.status_code} {res.text}")

# --- every failure reads the same ---
wipe()
wrong = login("admin", "not-the-password")
unknown = login("nobody-here", "not-the-password")
S.update_user("a.user", display_name="A User")
S.set_user_disabled("a.user", True)
disabled = login("a.user")
S.set_user_disabled("a.user", False)
check("wrong password, no such account, and disabled read the same", wrong.status_code == unknown.status_code == disabled.status_code == 401
      and wrong.json() == unknown.json() == disabled.json(), f"{wrong.text} {unknown.text} {disabled.text}")
check("and say nothing about which", wrong.json() == {"detail": "invalid credentials"}, wrong.text)
calls = []
real_check = store.bcrypt.checkpw
store.bcrypt.checkpw = lambda *a: calls.append(1) or real_check(*a)
login("nobody-else", "not-the-password")
store.bcrypt.checkpw = real_check
check("an unknown name still spends the time of a password check", calls == [1], str(calls))
wipe()
res = login("admin", "x" * 500)
check("a very long password is a plain failure, not a crash", res.status_code == 401, str(res.status_code))
long_pw = "L0ng-" + "y" * 200
long_id = S.create_user("long.pass", long_pw)
check("and one that long can still be set and used", login("long.pass", long_pw).status_code == 200 and bool(long_id))

# --- limits ---
wipe()
for n in range(5):
    last = login("admin", "wrong-guess", source="192.0.2.50")
check("five wrong guesses each read as a plain failure", last.status_code == 401, str(last.status_code))
res = login("admin", "wrong-guess", source="192.0.2.50")
check("the sixth is refused", res.status_code == 429 and "too many attempts" in res.text, f"{res.status_code} {res.text}")
check("with how long to wait", 0 < int(res.headers["retry-after"]) <= 901, res.headers.get("retry-after"))
check("the right password is refused too, from there", login("admin", source="192.0.2.50").status_code == 429)
check("by email or in another case as well", login("OWNER@example.com", source="192.0.2.50").status_code == 429)
check("the real owner elsewhere isn't locked out", login("admin", source="192.0.2.51").status_code == 200)
check("another account from there isn't either", login("a.user", source="192.0.2.50").status_code == 200)
audit = S.db.execute("SELECT detail FROM audit WHERE action = 'auth.locked_out' ORDER BY ts DESC LIMIT 1").fetchone()
check("the lockout is in the audit log, with the real address", audit and "192.0.2.50" in audit["detail"], str(audit and dict(audit)))

wipe()
for n in range(3):
    login("admin", "wrong-guess", source="192.0.2.60")
    login("owner@example.com", "wrong-guess", source="192.0.2.60")
check("alternating username and email counts as one account", login("admin", source="192.0.2.60").status_code == 429)

wipe()
for n in range(4):
    login("admin", "wrong-guess", source="192.0.2.70")
check("a success clears that source's count", login("admin", source="192.0.2.70").status_code == 200
      and login("admin", "wrong-guess", source="192.0.2.70").status_code == 401)

wipe()
for n in range(5):
    login("no-such-person", "wrong-guess", source="192.0.2.80")
check("an unknown name locks the same way, so limits don't reveal which names are real",
      login("no-such-person", "wrong-guess", source="192.0.2.80").status_code == 429)

wipe()
for n in range(20):
    login("admin", "wrong-guess", source=f"198.51.100.{n}")
check("guessing one account from many addresses stops too", login("admin", "wrong-guess", source="198.51.100.200").status_code == 429)

wipe()
for n in range(30):
    login(f"person-{n}", "wrong-guess", source="192.0.2.90")
check("one address trying many names stops too", login("person-99", "wrong-guess", source="192.0.2.90").status_code == 429)

wipe()
for n in range(6):
    login("admin", "wrong-guess", source="192.0.2.91")
check("a restart doesn't clear a lockout", store.Store(store.DB_PATH).login_wait(main._login_keys(
    type("R", (), {"client": type("C", (), {"host": "127.0.0.1"})(), "headers": {"x-forwarded-for": "192.0.2.91"}})(), "admin")) > 0)
S.db.execute("UPDATE login_failures SET ts = ts - 1000")
S.db.commit()
check("it does wear off", login("admin", source="192.0.2.91").status_code == 200)

# --- who's asking ---
wipe()
for n in range(6):
    res = PROXY.post("/api/auth/login", json={"username": "admin", "password": "wrong-guess"},
                     headers={"X-Forwarded-For": f"10.9.9.{n}, 192.0.2.95"})
check("a forged earlier address doesn't get round the limit", res.status_code == 429, str(res.status_code))
wipe()
direct = TestClient(main.app, client=("203.0.113.7", 50000))
for n in range(6):
    res = direct.post("/api/auth/login", json={"username": "admin", "password": "wrong-guess"}, headers={"X-Forwarded-For": f"10.8.8.{n}"})
check("from anything but the local proxy, the header isn't believed at all", res.status_code == 429, str(res.status_code))
check("a mapped address reads as itself", main._client_ip(type("R", (), {"client": type("C", (), {"host": "127.0.0.1"})(),
                                                                        "headers": {"x-forwarded-for": "::ffff:192.0.2.5"}})()) == "192.0.2.5")

# --- names stay unambiguous ---
wipe()
for username, email, why in (("ADMIN", "", "a username differing only by case"), ("someone", "OWNER@example.com", "an email differing only by case"),
                             ("owner@example.com", "", "a username that's another account's email"), ("newbie", "ADMIN", "an email that's another account's username")):
    try:
        S.create_user(username, PW, email=email)
        refused = False
    except store.sqlite3.IntegrityError:
        refused = True
    check(f"{why} is refused", refused)
check("renaming works", S.update_user("a.user", username="renamed.user")["username"] == "renamed.user" and login("RENAMED.user").status_code == 200)
for kwargs, why in (({"username": "ADMIN"}, "to another's username"), ({"email": "OWNER@EXAMPLE.COM"}, "to another's email"), ({"username": "x"}, "too short"),
                    ({"username": "has space"}, "with a space"), ({"email": "not-an-email"}, "not an email")):
    try:
        S.update_user("renamed.user", **kwargs)
        refused = False
    except store.UserError:
        refused = True
    check(f"renaming {why} is refused", refused)
old = Path(tempfile.mkdtemp()) / "old.db"
first = store.Store(old)
first.db.execute("DROP INDEX users_username_ci")
for uid, name in (("u1", "same"), ("u2", "SAME")):
    first.db.execute("INSERT INTO users (id, username, email, display_name, password_hash, role, created_at) VALUES (?,?,?,?,?,?,0)", (uid, name, "", name, "x", "member"))
first.db.commit()
try:
    store.Store(old)
    started = True
except RuntimeError:
    started = False
check("a database with such a clash says so plainly at startup", not started)

print(f"=== test_login: PASS ({len(PASSED)} checks) ===")
