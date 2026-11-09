"""Deterministic Redis-semantic proof for terminal replay prevention and claim recovery."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.tasks.base import TaskResult  # noqa: E402
from app.orchestrator import Orchestrator, RedisJobQueue  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from schemas.jobs import Job, JobInput, JobStatus  # noqa: E402


class RedisSemantics:
    def __init__(self):
        self.data, self.lists, self.sets = {}, {}, {}

    def set(self, key, value, ex=None): self.data[key] = value
    def get(self, key): return self.data.get(key)
    def incr(self, key):
        value = int(self.data.get(key) or 0) + 1
        self.data[key] = str(value)
        return value
    def llen(self, key): return len(self.lists.setdefault(key, []))
    def rpush(self, key, value): self.lists.setdefault(key, []).append(value)
    def lpop(self, key):
        values = self.lists.setdefault(key, [])
        return values.pop(0) if values else None
    def lrem(self, key, count, value):
        values = self.lists.setdefault(key, [])
        removed = 0
        kept = []
        for item in values:
            if item == value and (count == 0 or removed < count):
                removed += 1
            else:
                kept.append(item)
        self.lists[key] = kept
        return removed
    def lmove(self, source, destination, where_source, where_destination):
        source_values = self.lists.setdefault(source, [])
        if not source_values:
            return None
        item = source_values.pop(0 if where_source == "LEFT" else -1)
        self.lists.setdefault(destination, []).insert(0 if where_destination == "LEFT" else len(self.lists[destination]), item)
        return item
    def sadd(self, key, value): self.sets.setdefault(key, set()).add(value)
    def scard(self, key): return len(self.sets.setdefault(key, set()))
    def scan_iter(self, pattern):
        prefix = pattern.removesuffix("*")
        return (key for key in self.data if key.startswith(prefix))


def make_job(job_id: str, status=JobStatus.queued, tier=ModelTier.everyday, instruction="test") -> Job:
    now = datetime.now(timezone.utc)
    return Job(job_id=job_id, application="general_assist", status=status, model_tier=tier,
               input=JobInput(instruction=instruction), created_at=now, updated_at=now)


class Agent:
    name = "deterministic"
    uses_model = False
    calls = []

    def handle(self, job):
        self.calls.append(job.job_id)
        return TaskResult(job.application, output={"answer": job.job_id}, requires_human_review=False,
                          provenance_summary="deterministic queue test", detail="ok")


def main():
    redis = RedisSemantics()
    queue = RedisJobQueue("redis://isolated")
    queue._client = redis

    # These IDs simulate the audit's historical list: they must be removed without
    # becoming executable work, while the fresh queued job still progresses.
    for job_id, status in (("old-completed", JobStatus.completed),
                           ("old-review", JobStatus.needs_review),
                           ("old-failed", JobStatus.failed)):
        job = make_job(job_id, status)
        queue.update(job)
        redis.rpush(queue._INTERACTIVE, job_id)
    fresh = make_job("fresh")
    queue.enqueue(fresh)
    agent = Agent()
    processed = Orchestrator({"queue_backend": "memory", "result_retention_s": 60},
                             queue=queue, resolve=lambda *_a, **_k: agent)
    result = processed.process_next()
    assert result.job_id == "fresh" and result.status == JobStatus.completed
    assert agent.calls == ["fresh"]
    assert queue.pending() == 0
    assert redis.lists[queue._ACTIVE_INTERACTIVE] == []
    print("[PASS] historical completed/review/failed IDs are acknowledged without execution")
    print("[PASS] a fresh interactive job executes once after historical IDs")

    # Simulate a worker crash after claim: the active ledger survives and startup
    # recovery returns it to the lane. A terminal claim is discarded instead.
    crashed = make_job("crashed", JobStatus.queued, ModelTier.heavy)
    queue.enqueue(crashed)
    claimed = queue.dequeue()
    assert claimed.job_id == "crashed" and redis.lists[queue._ACTIVE_HEAVY] == ["crashed"]
    recovered = queue.recover_claims()
    assert recovered == 1 and queue.get("crashed").status == JobStatus.queued
    assert redis.lists[queue._ACTIVE_HEAVY] == [] and redis.lists[queue._HEAVY] == ["crashed"]
    print("[PASS] a claimed job is recoverable after worker crash")

    terminal = queue.get("crashed")
    terminal.status = JobStatus.completed
    queue.update(terminal)
    claimed = queue.dequeue()
    assert claimed is None and queue.pending() == 0, (claimed, queue.lanes(), queue.get("crashed").status)
    print("[PASS] terminal recovered claims cannot replay")

    # Reusing a terminal ID must not reset it to queued. A queued retry is
    # idempotent and must not create a second list entry.
    try:
        queue.enqueue(make_job("crashed", JobStatus.queued, ModelTier.heavy))
    except ValueError:
        print("[PASS] terminal job IDs cannot be reused")
    else:
        raise AssertionError("terminal ID was accepted as a new job")
    retry = make_job("retry-once")
    queue.enqueue(retry)
    queue.enqueue(retry)
    assert redis.lists[queue._INTERACTIVE].count("retry-once") == 1
    assert queue.dequeue().job_id == "retry-once"
    queue.ack("retry-once")
    print("[PASS] repeated queued submission is idempotent")
    conflict = make_job("retry-conflict", instruction="first")
    queue.enqueue(conflict)
    try:
        queue.enqueue(make_job("retry-conflict", instruction="different"))
    except ValueError:
        print("[PASS] conflicting queued submission is rejected")
    else:
        raise AssertionError("conflicting queued ID was accepted as idempotent")
    assert redis.lists[queue._INTERACTIVE].count("retry-conflict") == 1
    queue.dequeue()
    queue.ack("retry-conflict")

    # Corrupt records are acknowledged and quarantined without exposing or
    # attempting to execute their payload.
    redis.data[f"{queue._JOB_PREFIX}corrupt"] = "not-json"
    redis.rpush(queue._INTERACTIVE, "corrupt")
    assert queue.dequeue() is None
    assert "corrupt" in redis.sets[queue._QUARANTINE_SET]
    assert queue.lanes()["quarantined"] == 1
    counts = queue.status_counts()
    assert counts["completed"] >= 2 and counts["failed"] >= 1 and counts["quarantined"] == 1
    print("[PASS] queue health reports persisted statuses and quarantined records")
    print("[PASS] corrupt records are quarantined and never executed")
    print("queue recovery checks passed")


if __name__ == "__main__":
    main()
