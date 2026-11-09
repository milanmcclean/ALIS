"""Explicitly enabled queue consumer for restart recovery."""
from __future__ import annotations

import threading
import logging
from collections.abc import Callable


class QueueRunner:
    """Opt-in consumer; importing the service never starts it."""

    def __init__(self, queue, execute: Callable, poll_s: float = 0.5, max_failures: int = 8,
                 auto_recover: bool = False) -> None:
        self.queue = queue
        self.execute = execute
        self.poll_s = max(0.05, float(poll_s))
        self.max_failures = max(1, int(max_failures))
        self.auto_recover = bool(auto_recover)
        self.consecutive_failures = 0
        self.last_error: str | None = None
        self.degraded = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self.consecutive_failures = 0
        self.last_error = None
        self.degraded = False
        self._thread = threading.Thread(target=self._loop, name="alis-queue-runner", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=max(0.1, timeout))
        self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                # Lease refresh/acquisition belongs inside the same failure
                # boundary as dequeue.  Redis outages must degrade the runner
                # without killing its lifespan-managed recovery loop.
                refresh = getattr(self.queue, "refresh_lease", None)
                if refresh is not None and not refresh():
                    acquire = getattr(self.queue, "acquire_lease", None)
                    if acquire is None or not acquire():
                        self._stop.wait(self.poll_s)
                        continue
                job = self.queue.dequeue()
            except Exception as exc:  # noqa: BLE001 — keep transient Redis outages observable
                self.consecutive_failures += 1
                self.last_error = f"{type(exc).__name__}: {exc}"
                logging.getLogger(__name__).error("queue runner claim failed (%s/%s): %s",
                                                   self.consecutive_failures, self.max_failures, self.last_error)
                if self.consecutive_failures >= self.max_failures:
                    self.degraded = True
                    if not self.auto_recover:
                        return
                    self._stop.wait(min(self.poll_s * (2 ** (self.max_failures - 1)), 5.0))
                    self.consecutive_failures = 0
                    self.degraded = False
                    continue
                self._stop.wait(min(self.poll_s * (2 ** (self.consecutive_failures - 1)), 10.0))
                continue
            self.consecutive_failures = 0
            if job is None:
                self._stop.wait(self.poll_s)
                continue
            requires_lease = getattr(getattr(self.queue, "_execution_context", None),
                                     "requires_consumer_lease", True)
            claim_token = getattr(getattr(self.queue, "_execution_context", None), "claim_token", None)
            lease_stop = threading.Event()
            lease_thread = threading.Thread(target=self._refresh_while_running,
                                            args=(lease_stop, job.job_id, requires_lease, claim_token),
                                            name="alis-claim-lease", daemon=True)
            lease_thread.start()
            try:
                self.execute(job)
            except Exception as exc:  # noqa: BLE001 — one job must not kill the consumer
                self.last_error = f"{type(exc).__name__}: {exc}"
                logging.getLogger(__name__).error("queue runner job failed: %s", self.last_error)
            finally:
                lease_stop.set()
                lease_thread.join(timeout=max(0.1, self.poll_s * 2))
                ack = getattr(self.queue, "ack", None)
                if ack is not None:
                    while not self._stop.is_set():
                        try:
                            ack(job.job_id)
                            break
                        except Exception as exc:  # noqa: BLE001 — an ack outage must not kill the runner
                            self.consecutive_failures += 1
                            self.last_error = f"{type(exc).__name__}: {exc}"
                            logging.getLogger(__name__).error("queue runner ack failed (%s/%s): %s",
                                                               self.consecutive_failures, self.max_failures,
                                                               self.last_error)
                            if self.consecutive_failures >= self.max_failures:
                                self.degraded = True
                                return
                            self._stop.wait(min(self.poll_s * (2 ** (self.consecutive_failures - 1)), 10.0))

    def _refresh_while_running(self, stop: threading.Event, job_id: str | None = None,
                               requires_lease: bool = True, claim_token: str | None = None) -> None:
        """Keep a live claim's Redis ownership lease from expiring during execution."""
        refresh_for = getattr(self.queue, "refresh_execution_lease", None)
        refresh = getattr(self.queue, "refresh_lease", None)
        if refresh_for is None and refresh is None:
            return
        while not stop.wait(0.25):
            try:
                ok = (refresh_for(job_id, requires_lease, claim_token) if refresh_for is not None
                      else refresh())
                if not ok:
                    return
            except Exception as exc:  # noqa: BLE001 — execution still reaches its terminal path
                self.last_error = f"{type(exc).__name__}: {exc}"
                logging.getLogger(__name__).warning("claim lease refresh failed: %s", self.last_error)
