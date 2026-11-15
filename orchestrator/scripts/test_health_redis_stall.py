"""Regression: GET /health must stay BOUNDED and STRUCTURED during a Redis stall, never a plain 500.

The health report's queue-counter block (q.pending()/q.lanes()/q.status_counts()) touches Redis. When Redis
is merely *down* the connection refuses fast, but when it STALLS (socket accepted, no reply) an unbounded
call blocks, and — because that block sits unguarded in health()'s return dict — the TimeoutError bubbles out
as HTTP 500 after a long delay. A health endpoint must instead answer within a bound, say which dependency is
degraded, and never falsely claim readiness.

Deterministic + isolated: starts its own disposable Redis 7 container on a kernel-assigned port, drives the
real Orchestrator.health(), and stalls Redis with `docker pause`. Red: health() raises / exceeds the bound.
Green: health() returns a structured report with redis 'down' and a non-ok status, within the bound.
"""
from __future__ import annotations

import importlib
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PASSED, FAILED = [], []
def check(cond, label):
    (PASSED if cond else FAILED).append(label)
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}")

BOUND_S = 6.0  # a health answer during an outage must come back within this


def _docker(*args, **kw):
    return subprocess.run(["docker", *args], capture_output=True, text=True, **kw)


def _call_bounded(fn, bound):
    """Run fn() in a daemon thread; return (returned_ok, raised_exc, elapsed, value)."""
    box = {}
    done = threading.Event()
    def run():
        t = time.time()
        try:
            box["val"] = fn(); box["ok"] = True
        except Exception as e:  # noqa: BLE001
            box["exc"] = e; box["ok"] = False
        finally:
            box["dt"] = time.time() - t; done.set()
    threading.Thread(target=run, daemon=True).start()
    finished = done.wait(bound)
    return finished, box


name = f"alis-health-stall-{uuid.uuid4().hex[:8]}"
_docker("run", "-d", "--rm", "--name", name, "-p", "127.0.0.1:0:6379", "redis:7-alpine")
try:
    time.sleep(1.0)
    port = _docker("port", name, "6379/tcp").stdout.strip().splitlines()[0].rsplit(":", 1)[-1]
    url = f"redis://127.0.0.1:{port}/0"

    from app.orchestrator.orchestrator import Orchestrator
    from app.orchestrator.queue import RedisJobQueue
    H = importlib.import_module("app.orchestrator.health")

    cfg = {"queue_backend": "redis", "queue_url": url, "_environment": "health-stall-test"}
    orch = Orchestrator(cfg, queue=RedisJobQueue(url))

    # --- normal: health answers, redis active ---
    ok, box = _call_bounded(orch.health, BOUND_S)
    check(ok and box.get("ok"), f"health() returns normally with redis up (ok={ok}, {box.get('exc')})")
    rep = box.get("val") or {}
    check(rep.get("services", {}).get("redis", {}).get("state") == "active", "redis shows active when up")

    # --- stall redis ---
    _docker("pause", name)
    print("  [redis PAUSED -> stall]")
    ok, box = _call_bounded(orch.health, BOUND_S)
    # Red if it raised or exceeded the bound; green if it returned a structured report in time.
    check(ok, f"health() returns within {BOUND_S:.0f}s during a Redis stall (did not hang)")
    check(ok and box.get("ok"), f"health() does NOT raise during a Redis stall (→ would be HTTP 500): {box.get('exc')!r}")
    if ok and box.get("ok"):
        rep = box.get("val") or {}
        check(rep.get("services", {}).get("redis", {}).get("state") == "down",
              f"stalled redis is reported 'down' (got {rep.get('services', {}).get('redis')})")
        check(rep.get("status") in ("degraded", "down", "unavailable"),
              f"status is not falsely 'ok' during the outage (got {rep.get('status')!r})")
        check(isinstance(rep.get("queue"), dict), "queue block is still a structured dict (did not crash)")
        print(f"  (health answered in {box.get('dt', 0):.2f}s during the stall)")

    _docker("unpause", name)
finally:
    _docker("stop", name)
    print("  [disposable redis removed]")

print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
if FAILED:
    print("FAILED:", "; ".join(FAILED)); sys.exit(1)
print("[PASS] /health stays bounded + structured during a Redis stall, redis reported down, never 500")
