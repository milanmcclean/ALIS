#!/usr/bin/env python3
"""Server-side session expiry and revocation against disposable SQLite.

Proves idle + absolute expiry, throttled sliding renewal, opportunistic purge, user-wide revocation,
and the HTTP paths (logout-all, expired-session 401). Time is simulated by writing the session row's
created_at / last_seen, not by sleeping. No production contact.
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

_TMP = Path(tempfile.mkdtemp(prefix="alis-sess-"))
os.environ["ALIS_VAULT_KEY_FILE"] = str(_TMP / "vault.key")
os.environ["ALIS_ORCH_URL"] = "http://127.0.0.1:9"
os.environ["ALIS_ORCH_TOKEN"] = "test-only-token"

import store as store_mod  # noqa: E402

store_mod.DB_PATH = _TMP / "uiapi.db"
store_mod.Store.__init__.__defaults__ = (store_mod.DB_PATH,)

import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app, follow_redirects=False)
PW = "pw-Session-123!"
IDLE = store_mod.SESSION_IDLE_TTL_S
ABS = store_mod.SESSION_ABSOLUTE_TTL_S
FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'[PASS]' if ok else '[FAIL]'} {label}" + (f": {detail}" if detail and not ok else ""))
    if not ok:
        FAILED.append(label)


# session rows are keyed by the token's SHA-256 digest, never the plaintext token. These helpers
# simulate time / probe rows by writing the session row directly, so they must address it by the same
# digest the store uses (store_mod._token_key); the plaintext token is only ever a bearer credential.
def set_times(token: str, created: float, last: float) -> None:
    S.db.execute("UPDATE sessions SET created_at = ?, last_seen = ? WHERE token = ?",
                 (created, last, store_mod._token_key(token)))
    S.db.commit()


def row_exists(token: str) -> bool:
    return S.db.execute("SELECT 1 FROM sessions WHERE token = ?",
                        (store_mod._token_key(token),)).fetchone() is not None


uid = S.create_user("sess-user", PW, email="sess@example.test")
other = S.create_user("sess-other", PW, email="sess-other@example.test")

# 1. A fresh session resolves to the user.
t = S.create_session(uid)
check("fresh session resolves", bool(S.user_for_token(t)) and S.user_for_token(t)["id"] == uid)

# 2. Idle expiry: unused past the idle window → gone, and the row is deleted.
t_idle = S.create_session(uid)
now = store_mod._now()
set_times(t_idle, created=now - 100, last=now - IDLE - 100)
check("idle-expired session rejected", S.user_for_token(t_idle) is None)
check("idle-expired row deleted on access", not row_exists(t_idle))

# 3. Absolute expiry: recently used but older than the absolute cap → gone.
t_abs = S.create_session(uid)
now = store_mod._now()
set_times(t_abs, created=now - ABS - 100, last=now - 5)
check("absolute-expired session rejected", S.user_for_token(t_abs) is None)

# 4. Sliding renewal: a valid access past the throttle updates last_seen toward now.
t_slide = S.create_session(uid)
now = store_mod._now()
set_times(t_slide, created=now - 1000, last=now - 300)
assert S.user_for_token(t_slide) is not None
new_last = S.db.execute("SELECT last_seen FROM sessions WHERE token = ?",
                        (store_mod._token_key(t_slide),)).fetchone()["last_seen"]
check("sliding renewal advances last_seen", new_last > now - 10, f"last_seen={new_last:.0f} now={now:.0f}")

# 5. User-wide revocation deletes every session for that user, and no one else's.
a, b = S.create_session(uid), S.create_session(uid)
keep = S.create_session(other)
revoked = S.revoke_user_sessions(uid)
remaining = S.db.execute("SELECT COUNT(*) AS n FROM sessions WHERE user_id = ?", (uid,)).fetchone()["n"]
check("revoke removes all of the user's sessions",
      revoked >= 2 and not row_exists(a) and not row_exists(b) and remaining == 0, f"revoked={revoked} remaining={remaining}")
check("revoke leaves other users' sessions", row_exists(keep) and bool(S.user_for_token(keep)))

# 6. Purge removes expired rows and keeps live ones.
live = S.create_session(uid)
dead = S.create_session(uid)
now = store_mod._now()
set_times(dead, created=now - 100, last=now - IDLE - 100)
purged = S.purge_expired_sessions()
check("purge removes the expired session", purged >= 1 and not row_exists(dead))
check("purge keeps the live session", row_exists(live))

# 7. HTTP: logout-all revokes the current token; a later call with it is 401.
login = client.post("/api/auth/login", json={"username": "sess-user", "password": PW})
tok = login.json().get("token") if login.status_code == 200 else None
check("http login issues a token", bool(tok), f"status={login.status_code}")
auth = {"Authorization": f"Bearer {tok}"}
check("http me works before logout-all", client.get("/api/auth/me", headers=auth).status_code == 200)
la = client.post("/api/auth/logout-all", headers=auth)
check("http logout-all ok", la.status_code == 200 and la.json().get("sessions_revoked", 0) >= 1, str(la.status_code))
check("http me is 401 after logout-all", client.get("/api/auth/me", headers=auth).status_code == 401)

# 7b. Migration survival: a pre-migration row (last_seen NULL) still resolves (treated as created_at)
#     and is not falsely expired — existing sessions survive the additive migration.
t_old = S.create_session(uid)
S.db.execute("UPDATE sessions SET last_seen = NULL WHERE token = ?", (store_mod._token_key(t_old),))
S.db.commit()
check("a pre-migration session (NULL last_seen) still resolves", bool(S.user_for_token(t_old)))

# 8. HTTP: an idle-expired token reads as an invalid/expired session (401), not a 500.
login2 = client.post("/api/auth/login", json={"username": "sess-user", "password": PW})
tok2 = login2.json()["token"]
now = store_mod._now()
set_times(tok2, created=now - 100, last=now - IDLE - 100)
r = client.get("/api/auth/me", headers={"Authorization": f"Bearer {tok2}"})
check("http expired token is 401", r.status_code == 401, str(r.status_code))

print(f"\n{'FAIL' if FAILED else 'PASS'}: test_session_lifecycle ({len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
