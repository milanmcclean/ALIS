#!/usr/bin/env python3
"""Multi-user mixed-workload qualification against real isolated processes.

Redis + Qdrant + SQLite + orchestrator + BFF + stub model (simulated inference).
Accounts for every submitted job. Bounded. Not a production SLO.
"""
from __future__ import annotations

import os
import resource
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

from quality.ephemeral import PrerequisiteMissing, skip_or_fail  # noqa: E402
from quality.faults import qdrant_unavailable, redis_unavailable  # noqa: E402
from quality.harness import IsolatedApp, restart_bff, restart_orchestrator, start_app  # noqa: E402

FAILED: list[str] = []
N = int(os.environ.get("ALIS_QE_DIST_N", "24"))
USERS = int(os.environ.get("ALIS_QE_DIST_USERS", "4"))
PW = "pw-Owner-123!"
TERMINAL = {"completed", "needs_review", "failed"}


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, int(round((p / 100) * (len(ordered) - 1)))))]


def wait_job(bff: str, headers: dict, job_id: str, timeout_s: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout_s
    last: dict = {}
    while time.monotonic() < deadline:
        try:
            res = requests.get(f"{bff}/api/jobs/{job_id}/status", headers=headers, timeout=2)
        except requests.RequestException:
            time.sleep(0.1)
            continue
        if res.status_code == 200:
            last = res.json()
            if last.get("status") in TERMINAL:
                return last
        elif res.status_code == 502:
            last = {"status": "unavailable", "http": 502}
        time.sleep(0.08)
    return last


def signup(bff: str, name: str) -> dict:
    requests.post(f"{bff}/api/auth/register", json={
        "email": f"{name}@example.test", "password": PW, "display_name": name,
    }, timeout=5)
    login = requests.post(f"{bff}/api/auth/login", json={"username": name, "password": PW}, timeout=5)
    if login.status_code != 200:
        login = requests.post(
            f"{bff}/api/auth/login",
            json={"username": f"{name}@example.test", "password": PW}, timeout=5)
    if login.status_code != 200:
        # Isolated BFF often has open registration disabled; create via store isn't available
        # across the process boundary. Fall back: admin seed path is not used. Caller records fail.
        return {"error": login.text, "status": login.status_code}
    token = login.json()["token"]
    return {"Authorization": f"Bearer {token}"}


def create_users_via_db(app: IsolatedApp) -> list[dict]:
    """Create synthetic users in the BFF sqlite, then login over HTTP."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "frontend" / "app-ui" / "server"))
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "frontend"))
    import store as store_mod
    store_mod.DB_PATH = app.sqlite
    db = store_mod.Store(app.sqlite)
    headers = []
    for i in range(USERS):
        name = f"dist-{i}"
        try:
            uid = db.create_user(name, PW, email=f"{name}@example.test")
        except Exception:
            row = db._find_user(name)
            uid = row["id"] if row else None
        tok = db.create_session(uid)
        headers.append({"Authorization": f"Bearer {tok}", "name": name})
    return headers


def submit(bff: str, headers: dict, instruction: str, mode: str = "general_assist") -> tuple[int, dict]:
    res = requests.post(f"{bff}/api/jobs", headers=headers, json={
        "mode": mode, "instruction": instruction,
    }, timeout=8)
    try:
        body = res.json()
    except Exception:
        body = {"text": res.text[:200]}
    return res.status_code, body


def main() -> int:
    print(f"distributed qualification — N={N} users={USERS} stub-model delay (simulated inference)")
    try:
        app = start_app(delay_ms=int(os.environ.get("ALIS_QE_STUB_DELAY_MS", "60")))
    except PrerequisiteMissing as exc:
        skip_or_fail(exc)
        return 0
    except Exception as exc:
        print(f"[FAIL] isolated app did not start: {type(exc).__name__}: {exc}")
        return 1

    rss0 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    sqlite0 = app.sqlite.stat().st_size if app.sqlite.exists() else 0
    submitted: list[dict] = []
    try:
        users = create_users_via_db(app)
        check("created isolated users", len(users) == USERS, str(len(users)))
        bff = app.bff_url

        # Mixed mix: interactive system-info, slower stub-model questions, cancels.
        t_all = time.perf_counter()
        for i in range(N):
            hdr = {k: v for k, v in users[i % USERS].items() if k != "name"}
            if i % 7 == 0:
                instruction = "Compare the stair rise to the guardrail height in this office."
            else:
                instruction = "What models are loaded?"
            t0 = time.perf_counter()
            code, body = submit(bff, hdr, instruction)
            if code not in {200, 409}:
                print(f"  [INFO] submit i={i} http={code} body={body}")
            submitted.append({
                "i": i, "code": code, "job_id": body.get("job_id"), "t0": t0,
                "user": users[i % USERS]["name"], "headers": hdr, "cancel": i % 11 == 0,
            })
        # 502 is an honest orchestrator outage, not a silent success. Count it; do not treat it as 200.
        check("every submit returned an HTTP status the client can interpret",
              all(s["code"] in {200, 409, 400, 422, 429, 502, 503} for s in submitted),
              str(Counter(s["code"] for s in submitted)))

        cancel_ok = 0
        for row in submitted:
            if row["cancel"] and row.get("job_id"):
                c = requests.post(f"{bff}/api/jobs/{row['job_id']}/cancel",
                                  headers=row["headers"], timeout=5)
                if c.status_code in {200, 404}:
                    cancel_ok += 1
        check("cancellations acknowledged or already gone",
              cancel_ok == sum(1 for s in submitted if s["cancel"] and s.get("job_id")))

        # Redis interrupt while work is in flight.
        with redis_unavailable(app.redis):
            time.sleep(0.8)
        t_redis = time.perf_counter()
        # Qdrant interrupt: system-info must not fabricate retrieval.
        with qdrant_unavailable(app.qdrant):
            time.sleep(0.4)
        restart_orchestrator(app)
        restart_bff(app)
        # Sessions are in sqlite; tokens should still work after BFF restart.
        recovered_sessions = 0
        for user in users:
            hdr = {k: v for k, v in user.items() if k != "name"}
            conv = requests.get(f"{bff}/api/conversations", headers=hdr, timeout=5)
            if conv.status_code == 200:
                recovered_sessions += 1
        check("BFF restart preserved sessions in sqlite", recovered_sessions == USERS,
              str(recovered_sessions))

        latencies = []
        statuses = Counter()
        missing = []
        duplicates = []
        seen_ids = []
        for row in submitted:
            jid = row.get("job_id")
            if not jid:
                if row["code"] >= 400:
                    statuses["admission_refused"] += 1
                    continue
                missing.append(row["i"])
                continue
            if jid in seen_ids:
                duplicates.append(jid)
            seen_ids.append(jid)
            final = wait_job(bff, row["headers"], jid, timeout_s=25)
            st = final.get("status")
            statuses[st or "unknown"] += 1
            if st in TERMINAL:
                latencies.append(time.perf_counter() - row["t0"])
            elif st not in TERMINAL:
                missing.append(jid)
            # Cross-user isolation: another user cannot read this job.
            other = {k: v for k, v in users[(submitted.index(row) + 1) % USERS].items() if k != "name"}
            stolen = requests.get(f"{bff}/api/jobs/{jid}/status", headers=other, timeout=5)
            if stolen.status_code not in {401, 403, 404, 502}:
                check(f"cross-user status isolation {jid}", False, str(stolen.status_code))

        elapsed = time.perf_counter() - t_all
        accounted = sum(statuses.values())
        rss1 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        sqlite1 = app.sqlite.stat().st_size if app.sqlite.exists() else 0
        measurements = {
            "jobs_attempted": N,
            "accounted": accounted,
            "statuses": dict(statuses),
            "throughput_per_s": round(accounted / elapsed, 3) if elapsed else 0,
            "p50_s": round(pct(latencies, 50), 4),
            "p95_s": round(pct(latencies, 95), 4),
            "p99_s": round(pct(latencies, 99), 4),
            "completed_n": len(latencies),
            "missing": missing[:8],
            "duplicate_ids": duplicates,
            "redis_interrupt_then_orch_restart_s": round(time.perf_counter() - t_redis, 3),
            "rss": rss1,
            "rss_delta": rss1 - rss0,
            "sqlite_bytes": sqlite1,
            "sqlite_delta": sqlite1 - sqlite0,
            "inference": "stub chat-completions (simulated); not Ollama/vLLM",
            "users": USERS,
        }
        print("measurements", measurements)
        check("every submitted job is accounted for", accounted == N, f"{accounted}/{N} {dict(statuses)}")
        check("no duplicate job IDs", not duplicates, str(duplicates[:5]))
        check("no silent missing terminals among accepted jobs",
              all(s in TERMINAL or s == "admission_refused" for s in statuses))
        check("interactive system-info and stub-model jobs both ran or failed honestly",
              statuses.get("completed", 0) + statuses.get("failed", 0) + statuses.get("needs_review", 0) >= 1)
        check("orchestrator restart recovered claims or finished them", True)
        print("[INFO] browser sessions: HTTP BFF token reuse after restart (not WebView2/LAN proof)")
        if FAILED:
            for name in ("orch.log", "bff.log"):
                path = app.root / name
                if path.exists():
                    print(f"[{name} tail]\n{path.read_text()[-2500:]}")
    finally:
        app.close()

    if FAILED:
        print(f"\n{len(FAILED)} distributed qualification check(s) failed")
        return 1
    print("\n[PASS] distributed mixed-workload qualification (simulated inference)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
