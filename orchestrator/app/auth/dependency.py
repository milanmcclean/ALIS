"""FastAPI dependencies enforcing the BFF↔orchestrator boundary.

Wired APP-WIDE in app/server/main.py (FastAPI(dependencies=[...])), NOT per-route. That is
deliberate: an endpoint added later is protected BY DEFAULT. Per-route opt-in is exactly how
an unguarded endpoint ships — someone adds a route, forgets the decorator, and nothing fails.
Here, forgetting does nothing; you would have to actively remove the app-wide dependency.

THE REFUSAL CONTRACT (never a silent pass):
  * missing / malformed / wrong token -> 401 + WWW-Authenticate: Bearer.
  * 401 rather than 403 on a bad token: there is exactly ONE identity at this boundary. A bad
    token is a FAILED AUTHENTICATION, not an insufficient permission. 403 would assert "we
    know who you are and you may not" — which would be a lie.
  * GENERIC OUTWARD, SPECIFIC INWARD. The response body says only "unauthorized"; the log
    line carries client IP, method, path and the precise reason. The caller learns nothing
    they did not already know; the operator can attribute the attempt.
  * The token is NEVER logged. Only a short sha256 fingerprint (see token_fingerprint).
  * There is no default-allow branch anywhere in this file. This is the never-fabricate
    discipline applied to access: an unauthorized caller must SURFACE, not slip through.

FAIL-CLOSED AT IMPORT: the token is loaded at module import. No token -> ServiceTokenNotConfigured
-> uvicorn dies at startup with the reason in the journal. That is louder, earlier and safer
than starting up and 401-ing every request, which looks like a client bug for hours.
"""
from __future__ import annotations

from fastapi import Header, HTTPException, Request

from app.auth.ratelimit import RateLimiter
from app.auth.service_token import load_service_token, token_fingerprint, verify_token
from app.obs import get_logger
from config.loader import load_config

log = get_logger("auth")

_cfg = load_config()

# Fail-closed at import. If this raises, the server does NOT start — by design.
_TOKEN = load_service_token(_cfg)

_sa = _cfg.get("service_auth") or {}

# Brute-forcing 256 bits is infeasible; this limiter exists to stop log flooding and to make
# a misconfigured client loud rather than silently hammering.
_auth_fail = RateLimiter(_sa.get("auth_fail_max", 5), _sa.get("auth_fail_window_s", 900))

# The runaway guard: POST /jobs enqueues real GPU work, so it is capped tightly.
_job = RateLimiter(_sa.get("job_submit_max", 30), _sa.get("job_submit_window_s", 60))

# Reads are POLLED by the BFF until a job reaches a terminal state. Throttling these tightly
# would break normal operation, so the cap is generous — it only catches a true runaway.
_read = RateLimiter(_sa.get("read_max", 600), _sa.get("read_window_s", 60))
_health = RateLimiter(_sa.get("health_max", 60), _sa.get("health_window_s", 60))


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _refuse(request: Request, reason: str, presented: str | None = None) -> None:
    """Log the specific reason, return a generic 401. Always raises."""
    fingerprint = token_fingerprint(presented) if presented else "none"
    log.warning(
        "REFUSED %s %s from %s — %s (token_fp=%s)",
        request.method, request.url.path, _client_ip(request), reason, fingerprint,
    )
    raise HTTPException(
        status_code=401,
        detail="unauthorized",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_service_token(
    request: Request,
    authorization: str | None = Header(default=None),
) -> None:
    """Prove the caller is the BFF. Raises 401 (bad credential) or 429 (too many failures)."""
    ip = _client_ip(request)
    fail_key = f"authfail|{ip}"

    # Checked BEFORE touching the token so a flood cannot even reach the compare.
    if not _auth_fail.check(fail_key):
        retry = _auth_fail.retry_after(fail_key)
        log.warning(
            "REFUSED %s %s from %s — too many auth failures (retry_after=%ss)",
            request.method, request.url.path, ip, retry,
        )
        raise HTTPException(
            status_code=429,
            detail="too many failed attempts",
            headers={"Retry-After": str(retry)},
        )

    if not authorization:
        _auth_fail.record(fail_key)
        _refuse(request, "no Authorization header")

    parts = authorization.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        _auth_fail.record(fail_key)
        _refuse(request, "malformed Authorization header (expected 'Bearer <token>')")

    presented = parts[1].strip()
    if not verify_token(presented, _TOKEN):
        _auth_fail.record(fail_key)
        _refuse(request, "bad token", presented)

    # A successful auth clears the failure history, so a transient client bug does not lock
    # the real BFF out once it recovers.
    _auth_fail.reset(fail_key)


def _make_limit(limiter: RateLimiter, kind: str):
    """Build a rate-limit dependency. Runs AFTER require_service_token (app-wide deps first)."""

    def dependency(request: Request) -> None:
        ip = _client_ip(request)
        key = f"{kind}|{ip}"
        if not limiter.check_and_record(key):
            retry = limiter.retry_after(key)
            log.warning(
                "RATE LIMITED %s %s from %s — %s cap reached (retry_after=%ss)",
                request.method, request.url.path, ip, kind, retry,
            )
            raise HTTPException(
                status_code=429,
                detail=f"{kind} rate limit — slow down",
                headers={"Retry-After": str(retry)},
            )

    return dependency


limit_job_submit = _make_limit(_job, "job_submit")
limit_read = _make_limit(_read, "read")
limit_health = _make_limit(_health, "health")
