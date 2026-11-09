#!/usr/bin/env python3
"""Deterministic claim-interruption qualification.

Two required cases, synchronized on a test-owned ClaimBarrier — not a sleep.
"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

from quality.claim_barrier import ClaimBarrier  # noqa: E402
from quality.ephemeral import IsolationError, PrerequisiteMissing, skip_or_fail, start_redis  # noqa: E402
from quality.faults import redis_unavailable  # noqa: E402
from quality.jobs import make_job  # noqa: E402
from schemas.jobs import JobStatus  # noqa: E402
from app.orchestrator.orchestrator import Orchestrator  # noqa: E402
from app.orchestrator.queue import RedisJobQueue  # noqa: E402
from app.agents.tasks import system_info  # noqa: E402

FAILED: list[str] = []
SETTLED = {JobStatus.completed, JobStatus.needs_review, JobStatus.failed}


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


_ORIGINAL_FOR_JOB = system_info.for_job


def counting_for_job(runs: list[str]):
    inner = _ORIGINAL_FOR_JOB

    def wrapped(job, cfg):
        agent = inner(job, cfg)
        if agent is None:
            return None

        class Counting:
            name = agent.name
            uses_model = getattr(agent, "uses_model", False)

            def handle(self, handle_job):
                runs.append(handle_job.job_id)
                return agent.handle(handle_job)

            def bind_job_updates(self, fn):
                bind = getattr(agent, "bind_job_updates", None)
                if bind:
                    bind(fn)

        return Counting()
    return wrapped


def make_orch(url: str, queue=None, runs=None) -> Orchestrator:
    q = queue or RedisJobQueue(url)
    cfg = {
        "queue_backend": "redis", "queue_url": url, "agent_modules": [],
        "model_endpoint": "http://127.0.0.1:9", "paths": {},
    }
    captured = runs if runs is not None else []
    system_info.for_job = counting_for_job(captured)
    return Orchestrator(cfg, queue=q)


def terminal(queue: RedisJobQueue, job_id: str) -> bool:
    live = queue.get(job_id)
    return live is not None and live.status in SETTLED


def main() -> int:
    try:
        redis = start_redis()
    except PrerequisiteMissing as exc:
        skip_or_fail(exc)
        return 0
    except IsolationError as exc:
        print(f"[FAIL] {exc}")
        return 1

    try:
        print("case: interrupted active claim")
        runs: list[str] = []
        inner = RedisJobQueue(redis.url)
        barrier = ClaimBarrier(inner)
        orch = make_orch(redis.url, queue=barrier, runs=runs)
        job = make_job("claim-hold-1", instruction="What models are loaded?")
        orch.submit(job)

        def worker() -> None:
            try:
                orch.process_next()
            except Exception:
                pass

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        check("worker claimed through real dequeue (event, not sleep)",
              barrier.claimed.wait(timeout=10))
        check("claimed ID is on the active list",
              job.job_id in barrier.active_snapshot.get("interactive", []),
              str(barrier.active_snapshot))
        check("pending list no longer holds the claimed ID",
              job.job_id not in (inner._r().lrange(inner._INTERACTIVE, 0, -1) or []))
        check("no consequential side effect before the hold is resolved", runs == [])

        with redis_unavailable(redis):
            pass
        check("owner token survived pause/restore", redis.verify_owned() is None)

        barrier.abandon()
        thread.join(timeout=5)
        check("abandoned worker did not execute the agent", runs == [], str(runs))

        inner._r().delete("alis:queue:consumer_lease")
        recovered = RedisJobQueue(redis.url).recover_claims()
        check("recover_claims returned the unacked active claim", recovered == 1, str(recovered))
        q = RedisJobQueue(redis.url)
        r = q._r()
        check("recovered ID is pending, not active",
              job.job_id in (r.lrange(q._INTERACTIVE, 0, -1) or [])
              and job.job_id not in (r.lrange(q._ACTIVE_INTERACTIVE, 0, -1) or []))

        final_runs: list[str] = []
        final = make_orch(redis.url, runs=final_runs)
        done = final.process_next()
        check("recovered job reached a durable terminal state",
              done is not None and done.status in SETTLED,
              str(getattr(done, "status", None)))
        check("one durable result exists", final.get_result(job.job_id) is not None)
        check("agent ran exactly once after recovery", final_runs == [job.job_id], str(final_runs))
        check("no duplicate dequeue of the same ID", final.process_next() is None)
        check("job hash is terminal", terminal(final.queue, job.job_id))

        print("case: interruption after all jobs finished")
        drained_runs: list[str] = []
        drained = make_orch(redis.url, runs=drained_runs)
        finished = []
        for i in range(3):
            item = make_job(f"drained-{i}", instruction="What models are loaded?")
            drained.submit(item)
            finished.append(item.job_id)
        for _ in range(8):
            if drained.process_next() is None:
                break
        check("all drained jobs are terminal before interrupt",
              all(terminal(drained.queue, jid) for jid in finished))
        check("results persisted before interrupt",
              all(drained.get_result(jid) is not None for jid in finished))
        r = drained.queue._r()
        check("active lists are empty after ack",
              r.llen(drained.queue._ACTIVE_INTERACTIVE) == 0
              and r.llen(drained.queue._ACTIVE_HEAVY) == 0)
        with redis_unavailable(redis):
            pass
        recovered_idle = RedisJobQueue(redis.url).recover_claims()
        check("zero recovered claims is correct after a drained queue",
              recovered_idle == 0, str(recovered_idle))
        after = make_orch(redis.url)
        check("no result loss after idle interrupt",
              all(after.get_result(jid) is not None for jid in finished))
        check("idle interrupt did not replay drained jobs", after.process_next() is None)
        check("job hashes remain terminal", all(terminal(after.queue, jid) for jid in finished))
        check("agents ran once per drained job and not again after interrupt",
              set(drained_runs) == set(finished), str(drained_runs))
    finally:
        redis.stop()

    if FAILED:
        print(f"\n{len(FAILED)} claim-interruption check(s) failed")
        return 1
    print("\n[PASS] deterministic claim interruption (barrier, not sleep)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
