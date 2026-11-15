"""Regression: an upload job that keeps ending non-terminal must be re-queued only a bounded number of
times, then quarantined (removed from the lane for good and reconciled to failed) — not re-run forever.

Before the fix, the worker called lane.requeue() unconditionally on every non-terminal run, so a poison or
chronically-stalled upload re-ran OCR/embedding in an unbounded loop.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orchestrator.queue import MemoryIngestLane  # noqa: E402
from app.uploads import sessions as S  # noqa: E402
from app.uploads.worker import UploadWorker  # noqa: E402
from schemas.jobs import ApplicationType, Job, JobInput, JobStatus  # noqa: E402
from schemas.common import ModelTier  # noqa: E402

PASSED, FAILED = [], []


def ck(c, l):
    (PASSED if c else FAILED).append(l)
    if not c:
        print(f"  [FAIL] {l}")


# --- lane counter semantics ---
lane = MemoryIngestLane()
ck(lane.bump_attempts("j") == 1 and lane.bump_attempts("j") == 2, "bump_attempts increments per job")
lane.clear_attempts("j")
ck(lane.bump_attempts("j") == 1, "clear_attempts resets the counter")
lane.enqueue(NS(job_id="j", status=None))
lane.quarantine("j")
ck("j" in lane._quarantined and "j" not in lane._lane, "quarantine removes from lane and records it")

# --- worker cap decision ---
updates = []
S.update_upload = lambda cfg, sid, uid, **f: updates.append((sid, uid, f))
orch = NS(queue=NS(update=lambda job: updates.append(("job", job.job_id, {"status": job.status})), get=lambda j: None),
          ingest_depth=None)
cfg = {"ingest_max_attempts": 3}
lane2 = MemoryIngestLane()
worker = UploadWorker(cfg, orch, lane2, {})
now = datetime.now(timezone.utc)
job = Job(job_id="up-9", application=ApplicationType.document_ingest, model_tier=ModelTier.vision,
          created_at=now, updated_at=now,
          input=JobInput(files=["x.pdf"], parameters={"session_id": "conv-poison00000001", "upload_id": "u9"}))
lane2.enqueue(job)
lane2.claim()
# 3 non-terminal results -> re-queued, never quarantined
for i in range(3):
    worker._requeue_or_quarantine("up-9", job)
    lane2.claim()  # simulate the next pickup
ck("up-9" not in lane2._quarantined, "within the cap: still re-queued, not quarantined")
ck(job.status != JobStatus.failed, "within the cap: job not yet failed")
# the 4th non-terminal result (> max=3) -> quarantined + reconciled failed
worker._requeue_or_quarantine("up-9", job)
ck("up-9" in lane2._quarantined, "past the cap: quarantined (removed for good)")
ck(job.status == JobStatus.failed, "past the cap: job marked failed")
ck(any(u[0] == "conv-poison00000001" and u[2].get("state") == "failed" for u in updates),
   "past the cap: the upload manifest is reconciled to failed")

total = len(PASSED) + len(FAILED)
print(f"{'FAIL' if FAILED else 'PASS'}: test_ingest_poison_cap ({len(PASSED)}/{total} passed, {len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
