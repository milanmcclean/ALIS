"""Dependency check: the bounded give-up must NOT permanently strand a RECOVERABLE upload.

A recoverable upload is one whose predecessor is dead — its execution fence (TTL _CLAIM_FENCE_TTL_S = 15s) will
lapse on its own. The give-up budget (ingest_max_contended * ingest_contended_backoff_s) must comfortably exceed
that fence TTL, so such an upload is always reclaimed and run (exactly once) before the worker ever gives up;
only a fence that NEVER releases (a live/stuck predecessor past the budget) ends in an honest terminal failure.

Covers: predecessor-lease expiry -> successful reclamation; repeated restart; ownership / exactly-once.
Deterministic, no Redis.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.uploads.worker import UploadWorker  # noqa: E402
from app.orchestrator.queue import RedisJobQueue  # noqa: E402  (for the real fence TTL constant)
from schemas.jobs import JobStatus  # noqa: E402

PASSED, FAILED = [], []
def check(c, label):
    (PASSED if c else FAILED).append(label); print(f"  [{'PASS' if c else 'FAIL'}] {label}")


class Inp:  parameters = {"session_id": "c1", "upload_id": "u1"}
class Job:
    def __init__(self): self.job_id, self.status, self.input = "u1", JobStatus.queued, Inp()
class Lane:
    def __init__(self): self.p, self.a, self.q = ["u1"], [], False
    def recover(self):
        n = 0
        while self.a: self.p.insert(0, self.a.pop()); n += 1      # a prior process's claims go back to pending
        return n
    def depth(self): return len(self.p) + len(self.a)
    def claim(self):
        if self.p: j = self.p.pop(0); self.a.append(j); return j
        return None
    def requeue(self, j):
        if j in self.a: self.a.remove(j)
        self.p.insert(0, j)
    def bump_attempts(self, j): return 1
    def quarantine(self, j):
        self.q = True
        for L in (self.p, self.a):
            if j in L: L.remove(j)
    def done(self, j):
        if j in self.a: self.a.remove(j)
class Ctx:  job_id = claim_token = None
class Q:
    def __init__(self, fence_until): self.fence_until, self._execution_context, self.refresh_execution_lease = fence_until, Ctx(), None
    def begin_execution(self, j, allow_unlisted=False): return time.time() >= self.fence_until
    def get(self, j): return None
    def update(self, j): pass
    def ack(self, j): pass
class Orch:
    def __init__(self, q): self.queue, self.ran, self.ingest_depth = q, 0, None
    def run_job(self, job): self.ran += 1; job.status = JobStatus.completed


FENCE_TTL = RedisJobQueue._CLAIM_FENCE_TTL_S
# 1) config invariant: the give-up budget exceeds the real fence TTL, so a recoverable fence always lapses first
w0 = UploadWorker({}, Orch(Q(0)), Lane(), {})
budget_s = w0._max_contended * w0._contended_backoff_s
check(budget_s > FENCE_TTL,
      f"give-up budget ({budget_s:.0f}s = {w0._max_contended}x{w0._contended_backoff_s:.0f}s) > fence TTL ({FENCE_TTL}s)")

# 2) predecessor-lease expiry -> reclaimed and run exactly once (not stranded, not duplicated)
job, lane, q = Job(), Lane(), Q(fence_until=time.time() + 1.5)
orch = Orch(q)
w = UploadWorker({"ingest_contended_backoff_s": 0.3}, orch, lane, {})
w.jobs["u1"] = job
w.start(); time.sleep(3.0); w.stop()
check(not lane.q, "recoverable upload is NOT quarantined/stranded by the give-up")
check(orch.ran == 1, f"recoverable upload is reclaimed and run exactly once (ran={orch.ran})")
check(job.status == JobStatus.completed, "recoverable upload reaches completed")

# 3) repeated restart: worker A contends then 'restarts'; a fresh worker B reclaims after the fence lifts, once
job2 = Job(); lane2 = Lane(); q2 = Q(fence_until=time.time() + 1.6)
shared_depth = {"ran": 0}
orchA = Orch(q2)
wA = UploadWorker({"ingest_contended_backoff_s": 0.3}, orchA, lane2, {})
wA.jobs["u1"] = job2
wA.start(); time.sleep(0.8); wA.stop()                 # restart mid-contention, before the fence lifts
check(orchA.ran == 0 and not lane2.q, "across a restart mid-contention the upload is neither run nor lost yet")
orchB = Orch(q2)                                        # fresh process; shares the (persistent) lane + job
wB = UploadWorker({"ingest_contended_backoff_s": 0.3}, orchB, lane2, {})
wB.jobs["u1"] = job2
wB.start(); time.sleep(2.2); wB.stop()
total_runs = orchA.ran + orchB.ran
check(not lane2.q, "after restart the upload is still not stranded")
check(total_runs == 1, f"ownership preserved: the upload runs exactly once across the restart (runs={total_runs})")
check(job2.status == JobStatus.completed, "after restart the upload completes")

print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
if FAILED:
    print("FAILED:", "; ".join(FAILED)); sys.exit(1)
print("[PASS] no-strand: recoverable uploads are always reclaimed (exactly once) before any give-up")
