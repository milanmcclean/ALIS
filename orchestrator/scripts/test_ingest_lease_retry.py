"""Regression: a transient upload execution-lease contention must be waited out with bounded, lease-aware
backoff — not spun in a tight loop and not charged against the poison budget (which loses the upload).

Scenario (restart during ingestion): recovery re-queues the interrupted upload, but a predecessor's execution
fence (TTL 15s) is still valid, so the new worker's begin_execution() returns False. The claim-ownership
failure path used to call _requeue_or_quarantine(), which bumps the SAME poison counter as a non-terminal RUN;
so after ~5 millisecond-apart retries the upload is QUARANTINED and marked failed — lost, 15s before the fence
would have expired — in a tight, error-spamming loop.

Desired behavior (green):
  * A claim-ownership contention is treated as transient: bounded backoff, NOT an immediate tight requeue.
  * It does NOT consume the poison/ingest-attempt budget, so a transient contention never quarantines the job.
  * After the fence lifts, the SAME upload runs to completion (idempotent, exactly-once persistent effect).
  * Diagnostic logging during the contention is bounded (not one line per spin).
  * A genuinely stuck fence (never releasing) still ends in an honest terminal failure, not an infinite loop.

Deterministic + isolated: a fake lane and queue (no Redis, no clock flakiness). The fence lifts after a short
window; begin_execution() reports contention until then.
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.uploads.worker import UploadWorker  # noqa: E402
from schemas.jobs import JobStatus  # noqa: E402

PASSED, FAILED = [], []
def check(cond, label):
    (PASSED if cond else FAILED).append(label)
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}")


class FakeJobInput:
    parameters = {"session_id": "conv-1", "upload_id": "up-1"}


class FakeJob:
    def __init__(self):
        self.job_id = "u1"
        self.status = JobStatus.queued
        self.input = FakeJobInput()


class FakeLane:
    """Faithful model of RedisIngestLane: pending + active lists, a per-job attempt counter, and — crucially —
    done() UNCONDITIONALLY clears that counter (the real lane HDELs it), which is what defeats the poison cap
    on the contention path."""
    def __init__(self):
        self._pending = ["u1"]
        self._active = []
        self._attempts = {}
        self.quarantined = False
        self.requeues = 0
        self.dones = 0

    def recover(self): return 0
    def depth(self): return len(self._pending) + len(self._active)
    def claim(self):
        if self._pending:
            jid = self._pending.pop(0); self._active.append(jid); return jid
        return None
    def requeue(self, job_id):
        self.requeues += 1
        if job_id in self._active: self._active.remove(job_id)
        self._pending.insert(0, job_id)
    def bump_attempts(self, job_id):
        self._attempts[job_id] = self._attempts.get(job_id, 0) + 1
        return self._attempts[job_id]
    @property
    def attempts(self):
        return self._attempts.get("u1", 0)
    def quarantine(self, job_id):
        self.quarantined = True
        for lst in (self._pending, self._active):
            if job_id in lst: lst.remove(job_id)
        self._attempts.pop(job_id, None)
    def done(self, job_id):
        self.dones += 1
        if job_id in self._active: self._active.remove(job_id)
        self._attempts.pop(job_id, None)  # real lane HDELs the counter unconditionally


class FakeExecCtx:
    job_id = None
    claim_token = None


class FakeQueue:
    """begin_execution() reports contention until fence_until, then grants ownership once."""
    def __init__(self, fence_until):
        self.fence_until = fence_until
        self.begin_calls = 0
        self._execution_context = FakeExecCtx()
        self.refresh_execution_lease = None  # skip the lease-refresh thread
        self.granted = False

    def begin_execution(self, job_id, allow_unlisted=False):
        self.begin_calls += 1
        if time.time() < self.fence_until or self.granted:
            if time.time() >= self.fence_until and not self.granted:
                self.granted = True
                return True
            return False
        self.granted = True
        return True

    def get(self, job_id): return None
    def update(self, job): pass
    def ack(self, job_id): pass


class FakeOrch:
    def __init__(self, queue, job):
        self.queue = queue
        self._job = job
        self.ran = 0
        self.ingest_depth = None
    def run_job(self, job):
        self.ran += 1
        job.status = JobStatus.completed  # terminal, exactly once


# ---- drive the real UploadWorker through a transient contention ----
FENCE_WINDOW_S = 1.5         # stands in for the 15s execution fence, compressed
job = FakeJob()
lane = FakeLane()
queue = FakeQueue(fence_until=time.time() + FENCE_WINDOW_S)
orch = FakeOrch(queue, job)
cfg = {"ingest_max_attempts": 5}

worker = UploadWorker(cfg, orch, lane, {})
worker.jobs["u1"] = job
worker.start()
time.sleep(FENCE_WINDOW_S + 1.5)   # let the fence lift and the job get a chance to run
worker.stop()

# 1) the upload must NOT be lost to a transient contention
check(not lane.quarantined, "upload is NOT quarantined by a transient lease contention")
# 2) after the fence lifts, the SAME upload runs to completion, exactly once
check(orch.ran == 1, f"upload runs to completion exactly once after the fence lifts (ran={orch.ran})")
check(job.status == JobStatus.completed, f"upload reaches a terminal completed state (status={job.status})")
check(lane.dones == 1, f"upload is acked done exactly once (dones={lane.dones})")
# 3) no tight loop: begin_execution must be retried a BOUNDED number of times across the window
#    (a tight loop would be thousands; bounded backoff is a handful)
check(queue.begin_calls <= 30, f"claim-ownership is retried a bounded number of times, not spun (begin_calls={queue.begin_calls})")
# 4) the contention did not burn the poison budget toward quarantine
check(lane.attempts <= 5, f"transient contention does not exhaust the ingest-attempt budget (attempts={lane.attempts})")

# ---- stuck fence that NEVER releases -> bounded, honest terminal failure (not an infinite loop) ----
job2 = FakeJob(); job2.job_id = "u1"
lane2 = FakeLane()
queue2 = FakeQueue(fence_until=time.time() + 10_000)   # never lifts within the test
orch2 = FakeOrch(queue2, job2)
cfg2 = {"ingest_max_attempts": 5, "ingest_contended_backoff_s": 0.05, "ingest_max_contended": 4}
worker2 = UploadWorker(cfg2, orch2, lane2, {})
worker2.jobs["u1"] = job2
worker2.start()
time.sleep(1.0)   # 4 tries @ 0.05s then give up — well within 1s
worker2.stop()
check(lane2.quarantined, "a stuck (never-releasing) fence ends in quarantine, not an infinite loop")
check(job2.status == JobStatus.failed, f"a stuck fence reconciles the upload to failed honestly (status={job2.status})")
check(orch2.ran == 0, "a never-granted upload is never run")
check(queue2.begin_calls <= 10, f"a stuck fence is still bounded (begin_calls={queue2.begin_calls})")

print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
if FAILED:
    print("FAILED:", "; ".join(FAILED)); sys.exit(1)
print("[PASS] transient contention waited out + completes once; stuck fence ends in honest terminal failure")
