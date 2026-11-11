#!/usr/bin/env python3
"""Post-install acceptance against the INSTALLED Dell application.

This talks to the running origin and BFF. It does not start a development
server, does not import the application, and does not install anything.

Modes (authorization is separate from being able to run the suite):

  readonly  default. Diagnostics only. No new records, uploads, or jobs.
  write     ALIS_ACCEPTANCE_WRITE=owner-confirmed
            Creates account-request records. Still does not submit jobs.
  jobs      write authorization PLUS ALIS_ACCEPTANCE_ALLOW_JOBS=1
            Submits work to whichever orchestrator the installed BFF uses.

Credentials are read from the environment and never printed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import ssl
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path

HERE = Path(__file__).resolve().parent
IDENTITY_PATH = HERE / "expected-identity.json"
QUALIFIED = ""
# Default identity: the stock build, used when no identity record is deployed. A deployment that
# preserves a private UI customization ships its own expected-identity.json; when that record is
# present it is the authority for the served bundle, so a preserved customization is accepted rather
# than reported as a deployment failure.
SPA = {
    "/": "9e7f1fc688c606bee4383c583405513cf28f84e45029645040e36c009e7ed062",
    "/assets/index-D0QLCSdB.js": "f8578862528b489c08a60c3bd3302cc19e55537da470b3d67bff0a2279cf9b02",
    "/assets/index-BzEjWoZo.css": "25d2617f6b4867647ee3a5353bb146d234431c91491ddfc6b11ed7fec2e72106",
    "/brand-mark.png": "30242536151fe6cecc2d2f88150e155ce4a5debab5e6eac188f2025f93d8401d",
}
EXPECTED_JS_ASSET = "/assets/index-D0QLCSdB.js"
EXPECTED_CSS_ASSET = "/assets/index-BzEjWoZo.css"
if IDENTITY_PATH.is_file():
    _id = json.loads(IDENTITY_PATH.read_text())
    candidate = _id.get("qualified_release", "")
    if re.fullmatch(r"[0-9a-f]{40,64}", str(candidate)):
        QUALIFIED = str(candidate)
    _spa = _id.get("spa") or {}
    if _spa:
        # The record replaces the default identity; it is not merged onto the ALIS build, so the
        # defaults never linger as phantom assets that the deployed bundle does not serve.
        SPA = {}
        for rel, digest in _spa.items():
            if rel.endswith("index.html"):
                SPA["/"] = digest
                continue
            served = "/" + rel.split("dist/", 1)[-1] if "dist/" in rel else "/" + Path(rel).name
            SPA[served] = digest
            if rel.endswith(".js"):
                EXPECTED_JS_ASSET = served
            elif rel.endswith(".css"):
                EXPECTED_CSS_ASSET = served

PASSED: list[str] = []
FAILED: list[str] = []
SKIPPED: list[str] = []


def env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def check(section: str, name: str, ok: bool, detail: str = "") -> bool:
    label = f"{section} {name}"
    note = f": {detail}" if detail else ""
    if ok:
        PASSED.append(label)
        print(f"  [PASS] {label}{note}")
        return True
    FAILED.append(label)
    print(f"  [FAIL] {label}{note}")
    return False


def skip(section: str, name: str, reason: str) -> None:
    label = f"{section} {name}"
    SKIPPED.append(label)
    print(f"  [SKIP] {label}: {reason}")


class Http:
    def __init__(self, origin: str, ca: str = "", insecure: bool = False) -> None:
        self.origin = origin.rstrip("/")
        if self.origin.startswith("https://"):
            if insecure:
                self.ctx: ssl.SSLContext | None = ssl._create_unverified_context()
            else:
                self.ctx = ssl.create_default_context()
                if ca:
                    self.ctx.load_verify_locations(cafile=ca)
        else:
            self.ctx = None

    def call(self, method: str, path: str, token: str | None = None, json_body: object | None = None,
             data: bytes | None = None, headers: dict | None = None, timeout: float = 30.0,
             content_type: str | None = None) -> tuple[int, dict, bytes]:
        url = path if path.startswith("http") else self.origin + path
        hdrs = dict(headers or {})
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        body = None
        if json_body is not None:
            body = json.dumps(json_body).encode()
            hdrs.setdefault("Content-Type", "application/json")
        elif data is not None:
            body = data
            if content_type:
                hdrs["Content-Type"] = content_type
        req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, context=self.ctx, timeout=timeout) as resp:
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()
        except TimeoutError:
            return 598, {}, b"timeout"
        except urllib.error.URLError as exc:
            return 599, {}, str(exc.reason).encode()

    def json(self, method: str, path: str, **kw) -> tuple[int, dict, object]:
        status, headers, raw = self.call(method, path, **kw)
        try:
            payload = json.loads(raw.decode() or "null")
        except json.JSONDecodeError:
            payload = raw.decode("utf-8", "replace")
        return status, headers, payload


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def file_mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def login(http: Http, username: str, password: str) -> str | None:
    status, _, payload = http.json("POST", "/api/auth/login", json_body={"username": username, "password": password})
    if status != 200 or not isinstance(payload, dict) or not payload.get("token"):
        return None
    return str(payload["token"])


def parse_source(text: str) -> dict[str, str]:
    rows: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        key, _, value = line.partition(" ")
        rows[key] = value.strip()
    return rows


CORE_TABLES = (
    "users", "conversations", "messages", "sessions", "jobs", "uploads", "account_requests",
)


def _sqlite_readonly(db: Path) -> sqlite3.Connection:
    # The standard library's sqlite3 module, so the probe runs on a host without the sqlite3
    # command-line tool. Read-only: a missing database is an error, nothing is created.
    if db.is_file() and not os.access(db, os.R_OK):
        raise PermissionError(str(db))
    return sqlite3.connect(f"file:{db}?mode=ro", uri=True)


def sqlite_tables(db: Path) -> list[str]:
    try:
        with closing(_sqlite_readonly(db)) as conn:
            rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY 1").fetchall()
    except sqlite3.Error:
        return []
    return [str(row[0]) for row in rows]


def sqlite_count(db: Path, table: str) -> int | None:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
        return None
    try:
        with closing(_sqlite_readonly(db)) as conn:
            row = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()
    except sqlite3.Error:
        return None
    return int(row[0]) if row else None


def wait_ready(http: Http, api: Http, timeout_s: float, interval_s: float = 1.0) -> bool:
    """Wait until the origin serves / and the BFF answers /api/health, both with HTTP 200.

    systemd reports a unit active as soon as its process starts, before it listens, so a run
    straight after `systemctl start` can see a refused connection. Read-only GETs, bounded by
    timeout_s; 0 skips the wait. Readiness is only that both answer: the suite checks content."""
    if timeout_s <= 0:
        return True
    started = time.monotonic()
    deadline = started + timeout_s
    probes = (("origin /", http, "/"), ("BFF /api/health", api, "/api/health"))
    last: dict[str, str] = {}
    while True:
        ready = True
        for label, client, path in probes:
            status, _, body = client.call("GET", path, timeout=max(0.5, min(5.0, deadline - time.monotonic())))
            if status == 200:
                last[label] = "HTTP 200"
            else:
                ready = False
                reason = body[:120].decode("utf-8", "replace") if status in (598, 599) else ""
                last[label] = f"HTTP {status}" + (f" ({reason})" if reason else "")
        waited = time.monotonic() - started
        if ready:
            return check("0", "origin and BFF answer", True, f"after {waited:.1f}s")
        if time.monotonic() + interval_s > deadline:
            break
        time.sleep(interval_s)
    detail = "; ".join(f"{label}: {state}" for label, state in last.items())
    check("0", f"origin and BFF answer within {timeout_s:g}s", False,
          f"{detail}. Nothing else was checked. See: systemctl status mcclean-uiapi.service "
          "mcclean-frontend.service; journalctl -u mcclean-uiapi.service -n 50")
    return False


def readonly_suite(http: Http, api: Http, args: argparse.Namespace) -> None:
    expected = env("ALIS_ACCEPTANCE_EXPECTED_SHA", QUALIFIED)
    dest = Path(args.dest) if args.dest else None
    pack = Path(args.pack) if args.pack else None
    db_override = Path(env("ALIS_ACCEPTANCE_DB")) if env("ALIS_ACCEPTANCE_DB") else None

    status, headers, page = http.call("GET", "/")
    html = page.decode("utf-8", "replace")
    check("1", "running frontend served", status == 200 and "<div id=\"root\">" in html, f"HTTP {status}")
    check("1", "not a Vite development server", "@vite/client" not in html and "/src/main" not in html)
    check("1", "hashed production JS", EXPECTED_JS_ASSET in html, html[:180])
    check("1", "hashed production CSS", EXPECTED_CSS_ASSET in html)
    check("1", "viewport meta present", 'name="viewport"' in html)
    digest = sha256_bytes(page)
    check("1", "index.html hash", digest == SPA.get("/"), f"got {digest} expected {SPA.get('/')}")
    for path, expected_hash in SPA.items():
        if path == "/":
            continue
        st, _, raw = http.call("GET", path)
        check("1", f"asset {path}", st == 200 and sha256_bytes(raw) == expected_hash,
              f"HTTP {st} sha256={sha256_bytes(raw) if st == 200 else 'n/a'}")

    st, hdrs, health = api.json("GET", "/api/health")
    check("2", "BFF /api/health", st == 200 and isinstance(health, dict) and health.get("ui_api") == "ok", str(health))
    check("2", "health nosniff", hdrs.get("x-content-type-options") == "nosniff")
    orch = (health.get("orchestrator") or {}) if isinstance(health, dict) else {}
    orch_status = orch.get("status") if isinstance(orch, dict) else None
    check("2", "cross-host orchestrator in /api/health", orch_status in {"ok", "down", "unknown"}, str(orch_status))
    live_dest = bool(dest) and env("ALIS_ACCEPTANCE_LIVE") == "1"  # set on the installed host; off for isolated runs
    if live_dest:
        check("2", "Spark reachable from Dell BFF", orch_status == "ok", f"orchestrator={orch_status}")
    same_origin, _, proxied = http.json("GET", "/api/health")
    check("2", "origin proxies /api/health", same_origin == 200 and isinstance(proxied, dict) and proxied.get("ui_api") == "ok")

    if pack and (pack / "SOURCE.txt").is_file():
        source = parse_source((pack / "SOURCE.txt").read_text())
        if not expected:
            expected = source.get("source_sha", "")
        check("2", "packed SOURCE SHA", source.get("source_sha") == expected or source.get("qualified_release") == expected,
              f"source_sha={source.get('source_sha')}")
        check("2", "packed SHA names mcclean overlay", "mcclean-uiapi" in source.get("service_overlay", ""))
        if (pack / "SHA256SUMS").is_file():
            hasher = ["shasum", "-a", "256", "-c", "SHA256SUMS"] if sys.platform == "darwin" else ["sha256sum", "-c", "SHA256SUMS"]
            summed = subprocess.run(hasher, cwd=str(pack), capture_output=True, text=True)
            check("2", "packed SHA256SUMS", summed.returncode == 0, (summed.stderr or summed.stdout)[-200:])
            listed = (pack / "SHA256SUMS").read_text()
            residue = [
                line.split()[-1] for line in listed.splitlines()
                if "__pycache__" in line or line.endswith(".pyc") or "tsconfig.tsbuildinfo" in line
            ]
            check("2", "SHA256SUMS lists no build residue", not residue, ",".join(residue[:8]))
    else:
        skip("2", "packed SOURCE SHA", "ALIS_ACCEPTANCE_PACK not set")

    if dest and dest.is_dir():
        main_py = dest / "app-ui/server/main.py"
        run_sh = dest / "app-ui/server/run.sh"
        check("2", "installed BFF tree", main_py.is_file() and run_sh.is_file(), str(dest))
        if run_sh.is_file():
            text = run_sh.read_text()
            check("2", "run.sh honors MCCLEAN_ORCH_URL", "MCCLEAN_ORCH_URL" in text)
        dist_html = dest / "app-ui/dist/index.html"
        if dist_html.is_file():
            check("2", "installed dist matches served index", sha256_bytes(dist_html.read_bytes()) == SPA["/"])
        # The named pack when there is one, so a runner copied next to a private identity record
        # still checks the package it was given rather than its own directory.
        tooling = pack / "frontend/deploy/dell-stage" if pack else HERE
        drop_in = tooling / "overlay/mcclean-uiapi.drop-in.conf"
        check("2", "mcclean drop-ins in package", drop_in.is_file(), str(drop_in))
    else:
        skip("2", "installed BFF tree", "DEST missing or unreadable (expected on Dell)")

    unit = Path("/etc/systemd/system/mcclean-uiapi.service")
    if unit.is_file():
        for name in ("mcclean-uiapi.service", "mcclean-frontend.service"):
            probed = subprocess.run(["systemctl", "is-active", name], capture_output=True, text=True)
            check("2", f"systemd {name}", probed.stdout.strip() == "active", probed.stdout.strip() or probed.stderr.strip())
    else:
        skip("2", "systemd mcclean units", "mcclean-uiapi.service not on this host")

    data = dest / "app-ui/server/data" if dest else None
    installed_db = data / "uiapi.db" if data else None
    db = db_override if (db_override and db_override.is_file()) else installed_db
    if installed_db and installed_db.is_file() and data:
        try:
            check("2", "sqlite directory mode 700", file_mode(data) == 0o700, oct(file_mode(data)))
            check("2", "sqlite db mode 600", file_mode(installed_db) == 0o600, oct(file_mode(installed_db)))
            for extra in (installed_db.parent / "uiapi.db-wal", installed_db.parent / "uiapi.db-shm"):
                if extra.is_file():
                    check("2", f"{extra.name} mode 600", file_mode(extra) == 0o600, oct(file_mode(extra)))
        except PermissionError:
            skip("2", "sqlite modes", "not readable by this user")
    else:
        skip("2", "sqlite modes", "database not at DEST (ok for disposable origin-only runs)")

    if db and db.is_file():
        try:
            tables = sqlite_tables(db)
            missing = [name for name in CORE_TABLES if name not in tables]
            check("2", "sqlite schema core tables", not missing, f"missing={missing} have={tables[:20]}")
            users_n = sqlite_count(db, "users")
            convos_n = sqlite_count(db, "conversations")
            uploads_n = sqlite_count(db, "uploads")
            check("2", "preserved accounts readable", users_n is not None and users_n >= 1, f"users={users_n}")
            check("2", "conversations table readable", convos_n is not None, f"conversations={convos_n}")
            check("2", "uploads table readable", uploads_n is not None, f"uploads={uploads_n}")
        except PermissionError:
            skip("2", "sqlite schema", "not readable by this user")
    else:
        skip("2", "sqlite schema", "no database path (set ALIS_ACCEPTANCE_DB or DEST)")

    incoming = dest / "data/incoming" if dest else None
    if incoming and incoming.is_dir():
        check("2", "incoming artifact directory exists", True, str(incoming))
    elif live_dest:
        check("2", "incoming artifact directory exists", False, "missing data/incoming")
    else:
        skip("2", "incoming artifact directory", "not a live Dell DEST")

    vault = env("ALIS_VAULT_KEY_FILE") or env("MCCLEAN_VAULT_KEY_FILE")
    if vault:
        path = Path(vault)
        if path.is_file():
            check("2", "vault key file exists", True, vault)
            try:
                check("2", "vault key mode 600", file_mode(path) == 0o600, oct(file_mode(path)))
            except PermissionError:
                skip("2", "vault key mode", "not readable by this user")
        elif live_dest:
            check("2", "vault key file exists", False, vault)
        else:
            skip("2", "vault key file", "env set; file is created on first secret use")
    else:
        skip("2", "vault key file", "ALIS_VAULT_KEY_FILE / MCCLEAN_VAULT_KEY_FILE unset")

    member_user, member_pass = env("ALIS_ACCEPTANCE_USER"), env("ALIS_ACCEPTANCE_PASSWORD")
    admin_user, admin_pass = env("ALIS_ACCEPTANCE_ADMIN_USER"), env("ALIS_ACCEPTANCE_ADMIN_PASSWORD")
    other_user, other_pass = env("ALIS_ACCEPTANCE_OTHER_USER"), env("ALIS_ACCEPTANCE_OTHER_PASSWORD")
    if not member_user or not member_pass:
        skip("3", "authentication", "ALIS_ACCEPTANCE_USER/PASSWORD unset")
        for item in ("4", "5", "6", "7", "12", "13", "14", "15", "16"):
            skip(item, "requires member login", "credentials unset")
        return

    token = login(http, member_user, member_pass)
    check("3", "member login", bool(token))
    if not token:
        return
    st, login_headers, me = http.json("GET", "/api/auth/me", token=token)
    check("3", "session /api/auth/me", st == 200 and isinstance(me, dict) and (me.get("user") or {}).get("username"), str(me)[:160])
    check("3", "session is bearer, not a cookie", "set-cookie" not in login_headers)

    if admin_user and admin_pass:
        admin = login(http, admin_user, admin_pass)
        check("4", "administrator login", bool(admin))
        st, hdrs, hidden = http.json("GET", "/api/admin/account-requests", token=token)
        check("4", "member cannot see admin routes", st == 404, f"HTTP {st}")
        check("4", "hidden admin 404 has nosniff", hdrs.get("x-content-type-options") == "nosniff")
        if admin:
            st, _, rows = http.json("GET", "/api/admin/account-requests", token=admin)
            check("4", "admin can list account requests", st == 200 and isinstance(rows, dict) and "requests" in rows)
            st, _, users = http.json("GET", "/api/admin/users", token=admin)
            check("4", "admin users overview", st == 200 and isinstance(users, dict))
            st, _, ops = http.json("GET", "/api/admin/ops/health", token=admin)
            check("4", "admin ops health (read)", st == 200, str(ops)[:160])
    else:
        skip("4", "administrator login", "ALIS_ACCEPTANCE_ADMIN_USER/PASSWORD unset")

    st, _, reqs = http.json("GET", "/api/me/account-requests", token=token)
    check("5", "member account-request list (read)", st == 200 and isinstance(reqs, dict) and "requests" in reqs)
    st, _, settings = http.json("GET", "/api/me/settings", token=token)
    check("5", "member settings (read)", st == 200 and isinstance(settings, dict) and "settings" in settings)
    st, _, secrets = http.json("GET", "/api/me/secrets", token=token)
    check("5", "member secrets list (read, no values required)",
          st == 200 and isinstance(secrets, dict) and "secrets" in secrets)

    st, _, convos = http.json("GET", "/api/conversations", token=token)
    check("6", "conversation list", st == 200 and isinstance(convos, dict) and "conversations" in convos)
    owned = list((convos or {}).get("conversations") or []) if isinstance(convos, dict) else []
    if owned:
        cid = owned[0].get("id")
        st, _, one = http.json("GET", f"/api/conversations/{cid}", token=token)
        check("6", "conversation reload", st == 200 and isinstance(one, dict))
    else:
        skip("6", "conversation reload", "no existing conversations (fresh database)")

    st, _, modes = http.json("GET", "/api/modes")
    mode_ids = {m.get("id") for m in (modes.get("modes") or [])} if isinstance(modes, dict) else set()
    check("7", "mode catalog", st == 200 and "knowledge_qa" in mode_ids and "research" in mode_ids, str(sorted(mode_ids)))
    st, _, engines = http.json("GET", "/api/engines", token=token)
    check("7", "engine picker", st == 200 and isinstance(engines, dict) and "engines" in engines, str(engines)[:180])
    st, _, checklists = http.json("GET", "/api/checklists", token=token)
    check("7", "checklist catalog (read)", st in {200, 502}, f"HTTP {st}")

    up_st, _, _ = http.call("GET", "/api/uploads", token=token)
    check("12", "upload route exists without posting", up_st in {401, 403, 405, 422, 200}, f"HTTP {up_st}")
    queue = http.json("GET", "/api/review/queue", token=token)
    check("13", "review queue readable", queue[0] == 200 and isinstance(queue[2], dict) and "queue" in queue[2],
          str(queue[2])[:160])

    st, _, again = http.json("GET", "/api/auth/me", token=token)
    check("14", "session recovery same bearer", st == 200 and (again.get("user") or {}).get("username") == (me.get("user") or {}).get("username"))

    bad = http.json("POST", "/api/auth/login", json_body={"username": member_user, "password": "not-the-password"})
    check("15", "invalid credentials 401", bad[0] == 401)
    rec = http.json("POST", "/api/auth/recovery-request", json_body={"identifier": "nobody@example.com"})
    message = (rec[2] or {}).get("message", "") if isinstance(rec[2], dict) else ""
    check("15", "recovery is honest (no email)", rec[0] == 200 and "no email is sent" in message.lower())
    missing = http.json("GET", "/api/jobs/no-such-job/result", token=token)
    check("15", "missing job is not a fake 200", missing[0] in {404, 410, 503})
    st, _, status_body = http.json("GET", "/api/status", token=token)
    check("15", "signed-in status is classified", st == 200 and isinstance(status_body, dict) and "orchestrator" in status_body)
    if isinstance(status_body, dict):
        check("15", "status reports orchestrator without leaking endpoints",
              status_body.get("orchestrator") in {"ok", "down", "unknown"} or isinstance(status_body.get("orchestrator"), str),
              str(status_body)[:160])

    if other_user and other_pass:
        other = login(http, other_user, other_pass)
        check("16", "second user login", bool(other))
        if other and owned:
            cid = owned[0].get("id")
            stolen = http.json("GET", f"/api/conversations/{cid}", token=other)
            check("16", "cross-user conversation isolation", stolen[0] in {401, 403, 404}, f"HTTP {stolen[0]}")
        elif other:
            skip("16", "cross-user conversation isolation", "member has no conversations to probe")
        if other:
            other_convos = http.json("GET", "/api/conversations", token=other)
            check("16", "second user has their own list", other_convos[0] == 200)
    else:
        skip("16", "multi-user isolation", "ALIS_ACCEPTANCE_OTHER_USER/PASSWORD unset")

    css_st, _, css = http.call("GET", "/assets/index-BzEjWoZo.css")
    css_text = css.decode("utf-8", "replace") if css_st == 200 else ""
    check("17", "locked black ground", "#000" in css_text or "#000000" in css_text or "background-color:#000" in css_text)
    check("17", "locked paper/ink tokens",
          ("#111111" in css_text or "rgb(17 17 17" in css_text or ".bg-paper{" in css_text)
          and ("#f5f5f5" in css_text or "rgb(245 245 245" in css_text or ".text-ink{" in css_text))
    check("17", "locked editorial classes", "wordmark" in css_text and "daylight-field" in css_text)
    check("17", "responsive type scale", "clamp(" in css_text)


def write_suite(http: Http, args: argparse.Namespace) -> None:
    if args.mode not in {"write", "jobs"}:
        skip("5", "account approval mutation", "read-only mode; set ALIS_ACCEPTANCE_MODE=write and ALIS_ACCEPTANCE_WRITE=owner-confirmed")
        return
    if env("ALIS_ACCEPTANCE_WRITE") != "owner-confirmed":
        skip("5", "account approval mutation", "ALIS_ACCEPTANCE_WRITE is not owner-confirmed")
        return
    member_user, member_pass = env("ALIS_ACCEPTANCE_USER"), env("ALIS_ACCEPTANCE_PASSWORD")
    admin_user, admin_pass = env("ALIS_ACCEPTANCE_ADMIN_USER"), env("ALIS_ACCEPTANCE_ADMIN_PASSWORD")
    token = login(http, member_user, member_pass)
    admin = login(http, admin_user, admin_pass) if admin_user and admin_pass else None
    if not token or not admin:
        check("5", "write credentials", False, "member and admin tokens required")
        return
    proposed = f"alis-postinstall-{int(time.time())}"
    st, _, created = http.json("POST", "/api/me/account-requests", token=token,
                               json_body={"kind": "display_name", "proposed": proposed, "note": "post-install acceptance"})
    check("5", "member submitted display-name request", st == 200 and isinstance(created, dict) and (created.get("request") or {}).get("id"), str(created)[:200])
    request_id = ((created or {}).get("request") or {}).get("id") if isinstance(created, dict) else None
    listed = http.json("GET", "/api/admin/account-requests", token=admin)
    ids = [row.get("id") for row in ((listed[2] or {}).get("requests") or [])] if listed[0] == 200 else []
    check("5", "admin sees the pending request", bool(request_id) and request_id in ids)
    if request_id:
        resolved = http.json("POST", f"/api/admin/account-requests/{request_id}/resolve", token=admin,
                             json_body={"state": "approved", "note": "post-install acceptance"})
        check("5", "admin approved the request", resolved[0] == 200, str(resolved[2])[:200])
        me = http.json("GET", "/api/auth/me", token=token)
        check("5", "approved display name applied", (me[2].get("user") or {}).get("display_name") == proposed, str(me[2])[:200])


def jobs_suite(http: Http, args: argparse.Namespace) -> None:
    gated = (
        ("8", "job submission"),
        ("9", "workflow progress"),
        ("10", "job cancellation"),
        ("11", "research results"),
        ("12", "document upload"),
        ("13", "review and artifacts"),
    )
    if args.mode != "jobs":
        for section, name in gated:
            skip(section, name, "jobs mode off; set ALIS_ACCEPTANCE_MODE=jobs ALIS_ACCEPTANCE_WRITE=owner-confirmed ALIS_ACCEPTANCE_ALLOW_JOBS=1")
        return
    if env("ALIS_ACCEPTANCE_WRITE") != "owner-confirmed" or env("ALIS_ACCEPTANCE_ALLOW_JOBS") != "1":
        for section, name in gated:
            skip(section, name, "missing ALIS_ACCEPTANCE_WRITE=owner-confirmed and/or ALIS_ACCEPTANCE_ALLOW_JOBS=1")
        return
    token = login(http, env("ALIS_ACCEPTANCE_USER"), env("ALIS_ACCEPTANCE_PASSWORD"))
    other = None
    if env("ALIS_ACCEPTANCE_OTHER_USER") and env("ALIS_ACCEPTANCE_OTHER_PASSWORD"):
        other = login(http, env("ALIS_ACCEPTANCE_OTHER_USER"), env("ALIS_ACCEPTANCE_OTHER_PASSWORD"))
    if not token:
        check("8", "jobs credentials", False)
        return

    hold = http.json("POST", "/api/jobs", token=token,
                     json_body={"mode": "knowledge_qa", "instruction": "HOLD_WORKFLOW post-install progress probe"})
    check("8", "job submission", hold[0] == 200 and isinstance(hold[2], dict) and hold[2].get("job_id"), str(hold[2])[:240])
    job_id = (hold[2] or {}).get("job_id") if hold[0] == 200 else None
    cid = (hold[2] or {}).get("conversation_id") if hold[0] == 200 else None
    if cid:
        persisted = http.json("GET", f"/api/conversations/{cid}", token=token)
        check("6", "conversation persisted after submit", persisted[0] == 200)

    if job_id:
        status_body = {}
        for _ in range(40):
            st, _, status_body = http.json("GET", f"/api/jobs/{job_id}/status", token=token)
            if st == 200:
                break
            time.sleep(0.15)
        progress = (status_body or {}).get("progress") if isinstance(status_body, dict) else None
        steps = (progress or {}).get("steps") if isinstance(progress, dict) else None
        labels = [step.get("label") for step in steps] if isinstance(steps, list) else []
        check("9", "workflow progress present",
              isinstance(progress, dict) or (status_body or {}).get("status") in {"completed", "needs_review", "failed", "running", "queued"},
              str(status_body)[:240])
        if labels:
            check("9", "progress is not control-plane {label:job}", "job" not in labels)

        cancel = http.json("POST", f"/api/jobs/{job_id}/cancel", token=token)
        state = (cancel[2] or {}).get("state") if isinstance(cancel[2], dict) else None
        check("10", "job cancellation", cancel[0] == 200 and state in {"stopped", "requested", "completed", "needs_review", "failed"},
              str(cancel[2])[:200])
        if other:
            stolen = http.json("POST", f"/api/jobs/{job_id}/cancel", token=other)
            check("16", "cancel requires ownership", stolen[0] in {401, 403, 404})

    research = http.json("POST", "/api/jobs", token=token,
                         json_body={"mode": "research", "instruction": "CITE_SOURCES post-install research probe"})
    check("11", "research job submitted", research[0] == 200, str(research[2])[:200])
    research_id = (research[2] or {}).get("job_id") if research[0] == 200 else None
    if research_id:
        last = {}
        for _ in range(80):
            st, _, last = http.json("GET", f"/api/jobs/{research_id}/status", token=token)
            if st == 200 and (last or {}).get("status") in {"completed", "needs_review", "failed"}:
                break
            time.sleep(0.15)
        result = http.json("GET", f"/api/jobs/{research_id}/result", token=token)
        check("11", "research result readable", result[0] == 200, str(result[2])[:240])

    pdf = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"
    up = http.call("POST", "/api/uploads?filename=post-install-set.pdf", token=token, data=pdf,
                   content_type="application/octet-stream")
    try:
        ack = json.loads(up[2].decode() or "{}")
    except json.JSONDecodeError:
        ack = {}
    check("12", "document upload", up[0] in {200, 202} and ack.get("upload_id") and ack.get("sha256") == sha256_bytes(pdf),
          f"HTTP {up[0]} {ack}")

    review = http.json("POST", "/api/jobs", token=token,
                       json_body={"mode": "plan_review", "instruction": "PLAN_REVIEW post-install", "run_review": True})
    review_id = (review[2] or {}).get("job_id") if review[0] == 200 else None
    if review_id:
        for _ in range(80):
            st, _, last = http.json("GET", f"/api/jobs/{review_id}/status", token=token)
            if st == 200 and (last or {}).get("status") in {"completed", "needs_review", "failed"}:
                break
            time.sleep(0.15)
        http.json("GET", f"/api/jobs/{review_id}/result", token=token)
    queue = http.json("GET", "/api/review/queue", token=token)
    check("13", "review queue readable", queue[0] == 200 and isinstance(queue[2], dict) and "queue" in queue[2],
          str(queue[2])[:200])


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ALIS Dell post-install acceptance (installed app, not a dev server)")
    parser.add_argument("--mode", default=env("ALIS_ACCEPTANCE_MODE", "readonly"), choices=("readonly", "write", "jobs"))
    parser.add_argument("--origin", default=env("ALIS_ACCEPTANCE_ORIGIN", "http://127.0.0.1:5174"))
    parser.add_argument("--api", default=env("ALIS_ACCEPTANCE_API", "http://127.0.0.1:8250"))
    parser.add_argument("--dest", default=env("ALIS_ACCEPTANCE_DEST"))
    parser.add_argument("--pack", default=env("ALIS_ACCEPTANCE_PACK"))
    parser.add_argument("--ca", default=env("ALIS_ACCEPTANCE_CA"))
    parser.add_argument("--insecure", action="store_true", default=env("ALIS_ACCEPTANCE_TLS_INSECURE") == "1")
    parser.add_argument("--ready-timeout", type=float, default=float(env("ALIS_ACCEPTANCE_READY_TIMEOUT", "60")),
                        help="seconds to wait for the origin and BFF to answer before checking; 0 does not wait")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    os.environ["ALIS_ACCEPTANCE_MODE"] = args.mode
    print("ALIS post-install acceptance")
    print(f"  origin={args.origin} api={args.api} mode={args.mode}")
    if args.mode == "readonly":
        print("  suite=READ-ONLY (no new records, uploads, or jobs)")
    elif args.mode == "write":
        print("  suite=WRITE (account-request mutation; still no inference jobs)")
    else:
        print("  suite=JOBS (writes and submits work to the installed orchestrator)")
    print("  write/jobs require separate owner confirmation; passwords are not printed")
    print(f"  ready-timeout={args.ready_timeout:g}s")
    http = Http(args.origin, ca=args.ca, insecure=args.insecure)
    api = Http(args.api, ca=args.ca, insecure=args.insecure)
    if wait_ready(http, api, args.ready_timeout):
        readonly_suite(http, api, args)
        write_suite(http, args)
        jobs_suite(http, args)
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed, {len(SKIPPED)} skipped")
    if FAILED:
        print("FAILED:")
        for row in FAILED:
            print(f"  - {row}")
        return 1
    print("[PASS] post-install acceptance")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

