#!/usr/bin/env python
"""test_service_auth.py — PROVE the BFF<->orchestrator boundary. Real server, real HTTP.

No mocks and no monkeypatching: this starts the REAL app/server/main.py under uvicorn and
fires real requests at it over a real socket. What the BFF will do on the wire is exactly what
this does — send `Authorization: Bearer <token>`.

ISOLATION (why this is safe to run beside a live ingest):
  * ALIS_CONFIG=local -> queue_backend=memory, vector_store_backend=stub. Nothing touches
    the live Redis, Qdrant, or the corpus drive.
  * Port 8299, never 8200 — the live orchestrator is left alone.
  * Never touches Nemotron-Parse / :8100.

PASS criteria:
   1. no token configured        -> server REFUSES TO START (fail-closed, no bypass)
   2. valid token                -> reaches a protected endpoint (200)
   3. no Authorization header    -> 401 + WWW-Authenticate: Bearer
   4. malformed header (4 forms) -> 401
   5. wrong token                -> 401
   6. valid token                -> POST /jobs 202 (auth passes on the write path)
   7. job_submit rate limit      -> 429 + Retry-After
   8. auth-failure rate limit    -> 429 + Retry-After
   9. refusals are LOGGED with client IP + reason
  10. the token is NEVER in the log
  11. /docs, /redoc, /openapi.json -> 404 unless ALIS_DEBUG=1

Run:  .venv/bin/python scripts/test_service_auth.py
"""
from __future__ import annotations

import os
import secrets
import tempfile
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PORT = 8299                       # deliberately NOT 8200
BASE = f"http://127.0.0.1:{PORT}"
LOG = ROOT / "logs" / "alis.log"

PASS = True


def check(label: str, ok: bool, detail: str = "") -> None:
    global PASS
    if not ok:
        PASS = False
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f" — {detail}" if detail else ""))


def start_server(token: str | None, wait_token: str | None = None, home: str | None = None,
                 debug: bool = False):
    """Start the real app.

    token=None  => omit ALIS_ORCH_TOKEN from the environment.
    home=<dir>  => redirect $HOME so config's secrets_path ("~/.alis-secrets/secrets.env")
                   resolves somewhere empty. Both are needed to reach the genuine fail-closed
                   case: unsetting the env var alone is NOT enough, because the real secrets
                   file would still satisfy the loader (and legitimately so).
    """
    env = {**os.environ, "ALIS_CONFIG": "local", "PYTHONPATH": str(ROOT)}
    env.pop("ALIS_ORCH_TOKEN", None)
    env.pop("ALIS_DEBUG", None)
    if debug:
        env["ALIS_DEBUG"] = "1"
    if home is not None:
        env["HOME"] = home
    if token is not None:
        env["ALIS_ORCH_TOKEN"] = token
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.server.main:app",
         "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if wait_token is None:
        return proc
    for _ in range(60):
        if proc.poll() is not None:
            return proc
        try:
            requests.get(f"{BASE}/health",
                         headers={"Authorization": f"Bearer {wait_token}"}, timeout=2)
            return proc
        except Exception:
            time.sleep(0.5)
    return proc


def stop(proc) -> None:
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


print("=== test_service_auth — BFF<->orchestrator boundary ===")
print(f"    real uvicorn on :{PORT}, ALIS_CONFIG=local (memory queue, stub store)")
print()

TOKEN = secrets.token_urlsafe(32)
WRONG = secrets.token_urlsafe(32)

# ── 1. fail-closed: no token ANYWHERE => the server must NOT start ──────────
# Both sources must be absent to reach the real case: no env var AND no secrets file. $HOME is
# redirected to an empty dir so config's "~/.alis-secrets/secrets.env" resolves to nothing.
print("[1] fail-closed startup (no env token, no secrets file)")
import tempfile  # noqa: E402

with tempfile.TemporaryDirectory(prefix="alis-nohome-") as empty_home:
    proc = start_server(token=None, home=empty_home)
    rc = None
    for _ in range(40):
        rc = proc.poll()
        if rc is not None:
            break
        time.sleep(0.25)
    stop(proc)
    stderr = (proc.stderr.read().decode(errors="replace") if proc.stderr else "")

check("server REFUSES TO START with no token anywhere", rc is not None and rc != 0,
      f"exit={rc}")
check("startup failure names ServiceTokenNotConfigured", "ServiceTokenNotConfigured" in stderr,
      (stderr.strip().splitlines() or ["<no stderr>"])[-1][:140])
check("failure message tells the operator the remedy", "gen_service_token.py" in stderr)

# The inverse is worth asserting explicitly: with the env var absent but a secrets file
# present, the server MUST start — that is the production path (systemd sets no env token).
print("    (inverse: secrets-file path must still start the server)")
_secrets_home = tempfile.mkdtemp()
_secrets_dir = Path(_secrets_home) / ".alis-secrets"
_secrets_dir.mkdir(mode=0o700)
(_secrets_dir / "secrets.env").write_text(f"ALIS_ORCH_TOKEN={secrets.token_urlsafe(32)}\n")
(_secrets_dir / "secrets.env").chmod(0o600)
proc = start_server(token=None, wait_token=None, home=_secrets_home)
started_from_file = False
for _ in range(40):
    if proc.poll() is not None:
        break
    try:
        # any response at all — even 401 — proves the process came up
        requests.get(f"{BASE}/health", timeout=2)
        started_from_file = True
        break
    except Exception:
        time.sleep(0.5)
    started_from_file = proc.poll() is None
stop(proc)
check("server STARTS from the secrets file alone (production path)", started_from_file,
      "loaded ALIS_ORCH_TOKEN from ~/.alis-secrets/secrets.env")
print()

# ── start the real server for the rest ──────────────────────────────────────
server = start_server(token=TOKEN, wait_token=TOKEN)
if server.poll() is not None:
    err = server.stderr.read().decode(errors="replace") if server.stderr else ""
    print("FATAL: server did not start:\n" + err[-1500:])
    raise SystemExit(1)

log_before = LOG.stat().st_size if LOG.exists() else 0

try:
    # ── 2. valid token reaches a protected endpoint ─────────────────────────
    print("[2] valid token")
    r = requests.get(f"{BASE}/health", headers=auth(TOKEN), timeout=10)
    check("GET /health with valid token -> 200", r.status_code == 200, f"got {r.status_code}")
    check("/health returns the orchestrator health dict", "status" in r.json(),
          str(r.json())[:80])
    print()

    # ── 3. no header ────────────────────────────────────────────────────────
    print("[3] no Authorization header")
    r = requests.get(f"{BASE}/health", timeout=10)
    check("GET /health with NO header -> 401", r.status_code == 401, f"got {r.status_code}")
    check("401 carries WWW-Authenticate: Bearer",
          r.headers.get("WWW-Authenticate", "").lower().startswith("bearer"),
          repr(r.headers.get("WWW-Authenticate")))
    check("body is generic (no detail leak)", r.json().get("detail") == "unauthorized",
          str(r.json()))
    print()

    # ── 4. malformed headers ────────────────────────────────────────────────
    print("[4] malformed Authorization headers")
    for label, value in [
        ("bare 'Bearer'", "Bearer"),
        ("empty bearer value", "Bearer    "),
        ("wrong scheme (Basic)", "Basic abc123"),
        ("garbage", "not-even-a-scheme"),
    ]:
        r = requests.get(f"{BASE}/health", headers={"Authorization": value}, timeout=10)
        check(f"{label} -> 401", r.status_code == 401, f"got {r.status_code}")
    print()

    # ── 5. wrong token ──────────────────────────────────────────────────────
    print("[5] wrong token")
    r = requests.get(f"{BASE}/health", headers=auth(WRONG), timeout=10)
    check("valid-shaped but WRONG token -> 401", r.status_code == 401, f"got {r.status_code}")
    print()

    # ── 6. valid token on the write path ────────────────────────────────────
    print("[6] valid token on POST /jobs")
    from schemas.common import ModelTier                      # noqa: E402
    from schemas.jobs import ApplicationType, Job, JobInput   # noqa: E402

    def make_job() -> dict:
        now = datetime.now(timezone.utc)
        return Job(
            job_id=f"authtest-{uuid.uuid4().hex[:8]}",
            application=ApplicationType.general_assist,
            model_tier=ModelTier.everyday,
            input=JobInput(files=[], instruction="boundary test — not a real request",
                           parameters={}),
            created_at=now, updated_at=now,
        ).model_dump(mode="json")

    r = requests.post(f"{BASE}/jobs", json=make_job(), headers=auth(TOKEN), timeout=10)
    check("POST /jobs with valid token -> 202", r.status_code == 202, f"got {r.status_code}")
    check("202 returns a job_id", bool(r.json().get("job_id")), str(r.json())[:80])

    r = requests.post(f"{BASE}/jobs", json=make_job(), timeout=10)
    check("POST /jobs with NO token -> 401 (write path guarded)", r.status_code == 401,
          f"got {r.status_code}")
    print()

    # ── 7. job-submit rate limit (local cap = 5/60s) ────────────────────────
    print("[7] job_submit rate limit — the runaway guard")
    codes = []
    for _ in range(8):
        codes.append(requests.post(f"{BASE}/jobs", json=make_job(),
                                   headers=auth(TOKEN), timeout=10).status_code)
    check("a valid-token flood eventually gets 429", 429 in codes, f"codes={codes}")
    r = requests.post(f"{BASE}/jobs", json=make_job(), headers=auth(TOKEN), timeout=10)
    check("429 carries Retry-After", r.status_code == 429 and "Retry-After" in r.headers,
          f"status={r.status_code} retry_after={r.headers.get('Retry-After')}")
    print()

    # ── 8. auth-failure rate limit (local cap = 20/60s) ─────────────────────
    print("[8] auth-failure rate limit — brute-force / flood guard")
    codes = []
    for _ in range(26):
        codes.append(requests.get(f"{BASE}/health", headers=auth(WRONG), timeout=10).status_code)
    check("repeated bad tokens eventually get 429", 429 in codes,
          f"first 429 at attempt {codes.index(429) + 1}" if 429 in codes else f"codes={codes}")
    check("401s precede the 429 (limiter does not mask auth)", codes[0] == 401,
          f"first={codes[0]}")
    print()

    # ── 9/10. the log ───────────────────────────────────────────────────────
    print("[9] refusals are logged legibly")
    time.sleep(0.5)
    new_log = ""
    if LOG.exists():
        with open(LOG, "r", errors="replace") as fh:
            fh.seek(log_before)
            new_log = fh.read()
    check("log file grew", bool(new_log.strip()), f"{len(new_log)} new bytes")
    check("refusal lines present", "REFUSED" in new_log,
          f"{new_log.count('REFUSED')} REFUSED lines")
    check("refusal records the client IP", "127.0.0.1" in new_log)
    check("refusal records 'no Authorization header'", "no Authorization header" in new_log)
    check("refusal records 'malformed Authorization header'",
          "malformed Authorization header" in new_log)
    check("refusal records 'bad token'", "bad token" in new_log)
    check("rate limiting is logged", "RATE LIMITED" in new_log or "too many auth failures" in new_log)
    print()

    print("[10] the token is never written to the log")
    check("real token ABSENT from log", TOKEN not in new_log)
    check("wrong token ABSENT from log", WRONG not in new_log)
    check("only a fingerprint is logged", "token_fp=" in new_log)
    print()

    print("[11] API schema routes are off unless ALIS_DEBUG=1")
    for path in ("/docs", "/redoc", "/openapi.json"):
        r = requests.get(f"{BASE}{path}", timeout=10)
        check(f"GET {path} without a token -> 404", r.status_code == 404, f"got {r.status_code}")
        r = requests.get(f"{BASE}{path}", headers=auth(TOKEN), timeout=10)
        check(f"GET {path} with a valid token -> 404", r.status_code == 404, f"got {r.status_code}")
    stop(server)
    server = start_server(TOKEN, wait_token=TOKEN, debug=True)
    r = requests.get(f"{BASE}/openapi.json", timeout=10)
    check("GET /openapi.json with ALIS_DEBUG=1 -> 200", r.status_code == 200, f"got {r.status_code}")

finally:
    stop(server)

print()
print(f"=== test_service_auth: {'PASS' if PASS else 'FAIL'} ===")
raise SystemExit(0 if PASS else 1)
