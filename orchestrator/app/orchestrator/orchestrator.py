"""Orchestrator — the brain-stem between incoming Jobs and the task agents.

Deterministic control flow ONLY: it routes a Job to its task agent (via the registry), selects the
ModelTier by policy, runs the agent, updates JobStatus, sets requires_human_review, records the
result reference, and logs every step. The orchestrator NEVER calls a model itself — only agents do.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable, Optional
from dataclasses import asdict, is_dataclass
from collections import OrderedDict
from enum import Enum
import threading

from schemas.common import ModelTier
from schemas.jobs import ApplicationType, FailureCategory, Job, JobFailure, JobStatus

from app.agents.core.base import MODEL_CHOICE
from app.orchestrator import models
from app.agents.core import Retriever
from app.agents.tasks import load_allowlisted, resolve as registry_resolve, system_info, tier_for

from .queue import ClaimOwnershipLost, InMemoryJobQueue, make_queue
from .admission import AdmissionCancelled, AdmissionTimeout
from app.uploads.retrieval import SessionUnavailable

from app.obs import get_logger
_log = get_logger(__name__)

def _now():
    return datetime.now(timezone.utc)


def _jsonable(value):
    """Convert an AgentResult payload to JSON without changing the live result object."""
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if is_dataclass(value):
        return _jsonable(asdict(value))
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _failure(category: FailureCategory, code: str, message: str, retryable: bool) -> JobFailure:
    return JobFailure(category=category, code=code, message=message, retryable=retryable)


class _StructuredFailure(Exception):
    def __init__(self, failure: JobFailure):
        self.failure = failure
        super().__init__(failure.code)


class _BoundedResults(OrderedDict):
    """In-process result cache in front of the durable store. Bounded (insertion-ordered eviction) so a
    long-lived orchestrator process does not retain EVERY job's full TaskResult for its whole lifetime — plan
    reports and DocumentSet dumps are large, and on a memory-budgeted box that steady growth eats the free-memory
    headroom model admission depends on. Durable Redis results already expire (result_retention_s); an evicted
    entry is simply a cache miss that get_result reloads from the durable store, so bounding is behaviour-safe."""

    def __init__(self, maxsize: int):
        super().__init__()
        self._maxsize = max(1, int(maxsize))

    def __setitem__(self, key, value):
        if key in self:
            super().__delitem__(key)
        super().__setitem__(key, value)
        while len(self) > self._maxsize:
            super().__delitem__(next(iter(self)))


class Orchestrator:
    def __init__(self, cfg: dict, queue=None, resolve: Callable = registry_resolve,
                 retriever: Optional[Retriever] = None):
        self.cfg = cfg
        self.queue = queue or make_queue(cfg)
        self.resolve = resolve
        self.retriever = retriever
        self._results: dict[str, object] = _BoundedResults(int(cfg.get("result_cache_max", 512)))
        self.failures = 0
        load_allowlisted(cfg)  # the config's agent_modules; a module that won't load is reported, not fatal
        self.last_job: Optional[tuple] = None
        # EMBEDDING-DIM SAFETY NET: fail LOUD at startup if the configured embedding dimension and
        # the live Qdrant collection disagree (a mismatch makes retrieval silently wrong — the worst
        # outcome on a never-fabricate platform). Fail-SAFE: assert_embedding_dim raises ONLY on a
        # proven mismatch, never because Qdrant is slow/absent or embedding_dim is unset. A genuine
        # mismatch stops startup on purpose; a guard-internal error must NOT strand the box, so it is
        # swallowed to a non-fatal report.
        from app.rag import EmbeddingDimMismatch, assert_embedding_dim
        try:
            self._embedding_dim_report = assert_embedding_dim(cfg)
        except EmbeddingDimMismatch:
            raise  # intended loud startup failure
        except Exception as e:  # noqa: BLE001 — a guard bug must not strand a remote, console-less box
            self._embedding_dim_report = {"ok": True, "reason": f"dim guard errored, skipped: {e!r}"}

    # --- policy ---
    def select_tier(self, job: Job) -> ModelTier:
        """Normalize the Job's ModelTier to the tier its agent declared."""
        tier = tier_for(job.application) or job.model_tier
        if tier != job.model_tier:
            job.log.append(f"tier {job.model_tier.value} -> {tier.value} (policy)")
            job.model_tier = tier
        return tier

    # --- intake ---
    def accept(self, job: Job) -> bool:
        """Enqueue a submission. False means an identical queued submission already existed."""
        job.updated_at = _now()
        job.log.append("submitted")
        created = self.queue.enqueue(job)  # sets status=queued
        return created is not False  # queues that predate the return value always create

    def submit(self, job: Job) -> str:
        self.accept(job)
        return job.job_id

    def _cancel_seen(self, job: Job) -> bool:
        # Queue adapters predating cancellation may not expose a point lookup.
        # The in-flight Job remains authoritative for those adapters; production
        # queues provide get() so a remote cancellation is observed as well.
        get_job = getattr(self.queue, "get", None)
        latest = get_job(job.job_id) if get_job is not None else None
        return bool(job.cancel_requested or (latest and latest.cancel_requested))

    def request_cancel(self, job_id: str) -> dict:
        """Request cancellation without claiming that an uninterruptible model call stopped."""
        job = self.queue.get(job_id)
        if job is None:
            return {"state": "not_found", "job_id": job_id}
        if job.status in (JobStatus.completed, JobStatus.needs_review, JobStatus.failed):
            return {"state": job.status.value, "job_id": job_id, "failure": job.failure.model_dump(mode="json") if job.failure else None}
        job.cancel_requested = True
        job.cancel_requested_at = _now()
        if job.status == JobStatus.queued:
            job.status = JobStatus.failed
            job.failure = _failure(FailureCategory.job_cancelled, "job_cancelled",
                                   "The queued job was cancelled before execution.", False)
            job.provenance_summary = job.failure.message
            job.log.append("error: job_cancelled")
            job.updated_at = _now()
            cancel_queued = getattr(self.queue, "cancel_queued", None)
            if cancel_queued is None:
                self.queue.update(job)
                return {"state": "stopped", "job_id": job_id,
                        "failure": job.failure.model_dump(mode="json")}
            stopped = bool(cancel_queued(job))
            if not stopped:
                latest = self.queue.get(job_id)
                if latest is not None and latest.status != JobStatus.queued:
                    if latest.status in (JobStatus.completed, JobStatus.needs_review, JobStatus.failed):
                        return {"state": latest.status.value, "job_id": job_id,
                                "failure": latest.failure.model_dump(mode="json") if latest.failure else None}
                    # The job was claimed in the meantime. Record the request on the live
                    # record so a worker that has not started yet observes it.
                    self._flag_cancel(job_id, job)
                    return {"state": "requested", "job_id": job_id, "interruptible": False,
                            "message": "Cancellation raced with execution; completion may win."}
                self.queue.update(job)
            return {"state": "stopped", "job_id": job_id, "failure": job.failure.model_dump(mode="json")}
        # If the consumer lease has already been lost, the running worker no
        # longer has a valid dispatch generation. Fail closed rather than
        # leaving a job reported as running after its active ledger is later
        # acknowledged. The execution fence prevents that worker from saving
        # a result; a live, healthy consumer still retains the documented
        # requested/completion race.
        # Targeted HTTP jobs are owned by their submitting process, not by the shared consumer
        # lease, so a lapsed lease says nothing about them. Their owner observes the request
        # before execution starts, and recovery honours it.
        targeted = bool(getattr(self.queue, "is_targeted_registered", lambda _id: False)(job_id))
        if job.status == JobStatus.running and not targeted and hasattr(self.queue, "lease_held"):
            try:
                if not self.queue.lease_held():
                    failure = _failure(FailureCategory.job_cancelled, "job_cancelled",
                                       "The job was cancelled after its execution lease was lost.", False)
                    cancel_running = getattr(self.queue, "cancel_if_running", None)
                    if cancel_running is not None:
                        if cancel_running(job_id, failure):
                            return {"state": "requested", "job_id": job_id, "interruptible": False,
                                    "message": "Cancellation was recorded after execution ownership was lost."}
                        latest = self.queue.get(job_id)
                        if latest is not None and latest.status in (JobStatus.completed, JobStatus.needs_review,
                                                                    JobStatus.failed):
                            return {"state": latest.status.value, "job_id": job_id,
                                    "failure": latest.failure.model_dump(mode="json") if latest.failure else None}
                    else:
                        job.status = JobStatus.failed
                        job.failure = failure
                        job.provenance_summary = job.failure.message
                        job.log.append("error: job_cancelled")
                        job.updated_at = _now()
                        self.queue.update(job)
                        return {"state": "requested", "job_id": job_id, "interruptible": False,
                                "message": "Cancellation was recorded after execution ownership was lost."}
            except Exception:
                # A queue outage must not turn cancellation into an unsafe
                # claim mutation; retain the normal requested response.
                pass
        self._flag_cancel(job_id, job)
        return {"state": "requested", "job_id": job_id, "interruptible": False,
                "message": "Cancellation was requested. The current operation cannot be interrupted safely; completion may win."}

    def _flag_cancel(self, job_id: str, job: Job) -> None:
        flag = getattr(self.queue, "flag_cancel", None)
        if flag is not None:
            flag(job_id)
        else:
            self.queue.update(job)

    # --- session grounding (uploads) ---
    # Capabilities whose request is ABOUT a specific uploaded document: grounding is restricted to that
    # document (no curated-corpus evidence leaks in even on a successful-but-empty search). Corpus Q&A and
    # research still allow curated hits as separately-attributed reference. str-Enum members compare equal
    # to these names, so this matches whether job.application is the enum or a plain capability string.
    _DOCUMENT_RESTRICTED = {"checklist_check", "checklist_draft", "document_markup"}

    def _retriever_for(self, job: Job):
        """A job in an upload session grounds against that session first, then the curated corpus — unless the
        capability is restricted to the uploaded document, in which case no curated reference is added."""
        session_id = job.input.parameters.get("session_id")
        if not session_id or job.application == ApplicationType.document_ingest:
            return self.retriever
        from app.uploads.retrieval import make_session_retriever
        from app.query_scope import document_coverage_intent, document_only_request
        # Restricted to the uploaded document when the capability is inherently document-scoped, OR the user's
        # request EXPLICITLY excludes other projects / the curated corpus ("using only the uploaded …", "do not
        # use other projects or organizational reference documents"), OR the request is a WHOLE-DOCUMENT coverage
        # question (enumerate the document's systems/quantities, or check whether an exact model is specified in
        # it): those are questions ABOUT the uploaded document, where a "not specified" conclusion must rest on
        # the document itself, so an other-project curated passage naming that item would be a wrong answer.
        # A plain "summarize the uploaded document" is NOT coverage-intent and keeps legitimate, separately
        # attributed reference. curated_reference=False means no curated passage is ever gathered — the boundary
        # is enforced before retrieval, not by asking the model to ignore curated evidence it has already seen.
        instruction = job.input.instruction or ""
        restricted = (job.application in self._DOCUMENT_RESTRICTED
                      or document_only_request(instruction)
                      or document_coverage_intent(instruction) is not None)
        return make_session_retriever(self.cfg, session_id, self.retriever, curated_reference=not restricted)

    def _note_session_coverage(self, job: Job, result) -> None:
        """An answer from a partly read document says so and goes to review, whether it's still being
        read or finished with sheets unread."""
        session_id = job.input.parameters.get("session_id")
        if not session_id or job.application == ApplicationType.document_ingest:
            return
        from app.uploads import sessions
        cov = sessions.coverage(self.cfg, session_id)
        if cov and (cov["pending"] or cov["sheets_indexed"] < cov["sheets_total"]):
            result.provenance_summary = (f"{result.provenance_summary}. Partial: {cov['sheets_indexed']} of "
                                         f"{cov['sheets_total'] or '?'} uploaded sheets were readable when this was answered")
            result.requires_human_review = True

    @staticmethod
    def _progress_with(job: Job, stage: str, note: str | None = None) -> dict:
        progress = dict(job.progress or {})
        progress["stage"] = stage
        if note:
            progress["note"] = note
        events = list(progress.get("events") or [])
        events.append({"stage": stage, **({"note": note} if note else {})})
        progress["events"] = events[-12:]
        progress["steps"] = [{"label": "job", "state": stage}]
        return progress

    def _publish_progress(self, job: Job, stage: str, note: str | None = None) -> None:
        """Persist a safe, structured lifecycle event for polling clients.

        Agents may publish richer progress (uploads and plan review do so), but every
        job gets truthful control-plane stages even when its agent has no domain-specific
        progress hook. This is status, not fabricated percentage completion.
        """
        job.progress = self._progress_with(job, stage, note)
        try:
            self.queue.update(job)
        except Exception:  # noqa: BLE001 — progress must not change job truth
            _log.warning("job %s progress could not be persisted", job.job_id, exc_info=True)

    # --- run ---
    def run_job(self, job: Job) -> Job:
        if self._cancel_seen(job):
            job.status = JobStatus.failed
            job.failure = _failure(FailureCategory.job_cancelled, "job_cancelled",
                                   "The job was cancelled before execution.", False)
            job.provenance_summary = job.failure.message
            job.log.append("error: job_cancelled")
            job.updated_at = _now()
            try:
                self.queue.update(job)
            except Exception:
                _log.error("cancelled job %s could not be persisted", job.job_id, exc_info=True)
            self.last_job = (job.job_id, job.status.value)
            return job
        job.status = JobStatus.running
        job.failure = None
        job.updated_at = _now()
        job.log.append("running")
        self._publish_progress(job, "routing", "Selecting the task and model.")
        self.select_tier(job)
        persisted = False
        try:
            agent = system_info.for_job(job, self.cfg) or self.resolve(job.application, self.cfg, retriever=self._retriever_for(job))
            if hasattr(agent, "bind_job_updates"):
                agent.bind_job_updates(lambda: self.queue.update(job))
            job.log.append(f"routed -> {agent.name} @ tier {job.model_tier.value}")
            self._publish_progress(job, "executing", f"Running {agent.name}.")
            uses_model = getattr(agent, "uses_model", True)
            chosen = models.choice_for(self.cfg, job.input.parameters.get("model")) if uses_model else None
            token = MODEL_CHOICE.set(chosen)
            try:
                if uses_model:
                    from .admission import admission_for
                    timeout = float(self.cfg.get("model_admission_timeout_s", 300.0))
                    with admission_for(self.cfg).lease(timeout, cancelled=lambda: self._cancel_seen(job)):
                        # Recheck after waiting: the earlier inventory is only a hint, while this
                        # reservation is the serialization point for the actual model call.
                        if chosen:
                            models.require_fits(self.cfg, chosen)
                        result = agent.handle(job)
                else:
                    result = agent.handle(job)
            finally:
                MODEL_CHOICE.reset(token)
            if chosen:
                result.provenance_summary = f"{result.provenance_summary}; model: {chosen}"
            if uses_model:  # an answer about the system doesn't depend on how much of a document has been read
                self._note_session_coverage(job, result)
            if getattr(result, "detail", "") == "cancelled":
                raise _StructuredFailure(_failure(FailureCategory.job_cancelled, "job_cancelled",
                                                  "The job was cancelled before it finished.", False))
            if getattr(result, "detail", "") == "upload_refused":
                raise _StructuredFailure(_failure(FailureCategory.request_rejected, "request_rejected",
                                                  "The uploaded request was rejected and was not processed.", False))
            durable = {
                "application": getattr(result, "application", job.application),
                "output": _jsonable(result.output),
                "requires_human_review": bool(result.requires_human_review),
                "provenance_summary": result.provenance_summary,
                "output_ref": getattr(result, "output_ref", None),
                "detail": getattr(result, "detail", ""),
                "log": _jsonable(getattr(result, "log", [])),
            }
            retention = int(self.cfg.get("result_retention_s", 14 * 86400))
            if self._atomic_completion(job):
                # The result and the terminal state are written in one fenced operation, so a
                # persisted result can never sit beside a non-terminal record.
                self._publish_progress(job, "persisting", "Saving the result and provenance.")
                final = job.model_copy(deep=True)
                final.output_ref = f"result://{job.job_id}"
                final.provenance_summary = result.provenance_summary
                final.requires_human_review = result.requires_human_review
                final.status = JobStatus.needs_review if result.requires_human_review else JobStatus.completed
                final.failure = None
                final.log.extend(result.log)
                final.log.append(f"status -> {final.status.value}")
                final.progress = self._progress_with(final, "complete", "The job finished; review status is preserved.")
                try:
                    self.queue.complete_execution(final, durable, retention)
                except ClaimOwnershipLost:
                    raise
                except Exception as e:  # noqa: BLE001 — result persistence is a dependency boundary
                    raise _StructuredFailure(_failure(
                        FailureCategory.dependency_unavailable, "result_persistence_unavailable",
                        "The job finished, but its result could not be saved. Try again.", True)) from e
                for field in type(job).model_fields:
                    setattr(job, field, getattr(final, field))
                self._results[job.job_id] = result
                persisted = True
                _log.info("job %s -> %s (%s, review=%s)", job.job_id, job.status.value, agent.name,
                          job.requires_human_review)
            else:
                self._persist_completion(job, result, durable, agent, retention)
        except ClaimOwnershipLost:
            # Leave the durable record recoverable. External model/tool effects
            # cannot be interrupted here, so those remain explicitly at-least-once.
            _log.error("job %s lost claim ownership before terminal persistence", job.job_id)
        except _StructuredFailure as e:
            failure = e.failure
            job.status = JobStatus.failed
            job.failure = failure
            job.log.append(f"error: {failure.code}")
            job.provenance_summary = failure.message
            _log.warning("job %s stopped: %s", job.job_id, failure.code)
            self.failures += 1
        except AdmissionCancelled:
            failure = _failure(FailureCategory.job_cancelled, "job_cancelled",
                               "The job was cancelled before it acquired model capacity.", False)
            job.status = JobStatus.failed
            job.failure = failure
            job.log.append(f"error: {failure.code}")
            job.provenance_summary = failure.message
            self.failures += 1
        except AdmissionTimeout:
            failure = _failure(FailureCategory.temporary_resource_contention, "model_capacity_busy",
                               "The shared model capacity is busy. Try again shortly.", True)
            job.status = JobStatus.failed
            job.failure = failure
            job.log.append(f"error: {failure.code}")
            job.provenance_summary = failure.message
            _log.warning("job %s refused: %s", job.job_id, failure.code)
            self.failures += 1
        except models.ModelUnavailable as e:
            failure = _failure(FailureCategory.model_unavailable, "model_unavailable", str(e), True)
            job.status = JobStatus.failed
            job.failure = failure
            job.log.append(f"error: {failure.code}")
            job.provenance_summary = failure.message
            _log.warning("job %s refused: %s", job.job_id, failure.code)
            self.failures += 1
        except TimeoutError:
            failure = _failure(FailureCategory.job_timed_out, "job_timed_out",
                               "The job took too long and was stopped. Try again.", True)
            job.status = JobStatus.failed
            job.failure = failure
            job.log.append(f"error: {failure.code}")
            job.provenance_summary = failure.message
            _log.warning("job %s timed out", job.job_id)
            self.failures += 1
        except SessionUnavailable as e:
            # Defense in depth. A session-scoped document whose index is unreachable must never fall through to
            # the opaque internal_execution_failure (which reads to a user as a 500), and must never be answered
            # from unrelated records. Each session-dependent capability returns an actionable needs-review result
            # first (see knowledge_qa / general_assist / researcher / plan_review); this is the safety net for any
            # session-dependent path not individually wrapped, so the outcome stays truthful and retryable.
            failure = _failure(FailureCategory.dependency_unavailable, "document_unavailable",
                               "The uploaded document for this request couldn't be accessed — its processing may have "
                               "failed or is still in progress. Nothing was answered from other documents. Re-upload or "
                               "retry, then run this again.", True)
            job.status = JobStatus.failed
            job.failure = failure
            job.log.append(f"error: {failure.code}")
            job.provenance_summary = failure.message
            _log.warning("job %s document unavailable (not substituting other records): %r", job.job_id, e)
            self.failures += 1
        except Exception as e:  # noqa: BLE001 — orchestrator must never crash the loop
            failure = _failure(FailureCategory.internal_execution_failure, "internal_execution_failure",
                               "The job could not be completed. Try again or contact an administrator.", False)
            job.status = JobStatus.failed
            job.failure = failure
            job.log.append(f"error: {e!r}")
            job.log.append(f"failure: {failure.code}")
            job.provenance_summary = failure.message
            _log.error("job %s FAILED (%s): %r", job.job_id, job.application, e, exc_info=True)
            self.failures += 1
        finally:
            if not persisted:  # an atomic completion already wrote this exact terminal state
                job.updated_at = _now()
                try:
                    self.queue.update(job)  # persist mutations (no-op for in-memory, JSON write for Redis)
                except Exception:  # noqa: BLE001 — a persistence outage must not crash the worker loop
                    _log.error("job %s status could not be persisted", job.job_id, exc_info=True)
        self.last_job = (job.job_id, job.status.value)
        try:
            self.queue.processed = getattr(self.queue, "processed", 0) + 1
        except Exception:  # noqa: BLE001 — health accounting cannot change job truth
            _log.error("job %s processed counter could not be persisted", job.job_id, exc_info=True)
        return job

    def _persist_completion(self, job: Job, result, durable: dict, agent, retention: int) -> None:
        """Completion for queues without a fenced atomic seam (in-memory and test doubles)."""
        assert_claim = getattr(self.queue, "assert_claim_owned", None)
        if assert_claim is not None:
            # A worker may finish an uninterruptible call after losing its
            # Redis fences, but it must not publish a result or terminal
            # state that a replacement worker could overwrite.
            assert_claim(job.job_id)
        # Redis is the production durability boundary. Persist before publishing a terminal
        # status so a completed job can never be acknowledged without a recoverable result.
        save_result = getattr(self.queue, "save_result", None)
        if save_result is not None:
            try:
                save_result(job.job_id, durable, retention)
            except Exception as e:  # noqa: BLE001 — result persistence is a dependency boundary
                raise _StructuredFailure(_failure(
                    FailureCategory.dependency_unavailable, "result_persistence_unavailable",
                    "The job finished, but its result could not be saved. Try again.", True)) from e
        self._results[job.job_id] = result
        self._publish_progress(job, "persisting", "Saving the result and provenance.")
        job.output_ref = f"result://{job.job_id}"
        job.provenance_summary = result.provenance_summary
        job.requires_human_review = result.requires_human_review
        job.status = JobStatus.needs_review if result.requires_human_review else JobStatus.completed
        job.log.extend(result.log)
        job.log.append(f"status -> {job.status.value}")
        self._publish_progress(job, "complete", "The job finished; review status is preserved.")
        _log.info("job %s -> %s (%s, review=%s)", job.job_id, job.status.value, agent.name, job.requires_human_review)

    def _atomic_completion(self, job: Job) -> bool:
        complete = getattr(self.queue, "complete_execution", None)
        available = getattr(self.queue, "atomic_completion_available", None)
        ctx = getattr(self.queue, "_execution_context", None)
        return bool(complete is not None and available is not None and available()
                    and getattr(ctx, "job_id", None) == job.job_id and getattr(ctx, "claim_token", None))

    def process_next(self) -> Optional[Job]:
        job = self.queue.dequeue()
        if job is None:
            return None
        try:
            begin = getattr(self.queue, "begin_execution", None)
            if begin is not None and not begin(job.job_id):
                requeue = getattr(self.queue, "requeue_unstarted", None)
                if requeue is not None:
                    requeue(job)
                return None
            refresh = getattr(self.queue, "refresh_lease", None)
            refresh_for = getattr(self.queue, "refresh_execution_lease", None)
            requires_lease = getattr(getattr(self.queue, "_execution_context", None),
                                     "requires_consumer_lease", True)
            claim_token = getattr(getattr(self.queue, "_execution_context", None), "claim_token", None)
            stop_refresh = threading.Event() if refresh is not None else None
            refresh_thread = None
            if refresh is not None and stop_refresh is not None:
                def keep_claim_alive() -> None:
                    while not stop_refresh.wait(0.25):
                        try:
                            ok = (refresh_for(job.job_id, requires_lease, claim_token)
                                  if refresh_for is not None else refresh())
                            if not ok:
                                continue
                        except Exception:
                            continue
                refresh_thread = threading.Thread(target=keep_claim_alive,
                                                  name="alis-process-claim-lease", daemon=True)
                refresh_thread.start()
            try:
                return self.run_job(job)
            finally:
                if stop_refresh is not None:
                    stop_refresh.set()
                if refresh_thread is not None:
                    refresh_thread.join(timeout=1.0)
        finally:
            ack = getattr(self.queue, "ack", None)
            if ack is not None:
                ack(job.job_id)

    def process_all(self) -> list:
        done = []
        while self.queue.pending() > 0:
            j = self.process_next()
            if j is not None:
                done.append(j)
        return done

    # --- results ---
    def get_result(self, job_id: str):
        result = self._results.get(job_id)
        if result is not None:
            return result
        load_result = getattr(self.queue, "load_result", None)
        durable = load_result(job_id) if load_result is not None else None
        if not durable:
            return None
        from app.agents.tasks.base import TaskResult
        try:
            result = TaskResult(
                application=str(durable.get("application") or ""),
                output=durable.get("output"),
                requires_human_review=bool(durable.get("requires_human_review")),
                provenance_summary=str(durable.get("provenance_summary") or ""),
                output_ref=durable.get("output_ref"),
                detail=str(durable.get("detail") or ""),
                log=durable.get("log") or [],
            )
        except Exception as e:  # corrupt/old artifacts are treated as unavailable
            _log.error("durable result %s could not be decoded: %r", job_id, e)
            return None
        self._results[job_id] = result
        return result

    def health(self) -> dict:
        from app.orchestrator.health import health as _health
        return _health(self)
