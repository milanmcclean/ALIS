"""Test-owned hold between a real Redis LMOVE claim and job execution.

The production worker is not slowed down. Tests wrap dequeue: after the ID is on
the active list the wrapper blocks on threading events until the test interrupts
or releases. No sleep-based inference of in-flight claims.
"""
from __future__ import annotations

import threading
from typing import Optional

from quality.faults import ExpectedFault


class ClaimBarrier:
    """Wrap a RedisJobQueue. dequeue() claims, then waits."""

    def __init__(self, inner):
        self.inner = inner
        self.claimed = threading.Event()
        self._gate = threading.Event()
        self._abandon = threading.Event()
        self.job_id: Optional[str] = None
        self.active_snapshot: dict[str, list[str]] = {}

    def dequeue(self):
        job = self.inner.dequeue()
        if job is None:
            return None
        r = self.inner._r()
        self.active_snapshot = {
            "interactive": [x.decode() if isinstance(x, bytes) else x
                            for x in (r.lrange(self.inner._ACTIVE_INTERACTIVE, 0, -1) or [])],
            "heavy": [x.decode() if isinstance(x, bytes) else x
                      for x in (r.lrange(self.inner._ACTIVE_HEAVY, 0, -1) or [])],
        }
        self.job_id = job.job_id
        self.claimed.set()
        if not self._gate.wait(timeout=60):
            raise TimeoutError("claim barrier was not released within 60s")
        if self._abandon.is_set():
            raise ExpectedFault("test abandoned the claimed worker before execution")
        return job

    def release(self) -> None:
        self._gate.set()

    def abandon(self) -> None:
        """Unblock dequeue without returning the job, so process_next cannot run or ack it."""
        self._abandon.set()
        self._gate.set()

    def __getattr__(self, name):
        return getattr(self.inner, name)
