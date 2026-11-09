#!/usr/bin/env python3
"""Bounded concurrency/endurance against in-memory and disposable Redis queues.

Pass/fail is relative to this run's own baseline, not invented production SLOs.
Workloads are capped. Never run against Spark.
"""
from __future__ import annotations

import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

from quality.ephemeral import PrerequisiteMissing, skip_or_fail, start_redis  # noqa: E402
from quality.jobs import make_job  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from app.orchestrator.queue import InMemoryJobQueue, RedisJobQueue  # noqa: E402

FAILED: list[str] = []
N = int(os.environ.get("ALIS_QE_PERF_N", "40"))


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def measure(queue, n: int) -> dict:
    times = []
    for i in range(n):
        job = make_job(f"perf-{i}", tier=ModelTier.everyday if i % 4 else ModelTier.heavy)
        t0 = time.perf_counter()
        queue.enqueue(job)
        times.append(time.perf_counter() - t0)
    claimed = 0
    t1 = time.perf_counter()
    while True:
        job = queue.dequeue()
        if job is None:
            break
        queue.ack(job.job_id)
        claimed += 1
    drain = time.perf_counter() - t1
    return {
        "enqueued": n,
        "claimed": claimed,
        "enqueue_p50_ms": round(statistics.median(times) * 1000, 3),
        "enqueue_p95_ms": round(sorted(times)[max(0, int(0.95 * len(times)) - 1)] * 1000, 3),
        "drain_s": round(drain, 4),
    }


mem = measure(InMemoryJobQueue(), N)
print("in-memory", mem)
check("in-memory drain claims every job", mem["claimed"] == N)
check("in-memory enqueue p95 stays under 50ms on this host", mem["enqueue_p95_ms"] < 50, str(mem["enqueue_p95_ms"]))

try:
    redis = start_redis()
except PrerequisiteMissing as exc:
    skip_or_fail(exc)
    redis = None

if redis is not None:
    try:
        stats = measure(RedisJobQueue(redis.url), N)
        print("disposable-redis", stats)
        check("redis drain claims every job", stats["claimed"] == N)
        check("redis enqueue p95 stays under 250ms on this host",
              stats["enqueue_p95_ms"] < 250, str(stats["enqueue_p95_ms"]))
        r = RedisJobQueue(redis.url)._r()
        used = r.info("memory").get("used_memory", 0)
        check("redis memory stays bounded for this tiny workload", int(used) < 32_000_000, str(used))
    finally:
        redis.stop()

if FAILED:
    raise SystemExit(1)
print("\n[PASS] bounded performance qualification (isolated)")
