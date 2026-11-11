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
from fastapi.responses import JSONResponse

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
from app.orchestrator.targeted import (
    REASON_DISPATCH,
    REASON_FINALIZE,
    REASON_INTERRUPTED,
    REASON_SHUTDOWN,
    TARGETED_DISPATCH,
    TargetedLifecycle,
)
from app.orchestrator.alerts import AlertBoard, log as alerts_log
from app.orchestrator.gate import build_gate
from app.orchestrator.health import service_report
from app.orchestrator.runner_policy import runner_policy
from app.server.models import make_models_router
from app.server.ops import make_ops_router
from app.server.renders import make_render_router
from app.server.reviews import make_review_router
from app.server.archive import make_archive_router
from app.server.uploads import make_upload_router
from app.uploads.worker import UploadWorker

cfg = load_config()
from app.obs import get_logger, setup_logging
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
# Dependency outage alerts: one ALERT line per transition on the alis.alerts logger, state on /health.
# The heartbeat below is the Redis write path, so each beat is an observation. app/orchestrator/alerts.py.
_alerts = AlertBoard(names=("redis",) if isinstance(_orch.queue, RedisJobQueue) else ())
_orch.alerts_status = _alerts.status
# Ownership of targeted HTTP jobs accepted by this process, plus the heartbeat that proves this
# process is alive and the reconciler that resolves targeted jobs no live worker owns.
_targeted = TargetedLifecycle(_orch.queue, on_beat=_alerts.observe_heartbeat)
_orch.targeted_status = _targeted.status
# New work is admitted only while the node is not in maintenance and, right after start, only once
# its required dependencies answer, for a bounded wait. Reads are never gated. app/orchestrator/gate.py.
_gate = build_gate(cfg, lambda: service_report(cfg, _orch.queue))
_orch.gate_status = _gate.status
_log = get_logger(__name__)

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
    # before a consumer is allowed to claim anything during installation. A request without that
    # acknowledgement is refused here, once and loudly; dispatch stays HTTP-owned.
    policy = runner_policy(cfg, os.environ)
    if policy["enforced"]:
        alerts_log.error("ALERT queue runner %s", policy["enforced"])
    enabled = policy["enabled"]
    # Liveness first, so another process never mistakes this one for dead once it owns jobs.
    _targeted.start()
    # Readiness is armed here, so new work waits (bounded) for the dependencies to answer.
    _gate.start()
    if isinstance(_orch.queue, RedisJobQueue):
        _recover_queue_at_start()
    if enabled:
        _queue_runner = QueueRunner(_orch.queue, _queue_runner_execute,
                                    cfg.get("queue_runner_poll_s", 0.5),
                                    auto_recover=True)
        _orch.queue_runner = _queue_runner
        _queue_runner.start()
    yield
    # Stop resolving and stop starting new targeted work; executions already running finish.
    _gate.stop()
    _targeted.stop()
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
    """Acquire the consumer lease and recover claims only during service lifespan.

    If Redis is unavailable at startup, the service still starts and this recovery is
    retried in the background until it succeeds; it is idempotent and lease-gated, and it
    never touches targeted HTTP jobs (those are resolved by the targeted reconciler).
    """
    if not isinstance(_orch.queue, RedisJobQueue):
        return
    try:
        _orch.queue.acquire_lease()
        _orch.queue.recover_claims()
        return
    except Exception as exc:  # noqa: BLE001 — retried below, never fatal to startup
        _log.warning("startup claim recovery deferred: %s", type(exc).__name__)

    def retry() -> None:
        delay = 1.0
        while not _targeted.stopping.is_set():
            time.sleep(delay)
            try:
                _orch.queue.acquire_lease()
                _orch.queue.recover_claims()
                _log.info("startup claim recovery completed after a retry")
                return
            except Exception:  # noqa: BLE001
                delay = min(delay * 2, 10.0)
    threading.Thread(target=retry, name="alis-claim-recovery-retry", daemon=True).start()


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


def admit_submission() -> None:
    """Refuse new work during maintenance, or while the node is still starting. Reads are never gated.

    503 with the reason in the operator's or the gate's own words, and a Retry-After the BFF relays.
    """
    refusal = _gate.refusal()
    if refusal:
        raise HTTPException(status_code=503, detail=refusal.detail,
                            headers={"Retry-After": str(refusal.retry_after_s)})


# Uploads run on their own lane with one consumer. See app/uploads and app/orchestrator/queue.py.
_ingest_lane = make_ingest_lane(_orch.queue)
_upload_worker = UploadWorker(cfg, _orch, _ingest_lane, _jobs)
app.include_router(make_upload_router(cfg, _orch, _ingest_lane, _jobs, admit=admit_submission))
app.include_router(make_render_router(cfg))
app.include_router(make_review_router(cfg))
app.include_router(make_archive_router(cfg))
app.include_router(make_ops_router(cfg))
app.include_router(make_models_router(cfg))


def _resolve_targeted(job_id: str, reason: str, *, final_job: Job | None = None,
                      caller_token: str | None = None, attempts: int = 8) -> str:
    """Record a targeted job's truthful outcome, retrying briefly through Redis errors.

    If Redis stays unavailable, the job stays registered and this process's reconciler
    resolves it as soon as Redis returns; nothing waits for a restart.
    """
    resolve = getattr(_orch.queue, "resolve_targeted", None)
    if resolve is None:
        return "unsupported"
    delay = 0.1
    for _ in range(max(1, attempts)):
        try:
            return resolve(job_id, reason=reason, expected_owner=_orch.queue.owner_id,
                           final_job=final_job, caller_token=caller_token)
        except Exception as exc:  # noqa: BLE001 — retried here, then by the reconciler
            _log.warning("targeted job %s could not be resolved yet: %s", job_id, type(exc).__name__)
            time.sleep(delay)
            delay = min(delay * 2, 2.0)
    return "deferred"


def _run_background(_submitted: Job) -> None:
    """Run exactly the submitted job through the targeted HTTP compatibility path.

    The job is owned by this process from the moment it was registered. This worker claims,
    fences, executes, and resolves only that ID; anything it cannot finish is left to this
    process's reconciler, which resolves it truthfully. Upload jobs use their own lane.
    """
    job_id = _submitted.job_id
    try:
        _dispatch_targeted(job_id)
    except Exception:  # noqa: BLE001 — the reconciler resolves whatever this left unfinished
        _log.error("targeted dispatch of %s stopped unexpectedly", job_id, exc_info=True)
    finally:
        _targeted.release(job_id)


def _dispatch_targeted(job_id: str) -> None:
    queue = _orch.queue
    poll_s = max(0.05, float(cfg.get("queue_runner_poll_s", 0.5)))
    window_s = max(2.5, poll_s * 20.0)
    if _targeted.stopping.is_set():
        _resolve_targeted(job_id, REASON_SHUTDOWN)
        return

    # 1. Claim: queued -> running for this ID only, with bounded retry through Redis errors.
    deadline = time.monotonic() + window_s
    outcome, job = "error", None
    while time.monotonic() < deadline:
        try:
            outcome, job = queue.claim_targeted(job_id)
        except Exception as exc:  # noqa: BLE001 — retry the same ID only
            _log.warning("claim of %s failed: %s", job_id, type(exc).__name__)
            outcome, job = "error", None
        if outcome in ("error", "contended"):
            time.sleep(poll_s)
            continue
        break
    if outcome != "claimed":
        if outcome in ("error", "contended", "terminal", "cancelled", "missing"):
            # Terminal/cancelled/missing records only need bookkeeping or a cancellation
            # outcome; an unreachable queue becomes a truthful "not run" failure.
            _resolve_targeted(job_id, REASON_DISPATCH)
        else:
            _log.error("targeted job %s was not claimable (%s); leaving it to the reconciler", job_id, outcome)
        return
    _jobs[job_id] = job

    # 2. Authorize at the execution boundary.
    try:
        authorize_claimed_job(job, cfg, via="POST /jobs")
    except _StructuredFailure as exc:
        rejected = job.model_copy(deep=True)
        rejected.status = JobStatus.failed
        rejected.failure = exc.failure
        rejected.provenance_summary = exc.failure.message
        rejected.log.append(f"error: {exc.failure.code}")
        _resolve_targeted(job_id, REASON_FINALIZE, final_job=rejected)
        return

    # 3. Fence: only an owned, claimed, uncancelled job may start, and only once.
    started = "error"
    fence_deadline = time.monotonic() + window_s
    while time.monotonic() < fence_deadline:
        if _targeted.stopping.is_set():
            break
        try:
            started = queue.begin_targeted_execution(job_id)
        except Exception as exc:  # noqa: BLE001 — never execute without a fence
            _log.warning("fence for %s failed: %s", job_id, type(exc).__name__)
            started = "error"
        if started in ("started", "cancelled", "not_eligible"):
            break
        time.sleep(poll_s)
    if started != "started":
        _resolve_targeted(job_id, REASON_SHUTDOWN if _targeted.stopping.is_set() else REASON_DISPATCH)
        return
    token = getattr(getattr(queue, "_execution_context", None), "claim_token", None)

    # 4. Execute with the fence refreshed; completion persists the result and terminal state atomically.
    lease_stop = threading.Event()
    lease_thread = threading.Thread(target=_refresh_claim_lease, args=(lease_stop, job_id, False, token),
                                    name="alis-http-claim-lease", daemon=True)
    lease_thread.start()
    try:
        _orch.run_job(job)
    finally:
        lease_stop.set()
        lease_thread.join(timeout=1.0)

    # 5. Resolve: make sure the durable record is terminal and release the bookkeeping.
    if job.status in (JobStatus.completed, JobStatus.needs_review, JobStatus.failed):
        _resolve_targeted(job_id, REASON_FINALIZE, final_job=job, caller_token=token)
    else:
        _resolve_targeted(job_id, REASON_INTERRUPTED, caller_token=token)
    try:
        queue.ack(job_id)
    except Exception:  # noqa: BLE001 — resolution above already released this job's entries
        pass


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


def _is_queue_outage(error: Exception) -> bool:
    try:
        import redis as redislib
    except ImportError:  # pragma: no cover — in-memory deployments
        return False
    return isinstance(error, (redislib.ConnectionError, redislib.TimeoutError))


def _queue_runner_enabled() -> bool:
    """Requested and acknowledged (app/orchestrator/runner_policy.py); a bare request stays off."""
    return runner_policy(cfg, os.environ)["enabled"]


@app.post("/jobs", status_code=202, dependencies=[Depends(limit_job_submit), Depends(admit_submission)])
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
    # Exactly one dispatch owner: the opt-in runner (shared scheduling, as before), or the
    # targeted HTTP path, which owns and runs only this job.
    targeted = not _queue_runner_enabled()
    provenance = {"via": "POST /jobs", "at": _now().isoformat()}
    if targeted:
        provenance["dispatch"] = TARGETED_DISPATCH
    job.input.parameters["alis_provenance"] = provenance
    if not job.job_id:
        job.job_id = f"job-{uuid.uuid4().hex[:10]}"
    # Own the job in this process before it is registered, so the reconciler can never see a
    # registered job of this process that no worker holds.
    reserved = _targeted.reserve(job.job_id) if targeted else False
    try:
        created = _orch.accept(job)          # enqueues (sets status=queued)
    except DuplicateJobError as error:
        if reserved:
            _targeted.release(job.job_id)
        # Reusing a terminal or corrupt ID is a client conflict, not an internal
        # server failure. Do not replace the local reference to the existing job.
        raise HTTPException(status_code=409, detail="that job ID is already in use") from error
    except Exception as error:
        if reserved:
            _targeted.release(job.job_id)
        if _is_queue_outage(error):
            raise HTTPException(status_code=503,
                                detail="The job queue is unavailable, so the job was not accepted. Try again.") from error
        raise
    if not created:
        # An identical queued submission already exists. It is dispatched exactly once, by its
        # own targeted worker (or resolved by the reconciler). A queued record that is not a
        # registered targeted job is historical or internal work: never dispatch it from here.
        if reserved:
            _targeted.release(job.job_id)
        if targeted and not _orch.queue.is_targeted_registered(job.job_id):
            raise HTTPException(status_code=409, detail="that job ID is already in use")
        return {"job_id": job.job_id}
    _jobs[job.job_id] = job
    if targeted:
        try:
            _executor.submit(_run_background, job)
        except Exception as error:
            _targeted.release(job.job_id)
            _resolve_targeted(job.job_id, REASON_DISPATCH)
            raise HTTPException(status_code=503, detail="The job could not be scheduled. Try again.") from error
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


# 200 while new work is admitted, 503 while in maintenance or still starting; the body is the gate's
# state either way, so a deployment check can wait on this instead of guessing from `active`.
@app.get("/ready", dependencies=[Depends(limit_read)])
def ready():
    status = _gate.status()
    refusal = _gate.refusal()
    if refusal is None:
        return status
    return JSONResponse(status_code=503, content=status, headers={"Retry-After": str(refusal.retry_after_s)})
