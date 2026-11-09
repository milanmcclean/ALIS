"""FastAPI server — wraps Orchestrator for the front-end gateway.

Contract (matches RemoteOrchestratorClient in alis-frontend/gateway/gateway.py):
  POST /jobs                  body: Job JSON              → {"job_id": str}
  GET  /jobs/{id}/status                                  → {job_id, status, requires_human_review}
  GET  /jobs/{id}/result                                  → {job_id, status, result, ...}
  GET  /health                                            → orchestrator health dict
  GET  /capabilities                                      → {applications, modes, tools, module_errors}
  GET  /checklists                                        → {checklists, errors}
  POST /uploads?session_id=&filename=   streamed raw body   → {job_id, upload_id, sha256, ...}
  POST /uploads/resumable, then PUT .../{id}?offset=, GET, POST .../{id}/complete, DELETE: the same, in chunks

Jobs run in a background thread immediately after submit; status is polled via GET.
With queue_backend=redis, job envelopes and terminal result artifacts survive a process restart.
Results have a bounded Redis TTL (`result_retention_s`) and are never treated as authoritative
without their original provenance and human-review flag.
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException

from config.loader import load_config
from app import checklists as checklist_catalog
from app.auth.dependency import (
    limit_health,
    limit_job_submit,
    limit_read,
    require_service_token,
)
from schemas.jobs import FailureCategory, Job, JobFailure, JobStatus
from app.agents.tasks import capabilities_report, capability_for, on_hold
from app.orchestrator.orchestrator import Orchestrator, _StructuredFailure, _failure
from app.orchestrator.queue import DuplicateJobError, RedisJobQueue, make_ingest_lane
from app.orchestrator.runner import QueueRunner
from app.server.models import make_models_router
from app.server.ops import make_ops_router
from app.server.renders import make_render_router
from app.server.reviews import make_review_router
from app.server.archive import make_archive_router
from app.server.uploads import make_upload_router
from app.uploads.worker import UploadWorker

cfg = load_config()
from app.obs import setup_logging
setup_logging(cfg)
# Build the config-selected retriever (qdrant on Spark, lexical stub locally) and
# inject it, so grounded QA/research actually retrieves. Without this the Researcher falls back to an
# empty retriever and general_assist refuses every question. make_retriever ensures the collection
# exists, so an empty KB degrades to a graceful refuse rather than an error.
from training.rag.retrieval import make_retriever
_orch = Orchestrator(cfg, retriever=make_retriever(cfg))
_jobs: dict[str, Job] = {}          # server-local job store (reference-stable for in-place mutation)
_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="job-worker")
_queue_runner: QueueRunner | None = None

# require_service_token is APP-WIDE on purpose: every route, including any added later, is guarded
# by default. Per-route opt-in is exactly how an endpoint ships unguarded (add a route, forget the
# decorator, nothing fails). Rate limits stay per-route because the caps differ by cost. SERVICE
# auth only; user auth is the BFF's job.
#
# FastAPI's built-in schema routes skip app-level dependencies, so the token can't guard them. They
# stay off unless ALIS_DEBUG=1, and then answer without a token: local development only.
_debug = os.environ.get("ALIS_DEBUG") == "1"


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    global _queue_runner
    _upload_worker.start()
    # Explicitly disabled by default: preserved queue state must be reviewed
    # before a consumer is allowed to claim anything during installation.
    enabled = _queue_runner_enabled()
    if isinstance(_orch.queue, RedisJobQueue):
        _recover_queue_at_start()
    if enabled:
        _queue_runner = QueueRunner(_orch.queue, _queue_runner_execute,
                                    cfg.get("queue_runner_poll_s", 0.5),
                                    auto_recover=True)
        _orch.queue_runner = _queue_runner
        _queue_runner.start()
    yield
    if _queue_runner:
        _queue_runner.stop()
        _queue_runner = None
        _orch.queue_runner = None
    _upload_worker.stop()


app = FastAPI(
    lifespan=_lifespan,
    title="ALIS Orchestrator",
    version="0.1.0",
    docs_url="/docs" if _debug else None,
    redoc_url="/redoc" if _debug else None,
    openapi_url="/openapi.json" if _debug else None,
    dependencies=[Depends(require_service_token)],
)


def _recover_queue_at_start() -> None:
    """Acquire the consumer lease and recover claims only during service lifespan."""
    if isinstance(_orch.queue, RedisJobQueue):
        _orch.queue.acquire_lease()
        _orch.queue.recover_claims()


def _now():
    return datetime.now(timezone.utc)


def authorize_claimed_job(job: Job, cfg_: dict, *, via: str) -> None:
    """Revalidate policy and server-stamped provenance at the execution boundary."""
    capability = capability_for(job.application)
    provenance = job.input.parameters.get("alis_provenance")
    if capability is None:
        raise _StructuredFailure(_failure(FailureCategory.request_rejected, "unknown_application",
                                          "This queued application is no longer available.", False))
    if on_hold(capability, cfg_):
        raise _StructuredFailure(_failure(FailureCategory.request_rejected, "capability_on_hold",
                                          "This capability is currently unavailable.", False))
    if capability.created_by and capability.created_by != via:
        raise _StructuredFailure(_failure(FailureCategory.request_rejected, "invalid_job_origin",
                                          "This queued job is not permitted on this worker.", False))
    if capability.created_by is None and via == "POST /uploads":
        raise _StructuredFailure(_failure(FailureCategory.request_rejected, "invalid_job_origin",
                                          "This job is not an upload workflow.", False))
    accepted_via = {via}
    if via in ("internal", "POST /jobs"):
        accepted_via.add("internal")
        accepted_via.add("POST /jobs")
    if not isinstance(provenance, dict) or provenance.get("via") not in accepted_via:
        raise _StructuredFailure(_failure(FailureCategory.request_rejected, "invalid_provenance",
                                          "The queued job could not be safely authorized.", False))


def _persist_claim_failure(job: Job, failure: JobFailure) -> None:
    job.status = JobStatus.failed
    job.failure = failure
    job.provenance_summary = failure.message
    job.log.append(f"error: {failure.code}")
    job.updated_at = _now()
    _orch.queue.update(job)


# Uploads run on their own lane with one consumer. See app/uploads and app/orchestrator/queue.py.
_ingest_lane = make_ingest_lane(_orch.queue)
_upload_worker = UploadWorker(cfg, _orch, _ingest_lane, _jobs)
app.include_router(make_upload_router(cfg, _orch, _ingest_lane, _jobs))
app.include_router(make_render_router(cfg))
app.include_router(make_review_router(cfg))
app.include_router(make_archive_router(cfg))
app.include_router(make_ops_router(cfg))
app.include_router(make_models_router(cfg))


def _run_background(_submitted: Job) -> None:
    """Run the next queued job so lane priority is honored for HTTP submissions.

    Upload jobs use their own single-consumer lane and never enter this path. Redis dequeue
    reconstructs the durable Job, so replace the server-local reference before running it.
    """
    poll_s = max(0.05, float(cfg.get("queue_runner_poll_s", 0.5)))
    # A compatibility HTTP worker may arrive while another worker's lease is
    # active or while a crashed claim is waiting for lease expiry.  Retry only
    # for a bounded window, long enough for the lease-gated recovery path, and
    # never turn POST handling into an unbounded dispatcher.
    retry_until = time.monotonic() + max(2.5, poll_s * 20.0)
    job = None
    while job is None:
        job = _orch.queue.dequeue()
        if job is not None or time.monotonic() >= retry_until:
            break
        try:
            pending = _orch.queue.pending()
            lanes = _orch.queue.lanes() if hasattr(_orch.queue, "lanes") else {}
            active = int(lanes.get("active_interactive", 0)) + int(lanes.get("active_heavy", 0))
        except Exception:
            break
        if pending <= 0 and active <= 0:
            break
        time.sleep(poll_s)
    if job is None:
        return
    _jobs[job.job_id] = job
    lease_stop = None
    lease_thread = None
    try:
        authorize_claimed_job(job, cfg, via="POST /jobs")
        begin = getattr(_orch.queue, "begin_execution", None)
        if begin is not None and not begin(job.job_id):
            requeue = getattr(_orch.queue, "requeue_unstarted", None)
            if requeue is not None:
                requeue(job)
            return
        requires_lease = getattr(getattr(_orch.queue, "_execution_context", None),
                                 "requires_consumer_lease", True)
        claim_token = getattr(getattr(_orch.queue, "_execution_context", None), "claim_token", None)
        lease_stop = threading.Event()
        lease_thread = threading.Thread(target=_refresh_claim_lease,
                                        args=(lease_stop, job.job_id, requires_lease, claim_token),
                                        name="alis-http-claim-lease", daemon=True)
        lease_thread.start()
        _orch.run_job(job)
    except _StructuredFailure as exc:
        _persist_claim_failure(job, exc.failure)
    finally:
        if lease_stop is not None:
            lease_stop.set()
        if lease_thread is not None:
            lease_thread.join(timeout=1.0)
        ack = getattr(_orch.queue, "ack", None)
        if ack is not None:
            ack(job.job_id)


def _refresh_claim_lease(stop: threading.Event, job_id: str | None = None,
                         requires_lease: bool = True, claim_token: str | None = None) -> None:
    """Keep a live HTTP-dispatched claim owned while its agent is executing."""
    refresh_for = getattr(_orch.queue, "refresh_execution_lease", None)
    refresh = getattr(_orch.queue, "refresh_lease", None)
    if refresh_for is None and refresh is None:
        return
    while not stop.wait(0.25):
        try:
            ok = (refresh_for(job_id, requires_lease, claim_token) if refresh_for is not None
                  else refresh())
            if not ok:
                continue
        except Exception:
            # The execution path remains authoritative for the job outcome; a
            # Redis outage is surfaced through queue/health state and recovery.
            continue


def _queue_runner_execute(job: Job) -> None:
    """Execute a durable claim for the opt-in restart/recovery consumer."""
    _jobs[job.job_id] = job
    try:
        # authorize_claimed_job performs capability_for, on_hold, created_by, and
        # alis_provenance validation at this execution boundary.
        authorize_claimed_job(job, cfg, via="internal")
        begin = getattr(_orch.queue, "begin_execution", None)
        if begin is not None and not begin(job.job_id):
            requeue = getattr(_orch.queue, "requeue_unstarted", None)
            if requeue is not None:
                requeue(job)
            return
        _orch.run_job(job)
    except _StructuredFailure as exc:
        _persist_claim_failure(job, exc.failure)


def _queue_runner_enabled() -> bool:
    return bool(cfg.get("queue_runner_enabled", False) or
                os.environ.get("ALIS_QUEUE_RUNNER_ENABLED") == "1")


@app.post("/jobs", status_code=202, dependencies=[Depends(limit_job_submit)])
def submit_job(job: Job) -> dict:
    """Accept a Job, run it in a background thread, return immediately with the job_id."""
    capability = capability_for(job.application)
    if capability is None:
        raise HTTPException(status_code=422, detail=f"unknown application {job.application!r}; "
                                                    "GET /capabilities lists the registered ones")
    if on_hold(capability, cfg):
        raise HTTPException(status_code=422, detail="That capability isn't available here.")
    if capability.created_by:
        raise HTTPException(status_code=400, detail=f"{job.application} jobs are created by {capability.created_by} only")
    checklist_id = job.input.parameters.get("checklist_id")
    if job.application in checklist_catalog.APPLICATIONS and checklist_id is not None \
            and checklist_catalog.get(cfg, checklist_id) is None:
        raise HTTPException(status_code=422, detail=f"there's no checklist called {checklist_id!r}. GET /checklists lists them")
    job.input.parameters["alis_provenance"] = {"via": "POST /jobs", "at": _now().isoformat()}
    if not job.job_id:
        job.job_id = f"job-{uuid.uuid4().hex[:10]}"
    try:
        _orch.submit(job)                    # enqueues (sets status=queued)
    except DuplicateJobError as error:
        # Reusing a terminal or corrupt ID is a client conflict, not an internal
        # server failure. Do not replace the local reference to the existing job.
        raise HTTPException(status_code=409, detail="that job ID is already in use") from error
    _jobs[job.job_id] = job
    # Exactly one dispatch owner: the opt-in runner, or the HTTP-triggered
    # compatibility path when the runner is disabled.
    if not _queue_runner_enabled():
        _executor.submit(_run_background, job)
    return {"job_id": job.job_id}


@app.get("/jobs/{job_id}/status", dependencies=[Depends(limit_read)])
def get_status(job_id: str) -> dict:
    """Poll job status — the gateway calls this until status is terminal. Upload jobs add live
    per-sheet progress, and survive a restart through the queue's persisted copy."""
    job = _orch.queue.get(job_id) or _jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"job {job_id!r} not found")
    body = {
        "job_id": job_id,
        "status": job.status.value,
        "requires_human_review": job.requires_human_review,
        "cancel_requested": job.cancel_requested,
    }
    if job.progress is not None:
        body["progress"] = job.progress
    return body


@app.post("/jobs/{job_id}/cancel", dependencies=[Depends(limit_read)])
def cancel_job(job_id: str) -> dict:
    result = _orch.request_cancel(job_id)
    if result.get("state") == "not_found":
        raise HTTPException(status_code=404, detail=f"job {job_id!r} not found")
    return result


@app.get("/jobs/{job_id}/result", dependencies=[Depends(limit_read)])
def get_result(job_id: str) -> dict:
    """Return the full result for a completed job."""
    job = _orch.queue.get(job_id) or _jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"job {job_id!r} not found")
    task_result = _orch.get_result(job_id)
    output: Any = None
    if task_result is not None:
        raw = task_result.output
        if hasattr(raw, "model_dump"):
            output = raw.model_dump(mode="json")
        elif isinstance(raw, (dict, list, str, int, float, bool, type(None))):
            output = raw
        else:
            output = str(raw)
    elif job.progress is not None and job.status in (JobStatus.queued, JobStatus.running):
        output = job.progress  # results are in RAM: after a restart, an upload's sheet list still answers
    failure = job.failure.model_dump(mode="json") if job.failure else None
    if failure is None and task_result is None and job.status in (JobStatus.completed, JobStatus.needs_review):
        failure = {"category": "result_expired_or_unavailable", "code": "result_unavailable",
                   "message": "The completed result is no longer available. Retry or rerun the job.",
                   "retryable": True}
    return {
        "job_id": job_id,
        "status": job.status.value,
        "requires_human_review": job.requires_human_review,
        "cancel_requested": job.cancel_requested,
        "provenance_summary": job.provenance_summary,
        "failure": failure,
        "result": {
            "output": output,
            "detail": task_result.detail if task_result else None,
            "log": job.log,
        },
    }


@app.get("/capabilities", dependencies=[Depends(limit_read)])
def capabilities() -> dict:
    """What this box can do: registered applications, their UI modes, and the tools agents can call."""
    return capabilities_report(cfg)


@app.get("/checklists", dependencies=[Depends(limit_read)])
def checklists() -> dict:
    """The checklists a job can name, and any file that was refused."""
    return checklist_catalog.listing(cfg)


# /health is guarded too — no localhost exemption. It exposes model config and queue state, and
# an exemption is precisely the silent pass this boundary exists to prevent.
@app.get("/health", dependencies=[Depends(limit_health)])
def health() -> dict:
    return _orch.health()
