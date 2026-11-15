"""The account-request queue's lifecycle against the real BFF: pending by default, filters, archive, restore.

Three members and the admin, with requests in every state, some of them years old. Proves that archiving is a
flag and nothing else: every original value survives it, nothing is deleted, an archived request can never be
pending again, each archive and restore is in the audit log, and a member (or nobody) reaches none of it.

Run:  PYTHONPATH=frontend uv run --project frontend python frontend/app-ui/server/test_account_request_archive.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
TMP = Path(tempfile.mkdtemp(prefix="account-archive-"))
os.environ.setdefault("ALIS_VAULT_KEY_FILE", str(TMP / "keys" / "test-master.bin"))
os.environ.setdefault("ALIS_ORCH_TOKEN", "test-only-token")

import store  # noqa: E402

store.DB_PATH = TMP / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import main  # noqa: E402
from authpolicy import RateLimiter  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app, follow_redirects=False)
PW = "correct-horse-battery"
PASSED: list[str] = []
YEAR = 365 * 24 * 3600.0


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


def auth(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


def roomy_limiter() -> None:
    """The admin limiter allows 30 changes a minute. This suite makes more than that, and proves the limit apart."""
    main.admin_limiter = RateLimiter(max_attempts=10_000, window_seconds=60.0)


roomy_limiter()
ann = S.create_user("ann", PW, email="ann@example.com", display_name="Ann")
ben = S.create_user("ben", PW, email="ben@example.com", display_name="Ben")
cara = S.create_user("cara@example.com", PW, email="cara@example.com", display_name="Cara")
ops = S.create_user("ops", PW, email="ops@example.com", display_name="Ops", role="admin")
ANN, BEN, CARA, OPS = (S.create_session(u) for u in (ann, ben, cara, ops))


def request(tok: str, kind: str, proposed: str = "", note: str = "") -> str:
    r = client.post("/api/me/account-requests", headers=auth(tok), json={"kind": kind, "proposed": proposed, "note": note})
    assert r.status_code == 200, r.text
    return r.json()["request"]["id"]


def resolve(rid: str, state: str, note: str = ""):
    return client.post(f"/api/admin/account-requests/{rid}/resolve", headers=auth(OPS), json={"state": state, "note": note})


def listing(query: str = "") -> dict:
    r = client.get(f"/api/admin/account-requests{query}", headers=auth(OPS))
    assert r.status_code == 200, r.text
    return r.json()


def ids(query: str = "") -> set:
    return {x["id"] for x in listing(query)["requests"]}


def raw(rid: str) -> dict:
    return dict(S.db.execute("SELECT * FROM account_requests WHERE id = ?", (rid,)).fetchone())


def age(rid: str, seconds: float) -> None:
    """Make a request look this old, the way one made long ago is stored."""
    S.db.execute("UPDATE account_requests SET created_at = created_at - ?, resolved_at = resolved_at - ? WHERE id = ?",
                 (seconds, seconds, rid))
    S.db.commit()


def audit(action: str) -> list[dict]:
    return [dict(r) for r in S.db.execute("SELECT * FROM audit WHERE action = ? ORDER BY ts", (action,))]


# ── a queue with history: old approved and rejected requests, an expired one, and fresh pending ones ──
old_name = request(ANN, "display_name", "Ann Marie", "married name")
check("an old name request is approved", resolve(old_name, "approved", "confirmed in person").status_code == 200)
age(old_name, 3 * YEAR)
old_email = request(BEN, "email", "ben.old@example.com")
check("an old email request is rejected", resolve(old_email, "rejected", "use the office domain").status_code == 200)
age(old_email, 2 * YEAR)
check("someone asks for account recovery", client.post("/api/auth/recovery-request", json={"identifier": "cara@example.com"}).status_code == 200)
recovery = S.list_account_requests(cara, "pending")[0]["id"]
check("a recovery request is approved", resolve(recovery, "approved").status_code == 200)
lapsed = request(BEN, "display_name", "Benjamin")
S.db.execute("UPDATE account_requests SET expires_at = 1 WHERE id = ?", (lapsed,))
S.db.commit()
pending_name = request(CARA, "display_name", "Cara Lee")
pending_email = request(ANN, "email", "ann.marie@example.com")
EVERY = {old_name, old_email, recovery, lapsed, pending_name, pending_email}

# ── what the admin sees ──
everything = listing("?archived=include")
check("the listing carries counts", everything["counts"] == {"pending": 2, "approved": 2, "rejected": 1, "expired": 1, "archived": 0},
      json.dumps(everything["counts"]))
check("nothing is archived yet, so the plain listing is everything", ids() == EVERY == ids("?archived=include"))
check("pending shows only what is waiting", ids("?state=pending") == {pending_name, pending_email})
check("approved, rejected and expired each filter", ids("?state=approved") == {old_name, recovery}
      and ids("?state=rejected") == {old_email} and ids("?state=expired") == {lapsed})
check("the archive starts empty", ids("?archived=only") == set())
row = next(x for x in everything["requests"] if x["id"] == old_name)
check("an approved request says what it replaced and who resolved it",
      row["previous"] == "Ann" and row["proposed"] == "Ann Marie" and row["resolved_by_name"] == "ops"
      and row["admin_note"] == "confirmed in person" and row["requester_note"] == "married name", json.dumps(row))
check("a rejected request replaced nothing", next(x for x in everything["requests"] if x["id"] == old_email)["previous"] == "")

# ── filters: who, type, date ──
check("by user: username", ids("?archived=include&user=ben") == {old_email, lapsed})
check("by user: part of an email, any case", ids("?archived=include&user=CARA@EXAMPLE") == {recovery, pending_name})
check("by user: the name on the account", ids("?archived=include&user=ann marie") == {old_name, pending_email})
check("by the requested value", ids("?archived=include&user=office") == set() and ids("?archived=include&user=ben.old") == {old_email})
check("a search is literal, not a pattern", ids("?archived=include&user=%25") == set() and ids("?archived=include&user=_") == set())
check("by type", ids("?archived=include&kind=password_recovery") == {recovery}
      and ids("?archived=include&kind=email") == {old_email, pending_email})
now = time.time()
check("by date: older than a year", ids(f"?archived=include&end={now - YEAR}") == {old_name, old_email})
check("by date: the last day", ids(f"?archived=include&start={now - 86400}") == EVERY - {old_name, old_email})
check("filters combine", ids(f"?state=approved&kind=display_name&user=ann&end={now - YEAR}") == {old_name})
check("limit is honoured, newest first", len(listing("?archived=include&limit=2")["requests"]) == 2)
for bad in ("?state=nonsense", "?archived=maybe", "?kind=role"):
    check(f"an unknown filter is refused: {bad}", client.get(f"/api/admin/account-requests{bad}", headers=auth(OPS)).status_code == 400)

# ── archive ──
before = raw(old_name)
audit_before = S.db.execute("SELECT COUNT(*) AS n FROM audit").fetchone()["n"]
res = client.post(f"/api/admin/account-requests/{old_name}/archive", headers=auth(OPS))
check("the admin archives a completed request", res.status_code == 200 and res.json()["request"]["archived"] is True, res.text)
after = raw(old_name)
check("archiving changes the archive flag and nothing else",
      {k: v for k, v in after.items() if k not in ("archived_at", "archived_by")}
      == {k: v for k, v in before.items() if k not in ("archived_at", "archived_by")}, json.dumps(after))
check("who archived it and when are recorded", after["archived_by"] == ops and abs(after["archived_at"] - time.time()) < 60
      and res.json()["request"]["archived_by_name"] == "ops")
check("the archive is in the audit log, once", len(audit("admin.account_request.archived")) == 1
      and audit("admin.account_request.archived")[0]["actor"] == "ops"
      and old_name in audit("admin.account_request.archived")[0]["detail"]
      and S.db.execute("SELECT COUNT(*) AS n FROM audit").fetchone()["n"] == audit_before + 1)
check("it leaves the working queue", old_name not in ids() and old_name not in ids("?state=approved"))
check("and is in the archive, in full", ids("?archived=only") == {old_name})
archived_row = listing("?archived=only")["requests"][0]
check("an archived request keeps every original detail",
      all(archived_row[k] == row[k] for k in ("id", "kind", "state", "proposed", "previous", "requester_note", "admin_note",
                                               "resolved_by", "resolved_by_name", "created_at", "resolved_at", "expires_at",
                                               "user_id", "username", "email")), json.dumps(archived_row))
check("'all' still includes it", old_name in ids("?archived=include"))
check("counts follow", listing()["counts"] == {"pending": 2, "approved": 1, "rejected": 1, "expired": 1, "archived": 1})
check("no row was deleted", S.db.execute("SELECT COUNT(*) AS n FROM account_requests").fetchone()["n"] == len(EVERY))

# ── what can't be archived ──
res = client.post(f"/api/admin/account-requests/{pending_name}/archive", headers=auth(OPS))
check("a pending request can't be archived", res.status_code == 400 and "pending" in res.text.lower() and raw(pending_name)["archived_at"] is None, res.text)
res = client.post(f"/api/admin/account-requests/{old_name}/archive", headers=auth(OPS))
check("archiving twice is refused, and the first record stands", res.status_code == 400 and raw(old_name)["archived_at"] == after["archived_at"])
check("an unknown request is refused", client.post("/api/admin/account-requests/areq-nope/archive", headers=auth(OPS)).status_code == 400)
check("refusals wrote no audit entry", len(audit("admin.account_request.archived")) == 1)
for rid in (old_email, lapsed, recovery):
    check(f"rejected, expired and recovery requests archive too: {raw(rid)['state']} {raw(rid)['kind']}",
          client.post(f"/api/admin/account-requests/{rid}/archive", headers=auth(OPS)).status_code == 200)
check("the default view is now only what needs work", ids() == {pending_name, pending_email} == ids("?state=pending"))

# ── an archived request never returns as pending ──
res = resolve(old_name, "approved")
check("an archived request can't be resolved again", res.status_code == 400 and raw(old_name)["state"] == "approved")
res = resolve(old_email, "approved")
check("nor can a rejected one be approved from the archive", res.status_code == 400 and S.user_for_id(ben)["email"] == "ben@example.com")
again = request(ANN, "display_name", "Ann M.")
check("the same person asking again gets a new request", again != old_name and raw(again)["state"] == "pending")
check("and the archived one is untouched by it", raw(old_name) == after)
again_recovery = client.post("/api/auth/recovery-request", json={"identifier": "cara@example.com"})
new_recovery = [r["id"] for r in S.list_account_requests(cara, "pending") if r["kind"] == "password_recovery"]
check("a new recovery request is separate from the archived one", again_recovery.status_code == 200 and len(new_recovery) == 1
      and new_recovery[0] != recovery and raw(recovery)["state"] == "approved" and raw(recovery)["archived_at"] is not None)
S.expire_stale_account_requests()
check("expiry never touches an archived request", raw(old_name) == after and raw(lapsed)["state"] == "expired")
check("no archived request is pending, by any route",
      S.db.execute("SELECT COUNT(*) AS n FROM account_requests WHERE archived_at IS NOT NULL AND state = 'pending'").fetchone()["n"] == 0
      and not ({old_name, old_email, lapsed, recovery} & ids("?state=pending")))

# ── restore ──
res = client.post(f"/api/admin/account-requests/{old_email}/unarchive", headers=auth(OPS))
check("the admin restores a request to its list", res.status_code == 200 and res.json()["request"]["archived"] is False
      and res.json()["request"]["state"] == "rejected", res.text)
check("it returns where it was, never to pending", old_email in ids("?state=rejected") and old_email not in ids("?state=pending"))
check("the restore is in the audit log", len(audit("admin.account_request.unarchived")) == 1)
check("restoring something not archived is refused", client.post(f"/api/admin/account-requests/{old_email}/unarchive", headers=auth(OPS)).status_code == 400
      and client.post(f"/api/admin/account-requests/{pending_name}/unarchive", headers=auth(OPS)).status_code == 400)
check("it can be archived again", client.post(f"/api/admin/account-requests/{old_email}/archive", headers=auth(OPS)).status_code == 200)

# ── the member's own view is what it always was ──
mine = client.get("/api/me/account-requests", headers=auth(ANN)).json()["requests"]
check("a member still sees their own requests, archived or not", {x["id"] for x in mine} == {old_name, pending_email, again})
check("and nothing about the admin's archive", all(not ({"archived", "archived_at", "archived_by", "previous", "resolved_by_name", "user_id"} & set(x)) for x in mine),
      json.dumps(mine[0]))
check("another member's are not theirs", not ({x["id"] for x in client.get("/api/me/account-requests", headers=auth(BEN)).json()["requests"]} & {old_name, pending_email, again, recovery, pending_name}))

# ── only the admin: a member, a second member, nobody, a bad token, a signed-out admin ──
unknown = client.get("/api/no-such-route-here", headers=auth(BEN))
snapshot = [dict(r) for r in S.db.execute("SELECT * FROM account_requests ORDER BY id")]
audit_rows = S.db.execute("SELECT COUNT(*) AS n FROM audit").fetchone()["n"]
GONE = S.create_session(ops)
client.post("/api/auth/logout", headers=auth(GONE))
calls = [("list", "GET", "/api/admin/account-requests"), ("list archived", "GET", "/api/admin/account-requests?archived=only"),
         ("search", "GET", "/api/admin/account-requests?state=pending&user=ann"),
         ("resolve a pending request", "POST", f"/api/admin/account-requests/{pending_name}/resolve"),
         ("archive their own pending request", "POST", f"/api/admin/account-requests/{again}/archive"),
         ("archive an archived request", "POST", f"/api/admin/account-requests/{old_name}/archive"),
         ("restore an archived request", "POST", f"/api/admin/account-requests/{old_name}/unarchive"),
         ("restore another archived request", "POST", f"/api/admin/account-requests/{lapsed}/unarchive")]
for who, headers in (("a member", auth(BEN)), ("the requester", auth(ANN)), ("nobody", {}), ("a bad token", auth("not-a-token")),
                     ("a signed-out admin session", auth(GONE))):
    for label, method, path in calls:
        r = client.request(method, path, headers=headers, json={"state": "approved"} if method == "POST" else None)
        check(f"{who} can't {label}: not found", r.status_code == 404 and r.content == unknown.content, f"{r.status_code} {r.text[:120]}")
check("none of those calls changed a request", [dict(r) for r in S.db.execute("SELECT * FROM account_requests ORDER BY id")] == snapshot)
check("or wrote to the audit log", S.db.execute("SELECT COUNT(*) AS n FROM audit").fetchone()["n"] == audit_rows)

# ── the admin's rate limit covers archiving ──
main.admin_limiter = RateLimiter(max_attempts=2, window_seconds=60.0)
codes = [client.post(f"/api/admin/account-requests/{old_name}/unarchive", headers=auth(OPS)).status_code,
         client.post(f"/api/admin/account-requests/{old_name}/archive", headers=auth(OPS)).status_code,
         client.post(f"/api/admin/account-requests/{old_name}/unarchive", headers=auth(OPS)).status_code]
check("archive and restore count against the admin's limit", codes == [200, 200, 429], str(codes))
roomy_limiter()

# ── retention: the queue is never trimmed; a request goes only with its account, and the audit log stays ──
total = S.db.execute("SELECT COUNT(*) AS n FROM account_requests").fetchone()["n"]
check("no route deletes a request", not any("DELETE" in getattr(r, "methods", ()) and "account-requests" in r.path
                                            for r in main.app.routes if hasattr(r, "path")))
check("every request made is still stored", total == len(EVERY) + 2, str(total))
logged = S.db.execute("SELECT COUNT(*) AS n FROM audit WHERE target = 'ben' OR actor = 'ben'").fetchone()["n"]
check("deleting an account removes its requests with it", client.delete("/api/admin/users/ben", headers=auth(OPS)).status_code == 200
      and S.db.execute("SELECT COUNT(*) AS n FROM account_requests WHERE user_id = ?", (ben,)).fetchone()["n"] == 0)
check("but what was done about them stays in the audit log",
      S.db.execute("SELECT COUNT(*) AS n FROM audit WHERE target = 'ben' OR actor = 'ben'").fetchone()["n"] >= logged
      and any(a["target"] == "ben" for a in audit("admin.account_request.archived"))
      and any(a["target"] == "ben" for a in audit("admin.account_request.rejected")))
check("other people's requests are untouched", {old_name, pending_email, again, recovery, pending_name} <= ids("?archived=include"))

print(f"=== test_account_request_archive: PASS ({len(PASSED)} checks) ===")
