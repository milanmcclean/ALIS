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
        orchestrator.ingest_depth = lane.depth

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
        lease_stop = threading.Event()
        lease_thread = None
        try:
            if job is None:
                _log.error("ingest lane held unknown job %s", job_id)
                return
            self.jobs[job_id] = job
            begin = getattr(self.orch.queue, "begin_execution", None)
            if begin is not None and not begin(job_id, allow_unlisted=True):
                _log.error("ingest lane could not establish claim ownership for %s", job_id)
                self.lane.requeue(job_id)
                return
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
                self.lane.requeue(job_id)
            else:
                self.lane.done(job_id)
