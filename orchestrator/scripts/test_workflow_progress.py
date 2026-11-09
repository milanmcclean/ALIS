"""Structured control-plane progress is persisted without inventing completion percentage."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.tasks.base import TaskResult  # noqa: E402
from app.orchestrator import Orchestrator  # noqa: E402
from app.orchestrator.queue import InMemoryJobQueue  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from schemas.jobs import Job, JobInput  # noqa: E402


class Agent:
    name = "progress-test"
    uses_model = False

    def handle(self, job):
        return TaskResult(job.application, {"answer": "done"}, False, "test", detail="ok")


now = datetime.now(timezone.utc)
job = Job(job_id="progress-test", application="general_assist", model_tier=ModelTier.everyday,
          input=JobInput(instruction="test"), created_at=now, updated_at=now)
queue = InMemoryJobQueue()
orch = Orchestrator({"queue_backend": "memory"}, queue=queue, resolve=lambda *_a, **_k: Agent())
orch.submit(job)
result = orch.process_next()
assert result.status.value == "completed"
assert result.progress["stage"] == "complete"
assert result.progress["steps"] == [{"label": "job", "state": "complete"}]
assert [event["stage"] for event in result.progress["events"]] == ["routing", "executing", "persisting", "complete"]
assert "percent" not in result.progress
print("[PASS] lifecycle stages are structured, persisted, and honest")
