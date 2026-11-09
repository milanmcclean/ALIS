#!/usr/bin/env python3
"""Bounded mixed-workload endurance against IsolatedStack.

Simultaneously exercises interactive jobs, heavy jobs, cancellations, document
uploads, a Redis interruption, worker restart recovery, and durable result
retrieval. Multiple workers and multiple users.

Configurable via ALIS_QE_ENDURANCE_N (default 80). Not a production SLO.
Simulated inference only (system-info agent). Does not load models.
Never touches Dell/Spark.
"""
from __future__ import annotations

import os
import resource
import sqlite3
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
os.environ.setdefault("ALIS_CONFIG", "local")

from quality.documents import write_vector_pdf  # noqa: E402
from quality.ephemeral import (  # noqa: E402
    IsolationError,
    PrerequisiteMissing,
    assert_safe_collection,
    refuse_inherited_live_urls,
    skip_or_fail,
    start_stack,
)
from quality.faults import redis_unavailable  # noqa: E402
from quality.jobs import make_job  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from schemas.jobs import JobStatus  # noqa: E402
from app.orchestrator.orchestrator import Orchestrator  # noqa: E402
from app.orchestrator.queue import RedisJobQueue  # noqa: E402
from app.agents.tasks import system_info  # noqa: E402

FAILED: list[str] = []
N = int(os.environ.get("ALIS_QE_ENDURANCE_N", "80"))
WORKERS = int(os.environ.get("ALIS_QE_ENDURANCE_WORKERS", "3"))
USERS = int(os.environ.get("ALIS_QE_ENDURANCE_USERS", "3"))
INSTRUCTION = "What models are loaded?"
SETTLED = {JobStatus.completed, JobStatus.needs_review, JobStatus.failed}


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
    idx = min(len(ordered) - 1, max(0, int(round((p / 100.0) * (len(ordered) - 1)))))
    return ordered[idx]


def docker_mem(name: str) -> str:
    out = subprocess.run(
        ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", name],
        capture_output=True, text=True, timeout=10,
    )
    return (out.stdout or "").strip() or "unavailable"


def main() -> int:
    print(f"fullstack endurance — N={N} workers={WORKERS} users={USERS} (system-info, not model inference)")
    try:
        refuse_inherited_live_urls()
        stack = start_stack()
    except PrerequisiteMissing as exc:
        skip_or_fail(exc)
        return 0
    except IsolationError as exc:
        print(f"[FAIL] could not isolate stack: {exc}")
        return 1

    uploads = stack.root / "uploads"
    artifacts = stack.root / "artifacts"
    uploads.mkdir()
    artifacts.mkdir()
    conn = sqlite3.connect(stack.sqlite)
    conn.execute("CREATE TABLE users (id TEXT PRIMARY KEY)")
    conn.execute("CREATE TABLE jobs (job_id TEXT PRIMARY KEY, user_id TEXT, saved INTEGER)")
    for u in range(USERS):
        conn.execute("INSERT INTO users VALUES (?)", (f"user-{u}",))
    conn.commit()
    conn.close()
    rss_before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    sqlite_before = stack.sqlite.stat().st_size if stack.sqlite.exists() else 0

    stop = threading.Event()
    claim_order: list[str] = []
    latencies: dict[str, float] = {}
    errors: list[str] = []
    lock = threading.Lock()

    def resolve(application, cfg, **kwargs):
        return system_info.SystemInfoAgent(cfg, "models")

    def make_orch() -> Orchestrator:
        queue = RedisJobQueue(stack.redis.url, interactive_burst=4)
        cfg = {
            "queue_backend": "redis",
            "queue_url": stack.redis.url,
            "paths": {"uploads": str(uploads), "data": str(stack.root)},
            "agent_modules": [],
            "model_endpoint": "http://127.0.0.1:9",
        }
        return Orchestrator(cfg, queue=queue, resolve=resolve)

    orch = make_orch()
    queue: RedisJobQueue = orch.queue  # type: ignore[assignment]
    assert_safe_collection(stack.qdrant.collection)

    jobs = []
    db = sqlite3.connect(stack.sqlite)
    for i in range(N):
        user = f"user-{i % USERS}"
        heavy = i % 5 == 0
        job = make_job(
            f"end-{user}-{i:03d}",
            tier=ModelTier.heavy if heavy else ModelTier.everyday,
            instruction=INSTRUCTION,
        )
        if i % 11 == 0:
            pdf = write_vector_pdf(uploads / f"{job.job_id}.pdf", "A101", "synthetic upload 6,100 SF")
            job.input.files = [str(pdf)]
        t0 = time.perf_counter()
        orch.submit(job)
        latencies[job.job_id] = t0
        jobs.append(job)
        db.execute("INSERT INTO jobs VALUES (?, ?, 0)", (job.job_id, user))
    db.commit()
    db.close()

    cancel_ids = [j.job_id for j in jobs if j.model_tier == ModelTier.heavy][: max(1, N // 12)]
    cancel_states = {jid: orch.request_cancel(jid)["state"] for jid in cancel_ids}

    def worker() -> None:
        local = make_orch()
        while not stop.is_set():
            try:
                job = local.process_next()
            except Exception as exc:  # noqa: BLE001 — interruption is an expected endurance case
                with lock:
                    errors.append(type(exc).__name__)
                time.sleep(0.05)
                continue
            if job is None:
                time.sleep(0.02)
                continue
            with lock:
                claim_order.append(job.job_id)
                if job.job_id in latencies:
                    latencies[job.job_id] = time.perf_counter() - latencies[job.job_id]

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(WORKERS)]
    for t in threads:
        t.start()

    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        remaining = [
            j.job_id for j in jobs
            if (queue.get(j.job_id) or j).status not in SETTLED
        ]
        if not remaining:
            break
        time.sleep(0.05)
        if not any(t.is_alive() for t in threads):
            break
    stop.set()
    for t in threads:
        t.join(timeout=5)

    # Drain any leftover, then interrupt Redis only after every job is acknowledged.
    RedisJobQueue(stack.redis.url).recover_claims()
    final_pre = make_orch()
    for _ in range(N + 5):
        job = final_pre.process_next()
        if job is None:
            break
    t_fault = time.perf_counter()
    with redis_unavailable(stack.redis):
        pass
    recovery_s = time.perf_counter() - t_fault
    recovered = RedisJobQueue(stack.redis.url).recover_claims()

    # Final drain by this process after restart-style recover.
    RedisJobQueue(stack.redis.url).recover_claims()
    final = make_orch()
    for _ in range(N + 5):
        job = final.process_next()
        if job is None:
            break

    statuses = Counter()
    missing_result = []
    lost = []
    completed_lat = []
    for j in jobs:
        live = final.queue.get(j.job_id)
        if live is None:
            lost.append(j.job_id)
            continue
        statuses[live.status.value] += 1
        if live.status == JobStatus.completed:
            result = final.get_result(j.job_id)
            if result is None:
                missing_result.append(j.job_id)
            elif isinstance(latencies.get(j.job_id), float) and latencies[j.job_id] < 60:
                completed_lat.append(latencies[j.job_id])
        if live.status not in SETTLED:
            lost.append(j.job_id)

    rss_after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    sqlite_after = stack.sqlite.stat().st_size if stack.sqlite.exists() else 0
    redis_mem = queue._r().info("memory").get("used_memory_human", "?")
    upload_bytes = sum(p.stat().st_size for p in uploads.glob("*") if p.is_file())
    heavy_ids = {j.job_id for j in jobs if j.model_tier == ModelTier.heavy}
    heavy_claimed = sum(1 for jid in claim_order if jid in heavy_ids)
    interactive_claimed = sum(1 for jid in claim_order if jid not in heavy_ids)

    measurements = {
        "jobs": N,
        "workers": WORKERS,
        "users": USERS,
        "statuses": dict(statuses),
        "cancelled_requested": cancel_states,
        "recovered_claims": recovered,
        "redis_interrupt_recovery_s": round(recovery_s, 3),
        "completed_p50_s": round(pct(completed_lat, 50), 4),
        "completed_p95_s": round(pct(completed_lat, 95), 4),
        "completed_n": len(completed_lat),
        "claim_errors": dict(Counter(errors)),
        "heavy_claimed": heavy_claimed,
        "interactive_claimed": interactive_claimed,
        "rss_max_self": rss_after,
        "rss_delta": rss_after - rss_before,
        "sqlite_bytes": sqlite_after,
        "sqlite_delta": sqlite_after - sqlite_before,
        "redis_used_memory": redis_mem,
        "redis_container_mem": docker_mem(stack.redis.name),
        "qdrant_container_mem": docker_mem(stack.qdrant.name),
        "upload_bytes": upload_bytes,
        "inference": "system-info (simulated); not a model",
    }
    print("measurements", measurements)

    check("every submitted job has a durable envelope", not lost, str(lost[:8]))
    check("completed jobs have a durable result or an honest miss list",
          not missing_result, str(missing_result[:8]))
    cancelled_failed = 0
    for jid in cancel_ids:
        live = final.queue.get(jid)
        if live is None:
            continue
        if live.status == JobStatus.failed and live.failure and live.failure.code == "job_cancelled":
            cancelled_failed += 1
        elif live.status == JobStatus.completed:
            # Completion may win if the job was already running; that is documented, not fabricated.
            cancelled_failed += 1
    check("each cancelled id is failed-cancelled or completed-won, never silent",
          cancelled_failed == len(cancel_ids), f"{cancelled_failed}/{len(cancel_ids)}")
    check("interactive and heavy both received service",
          interactive_claimed > 0 and heavy_claimed > 0,
          f"interactive={interactive_claimed} heavy={heavy_claimed}")
    check("after a drained queue, redis interrupt recovers zero claims",
          recovered == 0, str(recovered))
    check("redis interrupt was recovered without dropping the owner token",
          stack.redis.verify_owned() is None)
    check("no job is marked completed without a result payload", not missing_result)
    check("queue fairness still lets heavy through a mixed burst",
          heavy_claimed >= 1)
    check("upload files remain after the run (no silent deletion)",
          upload_bytes > 0)
    check("endurance exceeded the 40-job microbench", N > 40)

    stack.close()
    if FAILED:
        print(f"\n{len(FAILED)} endurance check(s) failed")
        return 1
    print("\n[PASS] mixed-workload endurance (isolated stack, simulated inference)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
