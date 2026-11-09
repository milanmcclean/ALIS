"""Cancellation semantics across queue, admission wait, and uninterruptible execution."""
from __future__ import annotations

import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.orchestrator.admission import admission_for
from app.orchestrator.orchestrator import Orchestrator
from app.orchestrator.queue import InMemoryJobQueue
from schemas.common import ModelTier
from schemas.jobs import ApplicationType, FailureCategory, Job, JobInput, JobStatus


def check(label, condition):
    if not condition:
        raise AssertionError(label)
    print(f"ok: {label}")


now = datetime.now(timezone.utc)


def make(jid, tier=ModelTier.everyday):
    return Job(job_id=jid, application=ApplicationType.general_assist, model_tier=tier,
               input=JobInput(instruction=jid), created_at=now, updated_at=now)


class Agent:
    name = "cancel-test"
    uses_model = False
    def handle(self, job):
        return SimpleNamespace(application=job.application, output={"ok": True}, requires_human_review=False,
                               provenance_summary="ok", detail="", log=[])


def orch(queue=None, agent=None, cfg=None):
    o = Orchestrator.__new__(Orchestrator)
    o.cfg, o.queue, o.retriever, o.failures, o.last_job, o._results = cfg or {}, queue or InMemoryJobQueue(), None, 0, None, {}
    o.resolve = lambda *_a, **_k: agent or Agent()
    return o


# Queued cancellation stops before a worker can execute it.
o = orch()
o.submit(make("queued"))
answer = o.request_cancel("queued")
check("queued cancellation is stopped immediately", answer["state"] == "stopped")
check("queued cancellation is persisted", o.queue.get("queued").failure.category == FailureCategory.job_cancelled)
check("cancelled queue item is not executed", o.process_next() is None)


# Admission wait observes cancellation and releases the held slot.
class ModelAgent:
    name = "model-cancel-test"
    uses_model = True
    def handle(self, _job):
        raise AssertionError("cancelled admission should not execute")


cfg = {"model_execution_slots": 1, "model_admission_timeout_s": 5}
o = orch(agent=ModelAgent(), cfg=cfg)
o.submit(make("waiting"))
gate = admission_for(cfg)
gate.acquire()
done = {}
t = threading.Thread(target=lambda: done.setdefault("job", o.process_next()))
t.start()
time.sleep(0.05)
answer = o.request_cancel("waiting")
time.sleep(0.2)  # let the waiting admission poll observe the request while the slot is held
gate.release()
t.join(1)
check("admission cancellation is accepted", answer["state"] == "requested")
check("admission cancellation stops the waiting job", done["job"].failure.category == FailureCategory.job_cancelled)
check("admission slot is released", gate.active == 0)


# A non-interruptible execution keeps authority to complete; a request alone is not a false cancellation.
class SlowAgent:
    name = "slow"
    uses_model = False
    def handle(self, job):
        time.sleep(0.08)
        return SimpleNamespace(application=job.application, output={"finished": True}, requires_human_review=False,
                               provenance_summary="finished", detail="", log=[])


o = orch(agent=SlowAgent())
o.submit(make("running"))
result = {}
t = threading.Thread(target=lambda: result.setdefault("job", o.process_next()))
t.start()
time.sleep(0.02)
answer = o.request_cancel("running")
t.join(1)
check("running cancellation is marked requested", answer["state"] == "requested" and answer["interruptible"] is False)
check("completion wins when execution cannot be interrupted", result["job"].status == JobStatus.completed)
check("repeated cancellation reports terminal completion", o.request_cancel("running")["state"] == "completed")

print("job cancellation checks passed")
