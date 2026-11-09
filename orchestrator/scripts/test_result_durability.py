"""Offline regression: a terminal Redis-backed job result survives an orchestrator restart.

The fake client is intentionally tiny and isolated; no live Redis or model endpoint is needed.
"""
from datetime import datetime, timezone
import sys
from concurrent.futures import ThreadPoolExecutor

from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.agents.tasks.base import TaskResult
from app.orchestrator import Orchestrator, RedisJobQueue
from schemas.common import ModelTier
from schemas.jobs import Job, JobInput, JobStatus


class FakeRedis:
    def __init__(self):
        self.data = {}
        self.lists = {}
        self.expiries = {}

    def set(self, key, value, ex=None):
        self.data[key] = value
        if ex is not None:
            self.expiries[key] = ex

    def get(self, key):
        return self.data.get(key)

    def rpush(self, key, value):
        self.lists.setdefault(key, []).append(value)

    def lpop(self, key):
        values = self.lists.setdefault(key, [])
        return values.pop(0) if values else None

    def llen(self, key):
        return len(self.lists.setdefault(key, []))


class FakeAgent:
    name = "offline-result-agent"
    uses_model = False

    def handle(self, job):
        return TaskResult(
            job.application,
            output={"answer": "durable result", "nested": {"n": 3}},
            requires_human_review=True,
            provenance_summary="synthetic test evidence",
            detail="saved",
            log=["agent complete"],
        )


def job():
    now = datetime.now(timezone.utc)
    return Job(job_id="job-durable", application="general_assist", model_tier=ModelTier.everyday,
               input=JobInput(instruction="test"), created_at=now, updated_at=now)


def main():
    client = FakeRedis()
    queue = RedisJobQueue("redis://fake")
    queue._client = client
    cfg = {"queue_backend": "redis", "result_retention_s": 1234}
    resolve = lambda *_args, **_kwargs: FakeAgent()

    first = Orchestrator(cfg, queue=queue, resolve=resolve)
    original = job()
    first.submit(original)
    processed = first.process_next()
    assert processed.status == JobStatus.needs_review
    assert client.expiries["alis:result:job-durable"] == 1234

    # A fresh queue and orchestrator share only Redis, matching a process restart.
    second_queue = RedisJobQueue("redis://fake")
    second_queue._client = client
    second = Orchestrator(cfg, queue=second_queue, resolve=resolve)
    recovered = second.get_result("job-durable")
    assert recovered is not None
    assert recovered.output == {"answer": "durable result", "nested": {"n": 3}}
    assert recovered.requires_human_review is True
    assert recovered.provenance_summary == "synthetic test evidence"
    assert second_queue.get("job-durable").status == JobStatus.needs_review
    # Reads are side-effect free and safe to repeat concurrently.
    with ThreadPoolExecutor(max_workers=8) as pool:
        reads = list(pool.map(lambda _: second.get_result("job-durable").output, range(32)))
    assert all(value == reads[0] for value in reads)

    # Missing and corrupt entries fail closed rather than returning a partial answer.
    del client.data["alis:result:job-durable"]
    third = Orchestrator(cfg, queue=second_queue, resolve=resolve)
    assert third.get_result("job-durable") is None
    client.data["alis:result:job-durable"] = "not-json"
    assert third.get_result("job-durable") is None

    # A persistence failure cannot publish a completed result.
    class FailingQueue:
        def enqueue(self, value): self.job = value
        def dequeue(self): return self.job
        def update(self, value): pass
        def pending(self): return 0
        def save_result(self, *args): raise RuntimeError("redis unavailable")
    failed_queue = FailingQueue()
    failed = Orchestrator(cfg, queue=failed_queue, resolve=resolve)
    failed_job = job()
    failed.submit(failed_job)
    failed_job = failed.process_next()
    assert failed_job.status == JobStatus.failed and failed.get_result(failed_job.job_id) is None
    print("[PASS] terminal result survives restart with TTL and review metadata")
    print("[PASS] concurrent, missing, corrupt, and Redis-failure paths fail safely")


if __name__ == "__main__":
    main()
