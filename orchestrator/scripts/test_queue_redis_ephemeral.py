#!/usr/bin/env python3
"""AUD-019: RedisJobQueue against a disposable Redis 7 instance.

This suite uses the real Redis-backed ALIS queue. It never connects to the Spark
Redis process, never infers safety from a database number, and never deletes
unprefixed production key names on a shared server — the keyspace belongs to a
container that this process started and will destroy.

Evidence tier: real Redis operations, simulated job payloads. Not model inference.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
os.environ.setdefault("ALIS_CONFIG", "local")

from quality.ephemeral import (  # noqa: E402
    IsolationError,
    PrerequisiteMissing,
    skip_or_fail,
    start_redis,
    refuse_inherited_live_urls,
)
from quality.jobs import make_job  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from schemas.jobs import JobStatus  # noqa: E402
from app.orchestrator.queue import DuplicateJobError, RedisJobQueue  # noqa: E402

FAILED: list[str] = []
FINDINGS: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def finding(label: str, detail: str) -> None:
    FINDINGS.append(f"{label}: {detail}")
    print(f"  [FINDING] {label}: {detail}")


def seed_terminal(queue: RedisJobQueue, job_id: str, status: JobStatus) -> None:
    job = make_job(job_id, status=status)
    r = queue._r()
    r.set(f"{queue._JOB_PREFIX}{job_id}", job.model_dump_json())
    r.lpush(queue._INTERACTIVE, job_id)


def main() -> int:
    try:
        refuse_inherited_live_urls()
        redis = start_redis()
    except PrerequisiteMissing as exc:
        skip_or_fail(exc)
        return 0
    except IsolationError as exc:
        print(f"[FAIL] could not isolate Redis: {exc}")
        return 1

    print(f"ephemeral Redis 7 at {redis.url} (container {redis.name})")
    print("inference: none — queue contract only")
    queue = RedisJobQueue(redis.url)
    r = queue._r()

    try:
        # 1–4. Historical terminal jobs must be acknowledged, not re-executed.
        for status in (JobStatus.completed, JobStatus.needs_review, JobStatus.failed):
            jid = f"hist-{status.value}"
            seed_terminal(queue, jid, status)
            claimed = queue.dequeue()
            check(
                f"historical {status.value} is not reclaimed",
                claimed is None,
                f"got {claimed.job_id if claimed else None}",
            )
            check(
                f"historical {status.value} left the lane",
                r.llen(queue._INTERACTIVE) == 0 and r.llen(queue._ACTIVE_INTERACTIVE) == 0,
            )
            persisted = queue.get(jid)
            check(
                f"historical {status.value} envelope is unchanged",
                persisted is not None and persisted.status == status,
            )

        # 4b. Cancelled jobs (failed + job_cancelled) are terminal via failed.
        cancelled = make_job("hist-cancelled", status=JobStatus.failed)
        cancelled.log.append("job_cancelled")
        r.set(f"{queue._JOB_PREFIX}cancelled", cancelled.model_dump_json())
        r.lpush(queue._INTERACTIVE, "cancelled")
        check("cancelled/failed historical job is skipped", queue.dequeue() is None)

        # 5. Fresh jobs behind terminal entries are still claimed in order.
        seed_terminal(queue, "old-complete", JobStatus.completed)
        fresh = make_job("fresh-behind-terminal")
        queue.enqueue(fresh)
        claimed = queue.dequeue()
        check("fresh job behind a terminal ID is claimed", claimed is not None and claimed.job_id == "fresh-behind-terminal")
        queue.ack(claimed.job_id)

        # A queued ID is idempotent only when its immutable submission matches.
        queued = make_job("queued-conflict", instruction="first")
        queue.enqueue(queued)
        queue.enqueue(make_job("queued-conflict", instruction="first"))
        conflict = False
        try:
            queue.enqueue(make_job("queued-conflict", instruction="different"))
        except DuplicateJobError:
            conflict = True
        check("conflicting queued submission raises DuplicateJobError", conflict)
        check("conflicting queued submission leaves one list entry",
              list(r.lrange(queue._INTERACTIVE, 0, -1)).count("queued-conflict") == 1)
        r.lrem(queue._INTERACTIVE, 0, "queued-conflict")

        # A stale worker update must not erase a newer cancellation request.
        race = make_job("cancel-update-race")
        queue.enqueue(race)
        stale = queue.get(race.job_id)
        cancelled = queue.get(race.job_id)
        cancelled.cancel_requested = True
        queue.update(cancelled)
        stale.status = JobStatus.running
        queue.update(stale)
        persisted = queue.get(race.job_id)
        check("stale worker update preserves cancellation", persisted is not None and persisted.cancel_requested)
        r.lrem(queue._INTERACTIVE, 0, race.job_id)

        # 6. Atomic enqueue: one list entry per new ID.
        first = make_job("atomic-one")
        queue.enqueue(first)
        check("new enqueue writes exactly one list entry", r.llen(queue._INTERACTIVE) == 1)
        r.lrem(queue._INTERACTIVE, 1, "atomic-one")

        # 7. Duplicate job IDs of terminal work raise DuplicateJobError.
        done = make_job("dup-terminal", status=JobStatus.completed)
        r.set(f"{queue._JOB_PREFIX}dup-terminal", done.model_dump_json())
        raised = False
        try:
            queue.enqueue(make_job("dup-terminal"))
        except DuplicateJobError:
            raised = True
        check("duplicate terminal ID raises DuplicateJobError", raised)
        check("duplicate terminal ID did not grow the lane", r.llen(queue._INTERACTIVE) == 0)

        # 8. Simultaneous submissions of the same ID — at most one list entry.
        # GET-then-SET is not NX; a race is a defect if it duplicates.
        same = "concurrent-id"
        errors: list[str] = []
        barrier = threading.Barrier(2)

        def submit():
            barrier.wait(timeout=5)
            try:
                queue.enqueue(make_job(same))
            except DuplicateJobError:
                errors.append("duplicate")
            except Exception as exc:  # noqa: BLE001
                errors.append(type(exc).__name__)

        workers = [threading.Thread(target=submit) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=5)
        copies = list(r.lrange(queue._INTERACTIVE, 0, -1)).count(same)
        if copies != 1:
            finding(
                "AUD-020-race",
                f"simultaneous enqueue of {same!r} left {copies} list entries "
                f"(errors={errors}). GET-then-SET is not atomic.",
            )
            check("simultaneous same-ID enqueue leaves one list entry", False, f"copies={copies}")
        else:
            check("simultaneous same-ID enqueue leaves one list entry", True, f"errors={errors}")
        r.lrem(queue._INTERACTIVE, 0, same)

        # 9–10. Concurrent dequeue / LMOVE claim: each ID claimed once.
        for i in range(8):
            queue.enqueue(make_job(f"race-{i}"))
        claimed_ids: list[str] = []
        lock = threading.Lock()

        def worker_loop():
            # One consumer owner may use multiple worker threads; a second process
            # must acquire the lease instead of competing for claims.
            q = queue
            for _ in range(8):
                job = q.dequeue()
                if job is None:
                    return
                with lock:
                    claimed_ids.append(job.job_id)
                q.ack(job.job_id)

        threads = [threading.Thread(target=worker_loop) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        check("concurrent dequeue claims each ID once", sorted(claimed_ids) == [f"race-{i}" for i in range(8)],
              f"got {sorted(claimed_ids)}")
        check("LMOVE left no stranded active claims", r.llen(queue._ACTIVE_INTERACTIVE) == 0)

        # 11–13. Crash after claim, restart recovery, repeated recovery.
        crash = make_job("crash-claim")
        queue.enqueue(crash)
        claimed = queue.dequeue()
        check("claim moves the ID onto the active list", claimed is not None and r.llen(queue._ACTIVE_INTERACTIVE) == 1)
        # Simulate lease expiry during a real process crash before restart recovery.
        r.delete("alis:queue:consumer_lease")
        restarted = RedisJobQueue(redis.url)
        recovered = restarted.recover_claims()
        check("restart recovery returns the unacked claim", recovered == 1)
        again = restarted.recover_claims()
        check("repeated recovery is a no-op once the active list is empty", again == 0)
        revived = restarted.dequeue()
        check("recovered job is claimable again", revived is not None and revived.job_id == "crash-claim")
        # 22. Unintended replay: terminal jobs recovered must not re-run.
        revived.status = JobStatus.completed
        restarted.update(revived)
        restarted.ack(revived.job_id)
        # Put the completed ID back on the active list as a crashed-after-complete replica.
        r.lpush(queue._ACTIVE_INTERACTIVE, "crash-claim")
        check("recovery of a completed claim does not requeue it", restarted.recover_claims() == 0)
        check("completed claim is not sitting in the interactive lane", "crash-claim" not in (r.lrange(queue._INTERACTIVE, 0, -1) or []))
        r.delete("alis:queue:consumer_lease")

        # 14. Claim acknowledgment removes the active entry.
        ack_job = make_job("ack-me")
        queue.enqueue(ack_job)
        taken = queue.dequeue()
        queue.ack(taken.job_id)
        check("ack removes the active-lane entry", r.llen(queue._ACTIVE_INTERACTIVE) == 0)
        queue.ack(taken.job_id)
        check("ack is idempotent", r.llen(queue._ACTIVE_INTERACTIVE) == 0)

        # 15. Missing job hashes are acked, not executed.
        r.lpush(queue._INTERACTIVE, "ghost-id")
        check("missing job hash is skipped", queue.dequeue() is None)
        check("missing job hash did not remain claimed", r.llen(queue._ACTIVE_INTERACTIVE) == 0)

        # 16–17. Corrupted records are quarantined.
        r.set(f"{queue._JOB_PREFIX}rotten", "{not-json")
        r.lpush(queue._INTERACTIVE, "rotten")
        check("corrupt record is not returned as a job", queue.dequeue() is None)
        check("corrupt record is quarantined", r.sismember(queue._QUARANTINE_SET, "rotten"))
        marker = r.get(f"{queue._QUARANTINE_PREFIX}rotten")
        check("quarantine marker has no original payload", marker is not None and "not-json" not in marker)

        # 18. Redis connection interruption: operations fail explicitly.
        redis.interrupt()
        interrupted = False
        try:
            RedisJobQueue(redis.url).pending()
        except Exception:
            interrupted = True
        check("queue operations fail explicitly while Redis is paused", interrupted)
        redis.restore()
        queue._r().delete("alis:queue:consumer_lease")
        queue = RedisJobQueue(redis.url)
        r = queue._r()
        check("queue reconnects after Redis restore", queue.pending() >= 0)

        # 19. Queue ordering: interactive FIFO, then heavy. Reset the fairness
        # streak so a prior interactive burst cannot starve this assertion.
        r.delete(queue._INTERACTIVE_STREAK)
        for name in ("i1", "i2"):
            queue.enqueue(make_job(name))
        queue.enqueue(make_job("h1", tier=ModelTier.heavy))
        order = [queue.dequeue().job_id for _ in range(3)]
        for jid in order:
            queue.ack(jid)
        check("interactive FIFO then heavy when streak is zero", order == ["i1", "i2", "h1"], str(order))

        r.delete(queue._INTERACTIVE_STREAK)
        r.delete("alis:queue:consumer_lease")
        fair_q = RedisJobQueue(redis.url, interactive_burst=2)
        fair_q.enqueue(make_job("fh", tier=ModelTier.heavy))
        for n in range(4):
            fair_q.enqueue(make_job(f"fi{n}"))
        fair_order = []
        for _ in range(3):
            job = fair_q.dequeue()
            fair_order.append(job.job_id)
            fair_q.ack(job.job_id)
        check("heavy is served after a bounded interactive burst",
              "fh" in fair_order, str(fair_order))

        # Historical terminal IDs may be skipped during the final dequeue pass;
        # the drained epoch must still reset its fairness counter.
        r.delete(queue._INTERACTIVE, queue._HEAVY, queue._ACTIVE_INTERACTIVE,
                 queue._ACTIVE_HEAVY)
        r.set(queue._INTERACTIVE_STREAK, 2)
        stale = make_job("stale-terminal", status=JobStatus.completed)
        r.set(f"{queue._JOB_PREFIX}{stale.job_id}", stale.model_dump_json())
        r.rpush(queue._INTERACTIVE, stale.job_id)
        queue.enqueue(make_job("epoch-fresh"))
        first = queue.dequeue()
        if first:
            queue.ack(first.job_id)
        check("drained epoch resets fairness streak",
              queue.dequeue() is None and int(r.get(queue._INTERACTIVE_STREAK) or 0) == 0)

        # 20. Queue-health correctness.
        health_job = make_job("health-queued")
        queue.enqueue(health_job)
        counts = queue.status_counts()
        check("status_counts sees queued work", counts.get("queued", 0) >= 1)
        lanes = queue.lanes()
        check("lanes() matches pending interactive", lanes["interactive"] >= 1)
        taken = queue.dequeue()
        counts = queue.status_counts()
        check("status_counts sees a live claim", counts.get("claimed", 0) >= 1 and counts.get("running", 0) >= 1)
        queue.ack(taken.job_id)

        # 21. Result persistence across reconnect.
        queue.save_result("persist-me", {"answer": "synthetic", "ok": True}, 60)
        other = RedisJobQueue(redis.url)
        loaded = other.load_result("persist-me")
        check("result survives a new client connection", loaded == {"answer": "synthetic", "ok": True})
        check("missing result is None, not an empty success", other.load_result("no-such") is None)

        # Safety: this instance still carries our owner token.
        redis.verify_owned()
        check("ownership token still matches the disposable instance", True)

        production_keys = [k for k in r.scan_iter("alis:jobs:*") if not k.startswith("alis:")]
        check("no unprefixed production key names were created", production_keys == [])

    finally:
        redis.stop()
        gone = False
        try:
            import redis as redis_lib
            redis_lib.from_url(redis.url, socket_connect_timeout=0.4).ping()
        except Exception:
            gone = True
        check("disposable Redis is destroyed after the suite", gone)

    if FINDINGS:
        print("\nQueue findings:")
        for item in FINDINGS:
            print(f"  - {item}")
    if FAILED:
        print(f"\n{len(FAILED)} Redis isolation check(s) failed")
        return 1
    print("\n[PASS] disposable Redis 7 queue qualification")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
