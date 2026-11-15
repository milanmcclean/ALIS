"""Job queue — the interface between submitted Jobs and the orchestrator.

Redis-backed in production; in-memory fallback behind a common interface so the code never
needs to know which is live. Heavy jobs ride a SEPARATE lane and are only dequeued when the
interactive lane is empty — a long heavy job never blocks interactive use.

Redis queue persists job state as JSON hashes so status mutations survive a restart (the
orchestrator calls update(job) after each status change). InMemoryQueue.update() is a no-op
because get() returns the same object reference.
"""
from __future__ import annotations

import json
import hashlib
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Optional, Protocol

from schemas.common import ModelTier
from schemas.jobs import FailureCategory, Job, JobFailure, JobStatus

from app.plugins import make, register

# Absolute, like app.plugins above: release gates load this file's committed bytes standalone.
from app.orchestrator.targeted import (
    PHASE_CLAIMED,
    PHASE_EXECUTING,
    PHASE_SUBMITTED,
    is_targeted,
    resolution_for,
)


class JobQueue(Protocol):
    def enqueue(self, job: Job) -> bool: ...
    def dequeue(self) -> Optional[Job]: ...
    def is_targeted_registered(self, job_id: str) -> bool: ...
    def claim_targeted(self, job_id: str) -> tuple[str, Optional[Job]]: ...
    def begin_targeted_execution(self, job_id: str) -> str: ...
    def resolve_targeted(self, job_id: str, *, reason: str, expected_owner: Optional[str] = None,
                         final_job: Optional[Job] = None, caller_token: Optional[str] = None) -> str: ...
    def reconcile_targeted(self, inflight) -> dict: ...
    def flag_cancel(self, job_id: str) -> Optional[Job]: ...
    def get(self, job_id: str) -> Optional[Job]: ...
    def update(self, job: Job) -> None: ...
    def pending(self) -> int: ...
    def save_result(self, job_id: str, result: dict, retention_s: int) -> None: ...
    def load_result(self, job_id: str) -> Optional[dict]: ...

    def ack(self, job_id: str) -> None: ...


class DuplicateJobError(ValueError):
    """A caller attempted to reuse an ID that already represents work."""


class ClaimOwnershipLost(RuntimeError):
    """The worker no longer owns the durable claim for a running job."""


_TERMINAL_STATUSES = frozenset({
    JobStatus.completed,
    JobStatus.needs_review,
    JobStatus.failed,
})


def submission_fingerprint(job: Job) -> str:
    """Return the immutable identity of a submission, excluding runtime state.

    Job status, timestamps, logs, progress, cancellation, results, and review state
    are mutable execution metadata and must not make an identical retry conflict.
    """
    parameters = dict(job.input.parameters)
    parameters.pop("alis_provenance", None)
    immutable = {
        "application": str(job.application),
        "model_tier": job.model_tier.value,
        "input": {"files": list(job.input.files), "instruction": job.input.instruction,
                  "parameters": parameters},
    }
    canonical = json.dumps(immutable, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class InMemoryJobQueue:
    """Two-lane in-memory queue: interactive first, heavy never blocks interactive."""

    def __init__(self, interactive_burst: int = 4) -> None:
        self._interactive: deque[str] = deque()
        self._heavy: deque[str] = deque()
        self._jobs: dict[str, Job] = {}
        self._results: dict[str, dict] = {}
        # Targeted HTTP jobs and their lifecycle phase. Everything in one in-memory queue is
        # owned by its own process, so ownership is implicit here.
        self._targeted: dict[str, str] = {}
        self.owner_id = uuid.uuid4().hex
        self._interactive_burst = max(1, int(interactive_burst))
        self._interactive_streak = 0
        self._lock = threading.RLock()
        self.processed = 0

    def enqueue(self, job: Job) -> bool:
        """Queue a new job. Returns False for an idempotent retry of a queued submission."""
        with self._lock:
            existing = self._jobs.get(job.job_id)
            if existing is not None:
                if existing.status == JobStatus.queued:
                    if submission_fingerprint(existing) == submission_fingerprint(job):
                        return False  # idempotent retry of the same immutable submission
                    raise DuplicateJobError(f"job {job.job_id!r} conflicts with the queued submission")
                raise DuplicateJobError(f"job {job.job_id!r} already exists with status {existing.status.value}")
            job.status = JobStatus.queued
            self._jobs[job.job_id] = job
            if is_targeted(job):
                self._targeted[job.job_id] = PHASE_SUBMITTED
            # A new scheduling epoch starts after the pending lanes drain. Without this reset,
            # the previous epoch's interactive streak could make the first fresh interactive
            # request yield to heavy work that was submitted alongside it.
            if not self._interactive and not self._heavy:
                self._interactive_streak = 0
            lane = self._heavy if job.model_tier == ModelTier.heavy else self._interactive
            lane.append(job.job_id)
            return True

    def dequeue(self) -> Optional[Job]:
        while self._interactive or self._heavy:
            choose_heavy = bool(self._heavy) and (
                not self._interactive or self._interactive_streak >= self._interactive_burst)
            if self._interactive and not choose_heavy:
                jid = self._interactive.popleft()
                self._interactive_streak += 1
            else:
                jid = self._heavy.popleft()
                self._interactive_streak = 0
            job = self._jobs.get(jid)
            if job is None or job.status in _TERMINAL_STATUSES:
                continue
            if job.status != JobStatus.queued:
                continue
            if jid in self._targeted:
                continue  # owned by its targeted HTTP worker, never by the shared scheduler
            return job
        self._interactive_streak = 0
        return None

    # --- targeted HTTP dispatch (see app/orchestrator/targeted.py) ---------------------------
    def is_targeted_registered(self, job_id: str) -> bool:
        return job_id in self._targeted

    def targeted_counts(self) -> dict:
        counts = {PHASE_SUBMITTED: 0, PHASE_CLAIMED: 0, PHASE_EXECUTING: 0}
        for phase in self._targeted.values():
            counts[phase] = counts.get(phase, 0) + 1
        return counts

    def heartbeat(self) -> None:
        return None

    def claim_targeted(self, job_id: str) -> tuple[str, Optional[Job]]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return "missing", None
            if job.status in _TERMINAL_STATUSES:
                return "terminal", job
            if job.status != JobStatus.queued:
                return "not_queued", job
            if job.cancel_requested:
                return "cancelled", job
            if self._targeted.get(job_id) != PHASE_SUBMITTED:
                return "not_owner", job
            for lane in (self._interactive, self._heavy):
                while job_id in lane:
                    lane.remove(job_id)
            job.status = JobStatus.running
            job.log.append("claimed")
            job.updated_at = datetime.now(timezone.utc)
            self._targeted[job_id] = PHASE_CLAIMED
            return "claimed", job

    def begin_targeted_execution(self, job_id: str) -> str:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status != JobStatus.running:
                return "not_eligible"
            if job.cancel_requested:
                return "cancelled"
            if self._targeted.get(job_id) != PHASE_CLAIMED:
                return "not_eligible"
            self._targeted[job_id] = PHASE_EXECUTING
            return "started"

    def resolve_targeted(self, job_id: str, *, reason: str, expected_owner: Optional[str] = None,
                         final_job: Optional[Job] = None, caller_token: Optional[str] = None) -> str:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                self._targeted.pop(job_id, None)
                return "missing"
            phase = self._targeted.get(job_id)
            new = resolution_for(job, phase, self._results.get(job_id), reason, final_job)
            if new is not None:
                # The in-memory queue hands out the stored object; mutate it in place.
                for field in type(job).model_fields:
                    setattr(job, field, getattr(new, field))
            for lane in (self._interactive, self._heavy):
                while job_id in lane:
                    lane.remove(job_id)
            self._targeted.pop(job_id, None)
            return "resolved" if new is not None else "cleaned"

    def reconcile_targeted(self, inflight) -> dict:
        """``inflight`` must answer ``in`` live (see TargetedLifecycle); it is consulted per job."""
        resolved = 0
        with self._lock:
            pending = list(self._targeted)
        for job_id in pending:
            if job_id in inflight:
                continue
            if self.resolve_targeted(job_id, reason="abandoned") in ("resolved", "cleaned"):
                resolved += 1
        return {"resolved": resolved}

    def flag_cancel(self, job_id: str) -> Optional[Job]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status in _TERMINAL_STATUSES:
                return job
            if not job.cancel_requested:
                job.cancel_requested = True
                job.cancel_requested_at = datetime.now(timezone.utc)
            return job

    def get(self, job_id: str) -> Optional[Job]:
        return self._jobs.get(job_id)

    def update(self, job: Job) -> None:
        pass  # in-memory: get() hands back the same reference; mutations are already visible

    def pending(self) -> int:
        return len(self._interactive) + len(self._heavy)

    def save_result(self, job_id: str, result: dict, retention_s: int) -> None:
        # The in-memory backend is explicitly non-durable. Keeping the same seam here makes
        # local tests and the production Redis backend exercise the same orchestrator path.
        self._results[job_id] = result

    def load_result(self, job_id: str) -> Optional[dict]:
        return self._results.get(job_id)

    def ack(self, job_id: str) -> None:
        # In-memory dequeue removes the ID from its lane before returning it.
        return None

    def lanes(self) -> dict:
        return {"interactive": len(self._interactive), "heavy": len(self._heavy),
                "active_interactive": 0, "active_heavy": 0}

    def status_counts(self, stale_after_s: float = 900.0) -> dict:
        counts = {status.value: 0 for status in JobStatus}
        for job in self._jobs.values():
            counts[job.status.value] += 1
        counts.update({"claimed": 0, "stale_claims": 0, "quarantined": 0})
        return counts


class RedisJobQueue:
    """Two-lane Redis queue — interactive-first, heavy non-blocking, jobs persisted as JSON.

    Two Redis lists: alis:jobs:interactive and alis:jobs:heavy.
    Job data stored in alis:job:<id> hashes (JSON). Status mutations persist via update().
    """

    _INTERACTIVE = "alis:jobs:interactive"
    _HEAVY = "alis:jobs:heavy"
    _ACTIVE_INTERACTIVE = "alis:jobs:active:interactive"
    _ACTIVE_HEAVY = "alis:jobs:active:heavy"
    _JOB_PREFIX = "alis:job:"
    _PROCESSED_KEY = "alis:queue:processed"
    _RESULT_PREFIX = "alis:result:"
    _QUARANTINE_SET = "alis:queue:quarantined"
    _QUARANTINE_PREFIX = "alis:queue:quarantine:"
    # Targeted HTTP dispatch ownership (app/orchestrator/targeted.py). The owner hash maps a
    # job ID to the process that accepted it; the phase hash records how far that process got.
    _TARGET_OWNER = "alis:queue:http:owner"
    _TARGET_PHASE = "alis:queue:http:phase"
    _PROCESS_PREFIX = "alis:queue:process:"
    _PROCESS_TTL_S = 10
    _INTERACTIVE_STREAK = "alis:queue:interactive_streak"
    _DEFAULT_LEASE_TTL_S = 2
    # A claim fence deliberately outlives the short consumer lease.  It prevents
    # a transient Redis heartbeat stall from looking like an abandoned execution,
    # while still allowing a genuinely dead worker to be recovered without an
    # operator intervention.
    _CLAIM_FENCE_TTL_S = 15

    def __init__(self, url: str, interactive_burst: int = 4, claim_max_attempts: int = 3):
        self.url = url
        self._interactive_burst = max(1, int(interactive_burst))
        self._claim_max_attempts = max(1, int(claim_max_attempts))
        self._client = None
        self._lease_token = uuid.uuid4().hex
        self._lease_newly_acquired = False
        # Identity of this process for targeted HTTP ownership; announced by heartbeat().
        self.owner_id = uuid.uuid4().hex
        # A RedisJobQueue is shared by concurrent HTTP workers. Execution-fence
        # context must therefore be per worker, not a mutable queue singleton.
        self._execution_context = threading.local()

    def _r(self):
        if self._client is None:
            import redis
            self._client = redis.from_url(self.url, decode_responses=True)
        return self._client

    def enqueue(self, job: Job) -> bool:
        """Queue a new job. Returns False for an idempotent retry of a queued submission."""
        r = self._r()
        lane = self._HEAVY if job.model_tier == ModelTier.heavy else self._INTERACTIVE
        job_key = f"{self._JOB_PREFIX}{job.job_id}"
        fingerprint_key = f"{job_key}:fingerprint"
        fingerprint = submission_fingerprint(job)
        # Direct internal producers are explicitly marked; raw recovered envelopes are not
        # rewritten and therefore fail closed at claim time when provenance is absent.
        job.input.parameters.setdefault("alis_provenance", {"via": "internal",
                                                             "at": datetime.now(timezone.utc).isoformat()})
        targeted = is_targeted(job)
        job.status = JobStatus.queued
        # Reserve the ID and append it to its lane in one Redis-side operation. A Python
        # GET-then-SET allowed concurrent BFF workers to both observe a missing ID.
        if hasattr(r, "eval"):
            reserve = r.eval(
                """
                if redis.call('EXISTS', KEYS[1]) == 1 then
                  local existing_fingerprint = redis.call('GET', KEYS[2])
                  if existing_fingerprint and existing_fingerprint ~= ARGV[3] then return -1 end
                  return 0
                end
                for i = 3, 6 do
                  if redis.call('LPOS', KEYS[i], ARGV[2]) then
                    local existing_fingerprint = redis.call('GET', KEYS[2])
                    if existing_fingerprint and existing_fingerprint ~= ARGV[3] then return -1 end
                    return 0
                  end
                end
                redis.call('SET', KEYS[1], ARGV[1])
                redis.call('SET', KEYS[2], ARGV[3])
                if redis.call('LLEN', KEYS[3]) == 0 and redis.call('LLEN', KEYS[4]) == 0 then
                  redis.call('SET', ARGV[4], '0')
                end
                redis.call('RPUSH', KEYS[7], ARGV[2])
                if ARGV[5] == '1' then
                  -- Ownership is created with the record, so no process can ever observe a
                  -- targeted job that has no owner.
                  redis.call('HSET', KEYS[8], ARGV[2], ARGV[6])
                  redis.call('HSET', KEYS[9], ARGV[2], 'submitted')
                end
                return 1
                """,
                9, job_key, fingerprint_key, self._INTERACTIVE, self._HEAVY,
                self._ACTIVE_INTERACTIVE, self._ACTIVE_HEAVY, lane, self._TARGET_OWNER, self._TARGET_PHASE,
                job.model_dump_json(), job.job_id, fingerprint, self._INTERACTIVE_STREAK,
                "1" if targeted else "0", self.owner_id,
            )
        else:
            # Minimal queue doubles used by offline recovery tests predate the Redis script
            # seam. Keep them compatible; production Redis always takes the atomic Lua path.
            if hasattr(r, "setnx"):
                reserve = int(bool(r.setnx(job_key, job.model_dump_json())))
                if reserve:
                    r.set(fingerprint_key, fingerprint)
            else:
                reserve = 0 if r.get(job_key) is not None else 1
                if reserve:
                    r.set(job_key, job.model_dump_json())
                    r.set(fingerprint_key, fingerprint)
            if reserve:
                r.rpush(lane, job.job_id)
                if targeted and hasattr(r, "hset"):
                    r.hset(self._TARGET_OWNER, job.job_id, self.owner_id)
                    r.hset(self._TARGET_PHASE, job.job_id, PHASE_SUBMITTED)
        if int(reserve) == 1:
            # The streak is scheduler state, not durable job state. Reset it when both pending
            # lanes are empty so a fresh batch cannot inherit history from an earlier drained batch.
            return True
        prior = self.get(job.job_id)
        if prior is not None and prior.status == JobStatus.queued:
            prior_fingerprint = r.get(fingerprint_key)
            if prior_fingerprint is None:
                # Legacy records predate the fingerprint key. Derive their identity
                # from immutable fields and pin only that safe metadata for retries.
                prior_fingerprint = submission_fingerprint(prior)
                r.setnx(fingerprint_key, prior_fingerprint)
            if prior_fingerprint == fingerprint:
                return False
            raise DuplicateJobError(f"job {job.job_id!r} conflicts with the queued submission")
        status = prior.status.value if prior is not None else "already queued or claimed"
        raise DuplicateJobError(f"job {job.job_id!r} already exists with status {status}")

    def dequeue(self) -> Optional[Job]:
        r = self._r()
        owns_lease = self.acquire_lease()
        if owns_lease and self._lease_newly_acquired:
            # Recovery is part of the claim boundary.  A process that owns the
            # consumer lease must reconcile abandoned active claims before it
            # can take another item from a pending lane.  This is deliberately
            # not performed at import time: importing the HTTP module must not
            # let a second process steal a live worker's claim.
            self.recover_claims()
        elif not owns_lease:
            # A live owner may not be displaced while it has an active claim. Once
            # the active ledger is empty, an idle compatibility worker may take
            # over for a queued batch; recovery itself remains strictly lease-gated.
            if r.llen(self._ACTIVE_INTERACTIVE) or r.llen(self._ACTIVE_HEAVY):
                return None
        while True:
            jid = None
            interactive = r.llen(self._INTERACTIVE)
            heavy = r.llen(self._HEAVY)
            try:
                streak = int(r.get(self._INTERACTIVE_STREAK) or 0)
            except (TypeError, ValueError):
                streak = 0
            prefer_heavy = bool(heavy) and (not interactive or streak >= self._interactive_burst)
            lanes = ((self._HEAVY, self._ACTIVE_HEAVY), (self._INTERACTIVE, self._ACTIVE_INTERACTIVE)) \
                if prefer_heavy else ((self._INTERACTIVE, self._ACTIVE_INTERACTIVE), (self._HEAVY, self._ACTIVE_HEAVY))
            for lane, active in lanes:
                if not r.llen(lane):
                    continue
                # Another worker can drain the chosen lane between LLEN and
                # LMOVE. Fall through to heavy rather than abandoning work.
                mover = getattr(r, "lmove", None)
                jid = mover(lane, active, "LEFT", "RIGHT") if mover else r.lpop(lane)
                if jid:
                    break
            if not jid:
                # Historical terminal IDs can be present in a lane. Once the
                # last such entry is acknowledged, the scheduler is drained;
                # do not carry that epoch's streak into the next batch.
                if not r.llen(self._INTERACTIVE) and not r.llen(self._HEAVY):
                    r.set(self._INTERACTIVE_STREAK, 0)
                return None
            data = r.get(f"{self._JOB_PREFIX}{jid}")
            if not data:
                self.ack(jid)
                continue
            job = self._decode_job(data)
            if job is None:
                self._quarantine(jid, "corrupt_job_record")
                self.ack(jid)
                continue
            if job.status in _TERMINAL_STATUSES:
                # Historical terminal IDs may still be in a list after an older
                # worker or deployment. Acknowledge them without re-execution.
                self.ack(jid)
                continue
            if job.status != JobStatus.queued:
                # A duplicate queued ID must not run concurrently with its active
                # owner. Recovery handles legitimately stale running claims.
                self.ack(jid)
                continue
            if self._is_registered_targeted(r, jid):
                # Owned by the HTTP worker of the process that accepted it. The shared
                # scheduler never executes it; that owner or its reconciler resolves it.
                if hasattr(r, "lrem"):
                    r.lrem(active, 1, jid)
                continue
            if lane == self._INTERACTIVE:
                if hasattr(r, "incr"):
                    r.incr(self._INTERACTIVE_STREAK)
            elif hasattr(r, "set"):
                r.set(self._INTERACTIVE_STREAK, 0)
            job.status = JobStatus.running
            job.log.append("claimed")
            job.updated_at = datetime.now(timezone.utc)
            self.update(job)
            return job

    # --- targeted HTTP dispatch (see app/orchestrator/targeted.py) ---------------------------
    _CLAIM_TARGETED_LUA = """
    local raw = redis.call('GET', KEYS[1])
    if not raw then return 0 end
    if raw ~= ARGV[2] then return -1 end
    local ok, job = pcall(cjson.decode, raw)
    if not ok then return 0 end
    if job['status'] ~= 'queued' then return -4 end
    if job['cancel_requested'] == true then return -2 end
    if redis.call('HGET', KEYS[5], ARGV[1]) ~= ARGV[4] then return -5 end
    if redis.call('HGET', KEYS[6], ARGV[1]) ~= 'submitted' then return -6 end
    redis.call('SET', KEYS[1], ARGV[3])
    redis.call('LREM', KEYS[2], 0, ARGV[1])
    redis.call('LREM', KEYS[3], 0, ARGV[1])
    if redis.call('LPOS', KEYS[4], ARGV[1]) == false then redis.call('RPUSH', KEYS[4], ARGV[1]) end
    redis.call('HSET', KEYS[6], ARGV[1], 'claimed')
    return 1
    """

    _BEGIN_TARGETED_LUA = """
    local raw = redis.call('GET', KEYS[1])
    if not raw then return 0 end
    local ok, job = pcall(cjson.decode, raw)
    if not ok then return 0 end
    if job['status'] ~= 'running' then return -4 end
    if job['cancel_requested'] == true then return -2 end
    if redis.call('HGET', KEYS[4], ARGV[1]) ~= ARGV[4] then return -5 end
    if redis.call('HGET', KEYS[5], ARGV[1]) ~= 'claimed' then return -6 end
    if redis.call('EXISTS', KEYS[2]) == 1 or redis.call('EXISTS', KEYS[3]) == 1 then return -3 end
    if redis.call('LPOS', KEYS[6], ARGV[1]) == false and redis.call('LPOS', KEYS[7], ARGV[1]) == false then
      return -7
    end
    redis.call('SET', KEYS[2], ARGV[2], 'EX', ARGV[3])
    redis.call('SET', KEYS[3], ARGV[2], 'EX', ARGV[3])
    redis.call('HSET', KEYS[5], ARGV[1], 'executing')
    return 1
    """

    _COMPLETE_LUA = """
    local raw = redis.call('GET', KEYS[1])
    if not raw then return 0 end
    if raw ~= ARGV[2] then return -1 end
    local ok, job = pcall(cjson.decode, raw)
    if not ok or job['status'] ~= 'running' then return 0 end
    local execution = redis.call('GET', KEYS[3])
    if execution ~= ARGV[6] then
      -- Only a targeted job's owner may finish after its fence lapsed (for example after a
      -- long Redis stall), and only while nobody else holds a fence and it is still executing.
      if ARGV[7] == '' or execution then return 0 end
      if redis.call('HGET', KEYS[4], ARGV[1]) ~= ARGV[7] then return 0 end
      if redis.call('HGET', KEYS[5], ARGV[1]) ~= 'executing' then return 0 end
    end
    redis.call('SET', KEYS[2], ARGV[4], 'EX', ARGV[5])
    redis.call('SET', KEYS[1], ARGV[3])
    if ARGV[7] ~= '' then
      redis.call('HDEL', KEYS[4], ARGV[1])
      redis.call('HDEL', KEYS[5], ARGV[1])
    end
    return 1
    """

    _RESOLVE_TARGETED_LUA = """
    local raw = redis.call('GET', KEYS[1])
    if ARGV[2] ~= '' and raw ~= ARGV[2] then return -1 end
    local owner = redis.call('HGET', KEYS[6], ARGV[1])
    if owner and ARGV[4] ~= '' and owner ~= ARGV[4] then return -5 end
    -- Cross-process resolution: the recorded owner must be dead at this instant. KEYS[10] is
    -- that owner's heartbeat key, derived by the caller from the same owner value and checked
    -- here against the persisted owner so a caller cannot substitute another process's key.
    if owner and owner ~= ARGV[6] then
      if KEYS[10] ~= ARGV[7] .. owner then return -8 end
      if redis.call('EXISTS', KEYS[10]) == 1 then return -6 end
    end
    local execution = redis.call('GET', KEYS[8])
    local claim = redis.call('GET', KEYS[9])
    if (execution and execution ~= ARGV[5]) or (claim and claim ~= ARGV[5]) then return -3 end
    if ARGV[3] ~= '' then redis.call('SET', KEYS[1], ARGV[3]) end
    for i = 2, 5 do redis.call('LREM', KEYS[i], 0, ARGV[1]) end
    redis.call('HDEL', KEYS[6], ARGV[1])
    redis.call('HDEL', KEYS[7], ARGV[1])
    if execution then redis.call('DEL', KEYS[8]) end
    if claim then redis.call('DEL', KEYS[9]) end
    return 1
    """

    _CAS_SET_LUA = """
    if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
    redis.call('SET', KEYS[1], ARGV[2])
    return 1
    """

    def _is_registered_targeted(self, r, job_id: str) -> bool:
        hexists = getattr(r, "hexists", None)
        return bool(hexists and hexists(self._TARGET_OWNER, job_id))

    def is_targeted_registered(self, job_id: str) -> bool:
        return self._is_registered_targeted(self._r(), job_id)

    def targeted_owner(self, job_id: str) -> Optional[str]:
        r = self._r()
        return r.hget(self._TARGET_OWNER, job_id) if hasattr(r, "hget") else None

    def targeted_counts(self) -> dict:
        r = self._r()
        counts = {PHASE_SUBMITTED: 0, PHASE_CLAIMED: 0, PHASE_EXECUTING: 0}
        if not hasattr(r, "hgetall"):
            return counts
        for phase in r.hgetall(self._TARGET_PHASE).values():
            counts[phase] = counts.get(phase, 0) + 1
        counts["owned"] = int(r.hlen(self._TARGET_OWNER)) if hasattr(r, "hlen") else 0
        return counts

    def heartbeat(self) -> None:
        """Announce that this process is alive and still owns its targeted jobs."""
        self._r().set(f"{self._PROCESS_PREFIX}{self.owner_id}", "1", ex=self._PROCESS_TTL_S)

    def owner_alive(self, owner_id: str) -> bool:
        return owner_id == self.owner_id or bool(self._r().exists(f"{self._PROCESS_PREFIX}{owner_id}"))

    def claim_targeted(self, job_id: str) -> tuple[str, Optional[Job]]:
        """Claim a targeted job this process owns: queued -> running, pending -> active, atomically.

        Returns ("claimed", job) or a non-claim reason: missing, corrupt, terminal, not_queued,
        cancelled, not_owner, contended. Never touches any other queue entry.
        """
        r = self._r()
        key = f"{self._JOB_PREFIX}{job_id}"
        for _ in range(8):
            raw = r.get(key)
            if raw is None:
                return "missing", None
            job = self._decode_job(raw)
            if job is None:
                return "corrupt", None
            if job.status in _TERMINAL_STATUSES:
                return "terminal", job
            if job.status != JobStatus.queued:
                return "not_queued", job
            if job.cancel_requested:
                return "cancelled", job
            claimed = job.model_copy(deep=True)
            claimed.status = JobStatus.running
            claimed.log.append("claimed")
            claimed.updated_at = datetime.now(timezone.utc)
            active = self._ACTIVE_HEAVY if job.model_tier == ModelTier.heavy else self._ACTIVE_INTERACTIVE
            result = int(r.eval(self._CLAIM_TARGETED_LUA, 6, key, self._INTERACTIVE, self._HEAVY, active,
                                self._TARGET_OWNER, self._TARGET_PHASE,
                                job_id, raw, claimed.model_dump_json(), self.owner_id))
            if result == 1:
                return "claimed", claimed
            if result == -1:
                continue  # the record changed between read and claim; read it again
            return {0: "missing", -2: "cancelled", -4: "not_queued", -5: "not_owner",
                    -6: "not_queued"}.get(result, "not_queued"), job
        return "contended", None

    def begin_targeted_execution(self, job_id: str) -> str:
        """Fence a claimed targeted job. Returns started, cancelled, fenced, or not_eligible.

        The fence is set only if this process owns the job, it is still running and claimed,
        it is on an active list, nobody else holds a fence, and no cancellation was requested.
        """
        r = self._r()
        token = uuid.uuid4().hex
        result = int(r.eval(self._BEGIN_TARGETED_LUA, 7, f"{self._JOB_PREFIX}{job_id}",
                            self._execution_key(job_id), self._claim_key(job_id),
                            self._TARGET_OWNER, self._TARGET_PHASE,
                            self._ACTIVE_INTERACTIVE, self._ACTIVE_HEAVY,
                            job_id, token, self._CLAIM_FENCE_TTL_S, self.owner_id))
        if result == 1:
            self._execution_context.job_id = job_id
            self._execution_context.claim_token = token
            self._execution_context.requires_consumer_lease = False
            self._execution_context.targeted = True
            return "started"
        return {-2: "cancelled", -3: "fenced"}.get(result, "not_eligible")

    def atomic_completion_available(self) -> bool:
        return hasattr(self._r(), "eval")

    def complete_execution(self, job: Job, durable: dict, retention_s: int, *, attempts: int = 8) -> None:
        """Persist the result and the terminal state in one fenced operation.

        A job can therefore never have a durable result while its record is still running,
        and a later recovery can never contradict a persisted result. Raises
        ClaimOwnershipLost when another actor owns or has already resolved the job.
        """
        import redis as redislib

        if retention_s <= 0:
            raise ValueError("result retention must be positive")
        ctx = self._execution_context
        token = getattr(ctx, "claim_token", None) if getattr(ctx, "job_id", None) == job.job_id else None
        if not token:
            raise ClaimOwnershipLost(f"no execution fence for {job.job_id}")
        owner = self.owner_id if getattr(ctx, "targeted", False) else ""
        r = self._r()
        key = f"{self._JOB_PREFIX}{job.job_id}"
        result_key = f"{self._RESULT_PREFIX}{job.job_id}"
        payload = json.dumps(durable, ensure_ascii=False, separators=(",", ":"))
        delay = 0.1
        uncertain = False
        last_error: Optional[Exception] = None
        for _ in range(max(1, attempts)):
            try:
                raw = r.get(key)
                current = self._decode_job(raw) if raw else None
                if current is None:
                    raise ClaimOwnershipLost(f"job record missing for {job.job_id}")
                if current.status in _TERMINAL_STATUSES:
                    if uncertain and current.output_ref == job.output_ref and r.exists(result_key):
                        return  # an earlier attempt committed before its reply was lost
                    raise ClaimOwnershipLost(f"{job.job_id} was resolved by another actor")
                final = job.model_copy(deep=True)
                if current.cancel_requested and not final.cancel_requested:
                    final.cancel_requested = True
                    final.cancel_requested_at = current.cancel_requested_at
                final.updated_at = datetime.now(timezone.utc)
                outcome = int(r.eval(self._COMPLETE_LUA, 6, key, result_key, self._execution_key(job.job_id),
                                     self._TARGET_OWNER, self._TARGET_PHASE, self._claim_key(job.job_id),
                                     job.job_id, raw, final.model_dump_json(), payload, int(retention_s),
                                     token, owner))
                if outcome == 1:
                    job.cancel_requested = final.cancel_requested
                    job.cancel_requested_at = final.cancel_requested_at
                    job.updated_at = final.updated_at
                    return
                if outcome == -1:
                    continue
                raise ClaimOwnershipLost(f"claim ownership lost for {job.job_id}")
            except (redislib.ConnectionError, redislib.TimeoutError) as exc:
                uncertain = True
                last_error = exc
                time.sleep(delay)
                delay = min(delay * 2, 2.0)
        raise last_error or RuntimeError(f"could not complete {job.job_id}: concurrent updates did not settle")

    def resolve_targeted(self, job_id: str, *, reason: str, expected_owner: Optional[str] = None,
                         final_job: Optional[Job] = None, caller_token: Optional[str] = None) -> str:
        """Record the truthful outcome of an unfinished targeted job and release its bookkeeping.

        Returns resolved, cleaned (already terminal), missing, fenced (someone else still holds
        an execution fence), owner_alive (another process owns it and its heartbeat exists at the
        instant of the transition), not_owner, or contended. Never touches any other job.
        """
        r = self._r()
        key = f"{self._JOB_PREFIX}{job_id}"
        owner_arg = expected_owner or ""
        token_arg = caller_token or ""
        failures = {-3: "fenced", -5: "not_owner", -6: "owner_alive", -8: "not_owner"}

        def run(raw_expected: str, new_raw: str) -> int:
            # The heartbeat key is derived from the persisted owner (never from the caller),
            # and the script verifies that derivation before trusting it.
            owner = r.hget(self._TARGET_OWNER, job_id) or ""
            keys = (key, self._INTERACTIVE, self._HEAVY, self._ACTIVE_INTERACTIVE, self._ACTIVE_HEAVY,
                    self._TARGET_OWNER, self._TARGET_PHASE, self._execution_key(job_id), self._claim_key(job_id),
                    f"{self._PROCESS_PREFIX}{owner}")
            return int(r.eval(self._RESOLVE_TARGETED_LUA, 10, *keys, job_id, raw_expected, new_raw,
                              owner_arg, token_arg, self.owner_id, self._PROCESS_PREFIX))

        for _ in range(8):
            raw = r.get(key)
            if raw is None:
                outcome = run("", "")
                return "missing" if outcome == 1 else failures.get(outcome, "contended")
            current = self._decode_job(raw)
            if current is None:
                self._quarantine(job_id, "corrupt_job_record")
                outcome = run(raw, "")
                return "cleaned" if outcome == 1 else failures.get(outcome, "contended")
            phase = r.hget(self._TARGET_PHASE, job_id)
            durable = self.load_result(job_id) if current.status not in _TERMINAL_STATUSES else None
            new = resolution_for(current, phase, durable, reason, final_job)
            outcome = run(raw, new.model_dump_json() if new is not None else "")
            if outcome == 1:
                if getattr(self._execution_context, "job_id", None) == job_id and caller_token:
                    self._execution_context.job_id = None
                    self._execution_context.targeted = False
                return "resolved" if new is not None else "cleaned"
            if outcome == -1:
                continue
            return failures.get(outcome, "contended")
        return "contended"

    def reconcile_targeted(self, inflight) -> dict:
        """Resolve targeted jobs that no live worker owns. Safe to run while serving.

        ``inflight`` is consulted per job *after* the registry is read, and must answer ``in``
        live; jobs are reserved in-process before they are registered.

        A job this process accepted is skipped while a worker in this process holds it. A job
        accepted by another process is skipped while that process's heartbeat is alive; that
        check is only an optimisation, because the resolution script re-checks the recorded
        owner's heartbeat atomically with the state transition. Live execution fences are
        always respected.
        """
        r = self._r()
        out = {"resolved": 0, "waiting": 0, "skipped": 0}
        if not hasattr(r, "hgetall"):
            return out
        alive: dict[str, bool] = {}
        for job_id, owner in r.hgetall(self._TARGET_OWNER).items():
            if owner == self.owner_id:
                if job_id in inflight:
                    out["skipped"] += 1
                    continue
                reason = "abandoned"
            else:
                if owner not in alive:
                    alive[owner] = bool(r.exists(f"{self._PROCESS_PREFIX}{owner}"))
                if alive[owner]:
                    out["skipped"] += 1
                    continue
                reason = "restart"
            outcome = self.resolve_targeted(job_id, reason=reason, expected_owner=owner)
            out["resolved" if outcome in ("resolved", "cleaned", "missing") else "waiting"] += 1
        return out

    def _cas_set(self, key: str, expected_raw: str, new_raw: str) -> bool:
        return int(self._r().eval(self._CAS_SET_LUA, 1, key, expected_raw, new_raw)) == 1

    def flag_cancel(self, job_id: str) -> Optional[Job]:
        """Persist a cancellation request on the current record without overwriting anything else."""
        r = self._r()
        key = f"{self._JOB_PREFIX}{job_id}"
        for _ in range(8):
            raw = r.get(key)
            current = self._decode_job(raw) if raw else None
            if current is None or current.status in _TERMINAL_STATUSES or current.cancel_requested:
                return current
            current.cancel_requested = True
            current.cancel_requested_at = datetime.now(timezone.utc)
            if not hasattr(r, "eval"):
                r.set(key, current.model_dump_json())
                return current
            if self._cas_set(key, raw, current.model_dump_json()):
                return current
        return self.get(job_id)

    def cancel_if_running(self, job_id: str, failure: JobFailure) -> bool:
        """Mark a running job cancelled only if it is still running (never over a terminal state)."""
        r = self._r()
        key = f"{self._JOB_PREFIX}{job_id}"
        for _ in range(8):
            raw = r.get(key)
            current = self._decode_job(raw) if raw else None
            if current is None or current.status != JobStatus.running:
                return False
            current.cancel_requested = True
            current.cancel_requested_at = current.cancel_requested_at or datetime.now(timezone.utc)
            current.status = JobStatus.failed
            current.failure = failure
            current.provenance_summary = failure.message
            current.log.append(f"error: {failure.code}")
            current.updated_at = datetime.now(timezone.utc)
            if self._cas_set(key, raw, current.model_dump_json()):
                return True
        return False

    def ack(self, job_id: str) -> None:
        """Acknowledge a claimed job on both active lanes (idempotent)."""
        r = self._r()
        claim_key = self._claim_key(job_id)
        execution_key = self._execution_key(job_id)
        token = getattr(self._execution_context, "claim_token", None)
        execution_job = getattr(self._execution_context, "job_id", None)
        if hasattr(r, "eval"):
            # A stale worker must not acknowledge a replacement worker's claim.
            r.eval(
                """
                local owner = redis.call('GET', KEYS[1])
                local execution = redis.call('GET', KEYS[4])
                if ARGV[1] ~= '' and execution == ARGV[1] then
                  redis.call('LREM', KEYS[2], 0, ARGV[2])
                  redis.call('LREM', KEYS[3], 0, ARGV[2])
                  redis.call('DEL', KEYS[1])
                  redis.call('DEL', KEYS[4])
                  return 1
                end
                if not owner and not execution and ARGV[3] == '0' then
                  redis.call('LREM', KEYS[2], 0, ARGV[2])
                  redis.call('LREM', KEYS[3], 0, ARGV[2])
                  return 1
                end
                return 0
                """,
                4, claim_key, self._ACTIVE_INTERACTIVE, self._ACTIVE_HEAVY, execution_key,
                token or "", job_id, "1" if execution_job == job_id else "0",
            )
            if getattr(self._execution_context, "job_id", None) == job_id:
                self._execution_context.job_id = None
                self._execution_context.requires_consumer_lease = True
                self._execution_context.targeted = False
            return
        remover = getattr(r, "lrem", None)
        if remover:
            remover(self._ACTIVE_INTERACTIVE, 1, job_id)
            remover(self._ACTIVE_HEAVY, 1, job_id)
        if getattr(self._execution_context, "job_id", None) == job_id:
            self._execution_context.job_id = None
            self._execution_context.requires_consumer_lease = True

    def _claim_key(self, job_id: str) -> str:
        return f"alis:queue:claim:{job_id}"

    def _execution_key(self, job_id: str) -> str:
        return f"alis:queue:execution:{job_id}"

    def begin_execution(self, job_id: str, *, allow_unlisted: bool = False) -> bool:
        """Fence an active claim before invoking an agent or model."""
        r = self._r()
        key = self._claim_key(job_id)
        execution_key = self._execution_key(job_id)
        if (getattr(self._execution_context, "job_id", None) == job_id and
                getattr(self._execution_context, "claim_token", None) and
                r.get(execution_key) == self._execution_context.claim_token):
            return True
        claim_token = uuid.uuid4().hex
        acquired = False
        if hasattr(r, "set"):
            try:
                acquired = bool(r.set(execution_key, claim_token, nx=True, ex=self._CLAIM_FENCE_TTL_S))
                if acquired:
                    r.set(key, claim_token, nx=True, ex=self._CLAIM_FENCE_TTL_S)
            except TypeError:
                current = r.get(execution_key)
                acquired = current is None
                if acquired:
                    r.set(execution_key, claim_token)
                    r.set(key, claim_token)
                    if hasattr(r, "expire"):
                        r.expire(key, self._CLAIM_FENCE_TTL_S)
        if acquired and (allow_unlisted or self.lease_held()):
            self._execution_context.job_id = job_id
            self._execution_context.claim_token = claim_token
            self._execution_context.requires_consumer_lease = not allow_unlisted
            return True
        if acquired:
            # A compatibility worker may claim an idle queued batch while a
            # different process holds the consumer lease. Its per-claim fence
            # still prevents recovery or duplicate execution of this job.
            active = int(r.llen(self._ACTIVE_INTERACTIVE) or 0) + int(r.llen(self._ACTIVE_HEAVY) or 0)
            own_active = any(
                getattr(r, "lpos", lambda *_: None)(lane, job_id) is not None
                for lane in (self._ACTIVE_INTERACTIVE, self._ACTIVE_HEAVY)
            )
            if active == 1 and own_active:
                self._execution_context.job_id = job_id
                self._execution_context.claim_token = claim_token
                self._execution_context.requires_consumer_lease = False
                return True
        if acquired and hasattr(r, "delete"):
            r.delete(key)
            r.delete(execution_key)
        return False

    def claim_owned(self, job_id: str) -> bool:
        """Return true only while this execution's claim-generation fence is held."""
        r = self._r()
        token = getattr(self._execution_context, "claim_token", None)
        if not token or r.get(self._execution_key(job_id)) != token:
            return False
        raw = r.get(f"{self._JOB_PREFIX}{job_id}")
        current = self._decode_job(raw) if raw else None
        return not (current and current.status == JobStatus.failed and current.failure and
                    current.failure.code == "job_cancelled")

    def assert_claim_owned(self, job_id: str) -> None:
        if not self.claim_owned(job_id):
            raise ClaimOwnershipLost(f"claim ownership lost for {job_id}")

    def requeue_unstarted(self, job: Job) -> bool:
        """Return a claim to its lane when fencing failed before execution began."""
        r = self._r()
        claim_key = self._claim_key(job.job_id)
        execution_key = self._execution_key(job.job_id)
        owner = r.get(execution_key)
        token = getattr(self._execution_context, "claim_token", None)
        if owner and owner != token:
            return False
        if owner == token:
            r.delete(claim_key)
            r.delete(execution_key)
        current = self.get(job.job_id) or job
        if current.status != JobStatus.running:
            return False
        current.status = JobStatus.queued
        current.updated_at = datetime.now(timezone.utc)
        self.update(current)
        r.lrem(self._ACTIVE_INTERACTIVE, 0, job.job_id)
        r.lrem(self._ACTIVE_HEAVY, 0, job.job_id)
        lane = self._HEAVY if current.model_tier == ModelTier.heavy else self._INTERACTIVE
        r.lpush(lane, job.job_id)
        return True

    def recover_claims(self) -> int:
        """Recover claims left by a dead worker, preserving terminal safety.

        Redis lists are the durable claim ledger. Terminal jobs are acknowledged and
        discarded. Queued or running claims are put back in their original lane; a
        running claim is reset to queued because the prior worker may have died
        during execution. This is at-least-once execution, not exactly-once.
        """
        r = self._r()
        if not self.lease_held() and not self.acquire_lease():
            return 0
        recovered = 0
        for active, lane in ((self._ACTIVE_INTERACTIVE, self._INTERACTIVE),
                             (self._ACTIVE_HEAVY, self._HEAVY)):
            # Inspect first and only move claims whose execution fence has
            # expired. A live execution remains on the active ledger even when
            # the short consumer lease was lost during a Redis stall.
            legacy_traversal = not hasattr(r, "lrange")
            ids = list(r.lrange(active, 0, -1)) if not legacy_traversal else []
            if legacy_traversal:
                # Compatibility doubles without LRANGE retain the original
                # destructive traversal; production Redis takes the fenced,
                # inspect-before-move path above.
                ids = []
                mover = getattr(r, "lmove", None)
                while True:
                    old = mover(active, lane, "RIGHT", "LEFT") if mover else r.lpop(active)
                    if not old:
                        break
                    ids.append(old)
            while ids:
                jid = ids.pop(0)
                if r.get(self._execution_key(jid)) or r.get(self._claim_key(jid)):
                    continue
                if not legacy_traversal and self._is_registered_targeted(r, jid):
                    # A targeted HTTP job is resolved by its owner or by the targeted
                    # reconciler; putting it on a shared lane would strand it there.
                    continue
                remover = getattr(r, "lrem", None)
                if remover and not legacy_traversal:
                    removed = remover(active, 1, jid)
                    if not removed:
                        continue
                    r.lpush(lane, jid)
                else:
                    # The compatibility traversal already moved this item.
                    pass
                if not jid:
                    continue
                data = r.get(f"{self._JOB_PREFIX}{jid}")
                if not data:
                    if hasattr(r, "lrem"):
                        r.lrem(lane, 1, jid)
                    continue
                job = self._decode_job(data)
                if job is None:
                    self._quarantine(jid, "corrupt_job_record")
                    if hasattr(r, "lrem"):
                        r.lrem(lane, 1, jid)
                    continue
                if job.status in _TERMINAL_STATUSES:
                    if hasattr(r, "lrem"):
                        r.lrem(lane, 1, jid)
                    continue
                # Count every recovered execution attempt durably before
                # checking the bound.  The initial claim is attempt one; this
                # increment accounts for the next execution after a restart.
                job.claim_attempts += 1
                if job.claim_attempts >= self._claim_max_attempts:
                    from schemas.jobs import FailureCategory, JobFailure
                    job.status = JobStatus.failed
                    job.failure = JobFailure(category=FailureCategory.internal_execution_failure,
                                             code="max_recovery_attempts",
                                             message="The job exceeded the safe recovery limit and was quarantined.",
                                             retryable=False)
                    job.provenance_summary = job.failure.message
                    job.log.append("error: max_recovery_attempts")
                    job.updated_at = datetime.now(timezone.utc)
                    self.update(job)
                    self._quarantine(jid, "max_recovery_attempts")
                    if hasattr(r, "lrem"):
                        r.lrem(lane, 1, jid)
                    continue
                job.status = JobStatus.queued
                job.log.append("recovered after worker restart")
                job.updated_at = datetime.now(timezone.utc)
                self.update(job)
                recovered += 1
        return recovered

    def acquire_lease(self, ttl_s: int = _DEFAULT_LEASE_TTL_S) -> bool:
        r = self._r()
        if r.get("alis:queue:consumer_lease") == self._lease_token:
            self._lease_newly_acquired = False
            if hasattr(r, "expire"):
                r.expire("alis:queue:consumer_lease", ttl_s)
            return True
        try:
            acquired = bool(r.set("alis:queue:consumer_lease", self._lease_token, nx=True, ex=ttl_s))
            self._lease_newly_acquired = acquired
            return acquired
        except TypeError:  # minimal deterministic doubles predate Redis SET NX/EX kwargs
            if hasattr(r, "setnx"):
                acquired = bool(r.setnx("alis:queue:consumer_lease", self._lease_token))
            else:
                acquired = r.get("alis:queue:consumer_lease") is None
                if acquired:
                    r.set("alis:queue:consumer_lease", self._lease_token)
            self._lease_newly_acquired = acquired
            if acquired:
                if hasattr(r, "expire"):
                    r.expire("alis:queue:consumer_lease", ttl_s)
            return acquired

    def lease_held(self) -> bool:
        return self._r().get("alis:queue:consumer_lease") == self._lease_token

    def refresh_lease(self, ttl_s: int = _DEFAULT_LEASE_TTL_S) -> bool:
        return self.refresh_execution_lease(
            getattr(self._execution_context, "job_id", None),
            getattr(self._execution_context, "requires_consumer_lease", True),
            ttl_s=ttl_s,
        )

    def refresh_execution_lease(self, job_id: str | None, requires_consumer_lease: bool = True,
                                claim_token: str | None = None,
                                *, ttl_s: int = _DEFAULT_LEASE_TTL_S) -> bool:
        """Refresh a claim from a separate lease thread without losing context."""
        r = self._r()
        claim_key = self._claim_key(job_id) if job_id else ""
        execution_key = self._execution_key(job_id) if job_id else ""
        token = claim_token or getattr(self._execution_context, "claim_token", None)
        if claim_key and token:
            if hasattr(r, "eval"):
                return bool(r.eval(
                    """
                    if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
                    redis.call('EXPIRE', KEYS[1], ARGV[2])
                    if redis.call('GET', KEYS[3]) == ARGV[3] then
                      if redis.call('GET', KEYS[2]) == ARGV[1] then
                        redis.call('EXPIRE', KEYS[2], ARGV[2])
                      end
                      redis.call('EXPIRE', KEYS[3], ARGV[4])
                    end
                    return 1
                    """,
                    3, execution_key, claim_key, "alis:queue:consumer_lease",
                    token, self._CLAIM_FENCE_TTL_S, self._lease_token, ttl_s,
                ))
            if r.get(execution_key) != token:
                return False
            r.expire(execution_key, self._CLAIM_FENCE_TTL_S)
            if r.get(claim_key) == token:
                r.expire(claim_key, self._CLAIM_FENCE_TTL_S)
            if r.get("alis:queue:consumer_lease") == self._lease_token:
                r.expire("alis:queue:consumer_lease", ttl_s)
            return True
        if hasattr(r, "eval"):
            ok = r.eval(
                """
                if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
                redis.call('EXPIRE', KEYS[1], ARGV[2])
                if KEYS[2] ~= '' then
                  if redis.call('GET', KEYS[2]) ~= ARGV[1] then return 0 end
                  redis.call('EXPIRE', KEYS[2], ARGV[3])
                end
                return 1
                """,
                2, "alis:queue:consumer_lease", claim_key,
                self._lease_token, ttl_s, self._CLAIM_FENCE_TTL_S,
            )
            return bool(ok)
        if not self.lease_held():
            return False
        r.expire("alis:queue:consumer_lease", ttl_s)
        return True

    def cancel_queued(self, job: Job) -> bool:
        """Atomically mark a queued job cancelled and remove both pending references."""
        result = self._r().eval(
            """
            local raw = redis.call('GET', KEYS[1])
            if not raw then return 0 end
            local ok, current = pcall(cjson.decode, raw)
            if not ok or current['status'] ~= 'queued' then return 0 end
            redis.call('SET', KEYS[1], ARGV[1])
            redis.call('LREM', KEYS[2], 0, ARGV[2])
            redis.call('LREM', KEYS[3], 0, ARGV[2])
            return 1
            """,
            3, f"{self._JOB_PREFIX}{job.job_id}", self._INTERACTIVE, self._HEAVY,
            job.model_dump_json(), job.job_id,
        )
        return int(result) == 1

    def get(self, job_id: str) -> Optional[Job]:
        data = self._r().get(f"{self._JOB_PREFIX}{job_id}")
        if not data:
            return None
        return self._decode_job(data)

    @staticmethod
    def _decode_job(data) -> Optional[Job]:
        try:
            return Job.model_validate_json(data)
        except (TypeError, ValueError):
            return None

    def _quarantine(self, job_id: str, reason: str) -> None:
        """Record only safe diagnostic metadata; never copy a corrupt job payload."""
        r = self._r()
        marker = json.dumps({"job_id": job_id, "reason": reason,
                             "at": datetime.now(timezone.utc).isoformat()}, separators=(",", ":"))
        r.set(f"{self._QUARANTINE_PREFIX}{job_id}", marker)
        if hasattr(r, "sadd"):
            r.sadd(self._QUARANTINE_SET, job_id)

    def update(self, job: Job) -> None:
        """Persist mutations without losing a concurrent cancellation request."""
        import redis

        r = self._r()
        key = f"{self._JOB_PREFIX}{job.job_id}"
        context_job = getattr(self._execution_context, "job_id", None)
        context_token = getattr(self._execution_context, "claim_token", None)
        claim_key = self._execution_key(job.job_id)
        if context_job == job.job_id and context_token and r.get(claim_key) != context_token:
            return
        if not hasattr(r, "pipeline"):
            current_raw = r.get(key)
            current = self._decode_job(current_raw) if current_raw else None
            if current and current.cancel_requested and not job.cancel_requested:
                job.cancel_requested = True
                job.cancel_requested_at = current.cancel_requested_at
            if current and current.status == JobStatus.failed and current.failure \
                    and current.failure.category.value == "job_cancelled":
                job.status = current.status
                job.failure = current.failure
            if context_job == job.job_id and context_token and r.get(claim_key) != context_token:
                return
            r.set(key, job.model_dump_json())
            return
        for _ in range(8):
            try:
                with r.pipeline() as pipe:
                    pipe.watch(key, claim_key)
                    if context_job == job.job_id and context_token and pipe.get(claim_key) != context_token:
                        return
                    current_raw = pipe.get(key)
                    if current_raw:
                        current = self._decode_job(current_raw)
                        if current and current.cancel_requested and not job.cancel_requested:
                            job.cancel_requested = True
                            job.cancel_requested_at = current.cancel_requested_at
                        if current and current.status == JobStatus.failed and current.failure \
                                and current.failure.category.value == "job_cancelled":
                            job.status = current.status
                            job.failure = current.failure
                    pipe.multi()
                    pipe.set(key, job.model_dump_json())
                    pipe.execute()
                    return
            except redis.WatchError:
                continue
        raise RuntimeError(f"could not persist job {job.job_id}: concurrent updates did not settle")

    def pending(self) -> int:
        r = self._r()
        return r.llen(self._INTERACTIVE) + r.llen(self._HEAVY)

    def save_result(self, job_id: str, result: dict, retention_s: int) -> None:
        """Persist a completed result separately from the job envelope.

        Results can contain large structured outputs, so they are not folded into the job hash.
        EXPIRE supplies bounded retention and also makes cleanup safe across process restarts.
        A non-positive retention is rejected rather than accidentally creating an immortal result.
        """
        if retention_s <= 0:
            raise ValueError("result retention must be positive")
        key = f"{self._RESULT_PREFIX}{job_id}"
        r = self._r()
        payload = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        # SET with EX is atomic: a crash cannot leave a durable result without its retention.
        context_job = getattr(self._execution_context, "job_id", None)
        context_token = getattr(self._execution_context, "claim_token", None)
        if context_job == job_id and context_token and hasattr(r, "eval"):
            saved = r.eval(
                """
                if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
                local current = redis.call('GET', KEYS[3])
                if current then
                  local ok, job = pcall(cjson.decode, current)
                  if ok and job['status'] == 'failed' and type(job['failure']) == 'table'
                      and job['failure']['code'] == 'job_cancelled' then
                    return 0
                  end
                end
                redis.call('SET', KEYS[2], ARGV[2], 'EX', ARGV[3])
                return 1
                """,
                3, self._execution_key(job_id), key, f"{self._JOB_PREFIX}{job_id}",
                context_token, payload, int(retention_s),
            )
            if not saved:
                raise ClaimOwnershipLost(f"claim ownership lost for {job_id}")
            return
        if context_job == job_id and context_token and r.get(self._execution_key(job_id)) != context_token:
            raise ClaimOwnershipLost(f"claim ownership lost for {job_id}")
        r.set(key, payload, ex=int(retention_s))

    def load_result(self, job_id: str) -> Optional[dict]:
        data = self._r().get(f"{self._RESULT_PREFIX}{job_id}")
        if not data:
            return None
        try:
            value = json.loads(data)
        except (TypeError, ValueError):
            # A corrupt artifact must not be presented as a valid answer.
            return None
        return value if isinstance(value, dict) else None

    def lanes(self) -> dict:
        r = self._r()
        return {
            "interactive": r.llen(self._INTERACTIVE),
            "heavy": r.llen(self._HEAVY),
            "active_interactive": r.llen(self._ACTIVE_INTERACTIVE),
            "active_heavy": r.llen(self._ACTIVE_HEAVY),
            "quarantined": r.scard(self._QUARANTINE_SET) if hasattr(r, "scard") else 0,
            "targeted": int(r.hlen(self._TARGET_OWNER)) if hasattr(r, "hlen") else 0,
        }

    def status_counts(self, stale_after_s: float = 900.0) -> dict:
        """Count persisted states and active claims for operational health.

        This is a read-only diagnostic scan. A claim is stale only when its persisted
        job timestamp exceeds the configured observation window; health never requeues
        or deletes it automatically.
        """
        now = datetime.now(timezone.utc)
        counts = {status.value: 0 for status in JobStatus}
        stale = 0
        r = self._r()
        for key in r.scan_iter(f"{self._JOB_PREFIX}*") if hasattr(r, "scan_iter") else []:
            data = r.get(key)
            job = self._decode_job(data) if data else None
            if job is None:
                continue
            counts[job.status.value] += 1
            if job.status == JobStatus.running:
                age = (now - job.updated_at).total_seconds()
                if age >= float(stale_after_s):
                    stale += 1
        lanes = self.lanes()
        counts.update({"claimed": lanes["active_interactive"] + lanes["active_heavy"],
                       "stale_claims": stale, "quarantined": lanes["quarantined"]})
        return counts

    @property
    def processed(self) -> int:
        v = self._r().get(self._PROCESSED_KEY)
        return int(v) if v else 0

    @processed.setter
    def processed(self, value: int) -> None:
        self._r().set(self._PROCESSED_KEY, value)


# --- the ingest lane -------------------------------------------------------------------------
# Upload jobs have a real consumer: one worker thread (app/uploads/worker.py) claims them in order,
# so only one file at a time competes for the GPU. A claimed job moves to an active list until it
# finishes, so a restart re-runs it. The sheet writes are idempotent (deterministic point ids).
class RedisIngestLane:
    _LANE = "alis:jobs:ingest"
    _ACTIVE = "alis:jobs:ingest:active"

    def __init__(self, queue: RedisJobQueue):
        self.queue = queue

    def enqueue(self, job: Job) -> None:
        job.status = JobStatus.queued
        self.queue.update(job)
        self.queue._r().rpush(self._LANE, job.job_id)

    def claim(self) -> Optional[str]:
        return self.queue._r().lmove(self._LANE, self._ACTIVE, "LEFT", "RIGHT")

    def requeue(self, job_id: str) -> None:
        r = self.queue._r()
        r.lrem(self._ACTIVE, 1, job_id)
        r.lpush(self._LANE, job_id)

    # --- poison-job cap: a durable per-job attempt counter so a run that keeps ending non-terminal (e.g. the
    # execution fence lapsing under a chronic Redis stall) is bounded instead of re-queued and re-run forever. ---
    _ATTEMPTS = "alis:jobs:ingest:attempts"
    _QUARANTINE = "alis:jobs:ingest:quarantined"

    def bump_attempts(self, job_id: str) -> int:
        """Increment and return this upload job's recovery-attempt count (durable across restarts)."""
        return int(self.queue._r().hincrby(self._ATTEMPTS, job_id, 1))

    def clear_attempts(self, job_id: str) -> None:
        self.queue._r().hdel(self._ATTEMPTS, job_id)

    def quarantine(self, job_id: str) -> None:
        """Give up on a job: remove it from the lane entirely and record it, so it is never re-run."""
        r = self.queue._r()
        r.lrem(self._ACTIVE, 0, job_id)
        r.lrem(self._LANE, 0, job_id)
        r.hdel(self._ATTEMPTS, job_id)
        r.sadd(self._QUARANTINE, job_id)

    def done(self, job_id: str) -> None:
        r = self.queue._r()
        r.lrem(self._ACTIVE, 1, job_id)
        r.hdel(self._ATTEMPTS, job_id)

    def recover(self) -> int:
        """Put jobs a previous process had claimed back at the head of the lane."""
        n = 0
        while self.queue._r().lmove(self._ACTIVE, self._LANE, "RIGHT", "LEFT"):
            n += 1
        return n

    def depth(self) -> int:
        r = self.queue._r()
        return r.llen(self._LANE) + r.llen(self._ACTIVE)


class MemoryIngestLane:
    def __init__(self, queue=None):
        self._lane: deque[str] = deque()
        self._active = 0
        self._attempts: dict[str, int] = {}
        self._quarantined: set[str] = set()

    def enqueue(self, job: Job) -> None:
        job.status = JobStatus.queued
        self._lane.append(job.job_id)

    def claim(self) -> Optional[str]:
        if not self._lane:
            return None
        self._active += 1
        return self._lane.popleft()

    def done(self, job_id: str) -> None:
        self._active = max(0, self._active - 1)
        self._attempts.pop(job_id, None)

    def requeue(self, job_id: str) -> None:
        self._active = max(0, self._active - 1)
        self._lane.appendleft(job_id)

    def bump_attempts(self, job_id: str) -> int:
        self._attempts[job_id] = self._attempts.get(job_id, 0) + 1
        return self._attempts[job_id]

    def clear_attempts(self, job_id: str) -> None:
        self._attempts.pop(job_id, None)

    def quarantine(self, job_id: str) -> None:
        self._active = max(0, self._active - 1)
        try:
            self._lane.remove(job_id)
        except ValueError:
            pass
        self._attempts.pop(job_id, None)
        self._quarantined.add(job_id)

    def recover(self) -> int:
        return 0

    def depth(self) -> int:
        return len(self._lane) + self._active


def make_ingest_lane(queue) -> RedisIngestLane | MemoryIngestLane:
    return RedisIngestLane(queue) if isinstance(queue, RedisJobQueue) else MemoryIngestLane()


# --- queue seam (kind "queue") ----------------------------------------------------------------
# Migrated onto the common register/make convention (app/plugins). Same names, same semantics.
@register("queue", "redis")
def _build_redis_queue(cfg: dict) -> "RedisJobQueue":
    return RedisJobQueue(cfg["queue_url"], cfg.get("interactive_burst", 4),
                         cfg.get("queue_claim_max_attempts", 3))


@register("queue", "memory")
def _build_memory_queue(cfg: dict) -> "InMemoryJobQueue":
    return InMemoryJobQueue(cfg.get("interactive_burst", 4))


def make_queue(cfg: dict) -> InMemoryJobQueue | RedisJobQueue:
    """Factory: returns InMemoryJobQueue (default) or RedisJobQueue from config."""
    backend = cfg.get("queue_backend", "memory")
    return make("queue", backend, cfg, default="memory")
