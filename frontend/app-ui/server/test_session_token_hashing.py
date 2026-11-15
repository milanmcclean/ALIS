"""Regression: session bearer tokens are stored HASHED, never in plaintext — a copy of uiapi.db must not
yield live, replayable tokens (the vault's at-rest promise now covers the sessions table too). Auth still works:
the client holds the plaintext token and every lookup matches on its SHA-256 digest."""
import hashlib, os, sys, tempfile
os.environ["ALIS_UI_DB"] = os.path.join(tempfile.mkdtemp(), "uiapi.db")
from store import Store  # noqa: E402
P, F = [], []
def ck(c, l): (P if c else F).append(l); (print("  [FAIL]", l) if not c else None)
s = Store()
uid = s.create_user("alice", "correct horse battery staple", email="alice@example.com", display_name="Alice")
token = s.create_session(uid)
# the token is a normal urlsafe token, NOT a hash
ck(len(token) > 20 and token != hashlib.sha256(token.encode()).hexdigest(), "returned token is the plaintext token")
# what is STORED is the digest, not the token
row = s.db.execute("SELECT token FROM sessions").fetchone()
ck(row["token"] == hashlib.sha256(token.encode()).hexdigest(), "stored column is the SHA-256 digest")
ck(row["token"] != token, "the plaintext token is NOT in the database")
# auth round-trips
ck(s.user_for_token(token) is not None and s.user_for_token(token)["id"] == uid, "valid token authenticates")
ck(s.user_for_token("some-other-token") is None, "a wrong token is rejected")
# a DB-copy attacker holding the stored digest cannot replay it as a bearer token
ck(s.user_for_token(row["token"]) is None, "replaying the STORED digest as a token does NOT authenticate")
# logout removes it
s.delete_session(token)
ck(s.user_for_token(token) is None, "delete_session invalidates the token")
total = len(P) + len(F)
print(f"{'FAIL' if F else 'PASS'}: test_session_token_hashing ({len(P)}/{total} passed, {len(F)} failed)")
sys.exit(1 if F else 0)
