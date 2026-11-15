"""ALIS UI API — the bespoke front-end's backend-for-frontend (BFF).

A thin service the React app talks to (same-origin in dev via Vite proxy), so the
browser never has to cross-origin the orchestrator. Responsibilities:
  * Self-owned auth (username OR email + bcrypt; a development account is opt-in through ALIS_SEED_DEV_ADMIN).
  * Per-user conversation history (SQLite, via store.Store).
  * Job submission to the real orchestrator, reusing the proven Gateway contract.
  * Streaming document uploads through to the orchestrator, adding the service token (uploads.py).

It deliberately reuses the existing `gateway/` + `schemas/` so the UI speaks the
same Job envelope the platform already speaks. Orchestrator URL is config-driven
(env ALIS_ORCH_URL, default http://localhost:8200; the orchestrator's LAN
endpoint at deploy).

Run:  app-ui/server/run.sh   (uvicorn on :8250)
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Optional

# Make the frontend tree importable (gateway / schemas), regardless of cwd.
ROOT = Path(__file__).resolve().parents[2]  # ~/alis-frontend
sys.path.insert(0, str(ROOT))

import logging
import re
import shutil

import csv
from datetime import datetime
import io
import json
import sqlite3
import time
from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from gateway.gateway import Gateway, RemoteOrchestratorClient  # noqa: E402

import uuid  # noqa: E402

import adminsvc  # noqa: E402
import ai_providers  # noqa: E402
import uploads  # noqa: E402
from authpolicy import RateLimiter, WeakPassword, validate_password  # noqa: E402
import store as store_module  # noqa: E402
from modes import LiveModes  # noqa: E402
from reports import (bounded_text, is_compliance_report, is_extraction, is_render_job, render_compliance_report, render_extraction,
                     render_refinement)  # noqa: E402
from store import ADMIN_ROLE, RegistrationError, ReviewError, Store, UserError  # noqa: E402

# MCCLEAN_ORCH_URL is retained for the already-installed WSL2 service; new deployments use ALIS_ORCH_URL.
ORCH_URL = os.getenv("ALIS_ORCH_URL") or os.getenv("MCCLEAN_ORCH_URL", "http://localhost:8200")
# Where uploaded files land so the orchestrator/parser (same machine) can read
# them. The Job carries the absolute path in input.files. Config-driven.
INCOMING_DIR = Path(os.getenv("ALIS_INCOMING") or os.getenv(
    "MCCLEAN_INCOMING", str(Path.home() / "alis-orchestrator" / "data" / "incoming")))

log = logging.getLogger("uvicorn.error")
# No schema routes: they would list every route to anyone who asked.
app = FastAPI(title="ALIS UI API", version="0.1.0", docs_url=None, redoc_url=None, openapi_url=None)
store = Store()

MAX_RENDER_SOURCE_BYTES = 64 * 1024 * 1024
ADMIN_PATHS = ("/api/admin", "/api/auth/admin")
CONSOLE_MODULE = "/api/admin/ui/console.js"
CONSOLE_FILE = Path(__file__).resolve().parents[1] / "dist-admin" / "console.js"


def _is_admin_path(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in ADMIN_PATHS)


def _not_found() -> JSONResponse:
    # This response can be returned directly by the admin-hiding middleware,
    # before the normal security-header middleware has a chance to run. Keep
    # hidden admin paths indistinguishable from an unknown route, including
    # the common response headers.
    return JSONResponse(
        {"detail": "Not Found"},
        status_code=404,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "same-origin",
            "X-Frame-Options": "DENY",
            "Cache-Control": "no-store",
        },
    )


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """API responses are not cached and are not framed. The office HTTPS terminator adds HSTS and CSP."""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.middleware("http")
async def hide_admin_routes(request: Request, call_next):
    """To anyone but the admin, the admin routes don't exist. This runs before routing, because a guard on the
    route itself would still give them away: a wrong method answers 405, and a trailing slash redirects. The
    answer has to match any unknown path exactly. The decoded path is checked, the same one routing uses."""
    if _is_admin_path(request.scope["path"]):
        header = request.headers.get("authorization") or ""
        row = store.user_for_token(header.split(" ", 1)[1].strip()) if header.lower().startswith("bearer ") else None
        if not row or row["role"] != ADMIN_ROLE:
            return _not_found()
    return await call_next(request)



def _client_ip(request: Request) -> str:
    """Who's asking. The BFF is bound to loopback, so the peer is the UI's proxy, which appends the real address as
    the last X-Forwarded-For entry. Earlier entries are whatever the client sent, so they're not read."""
    peer = request.client.host if request.client else "unknown"
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded and peer in ("127.0.0.1", "::1"):
        return forwarded.split(",")[-1].strip().removeprefix("::ffff:") or peer
    return peer


def _login_keys(request: Request, identifier: str) -> dict:
    source, account = _client_ip(request), store.account_key(identifier)
    return {"pair": f"pair:{source}|{account}", "account": account, "source": f"source:{source}"}


def _refuse_if_limited(keys: dict) -> None:
    wait = store.login_wait(keys)
    if wait:
        raise HTTPException(429, "too many attempts — try again later", headers={"Retry-After": str(wait)})
gateway = Gateway({"gateway": {"mode": "remote", "orchestrator_endpoint": ORCH_URL}},
                  client=RemoteOrchestratorClient(ORCH_URL, timeout=120))
live_modes = LiveModes(gateway.capabilities)


# ── auth plumbing ───────────────────────────────────────────────────────────
def current_user(authorization: Optional[str] = Header(default=None)) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    row = store.user_for_token(token)
    if not row:
        raise HTTPException(401, "invalid or expired session")
    return dict(row)


def _public_user(u: dict) -> dict:
    return {
        "id": u["id"],
        "username": u["username"],
        "email": u.get("email"),
        "display_name": u.get("display_name") or u["username"],  # graceful fallback
        "role": u["role"],
        "disabled": bool(u.get("disabled", 0)),
        # Only the admin's sign-in names this module, so nothing a user is sent refers to it.
        **({"console": CONSOLE_MODULE} if u["role"] == ADMIN_ROLE else {}),
    }


def require_admin(user: dict = Depends(current_user)) -> dict:
    """Server-side admin guard, behind hide_admin_routes. To anyone else the route doesn't exist. Never
    trust the client; the role is read from the authenticated session's DB row."""
    if user.get("role") != ADMIN_ROLE:
        raise HTTPException(404, "Not Found")
    return user


REVIEWER_ROLES = ("member", ADMIN_ROLE)


def require_reviewer(user: dict = Depends(current_user)) -> dict:
    """Server-side sign-off guard. The role is read from the authenticated session's DB row, never
    the client. A session with any other role is refused 403; no bearer at all is 401 (from current_user)."""
    if user.get("role") not in REVIEWER_ROLES:
        raise HTTPException(403, "your account can't review results")
    return user


def _may_review(user: dict, message_id: str) -> bool:
    """A user reviews their own results, and the admin reviews anyone's. Nobody else sees them."""
    return user.get("role") == ADMIN_ROLE or store.message_owner(message_id) == user["id"]


# ── models ──────────────────────────────────────────────────────────────────
class LoginBody(BaseModel):
    username: str          # accepts username OR email
    password: str


class RegisterBody(BaseModel):
    email: str
    password: str
    display_name: Optional[str] = None


class AdminResetBody(BaseModel):
    identifier: str        # the target user's email or username
    new_password: str


class ResumableBody(BaseModel):
    filename: str
    total: int
    conversation_id: Optional[str] = None
    sha256: Optional[str] = None
    capability: Optional[str] = None        # the capability this upload was started under (see _declared_capability)


class JobBody(BaseModel):
    mode: str
    instruction: str
    conversation_id: Optional[str] = None
    files: Optional[list[str]] = None       # absolute paths returned by /api/upload
    checklist_id: Optional[str] = None      # a checklist mode only: one from /api/checklists
    refinement_type: Optional[str] = None   # image refinement only: photoreal | relight | material_change | upscale
    draft_narrative: bool = False           # a checklist mode only: also draft a note, returned unverified
    run_review: bool = False                # plan review only: run it. Typed text there is a question about the plan
    capability: Optional[str] = None        # declares the capability this conversation belongs to; must equal `mode`


class ConversationPatch(BaseModel):
    title: Optional[str] = None
    starred: Optional[bool] = None


class SignoffBody(BaseModel):
    decision: str                   # "approved" | "rejected"
    artifact_hash: str              # the hash of the EXACT result the reviewer saw (required, binds the sign-off)
    note: Optional[str] = None


# ── routes: auth ─────────────────────────────────────────────────────────────
@app.post("/api/auth/login")
def login(body: LoginBody, request: Request) -> dict:
    keys = _login_keys(request, body.username)
    _refuse_if_limited(keys)                      # before the password check: the right one is refused too
    row = store.verify_login(body.username, body.password)
    if not row:
        store.login_failed(keys)
        store.record_audit(body.username.strip(), "auth.login_failed",
                           detail=f"from {_client_ip(request)}", level="warn")
        if store.login_wait(keys):
            store.record_audit(body.username.strip(), "auth.locked_out",
                               detail=f"from {_client_ip(request)}: too many failed sign-ins", level="warn")
        raise HTTPException(401, "invalid credentials")
    store.login_clear(keys["pair"])               # this source knows the password. Other sources stay counted.
    store.purge_expired_sessions()                 # opportunistic cleanup of idle/absolute-expired sessions
    token = store.create_session(row["id"])
    store.record_audit(row["username"], "auth.login", detail=f"from {_client_ip(request)}")
    return {"token": token, "user": _public_user(dict(row))}


@app.post("/api/auth/register")
def register(body: RegisterBody, request: Request) -> dict:
    """Roster-gated self-registration. Only an email pre-loaded on the organization roster may register;
    the user sets their own password. Non-roster emails are rejected server-side. Rate-limited.
    No email is sent (sealed). On success the user is logged in."""
    keys = _login_keys(request, body.email)
    _refuse_if_limited(keys)
    try:
        uid = store.register_user(body.email, body.password, display_name=body.display_name or "")
    except RegistrationError as e:
        store.login_failed(keys)
        # 403 for roster/dup refusals, 400 for a weak password (client distinguishes by code)
        status = 400 if e.code == "weak_password" else 403
        raise HTTPException(status, str(e)) from None
    store.login_clear(keys["pair"])
    row = store.user_for_id(uid)
    token = store.create_session(uid)
    store.record_audit(row["username"], "auth.register", detail=f"role={row['role']}")
    return {"token": token, "user": _public_user(dict(row))}


@app.post("/api/auth/admin/reset")
def admin_reset(body: AdminResetBody, admin: dict = Depends(require_admin)) -> dict:
    """Admin-only password reset. NO email egress — the admin conveys the new password
    out-of-band. Revokes the target's
    existing sessions. Audited."""
    try:
        ok = store.admin_reset_password(body.identifier.strip(), body.new_password)
    except RegistrationError as e:
        raise HTTPException(400, str(e)) from None
    if not ok:
        raise HTTPException(404, "no such user")
    store.record_audit(admin["username"], "admin.reset", target=body.identifier.strip(),
                       detail="password reset; sessions revoked")
    return {"ok": True, "identifier": body.identifier.strip(), "sessions_revoked": True}


# ── routes: ADMIN / DEV CONSOLE (every endpoint gated by require_admin) ───────
# Server-side admin-only: to anyone else these don't exist (hide_admin_routes). No arbitrary
# execution anywhere (see adminsvc).
class RosterAddBody(BaseModel):
    email: str
    display_name: Optional[str] = None


class DisableBody(BaseModel):
    identifier: str
    disabled: bool


class RestartBody(BaseModel):
    service: str           # MUST be an adminsvc.RESTARTABLE key — validated, never a shell string


# light abuse-protection on the privileged mutations (per-admin), no external store / egress
admin_limiter = RateLimiter(max_attempts=30, window_seconds=60.0)


def _admin_throttle(admin: dict) -> None:
    key = f"admin|{admin['id']}"
    if not admin_limiter.check(key):
        raise HTTPException(429, "admin action rate limit — slow down")
    admin_limiter.record(key)


# --- account management ---
@app.get("/api/admin/users")
def admin_users(admin: dict = Depends(require_admin)) -> dict:
    return {"users": store.users_overview()}


class UserCreateBody(BaseModel):
    username: str
    password: str
    email: Optional[str] = ""
    display_name: Optional[str] = ""


class UserEditBody(BaseModel):
    username: Optional[str] = None
    email: Optional[str] = None
    display_name: Optional[str] = None


def _must_find(identifier: str) -> dict:
    row = store._find_user(identifier)
    if not row:
        raise HTTPException(400, "no such user")
    return dict(row)


@app.post("/api/admin/users", status_code=201)
def admin_user_create(body: UserCreateBody, admin: dict = Depends(require_admin)) -> dict:
    """Create an account directly. It's always a user: there's one admin, made on the machine itself."""
    _admin_throttle(admin)
    username, email = body.username.strip(), (body.email or "").strip().lower()
    try:
        validate_password(body.password, email=email)
        if not store_module._USERNAME.fullmatch(username):
            raise UserError("A username is 3 to 64 letters, digits, dots, dashes, underscores, or @.")
        if email and not store_module._EMAIL.fullmatch(email):
            raise UserError("That doesn't look like an email address.")
        uid = store.create_user(username, body.password, email=email, display_name=(body.display_name or "").strip())
    except (WeakPassword, UserError) as e:
        raise HTTPException(400, str(e)) from None
    except sqlite3.IntegrityError:
        raise HTTPException(400, "That username or email already belongs to an account.") from None
    store.record_audit(admin["username"], "admin.user_create", target=username, detail=f"email={email or '(none)'}")
    return {"ok": True, "user": _public_user(dict(store.user_for_id(uid)))}


@app.patch("/api/admin/users/{identifier}")
def admin_user_edit(identifier: str, body: UserEditBody, admin: dict = Depends(require_admin)) -> dict:
    _admin_throttle(admin)
    before = _must_find(identifier)
    try:
        after = store.update_user(identifier, username=body.username, email=body.email, display_name=body.display_name)
    except UserError as e:
        raise HTTPException(400, str(e)) from None
    changed = [f"{k}: {before[k] or '(none)'} -> {after[k] or '(none)'}" for k in ("username", "email", "display_name") if before[k] != after[k]]
    store.record_audit(admin["username"], "admin.user_edit", target=after["username"], detail="; ".join(changed) or "no change")
    return {"ok": True, "user": after}


@app.delete("/api/admin/users/{identifier}")
def admin_user_delete(identifier: str, admin: dict = Depends(require_admin)) -> dict:
    _admin_throttle(admin)
    victim = _must_find(identifier)
    try:
        leftovers = store.delete_user(identifier)
    except UserError as e:
        raise HTTPException(400, str(e)) from None
    for cid in leftovers["sessions"]:
        store.forget_uploads(cid)
        uploads.drop_session(ORCH_URL, cid)
    for upload_id in leftovers["resumables"]:
        uploads.discard_resumable(ORCH_URL, upload_id)
        store.forget_resumable(upload_id)
    for job_id in leftovers["renders"]:
        uploads.delete_render(ORCH_URL, job_id)
    store.record_audit(admin["username"], "admin.user_delete", target=victim["username"],
                       detail=f"email={victim.get('email') or '(none)'}; {len(leftovers['sessions'])} upload session(s) dropped", level="warn")
    return {"ok": True, "deleted": victim["username"]}


@app.post("/api/admin/users/{identifier}/unlock")
def admin_user_unlock(identifier: str, admin: dict = Depends(require_admin)) -> dict:
    target = _must_find(identifier)
    store.unlock_account(identifier)
    store.record_audit(admin["username"], "admin.user_unlock", target=target["username"])
    return {"ok": True}


@app.post("/api/admin/users/{identifier}/sign-out")
def admin_user_sign_out(identifier: str, admin: dict = Depends(require_admin)) -> dict:
    target = _must_find(identifier)
    n = store.revoke_sessions(identifier)
    store.record_audit(admin["username"], "admin.user_sign_out", target=target["username"], detail=f"{n} session(s) ended")
    return {"ok": True, "sessions_ended": n}


@app.get("/api/admin/users/{identifier}/activity")
def admin_user_activity(identifier: str, limit: int = 100, before: Optional[float] = None, admin: dict = Depends(require_admin)) -> dict:
    activity = store.user_activity(identifier, limit=limit, before=before)
    if activity is None:
        raise HTTPException(400, "no such user")
    return activity


@app.get("/api/admin/roster")
def admin_roster(admin: dict = Depends(require_admin)) -> dict:
    return {"roster": store.list_roster()}


@app.get("/api/admin/connectors")
def admin_connectors(admin: dict = Depends(require_admin)) -> dict:
    """Who has what, and whether it's on. Not their configuration, and never their secrets."""
    return {"connectors": store.all_connectors(), "types": store.connector_types(approved_only=False)}


class ToggleBody(BaseModel):
    enabled: bool


@app.post("/api/admin/connectors/{connector_id}/enabled")
def admin_connector_enabled(connector_id: str, body: ToggleBody, admin: dict = Depends(require_admin)) -> dict:
    if not store.set_connector_enabled(connector_id, body.enabled, admin["username"]):
        raise HTTPException(400, "no such connector")
    store.record_audit(admin["username"], "admin.connector_enabled" if body.enabled else "admin.connector_disabled", target=connector_id, level="warn")
    return {"ok": True}


@app.post("/api/admin/connector-types/{type_id}/approved")
def admin_connector_type(type_id: str, body: ToggleBody, admin: dict = Depends(require_admin)) -> dict:
    if not store.set_connector_type(type_id, body.enabled, admin["username"]):
        raise HTTPException(400, "no such connector type")
    store.record_audit(admin["username"], "admin.connector_type_approved" if body.enabled else "admin.connector_type_withdrawn", target=type_id, level="warn")
    return {"ok": True}


class ModelPolicyBody(BaseModel):
    default: str
    allowed: list[str]


@app.get("/api/admin/models")
def admin_models(admin: dict = Depends(require_admin)) -> dict:
    inventory = uploads.node_models(ORCH_URL)
    if not inventory:
        raise HTTPException(503, "The compute node can't list its models right now.")
    default, allowed = _engine_policy(inventory)
    return {**inventory, "default": default, "allowed": allowed}


@app.put("/api/admin/models")
def admin_models_set(body: ModelPolicyBody, admin: dict = Depends(require_admin)) -> dict:
    """Set the default and the allowed set, which stay within what the machine can hold."""
    inventory = uploads.node_models(ORCH_URL)
    if not inventory:
        raise HTTPException(503, "The compute node can't list its models right now.")
    rows = {m["name"]: m for m in inventory["models"]}
    for name in body.allowed:
        if name not in rows:
            raise HTTPException(400, f"{name} isn't a model this node has.")
        if not rows[name]["fits_ever"]:
            raise HTTPException(400, f"{name} needs about {rows[name]['needs_gb']} GB, more than this machine can spare.")
    if not body.allowed or body.default not in body.allowed:
        raise HTTPException(400, "The default has to be one of the allowed models.")
    store.set_system_setting("models_allowed", body.allowed, admin["username"])
    store.set_system_setting("models_default", body.default, admin["username"])
    store.record_audit(admin["username"], "admin.models_set", detail=f"default {body.default}; allowed {', '.join(body.allowed)}", level="warn")
    return {"ok": True, "default": body.default, "allowed": body.allowed}


# In-process guard so two admins (or a double-click) can't issue overlapping load/unload for one model.
_model_ops_inflight: set = set()


class ModelOpBody(BaseModel):
    name: str


def _model_lifecycle(op: str, name: str, admin: dict) -> dict:
    """Shared admission + relay + honest-status for load/unload. Residency is always re-read from the
    node; this never reports a model loaded (or unloaded) until the node's own inventory confirms it."""
    name = (name or "").strip()
    inv = uploads.node_models(ORCH_URL)
    if not inv:
        raise HTTPException(503, "The compute node can't list its models right now.")
    row = {m["name"]: m for m in inv["models"]}.get(name)
    if not row:
        raise HTTPException(400, f"{name!r} isn't a model this node has.")
    if op == "load":
        _, allowed = _engine_policy(inv)
        if name not in allowed:
            raise HTTPException(409, f"{name} isn't in the allowed set; add it to the policy first.")
        if row["loaded"]:
            raise HTTPException(409, f"{name} is already resident.")
        if not row["fits_ever"]:
            raise HTTPException(409, f"{name} needs about {row['needs_gb']} GB, more than this machine can hold.")
        if not row["fits_now"]:
            raise HTTPException(409, f"{name} won't fit right now (available {inv['memory_available_gb']} GB); unload another model first.")
    else:  # unload
        if not row["loaded"]:
            raise HTTPException(409, f"{name} isn't resident.")
    if name in _model_ops_inflight:
        raise HTTPException(409, f"An operation for {name} is already in progress.")
    _model_ops_inflight.add(name)
    try:
        ok, detail = (uploads.node_model_load if op == "load" else uploads.node_model_unload)(ORCH_URL, name)
        if not ok:
            store.record_audit(admin["username"], f"admin.model_{op}_failed", target=name, detail=detail, level="warn")
            if detail == "unsupported":
                raise HTTPException(501, f"This compute node does not support {op}ing models over the API.")
            raise HTTPException(502, f"The node refused the {op}: {detail}")
        after = uploads.node_models(ORCH_URL) or inv
        loaded_now = bool(next((m for m in after["models"] if m["name"] == name), {}).get("loaded", op == "unload"))
        done = (op == "load" and loaded_now) or (op == "unload" and not loaded_now)
        store.record_audit(admin["username"], f"admin.model_{op}", target=name, detail="confirmed" if done else "requested")
        status = {"load": ("loaded", "load_requested"), "unload": ("unloaded", "unload_requested")}[op]
        return {"ok": True, "name": name, "resident": loaded_now, "status": status[0] if done else status[1],
                "detail": ("Confirmed by the node." if done
                           else f"{op.capitalize()} requested; the node has not confirmed residency yet.")}
    finally:
        _model_ops_inflight.discard(name)


@app.post("/api/admin/models/load")
def admin_model_load(body: ModelOpBody, admin: dict = Depends(require_admin)) -> dict:
    return _model_lifecycle("load", body.name, admin)


@app.post("/api/admin/models/unload")
def admin_model_unload(body: ModelOpBody, admin: dict = Depends(require_admin)) -> dict:
    return _model_lifecycle("unload", body.name, admin)


@app.post("/api/admin/roster")
def admin_roster_add(body: RosterAddBody, admin: dict = Depends(require_admin)) -> dict:
    _admin_throttle(admin)
    # The roster never grants admin. There's one admin, made on the machine itself (add_user.py --admin).
    role = "member"
    added = store.seed_roster([{"email": body.email, "display_name": body.display_name or "", "role": role}])
    store.record_audit(admin["username"], "admin.roster_add", target=body.email.strip().lower(),
                       detail=f"role={role}; added={added}")
    return {"ok": True, "added": added, "roster": store.list_roster()}


@app.post("/api/admin/roster/remove")
def admin_roster_remove(body: RosterAddBody, admin: dict = Depends(require_admin)) -> dict:
    _admin_throttle(admin)
    removed = store.remove_roster(body.email)
    store.record_audit(admin["username"], "admin.roster_remove", target=body.email.strip().lower(),
                       detail=f"removed={removed}")
    return {"ok": removed, "roster": store.list_roster()}


@app.post("/api/admin/users/disable")
def admin_user_disable(body: DisableBody, admin: dict = Depends(require_admin)) -> dict:
    _admin_throttle(admin)
    if body.identifier.strip().lower() in (admin["username"].lower(), (admin.get("email") or "").lower()):
        raise HTTPException(400, "you cannot disable your own admin account")
    result = store.set_user_disabled(body.identifier, body.disabled)
    if result is None:
        raise HTTPException(404, "no such user")
    store.record_audit(admin["username"], "admin.user_disable", target=body.identifier.strip(),
                       detail=f"disabled={body.disabled}", level="warn" if body.disabled else "info")
    return {"ok": True, "user": result}


# --- operational visibility ---
@app.get(CONSOLE_MODULE)
def admin_console_module(admin: dict = Depends(require_admin)):
    """The console's own bundle. It isn't in the UI's static files, so only this route can serve it."""
    if not CONSOLE_FILE.is_file():
        raise HTTPException(404, "Not Found")
    return FileResponse(CONSOLE_FILE, media_type="text/javascript", headers={"Cache-Control": "no-store"})


@app.get("/api/admin/ops/health")
def admin_ops_health(admin: dict = Depends(require_admin)) -> dict:
    try:
        orch = gateway.health()
    except Exception as e:  # noqa: BLE001
        orch = {"status": "down", "detail": repr(e)}
    return {"bff": "ok", "orchestrator": orch, "system": adminsvc.system_state()}


def _audit_filters(action: Optional[str], level: Optional[str], user: Optional[str], start: Optional[float],
                   end: Optional[float], text: Optional[str]) -> dict:
    return {"action": action or None, "level": level or None, "user": user or None, "start": start, "end": end, "text": text or None}


@app.get("/api/admin/audit")
def admin_audit(limit: int = 50, before: Optional[float] = None, action: Optional[str] = None, level: Optional[str] = None,
                user: Optional[str] = None, start: Optional[float] = None, end: Optional[float] = None, text: Optional[str] = None,
                admin: dict = Depends(require_admin)) -> dict:
    page = store.audit_page(limit=limit, before=before, **_audit_filters(action, level, user, start, end, text))
    return {**page, "facets": store.audit_facets()}


def _csv_cell(value: Any) -> str:
    """A spreadsheet runs a cell starting with these as a formula, and sign-in names here are whatever someone typed."""
    text = "" if value is None else str(value)
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@app.get("/api/admin/audit/export")
def admin_audit_export(format: str = "csv", action: Optional[str] = None, level: Optional[str] = None, user: Optional[str] = None,
                       start: Optional[float] = None, end: Optional[float] = None, text: Optional[str] = None,
                       admin: dict = Depends(require_admin)) -> Response:
    if format not in ("csv", "jsonl"):
        raise HTTPException(400, "format must be csv or jsonl")
    rows = store.audit_rows(**_audit_filters(action, level, user, start, end, text))
    store.record_audit(admin["username"], "admin.audit_export", detail=f"{len(rows)} entries as {format}")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if format == "jsonl":
        return Response("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), media_type="application/x-ndjson",
                        headers={"Content-Disposition": f'attachment; filename="audit-{stamp}.jsonl"'})
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["time_utc", "level", "action", "actor", "target", "detail", "id"])
    for r in rows:
        when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r["ts"]))
        writer.writerow([when, r["level"], _csv_cell(r["action"]), _csv_cell(r["actor"]), _csv_cell(r["target"]), _csv_cell(r["detail"]), r["id"]])
    return Response(out.getvalue(), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="audit-{stamp}.csv"'})


class AuditClearBody(BaseModel):
    confirm: str


@app.post("/api/admin/audit/clear")
def admin_audit_clear(body: AuditClearBody, admin: dict = Depends(require_admin)) -> dict:
    """Clearing archives first, and records who and when. See store.clear_audit."""
    if body.confirm != "CLEAR":
        raise HTTPException(400, "Type CLEAR to confirm.")
    return {"ok": True, **store.clear_audit(admin["username"])}


@app.get("/api/admin/audit/archives")
def admin_audit_archives(admin: dict = Depends(require_admin)) -> dict:
    return {"archives": store.audit_archives()}


@app.get("/api/admin/audit/archives/{name}")
def admin_audit_archive(name: str, admin: dict = Depends(require_admin)) -> FileResponse:
    path = store.audit_archive_path(name)
    if not path:
        raise HTTPException(404, "Not Found")
    store.record_audit(admin["username"], "admin.audit_archive_download", target=name)
    return FileResponse(path, media_type="application/gzip", filename=name)


@app.get("/api/admin/ops/lockouts")
def admin_lockouts(admin: dict = Depends(require_admin)) -> dict:
    return {"lockouts": store.lockouts()}


@app.post("/api/admin/ops/lockouts/clear")
def admin_lockouts_clear(admin: dict = Depends(require_admin)) -> dict:
    """A shared office address can be locked out by one person's guessing, and only this clears that."""
    n = store.clear_lockouts()
    store.record_audit(admin["username"], "admin.lockouts_cleared", detail=f"{n} failed sign-in(s) forgotten", level="warn")
    return {"ok": True}


@app.get("/api/admin/ops/errors")
def admin_ops_errors(limit: int = 50, admin: dict = Depends(require_admin)) -> dict:
    # recent warn/error audit events = the "recent errors" view
    rows = store.list_audit(limit=300)
    errs = [r for r in rows if r["level"] in ("warn", "error")][:limit]
    return {"errors": errs}


# --- scoped debugging (named-service-restart + read-only state/logs ONLY) ---
@app.get("/api/admin/debug/state")
def admin_debug_state(admin: dict = Depends(require_admin)) -> dict:
    return {"state": adminsvc.system_state(), "restartable": adminsvc.restartable_here(), "node": uploads.node_services(ORCH_URL)}


@app.get("/api/admin/debug/logs")
def admin_debug_logs(service: str, lines: int = 100, admin: dict = Depends(require_admin)) -> dict:
    if service.startswith("node:"):
        return uploads.node_logs(ORCH_URL, service.split(":", 1)[1], lines)
    try:
        return adminsvc.tail_log(service, lines)
    except adminsvc.NotAllowlisted as e:
        raise HTTPException(400, str(e)) from None


@app.post("/api/admin/debug/restart")
def admin_debug_restart(body: RestartBody, admin: dict = Depends(require_admin)) -> dict:
    """Restart a NAMED service from the fixed allowlist. There is NO arbitrary-command path:
    `service` must be an adminsvc.RESTARTABLE key or it is refused (400) before any exec."""
    _admin_throttle(admin)
    if body.service.startswith("node:"):
        result = uploads.node_restart(ORCH_URL, body.service.split(":", 1)[1])
        store.record_audit(admin["username"], "admin.restart", target=body.service, detail=str(result.get("detail"))[:300],
                           level="warn" if result.get("ok") else "error")
        return result
    # Recorded first: restarting the BFF ends this very request.
    store.record_audit(admin["username"], "admin.restart_requested", target=body.service, level="warn")
    try:
        result = adminsvc.restart_service(body.service)
    except adminsvc.NotAllowlisted as e:
        store.record_audit(admin["username"], "admin.restart_refused", target=str(body.service),
                           detail="not on allowlist", level="warn")
        raise HTTPException(400, str(e)) from None
    store.record_audit(admin["username"], "admin.restart", target=body.service,
                       detail=result.get("detail", ""), level="info" if result.get("ok") else "error")
    return result


@app.get("/api/auth/me")
def me(user: dict = Depends(current_user)) -> dict:
    return {"user": _public_user(user)}


@app.post("/api/auth/logout")
def logout(authorization: Optional[str] = Header(default=None)) -> dict:
    if authorization and authorization.lower().startswith("bearer "):
        store.delete_session(authorization.split(" ", 1)[1].strip())
    return {"ok": True}


@app.post("/api/auth/logout-all")
def logout_all(user: dict = Depends(current_user)) -> dict:
    """Sign out of every session for this account, including the current one. Revocation is immediate
    and independent of the idle/absolute expiry."""
    revoked = store.revoke_user_sessions(user["id"])
    store.record_audit(user["username"], "auth.logout_all", detail=f"{revoked} session(s) revoked")
    return {"ok": True, "sessions_revoked": revoked}


RECOVERY_COPY = "If an account exists, whoever looks after this system can help. No email is sent from here."


class RecoveryBody(BaseModel):
    identifier: str = ""


@app.post("/api/auth/recovery-request")
def recovery_request(body: RecoveryBody) -> dict:
    """Unauthenticated recovery. Always the same copy. No mail, no account enumeration."""
    store.request_password_recovery((body.identifier or "").strip())
    return {"ok": True, "message": RECOVERY_COPY}


class PasswordChangeBody(BaseModel):
    current: str
    new_password: str


class AccountRequestBody(BaseModel):
    kind: str
    proposed: Optional[str] = ""
    note: Optional[str] = ""


class AccountResolveBody(BaseModel):
    state: str
    note: Optional[str] = ""


def _bearer_token(authorization: Optional[str]) -> Optional[str]:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1].strip() or None
    return None


@app.post("/api/me/password")
def change_password(body: PasswordChangeBody, authorization: Optional[str] = Header(default=None),
                    user: dict = Depends(current_user)) -> dict:
    try:
        store.change_own_password(user["id"], body.current, body.new_password,
                                  keep_token=_bearer_token(authorization))
    except UserError as e:
        raise HTTPException(400, str(e)) from None
    store.record_audit(user["username"], "auth.password_changed", detail="other sessions revoked")
    return {"ok": True, "other_sessions_revoked": True}


@app.get("/api/me/account-requests")
def my_account_requests(user: dict = Depends(current_user)) -> dict:
    return {"requests": store.list_account_requests(user["id"])}


@app.post("/api/me/account-requests")
def my_account_request(body: AccountRequestBody, user: dict = Depends(current_user)) -> dict:
    try:
        row = store.create_account_request(user["id"], body.kind.strip(), body.proposed or "", body.note or "")
    except UserError as e:
        raise HTTPException(400, str(e)) from None
    store.record_audit(user["username"], "account.request", target=body.kind.strip())
    return {"request": row}


@app.get("/api/admin/account-requests")
def admin_account_requests(state: Optional[str] = None, archived: Optional[str] = None, kind: Optional[str] = None,
                           user: Optional[str] = None, start: Optional[float] = None, end: Optional[float] = None,
                           limit: int = 500, admin: dict = Depends(require_admin)) -> dict:
    """The admin's request queue. Archived requests are left out unless asked for: `archived=only` shows them,
    `archived=include` shows everything. `counts` says how many sit in each view, whatever the filters."""
    try:
        rows = store.list_account_requests(state=state or None, for_admin=True, archived=archived or "exclude",
                                           kind=kind or None, who=user or None, start=start, end=end, limit=limit)
    except UserError as e:
        raise HTTPException(400, str(e)) from None
    return {"requests": rows, "counts": store.account_request_counts()}


@app.post("/api/admin/account-requests/{request_id}/resolve")
def admin_resolve_account_request(request_id: str, body: AccountResolveBody,
                                  admin: dict = Depends(require_admin)) -> dict:
    _admin_throttle(admin)
    try:
        row = store.resolve_account_request(request_id, body.state.strip(), admin["id"], body.note or "")
    except UserError as e:
        raise HTTPException(400, str(e)) from None
    store.record_audit(admin["username"], f"admin.account_request.{body.state.strip()}",
                       target=row.get("username") or request_id, detail=row.get("kind", ""))
    return {"ok": True, "request": row}


@app.post("/api/admin/account-requests/{request_id}/archive")
def admin_archive_account_request(request_id: str, admin: dict = Depends(require_admin)) -> dict:
    """Take a completed request out of the working queue. It keeps every detail and stays viewable under
    Archived. Nothing is deleted, a pending request is refused, and the store records the audit entry."""
    _admin_throttle(admin)
    try:
        row = store.archive_account_request(request_id, admin["id"], admin["username"])
    except UserError as e:
        raise HTTPException(400, str(e)) from None
    return {"ok": True, "request": row}


@app.post("/api/admin/account-requests/{request_id}/unarchive")
def admin_unarchive_account_request(request_id: str, admin: dict = Depends(require_admin)) -> dict:
    """Put an archived request back in the list it came from. Its state doesn't change, so it can't return as
    pending."""
    _admin_throttle(admin)
    try:
        row = store.unarchive_account_request(request_id, admin["id"], admin["username"])
    except UserError as e:
        raise HTTPException(400, str(e)) from None
    return {"ok": True, "request": row}


# ── routes: meta ─────────────────────────────────────────────────────────────
@app.get("/api/modes")
def modes() -> dict:
    return {"modes": live_modes.current()}


@app.get("/api/health")
def health() -> dict:
    # This route has no sign-in, so it says up or down and nothing about how the system is built.
    try:
        return {"ui_api": "ok", "orchestrator": {"status": gateway.health().get("status", "unknown")}}
    except Exception:  # noqa: BLE001
        return {"ui_api": "ok", "orchestrator": {"status": "down"}}


@app.get("/api/status")
def system_status(_user: dict = Depends(current_user)) -> dict:
    """Signed-in compute snapshot. Queue counts and whether new work is admitted (starting, or in
    maintenance with the operator's reason) — no endpoints, tokens, paths, or last-job ids."""
    try:
        raw = gateway.health()
    except Exception:  # noqa: BLE001
        return {"orchestrator": "down", "queue": None, "gate": None, "alerts": None}
    if not isinstance(raw, dict):
        return {"orchestrator": "unknown", "queue": None, "gate": None, "alerts": None}
    queue = raw.get("queue") if isinstance(raw.get("queue"), dict) else {}
    statuses = queue.get("statuses") if isinstance(queue.get("statuses"), dict) else {}
    public_queue = {
        key: statuses[key]
        for key in ("queued", "running", "completed", "failed", "needs_review")
        if key in statuses and isinstance(statuses[key], int)
    }
    pending = queue.get("pending") if isinstance(queue.get("pending"), int) else None
    return {
        "orchestrator": raw.get("status", "unknown"),
        "queue": public_queue or None,
        "pending": pending,
        "gate": _public_gate(raw.get("gate")),
        "alerts": _public_alerts(raw.get("alerts")),
    }


def _public_alerts(alerts: Any) -> Optional[dict]:
    """Which dependencies the node reports as down, and how long the queue store has been. Failure
    details, which can name hosts and ports, stay on the node."""
    if not isinstance(alerts, dict):
        return None
    active = [str(a) for a in alerts.get("active") or [] if isinstance(a, str)]
    redis = alerts.get("redis") if isinstance(alerts.get("redis"), dict) else None
    queue = None
    if redis and isinstance(redis.get("state"), str):
        down_for = redis.get("down_for_s")
        queue = {"state": redis["state"], "downForS": down_for if isinstance(down_for, (int, float)) else None}
    return {"active": active, "queue": queue}


def _public_gate(gate: Any) -> Optional[dict]:
    """What a user may know about admission: whether new work is taken, the startup phase, and the
    operator's maintenance reason. Who set the flag and where it lives stay on the node."""
    if not isinstance(gate, dict):
        return None
    readiness = gate.get("readiness") if isinstance(gate.get("readiness"), dict) else {}
    maintenance = gate.get("maintenance") if isinstance(gate.get("maintenance"), dict) else None
    phase = readiness.get("phase")
    until = maintenance.get("until") if maintenance else None
    return {
        "admitting": bool(gate.get("admitting", True)),
        "phase": phase if isinstance(phase, str) else None,
        "maintenance": {"reason": str(maintenance.get("reason") or "maintenance"),
                        "until": until if isinstance(until, str) else None} if maintenance else None,
    }


@app.get("/api/checklists")
def checklists(user: dict = Depends(current_user)) -> dict:
    """The checklists a job can name, from the orchestrator. They're deployment data, kept on that box."""
    try:
        catalog = dict(gateway.checklists())
        if user.get("role") != "admin":  # that some failed is shown; which files, and why, is an operator's concern
            catalog["errors"] = [{"file": "", "error": ""} for _ in catalog.get("errors") or []]
        return catalog
    except Exception as e:  # noqa: BLE001
        log.warning("/checklists unavailable: %r", e)
        raise HTTPException(502, "The compute node can't list checklists right now.") from None


# ── routes: conversations / history ──────────────────────────────────────────
@app.get("/api/conversations")
def list_conversations(user: dict = Depends(current_user)) -> dict:
    return {"conversations": store.list_conversations(user["id"])}


class WebSearchBody(BaseModel):
    query: str


@app.post("/api/websearch")
def websearch(body: WebSearchBody, user: dict = Depends(current_user)) -> dict:
    """User-initiated web search: reached ONLY by an authenticated user's explicit
    action — the model never calls this. Runs the confined search-airlock pipeline against the
    placeholder no-log provider; OFF by default (admin-enable). Returns cited UNTRUSTED material."""
    q = (body.query or "").strip()
    if not q:
        raise HTTPException(400, "empty query")
    if len(q) > 256:  # mirror the airlock query cap at the edge too
        raise HTTPException(400, "query too long")
    # Off by default, admin-enabled. Check the flag before importing so a disabled deployment answers
    # cleanly instead of running the pipeline.
    if os.getenv("ALIS_WEBSEARCH_ENABLED", "0") != "1":
        raise HTTPException(503, "Web search is turned off on this deployment.")
    # The pipeline lives in the compute node's search-airlock. On a host where that tree is not on the
    # path (for example the front-end host), answer with a clean unavailable rather than a 500 import error.
    try:
        from websearch import run_user_websearch  # local import (adds the search-airlock to path)
    except ImportError:
        raise HTTPException(503, "Web search is not available on this host.")
    return run_user_websearch(q)


@app.get("/api/search")
def search(q: str = "", user: dict = Depends(current_user)) -> dict:
    """Find across the signed-in user's own work, and the organization's archive by document name."""
    groups = store.search(user["id"], q)
    if not q.strip():
        groups["knowledge"] = {"status": "empty", "items": [], "note": "Type a name to search the archive's documents."}
    else:
        found = uploads.archive_documents(ORCH_URL, q)
        groups["knowledge"] = {"status": "not_loaded", "items": [], "note": "The archive couldn't be reached just now."} \
            if found is None else {"status": "ok", "items": [
                {"id": d["source"], "title": d["filename"], "snippet": d["folder"], "kind": "archive"} for d in found]}
    return {"query": q, "groups": groups}


@app.post("/api/conversations/clear")
def clear_conversations(user: dict = Depends(current_user)) -> dict:
    """Clear ALL of the signed-in user's Recents (conversations + messages + jobs)."""
    renders = store.conversation_render_jobs(user["id"])
    sessions = store.user_upload_conversations(user["id"])
    # A partial upload still heading for a new conversation must not bring one back after this.
    for upload_id in store.unclaimed_resumables(user["id"]):
        uploads.discard_resumable(ORCH_URL, upload_id)
        store.forget_resumable(upload_id)
    n = store.clear_conversations(user["id"])
    for job_id in renders:
        uploads.delete_render(ORCH_URL, job_id)
    for cid in sessions:
        store.forget_uploads(cid)
        uploads.drop_session(ORCH_URL, cid)
    return {"cleared": n}


@app.get("/api/conversations/{cid}")
def get_conversation(cid: str, user: dict = Depends(current_user)) -> dict:
    conv = store.get_conversation(user["id"], cid)
    if not conv:
        raise HTTPException(404, "conversation not found")
    return {
        "conversation": conv,
        "messages": [_public_message(m, user) for m in store.list_messages(cid)],
        "active_uploads": store.active_uploads(cid),
        # Unsaved inference jobs are durable BFF records too. Returning them on
        # reload lets the UI resume polling instead of losing a pending answer.
        "active_jobs": store.active_jobs(cid),
    }


@app.patch("/api/conversations/{cid}")
def patch_conversation(cid: str, body: ConversationPatch, user: dict = Depends(current_user)) -> dict:
    """Rename and/or star a conversation (Recents ⋯ menu)."""
    ok = True
    if body.title is not None:
        ok = store.rename_conversation(user["id"], cid, body.title) and ok
    if body.starred is not None:
        ok = store.set_starred(user["id"], cid, body.starred) and ok
    if not ok:
        raise HTTPException(404, "conversation not found")
    return {"conversation": store.get_conversation(user["id"], cid)}


@app.delete("/api/conversations/{cid}")
def delete_conversation(cid: str, user: dict = Depends(current_user)) -> dict:
    had_uploads = (store.conversation_has_uploads(cid) or store.conversation_has_resumable(cid)) \
        and bool(store.get_conversation(user["id"], cid))
    renders = store.conversation_render_jobs(user["id"], cid)
    if not store.delete_conversation(user["id"], cid):
        raise HTTPException(404, "conversation not found")
    for job_id in renders:
        uploads.delete_render(ORCH_URL, job_id)
    if had_uploads:
        store.forget_uploads(cid)
        uploads.drop_session(ORCH_URL, cid)
    return {"deleted": cid}


# ── a conversation's capability ──────────────────────────────────────────────
# A conversation belongs to the capability it was opened under, when the client says which that is. It is
# recorded once, at creation, and returned as `capability` on the conversation. From then on a job posted
# into that conversation under another capability, or an upload declaring another, is refused before
# anything is written or sent to the compute node. A conversation with no recorded capability (every one
# made before this, and any made by a client that doesn't declare it) is never checked.
def _declared_capability(value: Optional[str], offered_only: bool = False) -> Optional[str]:
    """The capability a request declares, as a known mode id, or None if it declares none.

    `offered_only` is the rule for an upload: the id must be one GET /api/modes is offering right now, so a
    built-in mode whose feature is switched off cannot be recorded on a conversation by naming it. Declaring
    nothing stays accepted on purpose: the SPA in production declares no capability on any upload, and the
    current one declares none when it uploads into an existing conversation, so requiring a declaration (or
    comparing "none" with a conversation's recorded capability) would refuse working clients. A conversation
    with no recorded capability is never checked for a mismatch."""
    if value is None or not value.strip():
        return None
    wanted = value.strip()
    mode = next((m for m in live_modes.current() if m["id"] == wanted), None) if offered_only else live_modes.by_id(wanted)
    if not mode:
        shown = wanted if len(wanted) <= 64 else wanted[:64] + "…"      # never echo an arbitrary-length value
        raise HTTPException(400, f"unknown capability {shown!r}")
    return mode["id"]


def _capability_label(mode_id: str) -> str:
    mode = live_modes.by_id(mode_id)
    return mode["label"] if mode else mode_id


def _refuse_other_capability(conversation: dict, declared: Optional[str]) -> None:
    recorded = conversation.get("capability")
    if recorded and declared and declared != recorded:
        raise HTTPException(
            409, f"This conversation belongs to {_capability_label(recorded)}. "
                 f"Start a new conversation to use {_capability_label(declared)}.",
            headers={"X-ALIS-Error": "capability_mismatch", "X-ALIS-Conversation-Capability": recorded})


@app.post("/api/uploads", status_code=202)
async def upload_document(request: Request, filename: str, conversation_id: Optional[str] = None,
                      capability: Optional[str] = None, user: dict = Depends(current_user)) -> dict:
    """Stream a document file straight through to the orchestrator. Nothing is buffered or kept here.
    The conversation is the session: its uploads ground every later question in it."""
    cid = conversation_id
    declared = _declared_capability(capability, offered_only=True)
    if cid:
        conversation = store.get_conversation(user["id"], cid)
        if not conversation:
            raise HTTPException(404, "conversation not found")
        _refuse_other_capability(conversation, declared)
    length = request.headers.get("content-length")
    try:
        first = await uploads.precheck(uploads.idle_limited(request.stream()), filename, int(length) if length else None)
    except uploads.Refused as e:
        raise HTTPException(e.status, e.detail) from None
    if not cid:
        cid = store.create_conversation(user["id"], title=filename, mode=declared or "document_read", capability=declared)
    try:
        ack = await uploads.forward(ORCH_URL, first, session_id=cid, filename=filename, content_length=length,
                                    client_sha256=request.headers.get("x-upload-sha256"))
    except uploads.Refused as e:
        raise HTTPException(e.status, e.detail) from None
    _record_accepted(user, cid, ack)
    return {**ack, "conversation_id": cid}


def _record_accepted(user: dict, cid: str, ack: dict) -> None:
    store.record_upload(ack["upload_id"], cid, user["id"], ack["job_id"], ack["filename"], ack["size"], ack["sha256"])
    store.record_job(ack["job_id"], cid, user["id"], "document_read")
    store.add_message(cid, "user", f"Uploaded {ack['filename']}",
                      meta={"mode": "document_read", "files": [ack["filename"]], "upload_id": ack["upload_id"]})
    store.record_audit(user["username"], "upload.accepted", target=ack["filename"],
                       detail=f"{ack['size']} bytes; sha256 {ack['sha256'][:12]}")


def _own_resumable(user: dict, upload_id: str) -> dict:
    """A chunked upload belongs to whoever opened it. Someone else's looks the same as no upload at all."""
    row = store.get_resumable(user["id"], upload_id)
    if not row or not (row["conversation_new"] or store.get_conversation(user["id"], row["conversation_id"])):
        raise HTTPException(404, "no such upload")
    return row


@app.post("/api/uploads/resumable", status_code=201)
async def begin_resumable_upload(body: ResumableBody, user: dict = Depends(current_user)) -> dict:
    """Open a chunked upload, for files too large to trust to one connection. POST /api/uploads stays
    the path for small files."""
    declared = _declared_capability(body.capability, offered_only=True)
    if body.conversation_id:
        conversation = store.get_conversation(user["id"], body.conversation_id)
        if not conversation:
            raise HTTPException(404, "conversation not found")
        _refuse_other_capability(conversation, declared)
    cid = body.conversation_id or store.new_conversation_id()
    try:
        uploads.check_name_and_size(body.filename, body.total)
        opened = await uploads.resumable_begin(ORCH_URL, session_id=cid, filename=body.filename, total=body.total,
                                               sha256=body.sha256)
    except uploads.Refused as e:
        raise HTTPException(e.status, e.detail) from None
    store.record_resumable(opened["upload_id"], cid, user["id"], opened["filename"], body.total, not body.conversation_id,
                           capability=None if body.conversation_id else declared)
    return {**opened, "conversation_id": cid}


@app.put("/api/uploads/resumable/{upload_id}")
async def put_resumable_chunk(request: Request, upload_id: str, offset: int, user: dict = Depends(current_user)) -> dict:
    """Stream one chunk straight through. Nothing is buffered or kept here."""
    _own_resumable(user, upload_id)
    try:
        return await uploads.resumable_chunk(ORCH_URL, upload_id, offset, uploads.idle_limited(request.stream()),
                                             content_length=request.headers.get("content-length"),
                                             chunk_sha256=request.headers.get("x-chunk-sha256"))
    except uploads.Refused as e:
        raise HTTPException(e.status, e.detail) from None


@app.get("/api/uploads/resumable/{upload_id}")
async def resumable_upload_status(upload_id: str, user: dict = Depends(current_user)) -> dict:
    """Bytes received so far, which is where a client resumes from."""
    row = _own_resumable(user, upload_id)
    try:
        return {**await uploads.resumable_status(ORCH_URL, upload_id), "conversation_id": row["conversation_id"]}
    except uploads.Refused as e:
        raise HTTPException(e.status, e.detail) from None


@app.post("/api/uploads/resumable/{upload_id}/complete", status_code=202)
async def complete_resumable_upload(upload_id: str, user: dict = Depends(current_user)) -> dict:
    """Finish a chunked upload and record it the way POST /api/uploads does. A retry after a lost
    answer gets the same acknowledgement and records nothing twice."""
    row = _own_resumable(user, upload_id)
    cid = row["conversation_id"]
    try:
        ack = await uploads.resumable_complete(ORCH_URL, upload_id)
    except uploads.Refused as e:
        raise HTTPException(e.status, e.detail) from None
    if not store.upload_recorded(upload_id):
        if row["conversation_new"]:
            declared = row.get("capability")
            store.create_conversation(user["id"], title=ack["filename"], mode=declared or "document_read", cid=cid,
                                      capability=declared)
            store.resumable_conversation_created(upload_id)
        _record_accepted(user, cid, ack)
    return {**ack, "conversation_id": cid}


@app.delete("/api/uploads/resumable/{upload_id}")
async def abandon_resumable_upload(upload_id: str, user: dict = Depends(current_user)) -> dict:
    _own_resumable(user, upload_id)
    try:
        answer = await uploads.resumable_discard(ORCH_URL, upload_id)
    except uploads.Refused as e:
        raise HTTPException(e.status, e.detail) from None
    if not store.upload_recorded(upload_id):
        store.forget_resumable(upload_id)
    return answer


@app.post("/api/upload")
def upload(file: UploadFile = File(...), user: dict = Depends(current_user)) -> dict:
    """Send a source image for refinement to the compute node, whose image service reads it there. Documents use
    POST /api/uploads, which indexes them. `path` is the reference a job passes back in `files`."""
    data = file.file.read(MAX_RENDER_SOURCE_BYTES + 1)
    if len(data) > MAX_RENDER_SOURCE_BYTES:
        raise HTTPException(413, "That image is too large.")
    try:
        ref = uploads.render_source(ORCH_URL, data)
    except uploads.Refused as e:
        raise HTTPException(e.status, e.detail) from None
    return {"filename": Path(file.filename or "image").name, "path": ref}


# ── routes: jobs ─────────────────────────────────────────────────────────────
def _orchestrator_refusal(e: Exception) -> Optional[tuple[int, str]]:
    """The orchestrator answered and refused this job, such as a mode cached from before a restart that
    dropped its application. That's a clear refusal to relay, not an outage. Only 400, 409, 422, and 429:
    a 401 here is this BFF's service token, and must never read as the user's session having failed. 409 is
    AUD-020: a duplicate job ID is a client conflict, not an orchestrator outage. 429 is a capacity
    cap, not an unavailable compute node."""
    response = getattr(e, "response", None)
    status = getattr(response, "status_code", None)
    if status not in (400, 409, 422, 429):
        return None
    try:
        detail = response.json().get("detail")
    except Exception:  # noqa: BLE001
        detail = None
    return status, detail if isinstance(detail, str) else "the orchestrator refused this job"


def _submission_refusal(e: Exception) -> Optional[tuple[int, str, dict]]:
    """A refusal of a new job, in the orchestrator's own words. Besides the refusals above, a 503 that
    carries a reason is the admission gate: the node is in maintenance or still starting. It is relayed
    with its Retry-After, so the UI can say when to try again. A 503 without a reason stays an outage."""
    refused = _orchestrator_refusal(e)
    if refused:
        return refused[0], refused[1], {}
    response = getattr(e, "response", None)
    if getattr(response, "status_code", None) != 503:
        return None
    try:
        detail = response.json().get("detail")
    except Exception:  # noqa: BLE001
        detail = None
    if not isinstance(detail, str) or not detail.strip():
        return None
    headers: dict = {}
    retry = (getattr(response, "headers", None) or {}).get("Retry-After")
    if retry:
        headers["Retry-After"] = str(retry)
    return 503, detail, headers


CHECKLIST_APPLICATIONS = ("checklist_check", "checklist_draft")


# ── review diagnostics stay with the admin ───────────────────────────────────
# A plan review's result can carry `rejected_candidates`: what the vision read raised and the review did not
# keep. They are unconfirmed, and are diagnostics for an authorised review, not conversation content. The full
# result is always stored. In an answer to anyone but the admin the list is replaced by
# `rejected_candidates_count`; the admin reads the records through /api/admin/review/rejected-candidates.
# A result with no such list is returned exactly as it is.
#
# ONE function decides this, `_public`, and every route that hands orchestrator result data to a signed-in
# user goes through it: job status, job result, job cancel, and a conversation's messages. The field is
# removed by NAME wherever it sits and whatever it holds (a list, a mapping, a string; on the envelope, under
# `result`, nested in another field or in a row of a list), so a result shaped differently from today's cannot
# carry it past. The text saved as the conversation message is derived from the same redacted view
# (`_derive_content`), because that text is also what search and the review queue show.
_REJECTED_KEY = "rejected_candidates"
_REDACT_MAX_DEPTH = 64      # a result is a few levels deep; anything nested past this is not relayed to a member


def _rejected_candidates(envelope: Any) -> Optional[list]:
    inner = envelope.get("result") if isinstance(envelope, dict) else None
    output = inner.get("output") if isinstance(inner, dict) else None
    found = output.get(_REJECTED_KEY) if isinstance(output, dict) else None
    return found if isinstance(found, list) else None


def _without_rejected(value: Any, depth: int = 0) -> tuple:
    """(value with every `rejected_candidates` removed, whether anything was removed). The original object is
    returned untouched when there is nothing to remove. A mapping that held the field gains
    `rejected_candidates_count` when the field was a list or a mapping."""
    if not isinstance(value, (dict, list)):
        return value, False
    if depth >= _REDACT_MAX_DEPTH:
        return None, True
    changed = False
    if isinstance(value, list):
        out_list = []
        for item in value:
            clean, hit = _without_rejected(item, depth + 1)
            changed = changed or hit
            out_list.append(clean)
        return (out_list, True) if changed else (value, False)
    out: dict = {}
    for key, item in value.items():
        if key == _REJECTED_KEY:
            changed = True
            continue
        clean, hit = _without_rejected(item, depth + 1)
        changed = changed or hit
        out[key] = clean
    if not changed:
        return value, False
    held = value.get(_REJECTED_KEY)
    if isinstance(held, (list, dict)):
        out["rejected_candidates_count"] = len(held)
    return out, True


def _public(data: Any, user: dict) -> Any:
    """Orchestrator result data as this user may have it: whole for the admin, without the discarded
    candidates for anyone else. Applied at every exit; see the note above."""
    if user.get("role") == ADMIN_ROLE:
        return data
    return _without_rejected(data)[0]


def _public_result(envelope: Any, user: dict) -> Any:
    """The orchestrator's result as this user may have it."""
    return _public(envelope, user)


def _public_message(message: dict, user: dict) -> dict:
    meta = message.get("meta")
    if not isinstance(meta, (dict, list)):
        return message
    clean = _public(meta, user)
    return message if clean is meta else {**message, "meta": clean}


@app.get("/api/admin/review/rejected-candidates")
def admin_rejected_candidates(job_id: Optional[str] = None, message_id: Optional[str] = None,
                              admin: dict = Depends(require_admin)) -> dict:
    """The candidates a plan review discarded, for one job or one result message, whoever ran it. Read-only.
    They were not confirmed and are not findings."""
    if bool(job_id) == bool(message_id):
        raise HTTPException(400, "Name one job_id or one message_id.")
    # A stored record that cannot be read (damaged metadata, or a shape this code does not know) is answered
    # plainly, never with a server error, and is not audited as read.
    unreadable = HTTPException(422, "The saved result for that job or message could not be read.")
    try:
        message = store.job_result_message(job_id) if job_id else store.get_message(message_id)
    except (ValueError, TypeError, AttributeError, KeyError):
        raise unreadable from None
    if not message or message.get("role") != "assistant":
        raise HTTPException(400, "no saved result for that job or message")
    meta = message.get("meta")
    if not isinstance(meta, dict):
        raise unreadable
    output: Any = meta
    for key in ("raw", "result", "output"):     # a level that is absent is an empty result; a wrong type is damage
        output = output.get(key)
        if output is None:
            output = {}
        if not isinstance(output, dict):
            raise unreadable
    held = output.get(_REJECTED_KEY)
    if held is not None and not (isinstance(held, list) and all(isinstance(c, dict) for c in held)):
        raise unreadable
    rejected = held or []
    store.record_audit(admin["username"], "admin.review_diagnostics", target=str(meta.get("job_id") or message["id"]),
                       detail=f"{len(rejected)} rejected candidate(s) read")
    return {"job_id": meta.get("job_id"), "message_id": message["id"], "conversation_id": message["conversation_id"],
            "owner": store._account_name(store.message_owner(message["id"]) or ""),
            "vision": output.get("vision") if isinstance(output.get("vision"), dict) else {},
            "count": len(rejected), "rejected_candidates": rejected}


@app.post("/api/jobs")
def submit_job(body: JobBody, user: dict = Depends(current_user)) -> dict:
    mode = live_modes.by_id(body.mode)
    if not mode:
        raise HTTPException(400, f"unknown mode {body.mode!r}")
    instruction = body.instruction.strip()
    if not instruction:
        raise HTTPException(400, "empty instruction")

    # A job's capability is its mode. Declaring it is what records it on a new conversation.
    declared = _declared_capability(body.capability)
    if declared and declared != mode["id"]:
        raise HTTPException(400, "capability must be the same as mode")

    # conversation: reuse or create (title from the first instruction)
    cid = body.conversation_id
    if cid:
        conversation = store.get_conversation(user["id"], cid)
        if not conversation:
            raise HTTPException(404, "conversation not found")
        _refuse_other_capability(conversation, mode["id"])   # before anything is written or submitted
    if not cid:
        cid = store.create_conversation(user["id"], title=instruction, mode=mode["id"], capability=declared)

    files = [f for f in (body.files or []) if f]
    meta = {"mode": mode["id"]}
    if files:
        meta["files"] = [Path(f).name for f in files]
    checklist_id = body.checklist_id if mode["application"] in CHECKLIST_APPLICATIONS else None
    if checklist_id:
        meta["checklist_id"] = checklist_id
    store.add_message(cid, "user", instruction, meta=meta)

    # A conversation with uploads is a session: ground on the session, then the curated corpus.
    # A checklist runs only when one was chosen. A typed follow-up there is a question about the documents.
    application, parameters = mode["application"], dict(mode["parameters"])
    if checklist_id:
        parameters["checklist_id"] = checklist_id
        if body.draft_narrative:
            parameters["draft_narrative"] = True
    if mode["application"] == "rendering_refinement" and body.refinement_type:
        parameters["refinement_type"] = body.refinement_type
    model = _selected_model(user["id"], uploads.node_models(ORCH_URL))
    if model:
        parameters["model"] = model
    if mode["application"] == "general_assist" and _MENTIONS_UPLOADS.search(instruction):
        parameters["your_uploads"] = _your_uploads(user["id"])
    if mode["application"] == "plan_review" and not body.run_review:
        application, parameters = "general_assist", {**parameters, "mode": "knowledge_qa"}
    if store.conversation_has_uploads(cid):
        parameters["session_id"] = cid
        question = mode["id"] in ("document_read", "general_assist") \
            or (mode["application"] in CHECKLIST_APPLICATIONS and not checklist_id)
        if question and not files:
            application, parameters["mode"] = "general_assist", "knowledge_qa"

    # submit through the proven Gateway contract → real orchestrator
    try:
        job_id = gateway.submit_job(
            application,
            instruction=instruction,
            files=files or None,
            parameters=parameters,
        )
    except Exception as e:  # noqa: BLE001
        refused = _submission_refusal(e)
        status, detail, headers = (refused if refused else (502, "The orchestrator is unavailable.", {}))
        try:
            store.add_message(cid, "assistant", detail, meta={"status": "failed"})
        except Exception:  # noqa: BLE001 — still tell the client even if history cannot be saved
            pass
        raise HTTPException(status, detail, headers=headers or None)

    store.record_job(job_id, cid, user["id"], mode["id"])
    return {"job_id": job_id, "conversation_id": cid}


def _own_job(job_id: str, user: dict) -> dict:
    """A job belongs to whoever submitted it. Reading another user's reads as not found, and
    the organization-wide view of flagged results is the review queue."""
    job = store.get_job(job_id)
    if not job or job["user_id"] != user["id"]:
        raise HTTPException(404, "job not found")
    return job


@app.get("/api/jobs/{job_id}/image")
def job_image(job_id: str, user: dict = Depends(current_user)) -> Response:
    _own_job(job_id, user)
    try:
        data = uploads.render_image(ORCH_URL, job_id)
    except uploads.Refused as e:
        raise HTTPException(e.status, e.detail) from None
    if data is None:
        raise HTTPException(404, "no image for this job")
    return Response(data, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.get("/api/jobs/{job_id}/annotated")
def job_annotated(job_id: str, user: dict = Depends(current_user)) -> Response:
    """The annotated plan a plan review made. Only the person whose review it was can have it."""
    job = _own_job(job_id, user)
    try:
        data = uploads.review_file(ORCH_URL, job_id, job["conversation_id"])
    except uploads.Refused as e:
        raise HTTPException(e.status, e.detail) from None
    if data is None:
        raise HTTPException(404, "This annotated plan is no longer available.")
    kind = _export_kind(job_id)
    headers = {"Cache-Control": "no-store",
               "Content-Disposition": f'attachment; filename="{_EXPORT_NAMES.get(kind, "plan-review")}-{job_id[:8]}.pdf"'}
    if kind:
        headers["X-ALIS-Export-Kind"] = kind
    return Response(data, media_type="application/pdf", headers=headers)


# What the review's file is, in its name. A review that marked nothing writes a report, not an annotated plan.
# A result that doesn't say (every one made before `export_kind`) keeps the name it always had.
_EXPORT_NAMES = {"annotated_plan": "plan-review", "report_only": "plan-review-report",
                 "report_with_clean_copy": "plan-review-report-and-plan"}


def _export_kind(job_id: str) -> Optional[str]:
    message = store.job_result_message(job_id)
    output = (((message or {}).get("meta") or {}).get("raw") or {}).get("result") if message else None
    output = output.get("output") if isinstance(output, dict) else None
    kind = output.get("export_kind") if isinstance(output, dict) else None
    return kind if kind in _EXPORT_NAMES else None


def _call_orchestrator(run, unavailable: str = "The orchestrator is unavailable."):
    """Relay a live orchestrator call. Connection failures become HTTP 502 with a public
    message. The job row is left unchanged — an outage is not a completion."""
    try:
        return run()
    except Exception as e:  # noqa: BLE001 — never leak a stack or the service token
        refused = _orchestrator_refusal(e)
        if refused:
            raise HTTPException(refused[0], refused[1]) from None
        raise HTTPException(502, unavailable) from None


@app.get("/api/jobs/{job_id}/status")
def job_status(job_id: str, user: dict = Depends(current_user)) -> dict:
    """Ownership first. An orchestrator outage is 502, never an uncaught ConnectionError
    and never a fabricated completed payload. Same relay boundary as cancel/result."""
    _own_job(job_id, user)
    return _public_result(_call_orchestrator(lambda: gateway.status(job_id)), user)


def _derive_content(result_obj: dict) -> str:
    """Pull a human-readable string out of the heterogeneous job result output."""
    output = (result_obj or {}).get("output")
    if is_compliance_report(output):
        return render_compliance_report(output)
    if is_extraction(output):
        return render_extraction(output)
    if is_render_job(output):
        return render_refinement(output)
    if isinstance(output, dict):
        for k in ("answer", "text", "summary", "draft", "echo"):
            if isinstance(output.get(k), str) and output[k].strip():
                return output[k]
    if isinstance(output, str):
        return output
    # Last resort: the output itself, as text. This text is saved as the conversation message, which search
    # and the review queue also show, so it is made from the redacted view for everyone (see `_public`).
    import json as _json
    return _json.dumps(_without_rejected(output)[0], indent=2) if output is not None else "(no output)"


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str, user: dict = Depends(current_user)) -> dict:
    """Ask the orchestrator to stop a queued or running job. Completion can still win.
    A missing cancel method is 404, matching an older orchestrator that has no such route."""
    _own_job(job_id, user)
    try:
        return _public(gateway.cancel(job_id), user)
    except RuntimeError:
        raise HTTPException(404, "job not found")
    except Exception as e:  # noqa: BLE001 — preserve the same safe relay boundary as status/result
        refused = _orchestrator_refusal(e)
        if refused:
            raise HTTPException(refused[0], refused[1])
        raise HTTPException(502, "orchestrator unavailable; cancellation was not confirmed") from None


# A terminal result can legitimately carry output=None: the orchestrator deliberately REFUSED the request
# (e.g. a document_read outside the read-only source root) and flagged it for review. That is a permanent,
# real result — not the transient "artifact missing" state (retention expired / corrupt) that warrants a
# 503 retry. Distinguish them by a terminal detail or the review flag. An access-denied provenance can also
# embed the denied path and the source_root, so it is replaced with a path-free summary before it is returned
# or persisted — a refusal must never disclose a protected filesystem path.
_SAFE_REFUSAL_MESSAGE = {
    "source_access_denied": "That document is outside this workspace's permitted source location, so it was "
                            "refused. Only documents inside the shared corpus can be read. Flagged for review.",
    "missing file": "No document was provided to read. Flagged for review.",
}


def _is_review_refusal(status, inner, res) -> bool:
    """A terminal result with no output that is a deliberate refusal / review, not a missing artifact."""
    if status not in ("completed", "needs_review") or not isinstance(inner, dict):
        return False
    if inner.get("output") is not None:
        return False
    return bool((inner.get("detail") or "").strip()) or bool(res.get("requires_human_review"))


def _sanitize_refusal(res: dict, inner: dict):
    """(path-safe envelope, path-safe user message) for a review-required refusal. An access-denied
    provenance may carry the denied path and the source_root, so it is dropped for a canned summary."""
    detail = (inner.get("detail") or "").strip()
    message = _SAFE_REFUSAL_MESSAGE.get(detail) or "The request was refused and flagged for review."
    if detail == "source_access_denied":
        safe = "SOURCE ACCESS DENIED: the requested document is outside the permitted source location."
        inner = {**inner, "provenance_summary": safe, "log": []}
        res = {**res, "result": inner, "provenance_summary": safe}
    return res, message


@app.get("/api/jobs/{job_id}/result")
def job_result(job_id: str, user: dict = Depends(current_user)) -> dict:
    """Ownership first. An orchestrator outage is 502, never an uncaught ConnectionError."""
    job = _own_job(job_id, user)
    res = _call_orchestrator(lambda: gateway.result(job_id))
    status = res.get("status")
    # A terminal status without its durable artifact is not a successful result. This can
    # happen after the orchestrator's bounded Redis retention expires or after a corrupt
    # result is rejected during recovery. Never turn that state into HTTP 200/output=null.
    inner0 = res.get("result") if isinstance(res.get("result"), dict) else None
    if status in ("completed", "needs_review") and inner0 is None:
        raise HTTPException(503, "The job completed, but its result is temporarily unavailable. Retry or rerun it.")
    # A deliberate refusal (output=None WITH a terminal detail or the review flag) is a permanent result,
    # not a transient outage: return it structured (path-sanitised) instead of a misleading 503 retry.
    review_refusal = _is_review_refusal(status, inner0, res)
    if status in ("completed", "needs_review") and inner0.get("output") is None and not review_refusal:
        raise HTTPException(503, "The job completed, but its output is unavailable. Retry or rerun it.")
    refusal_message = None
    if review_refusal:
        res, refusal_message = _sanitize_refusal(res, inner0)
    # persist the assistant message once, when the job first reaches a terminal state
    if not job["saved"] and status in ("completed", "needs_review", "failed"):
        inner = res.get("result") or {}
        failure = res.get("failure") if isinstance(res.get("failure"), dict) else None
        content = (refusal_message if refusal_message is not None
                   else _derive_content(inner) if status != "failed"
                   else (failure.get("message") if failure else (inner.get("detail") or "Job failed.")))
        meta = {
            "job_id": job_id,
            "status": status,
            "requires_human_review": bool(res.get("requires_human_review")),
            "provenance_summary": res.get("provenance_summary"),
            "sources": (inner.get("output") or {}).get("sources") if isinstance(inner.get("output"), dict) else None,
            "citations": (inner.get("output") or {}).get("citations") if isinstance(inner.get("output"), dict) else None,
            "raw": res,
            "failure": failure,
        }
        if is_render_job(inner.get("output")) and inner["output"].get("output_image_ref"):
            meta["image_job"] = job_id
        if isinstance(inner.get("output"), dict) and inner["output"].get("annotated_file"):
            meta["review_job"] = job_id
        # The message text has a ceiling (reports.MAX_MESSAGE_CHARS); `meta.raw` is the full result, always.
        store.save_job_result_once(job_id, job["conversation_id"], bounded_text(str(content)), meta)
    return _public_result(res, user)


# ── routes: which model answers ──────────────────────────────────────────────
# The admin sets which of the node's models may be used, and the default. Each user picks among those for themselves.
# It's one shared machine: the node refuses anything that doesn't fit, here and again when a job runs.
ENGINE_LOCAL = "local:"


def _engine_policy(inventory: dict) -> tuple:
    """(the default, the allowed names). Until the admin says otherwise, the configured model and whatever could ever fit."""
    names = [m["name"] for m in inventory["models"] if m["fits_ever"]]
    allowed = [n for n in store.get_system_setting("models_allowed", names) if n in names]
    default = store.get_system_setting("models_default", inventory.get("default"))
    if default not in allowed:
        default = inventory.get("default") if inventory.get("default") in allowed else (allowed[0] if allowed else None)
    return default, allowed


# Only a question that could be about uploads carries this user's upload history along with it.
_MENTIONS_UPLOADS = re.compile(r"upload|\b(?:file|document|doc|pdf)s?\b|\badded\b|\bindexed\b|\bingested\b", re.IGNORECASE)


def _your_uploads(user_id: str) -> list[dict]:
    return [{"filename": u["filename"], "conversation": u["conversation"],
             "when": datetime.fromtimestamp(u["created_at"]).astimezone().strftime("%B %-d, %Y at %-I:%M %p %Z")}
            for u in store.recent_uploads(user_id)]


def _selected_model(user_id: str, inventory: Optional[dict]) -> Optional[str]:
    """This user's model, if it's still allowed, else the default. None if the node can't say."""
    if not inventory:
        return None
    default, allowed = _engine_policy(inventory)
    chosen = store.get_settings(user_id).get("engine", "")
    name = chosen[len(ENGINE_LOCAL):] if chosen.startswith(ENGINE_LOCAL) else None
    return name if name in allowed else default


class EngineBody(BaseModel):
    engine: str


@app.get("/api/engines")
def engines(user: dict = Depends(current_user)) -> dict:
    """What this user may choose to answer them, and which they have now."""
    inventory = uploads.node_models(ORCH_URL)
    if not inventory:
        return {"engines": [], "selected": None, "available": False}
    default, allowed = _engine_policy(inventory)
    selected = _selected_model(user["id"], inventory)
    rows = [_public_engine_row(m, default) for m in inventory["models"] if m["name"] in allowed]
    routing = _public_routing(inventory.get("routing"))
    _apply_routing(rows, routing, default)
    return {"engines": rows, "selected": f"{ENGINE_LOCAL}{selected}" if selected else None,
            "available": True, **({"routing": routing} if routing else {})}


_ENGINE_PASSTHROUGH = ("fits_ever", "needs_gb", "family", "quantization", "runtime_state", "resident", "serving", "disabled")
_ROUTING_PUBLIC = ("tier", "model", "service", "installed", "available", "resident", "state")


def _public_routing(raw: object) -> dict:
    """Return tier state without exposing internal model endpoints."""
    if not isinstance(raw, dict):
        return {}
    public = {}
    for tier, item in raw.items():
        if not isinstance(item, dict) or not item.get("model"):
            continue
        public[str(tier)] = {key: item[key] for key in _ROUTING_PUBLIC if key in item}
    return public


def _apply_routing(rows: list, routing: dict, default: Optional[str]) -> None:
    """Overlay runtime routing, including configured models absent from Ollama tags."""
    by_name = {row["name"]: row for row in rows}
    for item in routing.values():
        name = item.get("model")
        if not name:
            continue
        resident = item.get("resident") is True
        row = by_name.get(name)
        if row is None:
            row = {"id": f"{ENGINE_LOCAL}{name}", "name": name, "kind": "local",
                   "where": "on-prem", "shared": True, "parameters": None,
                   "size_gb": None, "loaded": resident, "fits_now": item.get("available") is True,
                   "vision": item.get("tier") == "vision", "last_load_seconds": None,
                   "is_default": name == default}
            rows.append(row)
            by_name[name] = row
        if item.get("state") is not None:
            row["runtime_state"] = item["state"]
        row["resident"] = resident
        row["serving"] = resident
        if item.get("installed") is not None:
            row["installed"] = item["installed"]


def _public_engine_row(m: dict, default: Optional[str]) -> dict:
    row = {"id": f"{ENGINE_LOCAL}{m['name']}", "name": m["name"], "kind": "local",
           "where": "on-prem", "shared": True, "parameters": m.get("parameters"),
           "size_gb": m.get("size_gb"), "loaded": bool(m.get("loaded")),
           "fits_now": bool(m.get("fits_now")), "vision": bool(m.get("vision")),
           "last_load_seconds": m.get("last_load_seconds"), "is_default": m["name"] == default}
    for key in _ENGINE_PASSTHROUGH:
        if key in m and m[key] is not None:
            row[key] = m[key]
    return row


@app.put("/api/me/engine")
def my_engine(body: EngineBody, user: dict = Depends(current_user)) -> dict:
    """Switch which model answers this user, loading it now so the wait happens here, and say how long it took.
    It's saved only once it has loaded, so a choice that doesn't fit leaves the working one in place."""
    inventory = uploads.node_models(ORCH_URL)
    if not inventory:
        raise HTTPException(503, "The compute node can't list its models right now.")
    _, allowed = _engine_policy(inventory)
    name = body.engine[len(ENGINE_LOCAL):] if body.engine.startswith(ENGINE_LOCAL) else None
    if name not in allowed:
        raise HTTPException(400, "That model isn't available to choose.")
    try:
        loaded = uploads.node_load_model(ORCH_URL, name)
    except uploads.Refused as e:
        raise HTTPException(e.status, e.detail) from None
    store.set_setting(user["id"], "engine", body.engine)
    store.record_audit(user["username"], "engine.selected", target=body.engine, detail=f"{loaded['seconds']}s" + (" (already loaded)" if loaded["already_loaded"] else ""))
    return {"engine": body.engine, **loaded}


# ── routes: what's your own: settings, secrets, connectors ───────────────────
# Every route here takes the user from the session and no user id from the request, so there's no way to name someone
# else's. A connector or secret that isn't yours answers as if it doesn't exist.
_SECRET_NAME = re.compile(r"[A-Za-z0-9._:-]{1,80}")
MAX_SECRET_CHARS = 16384
# The settings a user has, with what each accepts. Anything else is refused.
USER_SETTINGS: dict = {"sidebar_collapsed": lambda v: isinstance(v, bool),
                       # Versioned ids of the landing's suggestion cards the user dismissed. Bounded
                       # so one account can't store an unbounded blob; per-user, so no cross-account leak.
                       "dismissed_suggestions": lambda v: (
                           isinstance(v, list) and len(v) <= 200
                           and all(isinstance(x, str) and 0 < len(x) <= 80 for x in v)
                       ),
                       }


class SettingBody(BaseModel):
    value: Any


class SecretBody(BaseModel):
    value: str


class ConnectorBody(BaseModel):
    type: str
    name: str
    config: dict = {}


@app.get("/api/me/settings")
def my_settings(user: dict = Depends(current_user)) -> dict:
    return {"settings": store.get_settings(user["id"])}


@app.put("/api/me/settings/{key}")
def my_setting(key: str, body: SettingBody, user: dict = Depends(current_user)) -> dict:
    check = USER_SETTINGS.get(key)
    if not check or not check(body.value):
        raise HTTPException(400, "That setting or value isn't accepted.")
    store.set_setting(user["id"], key, body.value)
    return {"settings": store.get_settings(user["id"])}


@app.get("/api/me/secrets")
def my_secrets(user: dict = Depends(current_user)) -> dict:
    """Names and dates only. A secret can be replaced or removed here, and never read back."""
    return {"secrets": store.list_secrets(user["id"])}


@app.put("/api/me/secrets/{name}")
def my_secret_put(name: str, body: SecretBody, user: dict = Depends(current_user)) -> dict:
    if not _SECRET_NAME.fullmatch(name) or not body.value or len(body.value) > MAX_SECRET_CHARS:
        raise HTTPException(400, "That secret's name or value isn't accepted.")
    store.put_secret(user["id"], name, body.value)
    store.record_audit(user["username"], "secret.saved", target=name)   # the name only
    return {"secrets": store.list_secrets(user["id"])}


@app.delete("/api/me/secrets/{name}")
def my_secret_delete(name: str, user: dict = Depends(current_user)) -> dict:
    if not store.delete_secret(user["id"], name):
        raise HTTPException(404, "Not Found")
    store.record_audit(user["username"], "secret.removed", target=name)
    return {"secrets": store.list_secrets(user["id"])}


@app.get("/api/me/connectors")
def my_connectors(user: dict = Depends(current_user)) -> dict:
    return {"connectors": store.list_connectors(user["id"]), "types": store.connector_types()}


@app.post("/api/me/connectors", status_code=201)
def my_connector_add(body: ConnectorBody, user: dict = Depends(current_user)) -> dict:
    try:
        connector = store.add_connector(user["id"], body.type, body.name, body.config)
    except UserError as e:
        raise HTTPException(400, str(e)) from None
    store.record_audit(user["username"], "connector.added", target=connector["id"], detail=f"{body.type}: {connector['name']}")
    return {"connector": connector}


@app.delete("/api/me/connectors/{connector_id}")
def my_connector_delete(connector_id: str, user: dict = Depends(current_user)) -> dict:
    if not store.delete_connector(user["id"], connector_id):
        raise HTTPException(404, "Not Found")
    store.record_audit(user["username"], "connector.removed", target=connector_id)
    return {"deleted": connector_id}


@app.post("/api/me/connectors/{connector_id}/test")
def my_connector_test(connector_id: str, user: dict = Depends(current_user)) -> dict:
    """Probe a connector's MCP transport: start the configured server, initialize, list tools, close.
    It never calls a tool and never transmits user data. The launch command is taken from a
    deployment allowlist keyed by connector TYPE (ALIS_MCP_COMMANDS), never from user input, so this
    cannot run an arbitrary command. A type that has no server-side transport configured answers
    honestly rather than pretending to be connected."""
    conn = next((c for c in store.list_connectors(user["id"]) if c.get("id") == connector_id), None)
    if not conn:
        raise HTTPException(404, "Not Found")
    type_id = conn.get("type_id") or conn.get("type")
    if type_id not in {t["id"] for t in store.connector_types(approved_only=True)}:
        raise HTTPException(409, "This connector type isn't approved on this deployment.")
    try:
        commands = json.loads(os.getenv("ALIS_MCP_COMMANDS", "{}"))
    except ValueError:
        commands = {}
    command = commands.get(type_id) if isinstance(commands, dict) else None
    if not (isinstance(command, list) and command and all(isinstance(x, str) for x in command)):
        store.record_audit(user["username"], "connector.test", target=connector_id, detail=f"{type_id}: no transport configured")
        return {"ok": False, "status": "no_transport",
                "detail": "No MCP transport is configured on this host for this connector type. "
                          "A deployment enables live testing by vetting a launch command in ALIS_MCP_COMMANDS."}
    from mcp_client import connectivity_test
    result = connectivity_test(command, timeout=15.0)
    store.record_audit(user["username"], "connector.test", target=connector_id,
                       detail=f"{type_id}: {'ok' if result.get('ok') else 'failed'}")
    # Honest status: only 'connected' when the probe actually initialized.
    return {"status": "connected" if result.get("ok") else "unreachable", **result}


# ── external AI providers (user-owned keys; every request leaves the building) ─────────────────────
AI_PROVIDER_DISCLOSURE = ("These are external services. Selecting one routes that request's content "
                          "outside the building; local inference stays the default.")
AI_PROVIDER_KINDS = {
    "openai_compatible": ("OpenAI-compatible API", "A user's own API key against an OpenAI-compatible base URL. "
                          "Consumer chat subscriptions and browser session tokens are not supported."),
}


def _ai_providers(user_id: str) -> list:
    v = store.get_settings(user_id).get("ai_providers")
    return v if isinstance(v, list) else []


class AIProviderBody(BaseModel):
    name: str
    base_url: str
    api_key: str
    kind: str = "openai_compatible"


def _require_ai_providers() -> None:
    if not ai_providers.enabled():
        raise HTTPException(403, "External AI providers are turned off on this deployment.")


@app.get("/api/me/ai-providers")
def my_ai_providers(user: dict = Depends(current_user)) -> dict:
    """Metadata only. Keys are stored encrypted per user and are never returned here. `enabled` says
    whether the deployment allows external providers; stored ones are listed either way so they can be
    removed."""
    return {"enabled": ai_providers.enabled(), "providers": _ai_providers(user["id"]),
            "disclosure": AI_PROVIDER_DISCLOSURE}


@app.post("/api/me/ai-providers", status_code=201)
def my_ai_provider_add(body: AIProviderBody, user: dict = Depends(current_user)) -> dict:
    _require_ai_providers()
    if body.kind not in ai_providers.SUPPORTED_KINDS:
        raise HTTPException(400, "That provider kind isn't supported. Use a user-owned key against an OpenAI-compatible base URL.")
    name = (body.name or "").strip()[:80]
    base_url = (body.base_url or "").strip()[:300]
    if not name or not base_url.startswith(("http://", "https://")):
        raise HTTPException(400, "A name and an http(s) base URL are required.")
    if not (body.api_key or "").strip():
        raise HTTPException(400, "An API key is required.")
    refused = ai_providers.destination_error(base_url)
    if refused:
        raise HTTPException(400, f"That base URL can't be used: {refused}.")
    providers = _ai_providers(user["id"])
    if len(providers) >= 20:
        raise HTTPException(400, "Too many providers.")
    pid = uuid.uuid4().hex
    store.put_secret(user["id"], f"aiprovider:{pid}", body.api_key.strip())  # encrypted; never returned
    meta = {"id": pid, "name": name, "base_url": base_url, "kind": body.kind, "external": True}
    store.set_setting(user["id"], "ai_providers", [*providers, meta])
    result = ai_providers.verify(base_url, body.api_key.strip())
    store.record_audit(user["username"], "ai_provider.added", target=pid,
                       detail=f"{name}: {'verified' if result.get('ok') else 'unverified'}")  # no key in the record
    return {"provider": meta, "verification": {"status": "connected" if result.get("ok") else "unverified", **result}}


@app.post("/api/me/ai-providers/{provider_id}/verify")
def my_ai_provider_verify(provider_id: str, user: dict = Depends(current_user)) -> dict:
    _require_ai_providers()
    meta = next((x for x in _ai_providers(user["id"]) if x.get("id") == provider_id), None)
    if not meta:
        raise HTTPException(404, "Not Found")
    key = store.read_secret(user["id"], f"aiprovider:{provider_id}")
    if not key:
        raise HTTPException(409, "This provider has no stored key.")
    result = ai_providers.verify(meta["base_url"], key)
    store.record_audit(user["username"], "ai_provider.verify", target=provider_id, detail="ok" if result.get("ok") else "failed")
    return {"status": "connected" if result.get("ok") else "unverified", "external": True, **result}


class AIChatBody(BaseModel):
    model: str
    message: str
    consent: bool = False


@app.post("/api/me/ai-providers/{provider_id}/chat")
def my_ai_provider_chat(provider_id: str, body: AIChatBody, user: dict = Depends(current_user)) -> dict:
    """Route one message to the user's external provider. External transfer is opt-in per request
    (consent), server-side selected by id, bounded, and audited WITHOUT the content or the key. Local
    inference stays the default; this endpoint is only reached by an explicit external selection."""
    _require_ai_providers()
    meta = next((x for x in _ai_providers(user["id"]) if x.get("id") == provider_id), None)
    if not meta:
        raise HTTPException(404, "Not Found")
    if body.consent is not True:
        raise HTTPException(403, "Sending this to an external provider needs explicit consent for this request.")
    msg = (body.message or "").strip()
    if not msg:
        raise HTTPException(400, "empty message")
    if len(msg) > 16000:
        raise HTTPException(413, "This message is too long to send to an external provider.")
    model = (body.model or "").strip()[:120]
    key = store.read_secret(user["id"], f"aiprovider:{provider_id}")
    if not key:
        raise HTTPException(409, "This provider has no stored key.")
    result = ai_providers.chat(meta["base_url"], key, model, [{"role": "user", "content": msg}])
    store.record_audit(user["username"], "ai_provider.chat", target=provider_id,
                       detail=f"{meta['name']} {model}: {'ok' if result.get('ok') else 'failed'}")  # no content, no key
    if not result.get("ok"):
        raise HTTPException(429 if result.get("retry") else 502, result.get("error", "The external request failed."))
    return {"content": result["content"], "model": result.get("model"), "external": True, "provider": provider_id}


@app.delete("/api/me/ai-providers/{provider_id}")
def my_ai_provider_delete(provider_id: str, user: dict = Depends(current_user)) -> dict:
    providers = _ai_providers(user["id"])
    if not any(x.get("id") == provider_id for x in providers):
        raise HTTPException(404, "Not Found")
    store.set_setting(user["id"], "ai_providers", [x for x in providers if x.get("id") != provider_id])
    store.delete_secret(user["id"], f"aiprovider:{provider_id}")  # revocation: the key is gone
    store.record_audit(user["username"], "ai_provider.removed", target=provider_id)
    return {"deleted": provider_id}


@app.get("/api/admin/ai-providers")
def admin_ai_providers(admin: dict = Depends(require_admin)) -> dict:
    """What the deployment allows for external AI providers, for the admin to read. Read-only by design: the
    switch is the service's own configuration, so there is nothing here to change it with. This reads the
    process environment and local counts. It resolves no name, opens no connection and contacts no provider."""
    private_hosts = sorted({h.strip().lower() for h in os.getenv("ALIS_AI_PROVIDER_PRIVATE_HOSTS", "").split(",") if h.strip()})
    return {
        "enabled": ai_providers.enabled(),
        "default_inference": "local",
        "managed_by": "server_configuration",
        "runtime_toggle": False,
        "restart_required": True,
        "setting": {"name": "ALIS_AI_PROVIDERS_ENABLED", "on_value": "1",
                    "present": os.getenv("ALIS_AI_PROVIDERS_ENABLED") is not None,
                    "service": "the UI API service"},
        "kinds": [{"id": k, "label": AI_PROVIDER_KINDS.get(k, (k, ""))[0], "description": AI_PROVIDER_KINDS.get(k, (k, ""))[1]}
                  for k in ai_providers.SUPPORTED_KINDS],
        "private_hosts": private_hosts,
        "disclosure": AI_PROVIDER_DISCLOSURE,
        "usage": store.ai_provider_usage(),
    }


# ── routes: review / sign-off (user|admin; the organization's flagged queue) ─────
# The decision-of-record for a flagged result. Durable in the BFF (store.review_decisions),
# NOT on the orchestrator (whose results are ephemeral RAM). Every sign-off is bound to the
# exact bytes reviewed by an artifact hash and appends to the immutable audit log.
@app.get("/api/review/queue")
def review_queue(state: Optional[str] = None, limit: int = 100,
                 reviewer: dict = Depends(require_reviewer)) -> dict:
    """Results flagged for human review: your own, or everyone's for the admin. `state` optionally
    filters: pending | approved | rejected | stale."""
    owner = None if reviewer.get("role") == ADMIN_ROLE else reviewer["id"]
    return {"queue": store.flagged_queue(state=state, limit=limit, owner=owner)}


@app.get("/api/review/{message_id}")
def review_item(message_id: str, reviewer: dict = Depends(require_reviewer)) -> dict:
    """One flagged result: its current decision, the live artifact hash the reviewer must echo
    back on sign-off, and whether an existing sign-off has gone stale (bytes changed under it)."""
    item = store.get_review_item(message_id) if _may_review(reviewer, message_id) else None
    if not item:
        raise HTTPException(404, "no such result awaiting review")
    return {"item": item}


@app.post("/api/review/{message_id}/signoff")
def review_signoff(message_id: str, body: SignoffBody,
                   reviewer: dict = Depends(require_reviewer)) -> dict:
    """Record a durable sign-off (approved|rejected) on a flagged result. Gated to
    user|admin. The sign-off is BOUND to the bytes reviewed: `artifact_hash` must match
    the result's current hash, or it is refused (409, re-review) with nothing written — a
    stale sign-off can never silently certify different bytes. Reviewer identity + note +
    timestamp are persisted and an audit row is appended."""
    if not _may_review(reviewer, message_id):
        raise HTTPException(404, "no such result awaiting review")
    try:
        item = store.record_review_decision(
            message_id=message_id,
            state=body.decision,
            reviewer_id=reviewer["id"],
            reviewer_name=reviewer.get("display_name") or reviewer["username"],
            expected_hash=body.artifact_hash,
            note=(body.note or "").strip(),
        )
    except ReviewError as e:
        status = {"not_found": 404, "bad_state": 400, "artifact_changed": 409}.get(e.code, 400)
        raise HTTPException(status, str(e)) from None
    return {"ok": True, "item": item}
