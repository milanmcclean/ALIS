"""The schema change, proved against a database the deployed store code made.

1. The UNMODIFIED store (the exact file in production, checked by its SHA-256) creates a database in its own
   process: accounts, live sessions, conversations, and account requests in every state, some years old.
2. This tree's store opens it. Every value the old code wrote must read back identical, in every table; only
   the new columns appear, empty. Opening it again changes nothing.
3. The new code archives a request and records a conversation's capability.
4. The UNMODIFIED store opens the migrated database again, as a rollback would, and has to work: read every
   request in the state it was in, sign in with the same sessions, take and resolve new requests.
5. This tree's store opens it once more: what it archived is still archived, and what the old code wrote in
   between reads as never archived.

The baseline file comes from ALIS_BASELINE_STORE (a path), or testdata/store_2026-11-12.py. If it is not the
exact installed bytes (checked by SHA-256) this FAILS; it never skips.

Run:  PYTHONPATH=frontend uv run --project frontend python frontend/app-ui/server/test_store_migration_archive.py
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FRONTEND = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(FRONTEND))
TMP = Path(tempfile.mkdtemp(prefix="store-migration-"))
os.environ["ALIS_VAULT_KEY_FILE"] = str(TMP / "keys" / "test-master.bin")

# The store.py that was installed before this schema change (the 2026-11-12 server release).
BASELINE_SHA256 = "94f857d6b49a1eaae577ff2f1f81e04ef96d3ca6db992aa106b39c4c4e732285"
BASELINE_FILE = HERE / "testdata" / "store_2026-11-12.py"
ADDED = {"account_requests": {"archived_at", "archived_by", "previous"},
         "conversations": {"capability"}, "resumable_uploads": {"capability"}}
PASSED: list[str] = []
DB = TMP / "data" / "uiapi.db"


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


def baseline_source() -> bytes:
    given = os.getenv("ALIS_BASELINE_STORE")
    if given:
        return Path(given).read_bytes()
    if not BASELINE_FILE.is_file():
        raise SystemExit("FAIL: the baseline store.py is not available. Set ALIS_BASELINE_STORE to the deployed file.")
    return BASELINE_FILE.read_bytes()


source = baseline_source()
check("the baseline is the exact store.py in production", hashlib.sha256(source).hexdigest() == BASELINE_SHA256,
      hashlib.sha256(source).hexdigest())
check("and this tree's store.py is not that file", hashlib.sha256((HERE / "store.py").read_bytes()).hexdigest() != BASELINE_SHA256)
OLD = TMP / "baseline"
OLD.mkdir()
(OLD / "store.py").write_bytes(source)

PRELUDE = f"""
import json, sys, time
from pathlib import Path
sys.path[:0] = [{str(OLD)!r}, {str(HERE)!r}, {str(FRONTEND)!r}]
import store
assert Path(store.__file__).resolve().parent == Path({str(OLD)!r}).resolve(), store.__file__
assert not hasattr(store.Store, "archive_account_request"), "this is not the unmodified store"
S = store.Store(Path({str(DB)!r}))
PW = "correct-horse-battery"
def out(**values):
    print("RESULT " + json.dumps(values))
"""


def old_code(body: str) -> dict:
    """Run `body` in a fresh interpreter whose `store` is the unmodified file."""
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("ALIS_SEED_DEV_ADMIN", None)
    done = subprocess.run([sys.executable, "-c", PRELUDE + body], capture_output=True, text=True, env=env, timeout=120)
    if done.returncode != 0:
        raise SystemExit(f"FAIL: the unmodified store raised:\n{done.stderr[-1500:]}")
    return json.loads(next(line for line in done.stdout.splitlines() if line.startswith("RESULT "))[7:])


def dump() -> dict:
    """Every row of every table, read with plain sqlite3 so neither store shapes it."""
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    tables = [r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
    data = {}
    for t in tables:
        rows = []
        for r in conn.execute(f"SELECT * FROM {t} ORDER BY rowid"):
            rows.append({k: (r[k].hex() if isinstance(r[k], bytes) else r[k]) for k in r.keys()})
        data[t] = rows
    conn.close()
    return data


def schema() -> dict:
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    cols = {r[0]: [c[1] for c in conn.execute(f"PRAGMA table_info({r[0]})")]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    other = sorted((r[0], r[1], r[2]) for r in conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE type != 'table'"))
    conn.close()
    return {"columns": cols, "other": other}


def without_added(data: dict) -> dict:
    return {t: [{k: v for k, v in row.items() if k not in ADDED.get(t, ())} for row in rows] for t, rows in data.items()}


# ── 1. the unmodified store builds a database with history ───────────────────
made = old_code("""
ann = S.create_user("ann", PW, email="ann@example.com", display_name="Ann")
ben = S.create_user("ben", PW, email="ben@example.com", display_name="Ben")
cara = S.create_user("cara@example.com", PW, email="cara@example.com", display_name="Cara")
ops = S.create_user("ops", PW, email="ops@example.com", display_name="admin", role="admin")
tokens = {"ann": S.create_session(ann), "ops": S.create_session(ops)}
YEAR = 365 * 24 * 3600.0

def aged(rid, seconds):
    S.db.execute("UPDATE account_requests SET created_at = created_at - ?, resolved_at = resolved_at - ? WHERE id = ?", (seconds, seconds, rid))
    S.db.commit()

# A request whose reviewer was later renamed: the admin's name went from "admin" to "Admin" long ago, and the request is still listed.
admin_name = S.create_account_request(ops, "display_name", "Admin")["id"]
S.resolve_account_request(admin_name, "approved", ops, "self")
aged(admin_name, 2 * YEAR)
approved_email = S.create_account_request(ben, "email", "ben.new@example.com", "new address")["id"]
S.resolve_account_request(approved_email, "approved", ops, "ok")
rejected = S.create_account_request(ann, "display_name", "Queen Ann")["id"]
S.resolve_account_request(rejected, "rejected", ops, "use your real name")
aged(rejected, YEAR)
S.request_password_recovery("cara@example.com")
recovery = S.list_account_requests(cara, "pending")[0]["id"]
S.resolve_account_request(recovery, "approved", ops)
expired = S.create_account_request(cara, "display_name", "Cara L.")["id"]
S.db.execute("UPDATE account_requests SET expires_at = 1 WHERE id = ?", (expired,))
S.db.commit()
S.expire_stale_account_requests()
pending_name = S.create_account_request(ann, "display_name", "Ann Marie", "married name")["id"]
pending_email = S.create_account_request(cara, "email", "cara.lee@example.com")["id"]
S.request_password_recovery("ben")
pending_recovery = [r["id"] for r in S.list_account_requests(ben, "pending") if r["kind"] == "password_recovery"][0]

conv = S.create_conversation(ann, "Site survey notes", "knowledge_qa")
S.add_message(conv, "user", "What does the survey say?", {"mode": "knowledge_qa"})
flagged = S.add_message(conv, "assistant", "It says little.", {"job_id": "job-1", "requires_human_review": True})
S.record_job("job-1", conv, ann, "knowledge_qa")
S.record_review_decision(flagged["id"], "rejected", ops, "admin", S.artifact_hash(flagged["id"]), "not grounded")
upload_conv = S.create_conversation(ben, "plan.pdf", "document_read")
S.record_upload("up-1", upload_conv, ben, "job-2", "plan.pdf", 10, "0" * 64)
S.record_resumable("res-1", S.new_conversation_id(), ben, "big.pdf", 99, True)
S.record_audit("ops", "admin.note", target="ann", detail="made by the unmodified store")
S.set_setting(ann, "sidebar_collapsed", True)
S.put_secret(ann, "note", "a-stored-value")
by_state = {s: sorted(r["id"] for r in S.list_account_requests(state=s)) for s in ("pending", "approved", "rejected", "expired")}
out(ids=dict(ann=ann, ben=ben, cara=cara, ops=ops), tokens=tokens, by_state=by_state, conv=conv, upload_conv=upload_conv,
    flagged=flagged["id"], requests=dict(admin_name=admin_name, approved_email=approved_email, rejected=rejected, recovery=recovery,
    expired=expired, pending_name=pending_name, pending_email=pending_email, pending_recovery=pending_recovery),
    listed=S.list_account_requests(for_admin=True))
""")
R = made["requests"]
before, schema_before = dump(), schema()
check("the unmodified store wrote requests in every state",
      {k: len(v) for k, v in made["by_state"].items()} == {"pending": 3, "approved": 3, "rejected": 1, "expired": 1}, json.dumps(made["by_state"]))
check("the unmodified schema has none of the new columns",
      all(not (ADDED[t] & set(schema_before["columns"][t])) for t in ADDED))

# ── 2. this tree's store opens it ────────────────────────────────────────────
import store  # noqa: E402

check("the store under test is this tree's", Path(store.__file__).resolve().parent == HERE and hasattr(store.Store, "archive_account_request"))
S = store.Store(DB)
migrated, schema_after = dump(), schema()
check("no table appeared or disappeared", set(migrated) == set(before))
for table in sorted(before):
    added = set(schema_after["columns"][table]) - set(schema_before["columns"][table])
    check(f"{table}: columns added are exactly {sorted(ADDED.get(table, ())) or 'none'}", added == ADDED.get(table, set())
          and schema_after["columns"][table][:len(schema_before["columns"][table])] == schema_before["columns"][table], str(added))
check("no index or trigger changed", schema_after["other"] == schema_before["other"])
check("every value the old code wrote reads back identical, in every table", without_added(migrated) == before,
      json.dumps({t: len(v) for t, v in before.items()}))
check("row counts are unchanged", {t: len(v) for t, v in migrated.items()} == {t: len(v) for t, v in before.items()})
check("the new request columns are empty on every existing row",
      all(r["archived_at"] is None and r["archived_by"] == "" and r["previous"] == "" for r in migrated["account_requests"]))
check("no existing conversation or upload has a capability",
      all(r["capability"] is None for r in migrated["conversations"] + migrated["resumable_uploads"]))
now_by_state = {s: sorted(r["id"] for r in S.list_account_requests(state=s)) for s in ("pending", "approved", "rejected", "expired")}
check("every request is in the state it was in", now_by_state == made["by_state"], json.dumps(now_by_state))
old_view = {r["id"]: r for r in made["listed"]}
new_view = {r["id"]: r for r in S.list_account_requests(for_admin=True)}
check("each request shows the admin what it showed before", set(old_view) == set(new_view)
      and all(all(new_view[i][k] == v for k, v in row.items()) for i, row in old_view.items()))
check("none is archived, and the default queue holds them all", all(not r["archived"] for r in new_view.values())
      and {r["id"] for r in S.list_account_requests(for_admin=True, archived="exclude")} == set(old_view)
      and S.list_account_requests(for_admin=True, archived="only") == [])
check("counts match", S.account_request_counts() == {"pending": 3, "approved": 3, "rejected": 1, "expired": 1, "archived": 0})
check("sessions made before the change still sign in", S.user_for_token(made["tokens"]["ann"])["username"] == "ann"
      and S.user_for_token(made["tokens"]["ops"])["role"] == "admin")
check("passwords still verify", S.verify_login("ann", "correct-horse-battery") is not None and S.verify_login("ann", "wrong-password") is None)
check("a stored secret still decrypts", S.read_secret(made["ids"]["ann"], "note") == "a-stored-value")
check("the review decision is intact", S.get_review_item(made["flagged"])["decision"]["state"] == "rejected"
      and S.get_review_item(made["flagged"])["decision"]["note"] == "not grounded" and not S.get_review_item(made["flagged"])["stale"])
check("conversations read as before", S.get_conversation(made["ids"]["ann"], made["conv"])["mode"] == "knowledge_qa"
      and len(S.list_messages(made["conv"])) == 2 and S.get_conversation(made["ids"]["ben"], made["upload_conv"])["mode"] == "document_read")
S.db.close()
store.Store(DB).db.close()
check("opening it a second time changes nothing", dump() == migrated and schema() == schema_after)

# ── 3. the new code uses its columns ─────────────────────────────────────────
S = store.Store(DB)
archived = S.archive_account_request(R["admin_name"], made["ids"]["ops"], "ops")
check("the admin's old approved name request archives", archived["archived"] and archived["state"] == "approved" and archived["proposed"] == "Admin")
check("a request resolved before the change has no recorded previous value, and none is invented", archived["previous"] == "")
check("it leaves the queue and can't be pending", R["admin_name"] not in {r["id"] for r in S.list_account_requests(for_admin=True, archived="exclude")}
      and R["admin_name"] not in {r["id"] for r in S.list_account_requests(state="pending")})
locked = S.create_conversation(made["ids"]["ann"], "A plan review", "plan_review", capability="plan_review")
S.db.close()
with_archive = dump()

# ── 4. rollback: the unmodified store opens the migrated database ────────────
back = old_code(f"""
tokens = {json.dumps(made["tokens"])}
ids = {json.dumps(made["ids"])}
by_state = {{s: sorted(r["id"] for r in S.list_account_requests(state=s)) for s in ("pending", "approved", "rejected", "expired")}}
signed_in = [S.user_for_token(tokens["ann"])["username"], S.user_for_token(tokens["ops"])["role"]]
login = S.verify_login("ann", PW) is not None
new_request = S.create_account_request(ids["ben"], "display_name", "Benjamin")["id"]
resolved = S.resolve_account_request({R["pending_name"]!r}, "approved", ids["ops"], "after rollback")
name = S.user_for_id(ids["ann"])["display_name"]
conv = S.create_conversation(ids["ben"], "made after rollback", "research")
S.add_message(conv, "user", "hello")
S.record_resumable("res-2", S.new_conversation_id(), ids["ben"], "later.pdf", 5, True)
locked = S.get_conversation(ids["ann"], {locked!r})
S.add_message({locked!r}, "user", "the old code posts here freely")
review = S.get_review_item({made["flagged"]!r})["decision"]["state"]
secret = S.read_secret(ids["ann"], "note")
out(by_state=by_state, signed_in=signed_in, login=login, new_request=new_request, resolved_state=resolved["state"], name=name,
    conv=conv, locked_mode=locked["mode"], review=review, secret=secret, listed=len(S.list_account_requests(for_admin=True)))
""")
expected = {s: list(v) for s, v in made["by_state"].items()}
check("the unmodified store opens the migrated database", back["listed"] == len(made["listed"]) + 1)
check("it reads every request in its own state, archived or not", back["by_state"] == expected, json.dumps(back["by_state"]))
check("the archived request reads to it as approved, never pending", R["admin_name"] in back["by_state"]["approved"]
      and R["admin_name"] not in back["by_state"]["pending"])
check("sessions and passwords still work under it", back["signed_in"] == ["ann", "admin"] and back["login"])
check("it takes a new request and resolves a pending one", back["resolved_state"] == "approved" and back["name"] == "Ann Marie")
check("it reads conversations, reviews and secrets", back["locked_mode"] == "plan_review" and back["review"] == "rejected" and back["secret"] == "a-stored-value")
rolled = dump()
check("the old code left the new columns alone on rows it didn't write",
      {r["id"]: (r["archived_at"], r["archived_by"]) for r in rolled["account_requests"] if r["id"] in old_view}
      == {r["id"]: (r["archived_at"], r["archived_by"]) for r in with_archive["account_requests"]})

# ── 5. forward again ─────────────────────────────────────────────────────────
S = store.Store(DB)
check("after the round trip the archived request is still archived", S.get_account_request(R["admin_name"], for_admin=True)["archived"])
fresh = S.get_account_request(back["new_request"], for_admin=True)
check("a request the old code made in between is pending and not archived", fresh["state"] == "pending" and not fresh["archived"] and fresh["previous"] == "")
after_rollback = S.get_account_request(R["pending_name"], for_admin=True)
check("one the old code approved reads as approved, with no previous value invented", after_rollback["state"] == "approved" and after_rollback["previous"] == "")
check("a conversation the old code made has no capability", S.get_conversation(made["ids"]["ben"], back["conv"])["capability"] is None)
check("a recorded capability survives the round trip", S.get_conversation(made["ids"]["ann"], locked)["capability"] == "plan_review")
check("nothing was lost across old -> new -> old -> new",
      {r["id"] for r in rolled["account_requests"]} >= set(old_view) and len(S.list_messages(made["conv"])) == 2)

print(f"=== test_store_migration_archive: PASS ({len(PASSED)} checks) ===")
