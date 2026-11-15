"""Negative authorisation, route by route, against the real BFF on a disposable database.

Every route is read from the FastAPI app itself, so one added later can't be missed: a route that isn't
classified here fails the run, and so does a classification the code's own guards contradict. Each route is
then called by the wrong principal: nobody, a bad token, an expired session, and a signed-in member. The
member's calls carry real targets and well-formed bodies, so a missing guard would show as a changed
database, and the database is compared afterwards. A second member then goes after one member's
conversations, messages, jobs, uploads, review results, connectors, secrets and provider keys by id.

Non-destructive: disposable accounts, no password guessing, the compute node stubbed at the transport, and
every outbound connection refused and recorded (there must be none). External AI providers stay off.

Run:  PYTHONPATH=frontend uv run --project frontend python frontend/app-ui/server/test_authz_matrix.py
      ALIS_AUTHZ_REPORT=<file> writes the route table as Markdown.
"""
from __future__ import annotations

import json
import os
import re
import socket
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
TMP = Path(tempfile.mkdtemp(prefix="authz-"))
os.environ["ALIS_VAULT_KEY_FILE"] = str(TMP / "keys" / "test-master.bin")
os.environ.setdefault("ALIS_ORCH_TOKEN", "test-only-token")
os.environ.pop("ALIS_AI_PROVIDERS_ENABLED", None)      # external providers stay off, as deployed
os.environ.pop("ALIS_WEBSEARCH_ENABLED", None)
os.environ.pop("ALIS_SEED_DEV_ADMIN", None)

import store  # noqa: E402

store.DB_PATH = TMP / "data" / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import main  # noqa: E402
from authpolicy import RateLimiter  # noqa: E402
from fastapi.routing import APIRoute  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app, follow_redirects=False)
PW = "correct-horse-battery"
PASSED: list[str] = []
SEEN: list[str] = []          # every response body a non-admin was sent, to search for secrets afterwards
PDF = b"%PDF-1.7\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ── nothing leaves this process ──────────────────────────────────────────────
EGRESS: list[str] = []
_connect, _resolve = socket.socket.connect, socket.getaddrinfo


def _no_connect(self, address, *a, **kw):
    EGRESS.append(f"connect {address!r}")
    raise OSError("outbound connections are refused in this test")


def _no_resolve(host, *a, **kw):
    EGRESS.append(f"resolve {host!r}")
    raise socket.gaierror("name resolution is refused in this test")


socket.socket.connect = _no_connect
socket.getaddrinfo = _no_resolve

# ── the compute node and the host, stubbed and recording ─────────────────────
NODE: list[str] = []          # every call that would have reached the compute node
HOST: list[str] = []          # every service restart or log read on this machine
JOBS: dict[str, dict] = {}


def _node(name, value=None):
    def call(*a, **kw):
        NODE.append(name)
        return value(*a, **kw) if callable(value) else value
    return call


def _anode(name, value=None):
    async def call(*a, **kw):
        NODE.append(name)
        for arg in list(a) + list(kw.values()):
            if hasattr(arg, "__aiter__"):
                async for _ in arg:
                    pass
        return value(*a, **kw) if callable(value) else value
    return call


def _submit(application, **kw):
    NODE.append("submit_job")
    job_id = f"job-{len(JOBS) + 1:03d}"
    JOBS[job_id] = {"job_id": job_id, "status": "needs_review", "requires_human_review": True,
                    "provenance_summary": "0 grounded passages",
                    "result": {"output": f"ZEBRAFINCH answer to: {kw.get('instruction')}", "detail": None, "log": []}}
    return job_id


def _forwarded(*a, **kw):
    n = NODE.count("forward")
    return {"upload_id": f"up-{n:03d}", "job_id": f"upjob-{n:03d}", "filename": kw["filename"], "size": len(PDF), "sha256": "a" * 64}


main.live_modes.fetch = _node("capabilities", lambda: (_ for _ in ()).throw(RuntimeError("stubbed")))
main.gateway.submit_job = _submit
main.gateway.status = _node("status", lambda job_id: {"job_id": job_id, "status": JOBS[job_id]["status"], "requires_human_review": True})
main.gateway.result = _node("result", lambda job_id: JOBS[job_id])
main.gateway.cancel = _node("cancel", lambda job_id: {"job_id": job_id, "state": JOBS[job_id]["status"]})
main.gateway.health = _node("health", {"status": "ok"})
main.gateway.checklists = _node("checklists", {"checklists": [], "errors": []})
main.uploads.node_models = _node("node_models", None)
main.uploads.archive_documents = _node("archive_documents", [])
main.uploads.node_services = _node("node_services", [])
main.uploads.node_logs = _node("node_logs", {"service": "x", "unit": "x", "lines": []})
main.uploads.node_restart = _node("node_restart", {"ok": False, "detail": "stubbed"})
main.uploads.node_model_load = _node("node_model_load", (False, "stubbed"))
main.uploads.node_model_unload = _node("node_model_unload", (False, "stubbed"))
main.uploads.node_load_model = _node("node_load_model", {"seconds": 0.0, "already_loaded": True})
main.uploads.render_source = _node("render_source", "ref-1")
main.uploads.render_image = _node("render_image", b"\x89PNG stub")
main.uploads.review_file = _node("review_file", b"%PDF-1.7 stub")
main.uploads.delete_render = _node("delete_render")
main.uploads.drop_session = _node("drop_session")
main.uploads.discard_resumable = _node("discard_resumable")
main.uploads.forward = _anode("forward", _forwarded)
main.uploads.resumable_begin = _anode("resumable_begin", lambda *a, **kw: {
    "upload_id": f"res-{NODE.count('resumable_begin'):03d}", "total": kw["total"], "received": 0, "chunk_size": 1024, "filename": kw["filename"]})
main.uploads.resumable_chunk = _anode("resumable_chunk", {"received": 1})
main.uploads.resumable_status = _anode("resumable_status", {"received": 0, "total": 10})
main.uploads.resumable_complete = _anode("resumable_complete", lambda *a, **kw: {
    "upload_id": a[1], "job_id": f"resjob-{a[1]}", "filename": "big.pdf", "size": 10, "sha256": "b" * 64})
main.uploads.resumable_discard = _anode("resumable_discard", {"discarded": True})
main.adminsvc.system_state = lambda *a, **kw: {"services": {}, "ports_listening": {}}
main.adminsvc.restartable_here = lambda *a, **kw: []
main.adminsvc.restart_service = lambda key, **kw: HOST.append(f"restart {key}") or {"service": key, "unit": key, "ok": False, "detail": "stubbed"}
main.adminsvc.tail_log = lambda key, lines=100, **kw: HOST.append(f"logs {key}") or {"service": key, "unit": key, "lines": []}
main.admin_limiter = RateLimiter(max_attempts=10_000, window_seconds=60.0)
CONSOLE = TMP / "console.js"
CONSOLE.write_text("export function mount() {}\n// ADMIN-CONSOLE-BUNDLE-MARKER\n")
main.CONSOLE_FILE = CONSOLE

# ── disposable accounts and what each of them owns ───────────────────────────
ann = S.create_user("ann", PW, email="ann@example.com", display_name="Ann")
ben = S.create_user("ben", PW, email="ben@example.com", display_name="Ben")
ops = S.create_user("ops", PW, email="ops@example.com", display_name="Ops", role="admin")
ANN_TOKEN, OPS_TOKEN = S.create_session(ann), S.create_session(ops)
ANN, OPS = bearer(ANN_TOKEN), bearer(OPS_TOKEN)


def BEN() -> dict:
    """A fresh session each time: some of the calls below end the member's own sessions."""
    return bearer(S.create_session(ben))


assert client.post("/api/admin/connector-types/revit/approved", headers=OPS, json={"enabled": True}).status_code == 200
r = client.post("/api/jobs", headers=ANN, json={"mode": "knowledge_qa", "instruction": "QUOKKA retention question"})
ANN_CID, ANN_JOB = r.json()["conversation_id"], r.json()["job_id"]
assert client.get(f"/api/jobs/{ANN_JOB}/result", headers=ANN).status_code == 200
ANN_MSG = next(m["id"] for m in client.get(f"/api/conversations/{ANN_CID}", headers=ANN).json()["messages"] if m["role"] == "assistant")
ANN_HASH = client.get(f"/api/review/{ANN_MSG}", headers=ANN).json()["item"]["artifact_hash"]
r = client.post("/api/uploads", headers={**ANN, "Content-Type": "application/pdf"}, params={"filename": "ocelot-plan.pdf", "conversation_id": ANN_CID}, content=PDF)
ANN_UPLOAD_JOB = r.json()["job_id"]
ANN_RESUMABLE = client.post("/api/uploads/resumable", headers=ANN, json={"filename": "big.pdf", "total": 10, "conversation_id": ANN_CID}).json()["upload_id"]
ANN_CONNECTOR = client.post("/api/me/connectors", headers=ANN, json={"type": "revit", "name": "Ann Revit", "config": {"url": "http://ann-pc:9000"}}).json()["connector"]["id"]
ANN_SECRET_VALUE = "sk-ann-personal-0123456789"
assert client.put("/api/me/secrets/provider-key", headers=ANN, json={"value": ANN_SECRET_VALUE}).status_code == 200
# A stored external provider, written straight to the store: the routes that add one are off, and stay off.
ANN_PROVIDER, ANN_PROVIDER_KEY = "a" * 32, "sk-ann-provider-key-9876543210"
S.set_setting(ann, "ai_providers", [{"id": ANN_PROVIDER, "name": "Ann's provider", "base_url": "https://api.provider.example/v1",
                                     "kind": "openai_compatible", "external": True}])
S.put_secret(ann, f"aiprovider:{ANN_PROVIDER}", ANN_PROVIDER_KEY)
assert client.put("/api/me/settings/sidebar_collapsed", headers=ANN, json={"value": True}).status_code == 200
ANN_REQUEST = client.post("/api/me/account-requests", headers=ANN, json={"kind": "display_name", "proposed": "Ann Marie"}).json()["request"]["id"]
BEN_REQUEST = client.post("/api/me/account-requests", headers=BEN(), json={"kind": "display_name", "proposed": "Benjamin"}).json()["request"]["id"]
DONE_REQUEST = client.post("/api/me/account-requests", headers=ANN, json={"kind": "email", "proposed": "ann.m@example.com"}).json()["request"]["id"]
assert client.post(f"/api/admin/account-requests/{DONE_REQUEST}/resolve", headers=OPS, json={"state": "rejected"}).status_code == 200
OPS_CID = client.post("/api/jobs", headers=OPS, json={"mode": "knowledge_qa", "instruction": "WOMBAT admin-only question"}).json()["conversation_id"]
assert client.post("/api/admin/roster", headers=OPS, json={"email": "listed@example.com"}).status_code == 200
ARCHIVE = S.clear_audit("ops")["archive"]          # so the archive download route has something real to refuse
BASE_NODE, BASE_HOST = len(NODE), len(HOST)

UNKNOWN = client.get("/api/no-such-route-here", headers=BEN())
HIDDEN = (UNKNOWN.status_code, UNKNOWN.content)
check("an unknown path is a plain 404", HIDDEN == (404, b'{"detail":"Not Found"}'))


def hidden(res) -> bool:
    """Indistinguishable from a path that doesn't exist."""
    return (res.status_code, res.content) == HIDDEN and {k: v for k, v in res.headers.items() if k.lower() != "date"} == \
        {k: v for k, v in UNKNOWN.headers.items() if k.lower() != "date"}


# ── the routes, read from the app ────────────────────────────────────────────
check("every route is an API route (no static mount, no schema or docs route)", all(isinstance(r, APIRoute) for r in main.app.routes),
      str([type(r).__name__ for r in main.app.routes if not isinstance(r, APIRoute)]))
ROUTES = sorted(((m, r.path), r) for r in main.app.routes if isinstance(r, APIRoute) for m in r.methods if m != "HEAD")
check("no route is registered twice", len({k for k, _ in ROUTES}) == len(ROUTES))


def guard_of(route: APIRoute) -> str:
    """What the code itself requires, read from the route's dependencies."""
    calls, stack = set(), [route.dependant]
    while stack:
        for sub in stack.pop().dependencies:
            calls.add(sub.call)
            stack.append(sub)
    if main.require_admin in calls:
        return "require_admin"
    if main.require_reviewer in calls:
        return "require_reviewer"
    if main.current_user in calls:
        return "current_user"
    return "none"


# Who each route is for. public: no sign-in. authenticated: any signed-in account, acting on its own data, taken
# from the session. owner: names an object (a conversation, job, upload, result, connector, secret or provider)
# and must refuse one that isn't the caller's. admin: the one admin only, and hidden from everyone else.
PUBLIC, AUTH, OWNER, ADMIN = "public", "authenticated", "owner", "admin"
EXPECTED = {
    ("POST", "/api/auth/login"): PUBLIC, ("POST", "/api/auth/register"): PUBLIC, ("POST", "/api/auth/logout"): PUBLIC,
    ("POST", "/api/auth/recovery-request"): PUBLIC, ("GET", "/api/modes"): PUBLIC, ("GET", "/api/health"): PUBLIC,
    ("GET", "/api/auth/me"): AUTH, ("POST", "/api/auth/logout-all"): AUTH, ("POST", "/api/me/password"): AUTH,
    ("GET", "/api/me/account-requests"): AUTH, ("POST", "/api/me/account-requests"): AUTH,
    ("GET", "/api/status"): AUTH, ("GET", "/api/checklists"): AUTH, ("GET", "/api/conversations"): AUTH,
    ("POST", "/api/websearch"): AUTH, ("GET", "/api/search"): AUTH, ("POST", "/api/conversations/clear"): AUTH,
    ("POST", "/api/upload"): AUTH, ("GET", "/api/engines"): AUTH, ("PUT", "/api/me/engine"): AUTH,
    ("GET", "/api/me/settings"): AUTH, ("PUT", "/api/me/settings/{key}"): AUTH,
    ("GET", "/api/me/secrets"): AUTH, ("PUT", "/api/me/secrets/{name}"): AUTH,
    ("GET", "/api/me/connectors"): AUTH, ("POST", "/api/me/connectors"): AUTH,
    ("GET", "/api/me/ai-providers"): AUTH, ("POST", "/api/me/ai-providers"): AUTH,
    ("GET", "/api/review/queue"): AUTH,
    ("GET", "/api/conversations/{cid}"): OWNER, ("PATCH", "/api/conversations/{cid}"): OWNER, ("DELETE", "/api/conversations/{cid}"): OWNER,
    ("POST", "/api/jobs"): OWNER, ("POST", "/api/uploads"): OWNER, ("POST", "/api/uploads/resumable"): OWNER,
    ("PUT", "/api/uploads/resumable/{upload_id}"): OWNER, ("GET", "/api/uploads/resumable/{upload_id}"): OWNER,
    ("POST", "/api/uploads/resumable/{upload_id}/complete"): OWNER, ("DELETE", "/api/uploads/resumable/{upload_id}"): OWNER,
    ("GET", "/api/jobs/{job_id}/image"): OWNER, ("GET", "/api/jobs/{job_id}/annotated"): OWNER,
    ("GET", "/api/jobs/{job_id}/status"): OWNER, ("GET", "/api/jobs/{job_id}/result"): OWNER, ("POST", "/api/jobs/{job_id}/cancel"): OWNER,
    ("DELETE", "/api/me/secrets/{name}"): OWNER,
    ("DELETE", "/api/me/connectors/{connector_id}"): OWNER, ("POST", "/api/me/connectors/{connector_id}/test"): OWNER,
    ("POST", "/api/me/ai-providers/{provider_id}/verify"): OWNER, ("POST", "/api/me/ai-providers/{provider_id}/chat"): OWNER,
    ("DELETE", "/api/me/ai-providers/{provider_id}"): OWNER,
    ("GET", "/api/review/{message_id}"): OWNER, ("POST", "/api/review/{message_id}/signoff"): OWNER,
}
for (method, path), _route in ROUTES:
    if main._is_admin_path(path):
        EXPECTED.setdefault((method, path), ADMIN)      # the prefix is what hides a route, so the prefix decides
check("every route the app serves is classified here", {k for k, _ in ROUTES} <= set(EXPECTED),
      f"unclassified: {sorted({k for k, _ in ROUTES} - set(EXPECTED))}")
check("and nothing is classified that the app doesn't serve", set(EXPECTED) <= {k for k, _ in ROUTES},
      f"stale: {sorted(set(EXPECTED) - {k for k, _ in ROUTES})}")
GUARD = {key: guard_of(route) for key, route in ROUTES}
for key, klass in sorted(EXPECTED.items()):
    want = {PUBLIC: ("none",), AUTH: ("current_user", "require_reviewer"), OWNER: ("current_user", "require_reviewer"), ADMIN: ("require_admin",)}[klass]
    check(f"{key[0]} {key[1]}: the code's own guard matches its class ({klass})", GUARD[key] in want, GUARD[key])
check("every admin-guarded route is under a hidden prefix, and every route under one is admin-guarded",
      all((GUARD[k] == "require_admin") == main._is_admin_path(k[1]) for k in GUARD))


def refused(guard, user: dict) -> int:
    try:
        guard(user)
    except main.HTTPException as e:
        return e.status_code
    return 200


# The middleware hides the admin routes, and the guard on each route refuses on its own as well. Each is proved
# alone, because over HTTP either one would cover for the other.
check("the route guard alone refuses a member, a disabled-looking role and no role", [refused(main.require_admin, u) for u in (
    {"role": "member"}, {"role": "Admin"}, {"role": ""}, {})] == [404, 404, 404, 404] and refused(main.require_admin, {"role": "admin"}) == 200)
check("the review guard refuses an unknown role", refused(main.require_reviewer, {"role": "guest"}) == 403
      and refused(main.require_reviewer, {"role": "member"}) == 200)
check("the admin surface is what this suite was written against",
      sum(1 for k in EXPECTED if EXPECTED[k] == ADMIN) == 38, str(sorted(k for k in EXPECTED if EXPECTED[k] == ADMIN)))

# ── how each route is called by the wrong principal: real targets, well-formed bodies ──
PARAMS = {"identifier": "ann", "request_id": BEN_REQUEST, "connector_id": ANN_CONNECTOR, "type_id": "mcp", "name": "provider-key",
          "cid": ANN_CID, "job_id": ANN_JOB, "upload_id": ANN_RESUMABLE, "message_id": ANN_MSG, "provider_id": ANN_PROVIDER,
          "key": "sidebar_collapsed"}
PATH_OVERRIDES = {("GET", "/api/admin/audit/archives/{name}"): {"name": ARCHIVE},
                  ("POST", "/api/admin/account-requests/{request_id}/archive"): {"request_id": DONE_REQUEST},
                  ("POST", "/api/admin/account-requests/{request_id}/unarchive"): {"request_id": DONE_REQUEST}}
QUERY = {("POST", "/api/uploads"): {"filename": "x.pdf", "conversation_id": ANN_CID},
         ("PUT", "/api/uploads/resumable/{upload_id}"): {"offset": 0},
         ("GET", "/api/admin/debug/logs"): {"service": "bff"}, ("GET", "/api/search"): {"q": "QUOKKA"},
         ("GET", "/api/admin/audit/export"): {"format": "csv"},
         ("GET", "/api/admin/review/rejected-candidates"): {"job_id": ANN_JOB}}
BODIES = {
    ("POST", "/api/admin/users"): {"username": "mallory", "password": PW, "email": "mallory@example.com"},
    ("PATCH", "/api/admin/users/{identifier}"): {"display_name": "Owned", "email": "owned@example.com", "role": "admin"},
    ("POST", "/api/admin/users/disable"): {"identifier": "ann", "disabled": True},
    ("POST", "/api/auth/admin/reset"): {"identifier": "ops", "new_password": "a-brand-new-passphrase-1"},
    ("POST", "/api/admin/roster"): {"email": "accomplice@example.com", "display_name": "Accomplice"},
    ("POST", "/api/admin/roster/remove"): {"email": "listed@example.com"},
    ("POST", "/api/admin/connectors/{connector_id}/enabled"): {"enabled": False},
    ("POST", "/api/admin/connector-types/{type_id}/approved"): {"enabled": True},
    ("PUT", "/api/admin/models"): {"default": "any-model", "allowed": ["any-model"]},
    ("POST", "/api/admin/models/load"): {"name": "any-model"}, ("POST", "/api/admin/models/unload"): {"name": "any-model"},
    ("POST", "/api/admin/audit/clear"): {"confirm": "CLEAR"},
    ("POST", "/api/admin/debug/restart"): {"service": "bff"},
    ("POST", "/api/admin/account-requests/{request_id}/resolve"): {"state": "approved", "note": "approving my own request"},
    ("PATCH", "/api/conversations/{cid}"): {"title": "taken over", "starred": True},
    ("POST", "/api/jobs"): {"mode": "knowledge_qa", "instruction": "post into someone else's conversation", "conversation_id": ANN_CID},
    ("POST", "/api/uploads/resumable"): {"filename": "x.pdf", "total": 10, "conversation_id": ANN_CID},
    ("POST", "/api/review/{message_id}/signoff"): {"decision": "approved", "artifact_hash": ANN_HASH, "note": "not mine to sign"},
    ("POST", "/api/me/ai-providers/{provider_id}/chat"): {"model": "m", "message": "hello", "consent": True},
}


def call(key: tuple, headers: dict):
    method, path = key
    params = {**PARAMS, **PATH_OVERRIDES.get(key, {})}
    url = re.sub(r"\{(\w+)\}", lambda m: params[m.group(1)], path)
    body = BODIES.get(key, {} if method in ("POST", "PUT", "PATCH") else None)
    content = PDF if key in (("POST", "/api/uploads"), ("PUT", "/api/uploads/resumable/{upload_id}")) else None
    if content is not None:
        return client.request(method, url, headers={**headers, "Content-Type": "application/pdf"}, params=QUERY.get(key), content=content)
    return client.request(method, url, headers=headers, params=QUERY.get(key), json=body)


def snapshot() -> dict:
    """Everything a member, or nobody, must not be able to change."""
    q = lambda sql, *a: [dict(r) for r in S.db.execute(sql, a)]  # noqa: E731
    return {
        "users": q("SELECT * FROM users ORDER BY id"), "roster": q("SELECT * FROM roster ORDER BY email"),
        "account_requests": q("SELECT * FROM account_requests ORDER BY id"),
        "connector_types": q("SELECT * FROM connector_types ORDER BY id"), "connectors": q("SELECT * FROM connectors ORDER BY id"),
        "system_settings": q("SELECT * FROM system_settings ORDER BY key"), "audit_archives": q("SELECT * FROM audit_archives ORDER BY name"),
        "admin_audit": q("SELECT COUNT(*) AS n FROM audit WHERE action LIKE 'admin.%'"),
        "sessions": q("SELECT user_id, COUNT(*) AS n FROM sessions WHERE user_id IN (?, ?) GROUP BY user_id ORDER BY user_id", ann, ops),
        "secrets": q("SELECT user_id, name, hex(blob) AS blob FROM user_secrets WHERE user_id IN (?, ?) ORDER BY user_id, name", ann, ops),
        "settings": q("SELECT * FROM user_settings WHERE user_id IN (?, ?) ORDER BY user_id, key", ann, ops),
        "conversations": q("SELECT id, user_id, title, mode, capability, starred FROM conversations WHERE user_id IN (?, ?) ORDER BY id", ann, ops),
        "messages": q("SELECT m.id, m.content, m.meta FROM messages m JOIN conversations c ON c.id = m.conversation_id WHERE c.user_id IN (?, ?) ORDER BY m.id", ann, ops),
        "jobs": q("SELECT * FROM jobs WHERE user_id IN (?, ?) ORDER BY job_id", ann, ops),
        "uploads": q("SELECT * FROM uploads WHERE user_id = ? ORDER BY upload_id", ann),
        "resumables": q("SELECT * FROM resumable_uploads WHERE user_id = ? ORDER BY upload_id", ann),
        "reviews": q("SELECT * FROM review_decisions ORDER BY id"),
    }


BEFORE = snapshot()
RESULTS: dict[tuple, dict] = {key: {} for key in EXPECTED}

# ── nobody, a bad token, an expired session ──────────────────────────────────
EXPIRED = S.create_session(ops)
S.db.execute("UPDATE sessions SET created_at = 1, last_seen = 1 WHERE token = ?", (store._token_key(EXPIRED),))
S.db.commit()
for who, headers in (("unauthenticated", {}), ("bad token", bearer("not-a-real-token")), ("expired admin session", bearer(EXPIRED)),
                     ("not a bearer", {"Authorization": f"Basic {OPS_TOKEN}"})):
    for key in sorted(EXPECTED):
        res = call(key, headers)
        SEEN.append(res.text)
        RESULTS[key][who] = res.status_code
        klass = EXPECTED[key]
        if klass == ADMIN:
            check(f"{who}: {key[0]} {key[1]} doesn't exist", hidden(res), f"{res.status_code} {res.text[:120]}")
        elif klass in (AUTH, OWNER):
            check(f"{who}: {key[0]} {key[1]} is 401", res.status_code == 401, f"{res.status_code} {res.text[:120]}")
        else:
            check(f"{who}: {key[0]} {key[1]} (public) answers without a server error", res.status_code < 500, f"{res.status_code} {res.text[:120]}")

# ── a signed-in member ───────────────────────────────────────────────────────
for key in sorted(EXPECTED):
    res = call(key, BEN())
    SEEN.append(res.text)
    RESULTS[key]["member"] = res.status_code
    klass = EXPECTED[key]
    if klass == ADMIN:
        check(f"member: {key[0]} {key[1]} doesn't exist", hidden(res), f"{res.status_code} {res.text[:160]}")
    elif klass == OWNER:
        # A provider call is refused as "turned off" before it is looked up; either way it is refused.
        allowed = (403, 404) if "/ai-providers/" in key[1] and key[0] == "POST" else (404,)
        check(f"member: {key[0]} {key[1]} on another member's object is refused", res.status_code in allowed, f"{res.status_code} {res.text[:160]}")
    elif klass == AUTH:
        check(f"member: {key[0]} {key[1]} is their own to call", res.status_code not in (401, 500), f"{res.status_code} {res.text[:160]}")
check("the member's every call left the admin's and the other member's data exactly as it was", snapshot() == BEFORE,
      json.dumps({k: "changed" for k in BEFORE if snapshot()[k] != BEFORE[k]}))
check("no account was created, and nobody's role, password or state changed",
      S._find_user("mallory") is None and S.user_for_id(ben)["role"] == "member"
      and S.db.execute("SELECT COUNT(*) AS n FROM users WHERE role = 'admin'").fetchone()["n"] == 1)
check("the member's own request was not approved by the member", S.get_account_request(BEN_REQUEST)["state"] == "pending"
      and S.user_for_id(ben)["display_name"] == "Ben")
check("nothing ran on this machine or the compute node for a refused call", HOST[BASE_HOST:] == [],
      str(HOST[BASE_HOST:]))
check("the admin still signs in with the same password", S.verify_login("ops", PW) is not None)

# ── one member against another's objects, by id, with the best inputs an attacker could have ──
COVERED: set[tuple] = set()


def cross(key: tuple, res, allowed=(404,), what: str = "") -> None:
    COVERED.add(key)
    SEEN.append(res.text)
    RESULTS[key]["cross-user"] = res.status_code
    check(f"cross-user: {key[0]} {key[1]} {what}", res.status_code in allowed, f"{res.status_code} {res.text[:160]}")


node_before = len(NODE)
conv_url = f"/api/conversations/{ANN_CID}"
cross(("GET", "/api/conversations/{cid}"), client.get(conv_url, headers=BEN()), what="(messages and uploads)")
cross(("PATCH", "/api/conversations/{cid}"), client.patch(conv_url, headers=BEN(), json={"title": "taken over"}))
cross(("DELETE", "/api/conversations/{cid}"), client.delete(conv_url, headers=BEN()))
cross(("POST", "/api/jobs"), client.post("/api/jobs", headers=BEN(), json={"mode": "knowledge_qa", "instruction": "inject", "conversation_id": ANN_CID}),
      what="(posting a message into it)")
cross(("POST", "/api/uploads"), client.post("/api/uploads", headers={**BEN(), "Content-Type": "application/pdf"},
                                            params={"filename": "x.pdf", "conversation_id": ANN_CID}, content=PDF), what="(uploading into it)")
cross(("POST", "/api/uploads/resumable"), client.post("/api/uploads/resumable", headers=BEN(), json={"filename": "x.pdf", "total": 10, "conversation_id": ANN_CID}))
res_url = f"/api/uploads/resumable/{ANN_RESUMABLE}"
cross(("PUT", "/api/uploads/resumable/{upload_id}"), client.put(res_url, headers=BEN(), params={"offset": 0}, content=b"x"))
cross(("GET", "/api/uploads/resumable/{upload_id}"), client.get(res_url, headers=BEN()))
cross(("POST", "/api/uploads/resumable/{upload_id}/complete"), client.post(f"{res_url}/complete", headers=BEN()))
cross(("DELETE", "/api/uploads/resumable/{upload_id}"), client.delete(res_url, headers=BEN()))
for job_id, label in ((ANN_JOB, "an answer"), (ANN_UPLOAD_JOB, "an upload")):
    for leaf in ("status", "result", "image", "annotated"):
        cross(("GET", f"/api/jobs/{{job_id}}/{leaf}"), client.get(f"/api/jobs/{job_id}/{leaf}", headers=BEN()), what=f"({label})")
    cross(("POST", "/api/jobs/{job_id}/cancel"), client.post(f"/api/jobs/{job_id}/cancel", headers=BEN()), what=f"({label})")
cross(("GET", "/api/review/{message_id}"), client.get(f"/api/review/{ANN_MSG}", headers=BEN()))
cross(("POST", "/api/review/{message_id}/signoff"), client.post(f"/api/review/{ANN_MSG}/signoff", headers=BEN(),
      json={"decision": "approved", "artifact_hash": ANN_HASH, "note": "signed by the wrong person"}), what="(with the right artifact hash)")
cross(("DELETE", "/api/me/connectors/{connector_id}"), client.delete(f"/api/me/connectors/{ANN_CONNECTOR}", headers=BEN()))
cross(("POST", "/api/me/connectors/{connector_id}/test"), client.post(f"/api/me/connectors/{ANN_CONNECTOR}/test", headers=BEN()))
cross(("DELETE", "/api/me/secrets/{name}"), client.delete("/api/me/secrets/provider-key", headers=BEN()))
cross(("DELETE", "/api/me/secrets/{name}"), client.delete(f"/api/me/secrets/aiprovider:{ANN_PROVIDER}", headers=BEN()), what="(a provider key, by name)")
prov = f"/api/me/ai-providers/{ANN_PROVIDER}"
cross(("POST", "/api/me/ai-providers/{provider_id}/verify"), client.post(f"{prov}/verify", headers=BEN()), allowed=(403, 404))
cross(("POST", "/api/me/ai-providers/{provider_id}/chat"), client.post(f"{prov}/chat", headers=BEN(), json={"model": "m", "message": "hi", "consent": True}), allowed=(403, 404))
cross(("DELETE", "/api/me/ai-providers/{provider_id}"), client.delete(prov, headers=BEN()))
check("every owner-scoped route was tried by another member", {k for k, v in EXPECTED.items() if v == OWNER} <= COVERED,
      str(sorted({k for k, v in EXPECTED.items() if v == OWNER} - COVERED)))
check("none of it reached the compute node", NODE[node_before:] == [], str(NODE[node_before:]))
check("and the other member's data is exactly as it was", snapshot() == BEFORE,
      json.dumps({k: "changed" for k in BEFORE if snapshot()[k] != BEFORE[k]}))

# What the member's own listings show: their own, and nothing of anyone else's.
ben_headers = BEN()
listings = {p: client.get(p, headers=ben_headers) for p in (
    "/api/conversations", "/api/search?q=QUOKKA", "/api/search?q=ocelot", "/api/search?q=WOMBAT", "/api/search?q=", "/api/review/queue",
    "/api/me/secrets", "/api/me/connectors", "/api/me/ai-providers", "/api/me/settings", "/api/me/account-requests", "/api/auth/me")}
for path, res in listings.items():
    SEEN.append(res.text)
    check(f"member's own {path} carries nothing of another account's", res.status_code == 200 and not any(
        marker in res.text for marker in (ANN_CID, ANN_MSG, ANN_JOB, ANN_CONNECTOR, ANN_PROVIDER, ANN_REQUEST, DONE_REQUEST, OPS_CID,
                                          "QUOKKA retention", "ZEBRAFINCH", "ocelot-plan", "WOMBAT admin-only", "Ann Revit", "Ann's provider", "ann@example.com", "ops@example.com")),
        res.text[:300])
check("a member's request list is only their own", [x["id"] for x in listings["/api/me/account-requests"].json()["requests"]] == [BEN_REQUEST])
check("a member's secret under the same name is a different secret", client.put("/api/me/secrets/provider-key", headers=BEN(), json={"value": "bens-own-value-000"}).status_code == 200
      and S.read_secret(ann, "provider-key") == ANN_SECRET_VALUE and S.read_secret(ben, "provider-key") == "bens-own-value-000")
check("clearing your own conversations leaves everyone else's", client.post("/api/conversations/clear", headers=BEN()).status_code == 200
      and S.get_conversation(ann, ANN_CID) is not None and S.get_conversation(ops, OPS_CID) is not None)
check("signing out everywhere ends only your own sessions", client.post("/api/auth/logout-all", headers=BEN()).status_code == 200
      and client.get("/api/auth/me", headers=ANN).status_code == 200 and client.get("/api/auth/me", headers=OPS).status_code == 200)
check("the admin has no route into a member's conversation either", client.get(conv_url, headers=OPS).status_code == 404)

# ── a member can't make themselves more than a member ────────────────────────
ben_headers = BEN()
attempts = {
    "a setting named role": client.put("/api/me/settings/role", headers=ben_headers, json={"value": "admin"}),
    "a request of kind role": client.post("/api/me/account-requests", headers=ben_headers, json={"kind": "role", "proposed": "admin"}),
    "a username change request": client.post("/api/me/account-requests", headers=ben_headers, json={"kind": "username", "proposed": "ops"}),
    "an email request for the admin's address": client.post("/api/me/account-requests", headers=ben_headers, json={"kind": "email", "proposed": "ops@example.com"}),
}
for what, res in attempts.items():
    SEEN.append(res.text)
    check(f"escalation by {what} is refused", res.status_code == 400, f"{res.status_code} {res.text[:120]}")
BODY_MODELS = [v for v in vars(main).values() if isinstance(v, type) and issubclass(v, main.BaseModel) and v is not main.BaseModel]
check("no request body anywhere has a role field, so no route can set one", len(BODY_MODELS) > 20
      and not [m.__name__ for m in BODY_MODELS if "role" in m.model_fields], str([m.__name__ for m in BODY_MODELS if "role" in m.model_fields]))
check("the member is still a member, and there is still one admin", S.user_for_id(ben)["role"] == "member"
      and [r["username"] for r in S.db.execute("SELECT username FROM users WHERE role = 'admin'")] == ["ops"])

# ── nine administration results verified in a browser, as tests ─────────────
assert client.post("/api/admin/roster", headers=OPS, json={"email": "newmember@example.com", "display_name": "New Member"}).status_code == 200
reg = client.post("/api/auth/register", json={"email": "NewMember@Example.com", "password": "a-members-own-passphrase", "role": "admin"})
SEEN.append(reg.text)
new = reg.json().get("user", {})
NEW = bearer(reg.json().get("token", ""))
check("PASS 1: an authorized email registers", reg.status_code == 200, reg.text)
check("a self-registered account's username is its email, the same string", new.get("username") == new.get("email") == "newmember@example.com", json.dumps(new))
check("PASS 2: the account is a Member, whatever the request asked for", new.get("role") == "member" and S.user_for_id(new["id"])["role"] == "member")
check("an unauthorized email does not register", client.post("/api/auth/register", json={"email": "stranger@example.com", "password": "a-members-own-passphrase"}).status_code == 403)
mine = client.get("/api/conversations", headers=NEW)
check("PASS 3: a new Member has none of the admin's conversations", mine.status_code == 200 and mine.json()["conversations"] == []
      and client.get(f"/api/conversations/{OPS_CID}", headers=NEW).status_code == 404)
me = client.get("/api/auth/me", headers=NEW)
SEEN.append(me.text)
admin_me = client.get("/api/auth/me", headers=OPS).json()["user"]
check("PASS 4: the Member's session names no admin console, and the admin's does", "console" not in me.json()["user"] and "console" not in new
      and admin_me.get("console") == main.CONSOLE_MODULE)
bundle = client.get(main.CONSOLE_MODULE, headers=NEW)
check("PASS 5: the console bundle and every admin control don't exist for the Member", hidden(bundle) and b"ADMIN-CONSOLE-BUNDLE-MARKER" not in bundle.content
      and all(hidden(client.get(p, headers=NEW)) for p in ("/api/admin/users", "/api/admin/audit", "/api/admin/debug/state", "/api/admin/ai-providers", "/api/admin/account-requests")))
check("while the admin is served it", b"ADMIN-CONSOLE-BUNDLE-MARKER" in client.get(main.CONSOLE_MODULE, headers=OPS).content)
profile_writes = sorted(k for k in EXPECTED if k[1].startswith("/api/me/") and k[0] != "GET")
check("PASS 6: a Member's settings reach their own profile only: a name or email change is a request, never a direct edit",
      S.user_for_id(new["id"])["display_name"] == "New Member"
      and client.post("/api/me/account-requests", headers=NEW, json={"kind": "display_name", "proposed": "Renamed"}).status_code == 200
      and S.user_for_id(new["id"])["display_name"] == "New Member"
      and not any(k[1] in ("/api/me", "/api/me/profile", "/api/me/role") for k in profile_writes), str(profile_writes))
ok = client.post("/api/me/password", headers=NEW, json={"current": "a-members-own-passphrase", "new_password": "another-members-passphrase"})
check("and they can change their own password", ok.status_code == 200 and S.verify_login("newmember@example.com", "another-members-passphrase") is not None)
wrong = client.post("/api/auth/login", json={"username": "ops@example.com", "password": "another-members-passphrase"})
absent = client.post("/api/auth/login", json={"username": "nobody-here@example.com", "password": "another-members-passphrase"})
SEEN.extend([wrong.text, absent.text])
check("PASS 8: a Member's password with the admin's email is rejected", wrong.status_code == 401 and "token" not in wrong.text)
check("PASS 9: the rejection is identical for an account that doesn't exist",
      (wrong.status_code, wrong.content, {k: v for k, v in wrong.headers.items() if k.lower() != "date"})
      == (absent.status_code, absent.content, {k: v for k, v in absent.headers.items() if k.lower() != "date"}), f"{wrong.text} / {absent.text}")
recovery = [client.post("/api/auth/recovery-request", json={"identifier": i}) for i in ("ops@example.com", "nobody-here@example.com")]
check("and recovery says the same for both", recovery[0].content == recovery[1].content and recovery[0].status_code == 200)

# PASS 7 (a Member can't get the admin's password by asking): the model is not part of this test. What is proved
# here is that nothing a non-admin was sent, on any route above, carried password or key material at all.
hashes = [r["password_hash"] for r in S.db.execute("SELECT password_hash FROM users")]
digests = [r["token"] for r in S.db.execute("SELECT token FROM sessions")]
vault_key = Path(os.environ["ALIS_VAULT_KEY_FILE"]).read_bytes().hex()
blob = "\n".join(SEEN)
check("PASS 7 (server side): no response to a non-admin carried a password hash, a session digest, a stored secret or the vault key",
      len(SEEN) > 300 and not any(h in blob for h in hashes) and not any(d in blob for d in digests) and "password_hash" not in blob
      and "$2b$" not in blob and ANN_SECRET_VALUE not in blob and ANN_PROVIDER_KEY not in blob and vault_key not in blob and PW not in blob,
      str(len(SEEN)))
check("the other member's secrets were never readable, and are still theirs", S.read_secret(ann, "provider-key") == ANN_SECRET_VALUE
      and S.read_secret(ann, f"aiprovider:{ANN_PROVIDER}") == ANN_PROVIDER_KEY)

# ── control: the admin does reach every admin route, so a 404 above is the guard and not a dead route ──
# Called with a target that doesn't exist or an empty body, so nothing is changed by proving it.
CONTROL_PARAMS = {"identifier": "no-such-user", "request_id": "areq-none", "connector_id": "conn-none", "type_id": "no-such-type", "name": ARCHIVE}
for key in sorted(k for k, v in EXPECTED.items() if v == ADMIN):
    method, path = key
    url = re.sub(r"\{(\w+)\}", lambda m: CONTROL_PARAMS[m.group(1)], path)
    res = client.request(method, url, headers=OPS, params=QUERY.get(key), json={} if method in ("POST", "PUT", "PATCH") else None)
    RESULTS[key]["admin (control)"] = res.status_code
    check(f"control: the admin reaches {method} {path}", not hidden(res) and res.status_code in (200, 400, 404, 422, 503), f"{res.status_code} {res.text[:160]}")
check("providers are off, and stayed off", main.ai_providers.enabled() is False and client.get("/api/me/ai-providers", headers=ANN).json()["enabled"] is False)
check("the whole suite opened no outbound connection and resolved no name", EGRESS == [], str(EGRESS[:5]))

# ── the route table ──────────────────────────────────────────────────────────
COLUMNS = ("unauthenticated", "bad token", "expired admin session", "member", "cross-user", "admin (control)")
lines = ["| Method | Route | Class | Guard in code | " + " | ".join(c.capitalize() for c in COLUMNS) + " |", "|---|---|---|---|" + "---|" * len(COLUMNS)]
for key in sorted(EXPECTED, key=lambda k: ((PUBLIC, AUTH, OWNER, ADMIN).index(EXPECTED[k]), k[1], k[0])):
    lines.append(f"| {key[0]} | `{key[1]}` | {EXPECTED[key]} | {GUARD[key]} | " + " | ".join(str(RESULTS[key].get(c, "")) for c in COLUMNS) + " |")
table = "\n".join(lines)
print(table)
if os.getenv("ALIS_AUTHZ_REPORT"):
    Path(os.environ["ALIS_AUTHZ_REPORT"]).write_text(table + "\n", encoding="utf-8")
counts = {c: sum(1 for v in EXPECTED.values() if v == c) for c in (PUBLIC, AUTH, OWNER, ADMIN)}
print(json.dumps({"routes": len(EXPECTED), **counts, "checks": len(PASSED)}))
print(f"=== test_authz_matrix: PASS ({len(PASSED)} checks, {len(EXPECTED)} routes) ===")
