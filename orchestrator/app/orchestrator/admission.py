"""Small, process-local admission control for shared model memory.

The model inventory is a point-in-time observation.  It is not a reservation, so two
threads can both pass the same fit check unless execution is admitted separately.  A
single slot is the safe default for the unified-memory deployment; tests and larger
machines may raise the capacity explicitly.
"""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager


class AdmissionTimeout(RuntimeError):
    """No execution slot became available before the caller's deadline."""


class AdmissionCancelled(RuntimeError):
    """The waiting job was cancelled before it acquired a resource."""


class ModelAdmission:
    def __init__(self, capacity: int = 1):
        if int(capacity) < 1:
            raise ValueError("model admission capacity must be positive")
        self.capacity = int(capacity)
        self._condition = threading.Condition()
        self._active = 0

    @property
    def active(self) -> int:
        with self._condition:
            return self._active

    def acquire(self, timeout: float | None = None, cancelled=None) -> None:
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        with self._condition:
            while self._active >= self.capacity:
                if cancelled is not None and cancelled():
                    raise AdmissionCancelled("admission cancelled")
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    raise AdmissionTimeout("shared model capacity is busy")
                # Poll briefly so a cancellation request can be observed even when the
                # resource holder does not release immediately.
                self._condition.wait(0.1 if remaining is None else min(remaining, 0.1))
            self._active += 1

    def release(self) -> None:
        with self._condition:
            if self._active <= 0:
                raise RuntimeError("model admission released without a reservation")
            self._active -= 1
            self._condition.notify()

    @contextmanager
    def lease(self, timeout: float | None = None, cancelled=None):
        self.acquire(timeout, cancelled=cancelled)
        try:
            yield
        finally:
            self.release()


_DEFAULT = ModelAdmission(1)


def admission_for(cfg: dict) -> ModelAdmission:
    """Return the process-wide gate, rebuilding it only when configured capacity changes."""
    capacity = int(cfg.get("model_execution_slots", 1))
    global _DEFAULT
    if _DEFAULT.capacity != capacity and _DEFAULT.active == 0:
        _DEFAULT = ModelAdmission(capacity)
    return _DEFAULT
