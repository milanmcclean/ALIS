"""The ingest lane's consumer: one upload at a time, in order, plus the idle-session sweep."""
from __future__ import annotations

import threading
import time

from app.obs import get_logger
from schemas.jobs import JobStatus

from . import sessions

_log = get_logger(__name__)
_SWEEP_EVERY_S = 3600.0


class UploadWorker:
    def __init__(self, cfg: dict, orchestrator, lane, jobs: dict):
        self.cfg, self.orch, self.lane, self.jobs = cfg, orchestrator, lane, jobs
        self._stop = threading.Event()
        self._thread = None
        self._last_sweep = 0.0
        self._recovered = False
        # Cap on how many times one upload job may be re-queued after ending non-terminal, before it is given
        # up on. Without it, a run that keeps ending non-terminal (e.g. the execution fence lapsing under a
        # chronic Redis stall) re-runs OCR/embedding forever.
        self._max_ingest_attempts = max(1, int(cfg.get("ingest_max_attempts", 5)))
        # Execution-lease contention is TRANSIENT — a predecessor's claim fence (TTL ~15s) has not expired yet
        # after a restart — not a poison run. Back off and let it lapse instead of spinning a tight, log-
        # spamming retry loop; give up honestly only if the fence never releases well past its TTL. Tracked
        # in-memory per job, because the lane's attempt counter is cleared by done() on every tick and so
        # cannot bound a contention that never reaches a run.
        self._contended_backoff_s = float(cfg.get("ingest_contended_backoff_s", 1.0))
        self._max_contended = max(1, int(cfg.get("ingest_max_contended", 60)))  # ~60s @1s, well past the ~15s fence
        self._contended: dict[str, int] = {}
        orchestrator.ingest_depth = lane.depth

    def _requeue_or_quarantine(self, job_id: str, job) -> None:
        """Re-queue a non-terminal upload job — but only up to _max_ingest_attempts times. Past that, quarantine
        it (remove from the lane for good) and reconcile it to failed, so a poison/degraded-Redis upload cannot
        loop forever. A lane without the counter methods keeps the legacy unconditional re-queue."""
        bump = getattr(self.lane, "bump_attempts", None)
        quarantine = getattr(self.lane, "quarantine", None)
        if bump is None or quarantine is None:
            self.lane.requeue(job_id)
            return
        attempts = bump(job_id)
        if attempts <= self._max_ingest_attempts:
            self.lane.requeue(job_id)
            return
        quarantine(job_id)
        _log.error("upload job %s quarantined after %d non-terminal attempts; not re-run", job_id, attempts - 1)
        if job is not None:
            try:
                job.status = JobStatus.failed
                self.orch.queue.update(job)
            except Exception as e:  # noqa: BLE001 — quarantine must not raise out of the worker loop
                _log.warning("could not mark quarantined upload job %s failed: %r", job_id, e)
            params = getattr(job.input, "parameters", None) or {}
            sid, uid = params.get("session_id"), params.get("upload_id")
            if sid and uid:
                try:
                    sessions.update_upload(self.cfg, sid, uid, state="failed")
                except Exception:  # noqa: BLE001 — manifest reconcile is best-effort
                    pass

    def _give_up(self, job_id: str, job, reason: str) -> None:
        """Honest terminal failure: quarantine the job and reconcile it to failed. Never raises out of the loop."""
        quarantine = getattr(self.lane, "quarantine", None)
        if quarantine is not None:
            quarantine(job_id)
        _log.error("upload job %s given up (%s); not re-run", job_id, reason)
        if job is not None:
            try:
                job.status = JobStatus.failed
                self.orch.queue.update(job)
            except Exception as e:  # noqa: BLE001 — giving up must not raise out of the worker loop
                _log.warning("could not mark upload job %s failed: %r", job_id, e)
            params = getattr(job.input, "parameters", None) or {}
            sid, uid = params.get("session_id"), params.get("upload_id")
            if sid and uid:
                try:
                    sessions.update_upload(self.cfg, sid, uid, state="failed")
                except Exception:  # noqa: BLE001 — manifest reconcile is best-effort
                    pass

    def _defer_contended(self, job_id: str, job) -> None:
        """A predecessor's execution fence is still valid. Re-queue with bounded backoff and rate-limited logging
        so the fence can lapse — without spinning a tight loop or charging the poison budget. Give up honestly
        only if the fence has still not released long past its TTL (a genuinely stuck predecessor)."""
        n = self._contended.get(job_id, 0) + 1
        self._contended[job_id] = n
        if n == 1 or n % 20 == 0:
            _log.warning("ingest claim ownership for %s is held by a predecessor (try %d); backing off", job_id, n)
        if n > self._max_contended:
            self._contended.pop(job_id, None)
            self._give_up(job_id, job, "execution lease never released")
            return
        self.lane.requeue(job_id)
        self._stop.wait(self._contended_backoff_s)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="upload-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as e:  # noqa: BLE001 — the loop outlives any one failure
                _log.error("upload worker error: %r", e, exc_info=True)
                self._stop.wait(5.0)

    def _tick(self) -> None:
        # Retried until it works: at boot, Redis may still be loading when this starts.
        if not self._recovered:
            recovered = self.lane.recover()
            self._recovered = True
            if recovered:
                _log.warning("re-queued %d upload job(s) interrupted by a restart", recovered)
        job_id = self.lane.claim()
        if job_id is None:
            if time.time() - self._last_sweep >= _SWEEP_EVERY_S:
                self._last_sweep = time.time()
                sessions.sweep(self.cfg)
            self._stop.wait(0.5)
            return
        job = self.jobs.get(job_id) or self.orch.queue.get(job_id)
        claim_started = False
        finished = False
        deferred = False
        lease_stop = threading.Event()
        lease_thread = None
        try:
            if job is None:
                _log.error("ingest lane held unknown job %s", job_id)
                return
            self.jobs[job_id] = job
            begin = getattr(self.orch.queue, "begin_execution", None)
            if begin is not None and not begin(job_id, allow_unlisted=True):
                # Claim ownership not established: a predecessor's execution fence is still valid. Transient —
                # defer with bounded backoff instead of a tight, log-spamming requeue loop, and do not let the
                # finally re-queue/ack/done this job (which would also reset the attempt counter and spin).
                deferred = True
                self._defer_contended(job_id, job)
                return
            self._contended.pop(job_id, None)  # claimed cleanly — clear any contention state
            claim_started = begin is not None
            if claim_started:
                context = getattr(self.orch.queue, "_execution_context", None)
                token = getattr(context, "claim_token", None)
                refresh_for = getattr(self.orch.queue, "refresh_execution_lease", None)
                if refresh_for is not None and token:
                    def refresh_claim() -> None:
                        while not lease_stop.wait(0.25):
                            try:
                                if not refresh_for(job_id, False, token):
                                    continue
                            except Exception as exc:  # noqa: BLE001 — recovery remains durable
                                _log.warning("upload claim refresh failed: %r", exc)
                                continue
                    lease_thread = threading.Thread(target=refresh_claim,
                                                    name="alis-upload-claim-lease", daemon=True)
                    lease_thread.start()
            self.orch.run_job(job)
            finished = job.status not in (JobStatus.queued, JobStatus.running)
        finally:
            lease_stop.set()
            if lease_thread is not None:
                lease_thread.join(timeout=1.0)
            # A deferred contention already re-queued (or gave up on) the job and backed off — leave the lane
            # untouched here so it is not also acked/done (which resets the counter) or double-requeued.
            if not deferred:
                if claim_started:
                    ack = getattr(self.orch.queue, "ack", None)
                    if ack is not None:
                        ack(job_id)
                if claim_started and not finished:
                    # The run ended without a terminal state, which happens when the execution fence
                    # lapsed during a long Redis stall and the result was refused. Dropping the
                    # claim here would leave the upload "running" forever. Sheet writes are
                    # idempotent (deterministic point IDs), so run it again.
                    _log.warning("upload %s did not reach a terminal state; requeued", job_id)
                    self._requeue_or_quarantine(job_id, job)
                else:
                    self.lane.done(job_id)
