"""Queue priority regression: interactive work is dequeued before heavy work."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.orchestrator.orchestrator import Orchestrator
from app.orchestrator.queue import InMemoryJobQueue
from schemas.common import ModelTier
from schemas.jobs import ApplicationType, Job, JobInput


def check(label, condition):
    if not condition:
        raise AssertionError(label)
    print(f"ok: {label}")


class Agent:
    name = "deterministic"
    uses_model = False
    def __init__(self, seen):
        self.seen = seen
    def handle(self, job):
        from app.agents.tasks.base import TaskResult
        self.seen.append(job.job_id)
        return TaskResult(job.application, {"job": job.job_id}, False, "test")


seen = []
queue = InMemoryJobQueue()
orch = Orchestrator.__new__(Orchestrator)
orch.cfg, orch.queue, orch.retriever, orch.failures, orch.last_job, orch._results = {}, queue, None, 0, None, {}
orch.resolve = lambda *_a, **_k: Agent(seen)
now = datetime.now(timezone.utc)


def make(jid, tier):
    return Job(job_id=jid, application=ApplicationType.general_assist, model_tier=tier,
               input=JobInput(instruction=jid), created_at=now, updated_at=now)


orch.submit(make("heavy-first", ModelTier.heavy))
orch.submit(make("interactive-second", ModelTier.everyday))
orch.process_next()
check("interactive lane is selected before heavy lane", seen == ["interactive-second"])
orch.process_next()
check("heavy lane remains queued and then runs", seen == ["interactive-second", "heavy-first"])

# A continuously non-empty interactive lane must not starve heavy work.
fair_seen = []
fair_queue = InMemoryJobQueue(interactive_burst=2)
fair_orch = Orchestrator.__new__(Orchestrator)
fair_orch.cfg, fair_orch.queue, fair_orch.retriever, fair_orch.failures, fair_orch.last_job, fair_orch._results = {}, fair_queue, None, 0, None, {}
fair_orch.resolve = lambda *_a, **_k: Agent(fair_seen)
fair_orch.submit(make("fair-heavy", ModelTier.heavy))
for n in range(5):
    fair_orch.submit(make(f"fair-interactive-{n}", ModelTier.everyday))
for _ in range(3):
    fair_orch.process_next()
check("heavy work receives service after a bounded interactive burst", fair_seen[2] == "fair-heavy")
print("job scheduling checks passed")
