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
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Optional, Protocol

from schemas.common import ModelTier
from schemas.jobs import Job, JobStatus

from app.plugins import make, register


class JobQueue(Protocol):
    def enqueue(self, job: Job) -> None: ...
    def dequeue(self) -> Optional[Job]: ...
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
        self._interactive_burst = max(1, int(interactive_burst))
        self._interactive_streak = 0
        self._lock = threading.RLock()
        self.processed = 0

    def enqueue(self, job: Job) -> None:
        with self._lock:
            existing = self._jobs.get(job.job_id)
            if existing is not None:
                if existing.status == JobStatus.queued:
                    if submission_fingerprint(existing) == submission_fingerprint(job):
                        return  # idempotent retry of the same immutable submission
                    raise DuplicateJobError(f"job {job.job_id!r} conflicts with the queued submission")
                raise DuplicateJobError(f"job {job.job_id!r} already exists with status {existing.status.value}")
            job.status = JobStatus.queued
            self._jobs[job.job_id] = job
            # A new scheduling epoch starts after the pending lanes drain. Without this reset,
            # the previous epoch's interactive streak could make the first fresh interactive
            # request yield to heavy work that was submitted alongside it.
            if not self._interactive and not self._heavy:
                self._interactive_streak = 0
            lane = self._heavy if job.model_tier == ModelTier.heavy else self._interactive
            lane.append(job.job_id)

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
            return job
        self._interactive_streak = 0
        return None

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
        # A RedisJobQueue is shared by concurrent HTTP workers. Execution-fence
        # context must therefore be per worker, not a mutable queue singleton.
        self._execution_context = threading.local()

    def _r(self):
        if self._client is None:
            import redis
            self._client = redis.from_url(self.url, decode_responses=True)
        return self._client

    def enqueue(self, job: Job) -> None:
        r = self._r()
        lane = self._HEAVY if job.model_tier == ModelTier.heavy else self._INTERACTIVE
        job_key = f"{self._JOB_PREFIX}{job.job_id}"
        fingerprint_key = f"{job_key}:fingerprint"
        fingerprint = submission_fingerprint(job)
        # Direct internal producers are explicitly marked; raw recovered envelopes are not
        # rewritten and therefore fail closed at claim time when provenance is absent.
        job.input.parameters.setdefault("alis_provenance", {"via": "internal",
                                                             "at": datetime.now(timezone.utc).isoformat()})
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
                return 1
                """,
                7, job_key, fingerprint_key, self._INTERACTIVE, self._HEAVY,
                self._ACTIVE_INTERACTIVE, self._ACTIVE_HEAVY, lane,
                job.model_dump_json(), job.job_id, fingerprint, self._INTERACTIVE_STREAK,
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
        if int(reserve) == 1:
            # The streak is scheduler state, not durable job state. Reset it when both pending
            # lanes are empty so a fresh batch cannot inherit history from an earlier drained batch.
            return
        prior = self.get(job.job_id)
        if prior is not None and prior.status == JobStatus.queued:
            prior_fingerprint = r.get(fingerprint_key)
            if prior_fingerprint is None:
                # Legacy records predate the fingerprint key. Derive their identity
                # from immutable fields and pin only that safe metadata for retries.
                prior_fingerprint = submission_fingerprint(prior)
                r.setnx(fingerprint_key, prior_fingerprint)
            if prior_fingerprint == fingerprint:
                return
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
        claim_key = self._execution_key(job.job_id)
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
                local current = redis.call('GET', KEYS[3]) or ''
                if string.find(current, 'job_cancelled', 1, true) then return 0 end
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

    def done(self, job_id: str) -> None:
        self.queue._r().lrem(self._ACTIVE, 1, job_id)

    def requeue(self, job_id: str) -> None:
        r = self.queue._r()
        r.lrem(self._ACTIVE, 1, job_id)
        r.lpush(self._LANE, job_id)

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

    def requeue(self, job_id: str) -> None:
        self._active = max(0, self._active - 1)
        self._lane.appendleft(job_id)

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
