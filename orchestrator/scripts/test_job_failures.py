"""Structured failure propagation checks; no model, Redis, or live endpoint is used."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.orchestrator import models
from app.orchestrator.admission import admission_for
from app.orchestrator.orchestrator import Orchestrator
from schemas.common import ModelTier
from schemas.jobs import ApplicationType, FailureCategory, Job, JobInput, JobStatus


def check(label, condition):
    if not condition:
        raise AssertionError(label)
    print(f"ok: {label}")


now = datetime.now(timezone.utc)


def job():
    return Job(job_id="failure-job", application=ApplicationType.general_assist, model_tier=ModelTier.everyday,
               input=JobInput(instruction="test"), created_at=now, updated_at=now)


class ModelAgent:
    name = "model"
    uses_model = True
    def handle(self, _job):
        raise AssertionError("admission should timeout before execution")


orch = Orchestrator.__new__(Orchestrator)
orch.cfg = {"model_execution_slots": 1, "model_admission_timeout_s": 0.01}
orch.resolve = lambda *_a, **_k: ModelAgent()
orch.retriever = None
orch.failures = 0
orch.last_job = None
orch._results = {}
from app.orchestrator.queue import InMemoryJobQueue
orch.queue = InMemoryJobQueue()

gate = admission_for(orch.cfg)
gate.acquire()
try:
    done = orch.run_job(job())
finally:
    gate.release()

check("admission timeout fails the job", done.status == JobStatus.failed)
check("admission timeout has structured category", done.failure.category == FailureCategory.temporary_resource_contention)
check("admission timeout is retryable", done.failure.retryable is True)
check("admission timeout message is safe", done.failure.message == "The shared model capacity is busy. Try again shortly.")
check("admission timeout does not expose exception text", all("Traceback" not in line for line in done.log))


class BrokenAgent:
    name = "broken"
    uses_model = False
    def handle(self, _job):
        raise RuntimeError("secret path /srv/private/token")


orch.resolve = lambda *_a, **_k: BrokenAgent()
done = orch.run_job(job())
check("internal failure has a stable category", done.failure.category == FailureCategory.internal_execution_failure)
check("internal failure hides exception details", "/srv/private" not in done.failure.message and "token" not in done.failure.message)
check("internal failure is not retryable by default", done.failure.retryable is False)


class CancelledAgent:
    name = "cancelled"
    uses_model = False
    def handle(self, _job):
        return SimpleNamespace(application="general_assist", output={"summary": "cancelled"},
                               requires_human_review=False, provenance_summary="", detail="cancelled", log=[])


orch.resolve = lambda *_a, **_k: CancelledAgent()
done = orch.run_job(job())
check("cancelled work is not reported completed", done.status == JobStatus.failed)
check("cancelled work has a stable category", done.failure.category == FailureCategory.job_cancelled)


class RefusingQueue(InMemoryJobQueue):
    def save_result(self, *_args):
        raise OSError("redis unavailable")


orch.queue = RefusingQueue()
orch.resolve = lambda *_a, **_k: BrokenAgent()
# This agent fails before the persistence boundary; use a successful result to exercise it.
class SuccessfulAgent:
    name = "successful"
    uses_model = False
    def handle(self, _job):
        return SimpleNamespace(application="general_assist", output={"answer": "ok"},
                               requires_human_review=False, provenance_summary="ok", detail="", log=[])
orch.resolve = lambda *_a, **_k: SuccessfulAgent()
done = orch.run_job(job())
check("result persistence failure fails the job", done.status == JobStatus.failed)
check("result persistence failure has dependency category", done.failure.category == FailureCategory.dependency_unavailable)
check("result persistence failure is retryable", done.failure.retryable is True)

print("job failure checks passed")
