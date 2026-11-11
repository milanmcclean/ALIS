"""Targeted HTTP dispatch: ownership, truthful resolution, and in-process reconciliation.

A job submitted through ``POST /jobs`` while the optional queue runner is disabled is
executed only by the process that accepted it. The queue records that ownership durably
(owner process ID plus a lifecycle phase) in the same atomic operation that creates the
job. Ownership, not the shared consumer lease, decides who may claim, start, finish, or
resolve the job:

* the owning process claims and fences the job and is the only process that may start it;
* a job this process accepted is resolved by this process, never by startup recovery;
* a job owned by a process whose heartbeat has expired, and whose execution fence has
  expired, is resolved by whichever live process sees it first;
* a job whose worker gave up (for example after a Redis outage) is resolved by its own
  process's reconciler as soon as Redis allows, without waiting for a restart.

Resolution never re-executes work automatically. It records what is known: a durable
result is finalized as completed, a cancellation request becomes ``job_cancelled``, a job
that never started is reported as not run, and a job whose execution may have begun is
reported as interrupted with a retry hint that depends on whether the job type changes
anything outside ALIS.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Callable, Optional

from app.obs import get_logger
from schemas.jobs import FailureCategory, Job, JobFailure, JobStatus

_log = get_logger(__name__)

TARGETED_DISPATCH = "http-targeted-v1"

PHASE_SUBMITTED = "submitted"
PHASE_CLAIMED = "claimed"
PHASE_EXECUTING = "executing"

# Job types whose execution changes state outside ALIS. An interrupted execution of one of
# these must not be presented as safe to retry, because the external effect may already exist.
SIDE_EFFECTING_APPLICATIONS = frozenset({"rendering_refinement"})

_TERMINAL = frozenset({JobStatus.completed, JobStatus.needs_review, JobStatus.failed})

# Why a targeted job is being resolved. The job's own durable state still decides the outcome;
# the reason only selects wording for a job that did not finish.
REASON_RESTART = "restart"                    # its owning process is gone
REASON_ABANDONED = "abandoned"                # its own worker stopped without resolving it
REASON_SHUTDOWN = "shutdown"                  # the service was stopping before it started
REASON_DISPATCH = "dispatch_unavailable"      # it could not be claimed or started
REASON_INTERRUPTED = "execution_interrupted"  # it started but did not reach a terminal state
REASON_FINALIZE = "finalize"                  # the worker supplies the terminal state


def is_targeted(job: Job) -> bool:
    provenance = job.input.parameters.get("alis_provenance")
    return isinstance(provenance, dict) and provenance.get("dispatch") == TARGETED_DISPATCH


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _merge_cancel(target: Job, current: Job) -> None:
    if current.cancel_requested and not target.cancel_requested:
        target.cancel_requested = True
        target.cancel_requested_at = current.cancel_requested_at


def _fail(job: Job, category: FailureCategory, code: str, message: str, retryable: bool) -> Job:
    job.status = JobStatus.failed
    job.failure = JobFailure(category=category, code=code, message=message, retryable=retryable)
    job.provenance_summary = message
    job.log.append(f"error: {code}")
    return job


def resolution_for(current: Job, phase: Optional[str], result: Optional[dict], reason: str,
                   final_job: Optional[Job] = None) -> Optional[Job]:
    """Return the truthful terminal state for an unfinished targeted job.

    ``None`` means the durable record is already terminal and only bookkeeping remains.
    """
    if current.status in _TERMINAL:
        return None
    if final_job is not None and final_job.status in _TERMINAL:
        new = final_job.model_copy(deep=True)
        _merge_cancel(new, current)
        new.updated_at = _now()
        return new
    new = current.model_copy(deep=True)
    new.updated_at = _now()
    if result:
        # A persisted result is authoritative. Recovery must never report it as a failure.
        review = bool(result.get("requires_human_review"))
        new.status = JobStatus.needs_review if review else JobStatus.completed
        new.failure = None
        new.requires_human_review = review
        new.output_ref = f"result://{current.job_id}"
        if result.get("provenance_summary"):
            new.provenance_summary = str(result["provenance_summary"])
        new.log.append(f"status -> {new.status.value} (recovered from the durable result)")
        return new
    # A queued job never started. A running job without an "executing" phase was claimed but
    # never fenced, so it never started either. A missing phase on a running job is uncertain.
    if current.status == JobStatus.queued:
        started = False
    else:
        started = phase is None or phase == PHASE_EXECUTING
    if current.cancel_requested:
        message = ("The job was cancelled. It may have partly run before it stopped."
                   if started else "The job was cancelled before it started.")
        return _fail(new, FailureCategory.job_cancelled, "job_cancelled", message, False)
    if not started:
        if reason in (REASON_RESTART, REASON_SHUTDOWN):
            message = ("The service restarted before this job started. It did not run, "
                       "so it is safe to try again." if reason == REASON_RESTART else
                       "The service was stopping before this job started. It did not run, "
                       "so it is safe to try again.")
            return _fail(new, FailureCategory.internal_execution_failure,
                         "interrupted_before_start", message, True)
        return _fail(new, FailureCategory.dependency_unavailable, "dispatch_unavailable",
                     "The job could not be started because the job queue was unavailable. "
                     "It did not run, so it is safe to try again.", True)
    side_effecting = getattr(current.application, "value", str(current.application)) in SIDE_EFFECTING_APPLICATIONS
    code = "interrupted_by_restart" if reason == REASON_RESTART else "execution_interrupted"
    if side_effecting:
        message = ("The job was interrupted before it finished and may have partly run. It sends work "
                   "to another service, so check that service before running it again.")
    else:
        message = "The job was interrupted before it finished and may have partly run. You can try again."
    return _fail(new, FailureCategory.internal_execution_failure, code, message, not side_effecting)


class TargetedLifecycle:
    """Per-process ownership bookkeeping plus the heartbeat and reconciler threads."""

    def __init__(self, queue, *, reconcile_interval_s: float = 1.0,
                 heartbeat_interval_s: float = 2.0,
                 on_beat: Optional[Callable[[bool, Optional[str]], None]] = None) -> None:
        self.queue = queue
        self.reconcile_interval_s = max(0.1, float(reconcile_interval_s))
        self.heartbeat_interval_s = max(0.1, float(heartbeat_interval_s))
        # Each heartbeat is also an observation of the queue store; the outage alerts listen here.
        self.on_beat = on_beat
        self.stopping = threading.Event()
        self._lock = threading.Lock()
        self._inflight: set[str] = set()
        self._stop = threading.Event()
        self._reconciler: Optional[threading.Thread] = None
        self._heartbeat: Optional[threading.Thread] = None
        self.last_pass_at: Optional[str] = None
        self.last_error: Optional[str] = None
        self.heartbeat_error: Optional[str] = None
        self.resolved_total = 0

    @property
    def supported(self) -> bool:
        return hasattr(self.queue, "reconcile_targeted")

    # --- in-flight ownership -------------------------------------------------------------
    def reserve(self, job_id: str) -> bool:
        """Mark a job as owned by a live worker in this process. False if it already is."""
        with self._lock:
            if job_id in self._inflight:
                return False
            self._inflight.add(job_id)
            return True

    def release(self, job_id: str) -> None:
        with self._lock:
            self._inflight.discard(job_id)

    def snapshot(self) -> frozenset:
        with self._lock:
            return frozenset(self._inflight)

    def __contains__(self, job_id: object) -> bool:
        # A live view, checked at the moment of use. A job is reserved before it is registered,
        # so a reconciler that reads the registry first and then asks here can never mistake a
        # just-accepted job for an abandoned one (a snapshot taken earlier could).
        with self._lock:
            return job_id in self._inflight

    # --- threads -------------------------------------------------------------------------
    def start(self) -> None:
        if not self.supported:
            return
        self.stopping.clear()
        self._beat()  # announce liveness before this process registers any job
        if self._heartbeat is None or not self._heartbeat.is_alive():
            # The heartbeat lives as long as the process: executor threads may still finish
            # jobs after the lifespan ends, and they remain owned until the process exits.
            self._heartbeat = threading.Thread(target=self._heartbeat_loop,
                                               name="alis-targeted-heartbeat", daemon=True)
            self._heartbeat.start()
        if self._reconciler is None or not self._reconciler.is_alive():
            self._stop.clear()
            self._reconciler = threading.Thread(target=self._reconcile_loop,
                                                name="alis-targeted-reconciler", daemon=True)
            self._reconciler.start()

    def stop(self, timeout: float = 2.0) -> None:
        self.stopping.set()
        self._stop.set()
        if self._reconciler is not None:
            self._reconciler.join(timeout=max(0.1, timeout))
        self._reconciler = None

    def _beat(self) -> None:
        beat = getattr(self.queue, "heartbeat", None)
        if beat is None:
            return
        try:
            beat()
            self.heartbeat_error = None
        except Exception as exc:  # noqa: BLE001 — retried on the next interval
            self.heartbeat_error = f"{type(exc).__name__}: {exc}"
        if self.on_beat is not None:
            try:
                self.on_beat(self.heartbeat_error is None, self.heartbeat_error)
            except Exception:  # noqa: BLE001 — an observer must never stop the heartbeat
                pass

    def _heartbeat_loop(self) -> None:
        while True:
            time.sleep(self.heartbeat_interval_s)
            self._beat()

    def reconcile_once(self) -> dict:
        outcome = self.queue.reconcile_targeted(self)
        self.resolved_total += int(outcome.get("resolved", 0))
        self.last_pass_at = _now().isoformat()
        self.last_error = None
        return outcome

    def _reconcile_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.reconcile_once()
            except Exception as exc:  # noqa: BLE001 — Redis loss is retried, never fatal
                self.last_error = f"{type(exc).__name__}: {exc}"
            self._stop.wait(self.reconcile_interval_s)

    def status(self) -> dict:
        counts: Optional[dict] = None
        counter: Optional[Callable] = getattr(self.queue, "targeted_counts", None)
        if counter is not None:
            try:
                counts = counter()
            except Exception as exc:  # noqa: BLE001 — health stays available during Redis loss
                counts = {"error": type(exc).__name__}
        return {
            "inflight": len(self.snapshot()),
            "registered": counts,
            "reconciler_running": bool(self._reconciler and self._reconciler.is_alive()),
            "last_pass_at": self.last_pass_at,
            "last_error": self.last_error,
            "heartbeat_error": self.heartbeat_error,
            "resolved_total": self.resolved_total,
        }
