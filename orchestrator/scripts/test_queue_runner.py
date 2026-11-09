"""Proof for the explicitly enabled, disposable queue runner."""
from __future__ import annotations

import threading
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orchestrator.queue import InMemoryJobQueue
from app.orchestrator.runner import QueueRunner
from quality.jobs import make_job


def main() -> None:
    queue = InMemoryJobQueue()
    seen: list[str] = []
    finished = threading.Event()

    def execute(job):
        seen.append(job.job_id)
        finished.set()

    queue.enqueue(make_job("runner-job"))
    runner = QueueRunner(queue, execute, poll_s=0.01)
    assert not runner.running
    runner.start()
    assert finished.wait(2), "enabled runner did not execute queued work"
    runner.stop()
    assert seen == ["runner-job"]
    assert queue.pending() == 0
    print("queue runner checks passed: explicit start, execution, and stop")

    class FlakyQueue:
        def __init__(self):
            self.calls = 0
            self._job = make_job("after-redis-retry")

        def dequeue(self):
            self.calls += 1
            if self.calls < 3:
                raise ConnectionError("disposable Redis outage")
            job, self._job = self._job, None
            return job

        def ack(self, _job_id):
            return None

    recovered: list[str] = []
    flaky = FlakyQueue()
    retry_runner = QueueRunner(flaky, lambda job: recovered.append(job.job_id), poll_s=0.01, max_failures=4)
    retry_runner.start()
    for _ in range(100):
        if recovered:
            break
        threading.Event().wait(0.01)
    retry_runner.stop()
    assert recovered == ["after-redis-retry"]
    assert not retry_runner.degraded
    print("queue runner checks passed: transient claim failure recovery")


if __name__ == "__main__":
    main()
