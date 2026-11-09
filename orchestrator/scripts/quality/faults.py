"""Reusable, deterministic fault injection for isolated ALIS tests.

Operators pause/restore disposable containers or raise controlled errors.
Nothing here targets production Spark/Dell or exhausts the host.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from .ephemeral import EphemeralQdrant, EphemeralRedis


class ExpectedFault(Exception):
    """A fault was injected and the caller must treat the operation as failed."""


@contextmanager
def redis_unavailable(service: EphemeralRedis) -> Iterator[None]:
    service.interrupt()
    try:
        yield
    finally:
        service.restore()


@contextmanager
def qdrant_unavailable(service: EphemeralQdrant) -> Iterator[None]:
    service.interrupt()
    try:
        yield
    finally:
        service.restore()


class FaultyQueue:
    """Wrap a real queue and fail at named seams without replacing Redis semantics."""

    def __init__(self, inner, *, fail_on: str | None = None):
        self.inner = inner
        self.fail_on = fail_on

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def enqueue(self, job):
        if self.fail_on == "admission":
            raise ExpectedFault("redis unavailable during admission")
        return self.inner.enqueue(job)

    def dequeue(self):
        job = self.inner.dequeue()
        if self.fail_on == "after_claim" and job is not None:
            raise ExpectedFault("redis failed after claim")
        return job

    def save_result(self, job_id, result, retention_s):
        if self.fail_on == "persistence":
            raise ExpectedFault("crash during persistence")
        return self.inner.save_result(job_id, result, retention_s)

    def ack(self, job_id):
        if self.fail_on == "ack":
            raise ExpectedFault("crash before acknowledgment")
        return self.inner.ack(job_id)
