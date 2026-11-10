#!/usr/bin/env python3
"""Targeted HTTP dispatch failure handling through the real worker and the real run_job.

Uses app.server.main's real submit_job, _run_background, reconciler, and Orchestrator.run_job
on disposable Redis. Only the task agent is replaced (no model call). Faults are injected at
the Redis client boundary as connection errors, which is how an outage reaches the code.
Process crashes, restarts, and real lease/fence expiry are covered by
test_execution_lifecycle.py.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("ALIS_CONFIG_PATH", str(ROOT / "config/config.local.yaml"))
os.environ.setdefault("ALIS_IGNORE_DEPLOY_OVERLAY", "1")
os.environ.setdefault("ALIS_ORCH_TOKEN", "targeted-dispatch-test-token-0123456789")

import redis as redislib  # noqa: E402

from quality.ephemeral import (  # noqa: E402
    IsolationError,
    PrerequisiteMissing,
    refuse_inherited_live_urls,
    skip_or_fail,
    start_redis,
)
from quality.jobs import make_job  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from schemas.jobs import JobStatus  # noqa: E402
from app.agents.tasks.base import TaskResult  # noqa: E402
from app.orchestrator.orchestrator import Orchestrator  # noqa: E402
from app.orchestrator.queue import RedisJobQueue  # noqa: E402
from app.orchestrator.targeted import TargetedLifecycle  # noqa: E402
import app.server.main as server  # noqa: E402


FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
    else:
        FAILED.append(label)
        print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


class Faults:
    outage_until = 0.0
    eval_hooks: list = []
    before: dict = {}   # method name -> callable run once, just before that Redis call


class FaultyClient:
    """Delegates to a real Redis client; raises ConnectionError while an outage is active."""

    def __init__(self, real):
        object.__setattr__(self, "_real", real)

    def __getattr__(self, name):
        attr = getattr(self._real, name)
        if not callable(attr):
            return attr

        def call(*args, **kwargs):
            if time.monotonic() < Faults.outage_until:
                raise redislib.ConnectionError(f"injected outage ({name})")
            if name in Faults.before:
                Faults.before.pop(name)()
            if name == "eval":
                for hook in list(Faults.eval_hooks):
                    outcome = hook(args, kwargs, attr)
                    if outcome is not None:
                        return outcome
            return attr(*args, **kwargs)
        return call


EXECUTIONS: dict[str, int] = {}
OBS = None  # a direct client for observations, never subject to injected faults
RELEASE = threading.Event()


class StubAgent:
    name = "stub"
    uses_model = False

    def handle(self, job):
        EXECUTIONS[job.job_id] = EXECUTIONS.get(job.job_id, 0) + 1
        mode = (job.input.instruction or "").split()[-1]
        if mode == "explode":
            raise RuntimeError("agent failure")
        if mode == "wait":
            RELEASE.wait(10)
        return TaskResult(application=str(job.application), output={"ok": job.job_id},
                          requires_human_review=False, provenance_summary="stub")


def record(q: RedisJobQueue, job_id: str) -> dict:
    raw = OBS.get(f"{q._JOB_PREFIX}{job_id}")
    return json.loads(raw) if raw else {}


def code(q, job_id) -> str | None:
    return (record(q, job_id).get("failure") or {}).get("code")


def leftovers(q: RedisJobQueue, job_id: str) -> list[str]:
    r = OBS
    found = [k for k in (q._INTERACTIVE, q._HEAVY, q._ACTIVE_INTERACTIVE, q._ACTIVE_HEAVY)
             if r.lpos(k, job_id) is not None]
    if r.hexists(q._TARGET_OWNER, job_id):
        found.append("owner")
    if r.exists(q._execution_key(job_id)) or r.exists(q._claim_key(job_id)):
        found.append("fence")
    return found


def wait_terminal(q, job_id, timeout=15.0) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        rec = record(q, job_id)
        if rec.get("status") in ("completed", "needs_review", "failed") and not leftovers(q, job_id):
            return rec
        time.sleep(0.05)
    return record(q, job_id)


def submit(job_id: str, mode: str = "quick", tier=ModelTier.everyday):
    return server.submit_job(make_job(job_id, instruction=f"probe {mode}", tier=tier))


def main() -> int:
    try:
        refuse_inherited_live_urls()
        redis = start_redis()
    except (PrerequisiteMissing, IsolationError) as exc:
        skip_or_fail(exc)
        return 0

    global OBS
    OBS = redislib.from_url(redis.url, decode_responses=True)
    q = RedisJobQueue(redis.url)
    q._r()
    q._client = FaultyClient(q._client)
    orch = Orchestrator(dict(server.cfg, queue_backend="redis"), queue=q,
                        resolve=lambda *a, **k: StubAgent())
    lifecycle = TargetedLifecycle(q, reconcile_interval_s=0.2, heartbeat_interval_s=0.5)
    server._orch = orch
    server._targeted = lifecycle
    server.cfg = dict(server.cfg, queue_runner_poll_s=0.05, queue_runner_enabled=False)
    server._jobs = {}
    lifecycle.start()
    print(f"disposable Redis: {redis.url}")
    print("inference: none")
    r = OBS

    try:
        # Historical entries that must never be touched.
        q.enqueue(make_job("hist-interactive", instruction="historical"))
        q.enqueue(make_job("hist-heavy", tier=ModelTier.heavy, instruction="historical"))
        hist_before = (list(r.lrange(q._INTERACTIVE, 0, -1)), list(r.lrange(q._HEAVY, 0, -1)),
                       r.get(f"{q._JOB_PREFIX}hist-interactive"), r.get(f"{q._JOB_PREFIX}hist-heavy"))

        submit("ok-1")
        rec = wait_terminal(q, "ok-1")
        check("a submitted job completes through the real worker and run_job",
              rec.get("status") == "completed" and EXECUTIONS.get("ok-1") == 1 and q.load_result("ok-1") is not None)
        check("completion leaves no queue, ownership, or fence entries", leftovers(q, "ok-1") == [])

        submit("heavy-1", tier=ModelTier.heavy)
        check("a heavy-tier targeted job completes", wait_terminal(q, "heavy-1").get("status") == "completed")

        submit("boom", "explode")
        rec = wait_terminal(q, "boom")
        check("an agent failure is persisted as that failure, not as an interruption",
              rec.get("status") == "failed" and code(q, "boom") == "internal_execution_failure" and
              leftovers(q, "boom") == [], str(rec.get("failure")))

        # One Redis error while claiming: the same ID is retried and completes.
        fired = {"n": 0}

        def blip_claim(args, kwargs, real):
            if "'submitted'" in args[0] and "HSET', KEYS[6]" in args[0] and fired["n"] == 0:
                fired["n"] += 1
                raise redislib.ConnectionError("injected blip before the claim")
            return None
        Faults.eval_hooks = [blip_claim]
        submit("blip-claim")
        rec = wait_terminal(q, "blip-claim")
        Faults.eval_hooks = []
        check("a Redis error during the claim is retried for the same job only",
              fired["n"] == 1 and rec.get("status") == "completed" and EXECUTIONS.get("blip-claim") == 1)

        # The claim committed but its reply was lost: retrying must not run anything twice.
        fired = {"n": 0}

        def lost_claim_reply(args, kwargs, real):
            if "'submitted'" in args[0] and "HSET', KEYS[6]" in args[0] and fired["n"] == 0:
                fired["n"] += 1
                real(*args, **kwargs)
                raise redislib.ConnectionError("injected lost reply after the claim")
            return None
        Faults.eval_hooks = [lost_claim_reply]
        submit("lost-claim")
        rec = wait_terminal(q, "lost-claim")
        Faults.eval_hooks = []
        check("a lost claim reply ends truthfully as not run",
              rec.get("status") == "failed" and code(q, "lost-claim") == "dispatch_unavailable" and
              EXECUTIONS.get("lost-claim", 0) == 0 and leftovers(q, "lost-claim") == [], str(rec.get("failure")))

        # A Redis outage longer than the dispatch window: resolved by this process, no restart.
        real_submit = orch.accept

        def accept_then_outage(job):
            created = real_submit(job)
            if job.job_id == "outage":
                Faults.outage_until = time.monotonic() + 4.0
            return created
        orch.accept = accept_then_outage
        submit("outage")
        orch.accept = real_submit
        mid = record(q, "outage").get("status")
        rec = wait_terminal(q, "outage", timeout=20)
        check("a job whose dispatch window ends inside an outage is not left queued",
              mid == "queued" and rec.get("status") == "failed" and code(q, "outage") == "dispatch_unavailable" and
              EXECUTIONS.get("outage", 0) == 0 and leftovers(q, "outage") == [], str(rec.get("failure")))

        # Completion committed but its reply was lost: the result stands and nothing re-runs.
        fired = {"n": 0}

        def lost_completion_reply(args, kwargs, real):
            if "redis.call('SET', KEYS[2], ARGV[4], 'EX', ARGV[5])" in args[0] and fired["n"] == 0:
                fired["n"] += 1
                real(*args, **kwargs)
                raise redislib.ConnectionError("injected lost reply after completion")
            return None
        Faults.eval_hooks = [lost_completion_reply]
        submit("lost-complete")
        rec = wait_terminal(q, "lost-complete")
        Faults.eval_hooks = []
        check("a lost completion reply keeps the completed result",
              fired["n"] == 1 and rec.get("status") == "completed" and q.load_result("lost-complete") is not None
              and EXECUTIONS.get("lost-complete") == 1)
        check("the worker knows its retried completion succeeded (health reports it completed)",
              server._jobs["lost-complete"].status == JobStatus.completed, str(orch.last_job))

        # Completion cannot be written at all for a while: never reported completed without a result.
        fired = {"n": 0}

        def failing_completion(args, kwargs, real):
            if "redis.call('SET', KEYS[2], ARGV[4], 'EX', ARGV[5])" in args[0] and fired["n"] < 50:
                fired["n"] += 1
                raise redislib.ConnectionError("injected completion outage")
            return None
        Faults.eval_hooks = [failing_completion]
        submit("no-complete")
        rec = wait_terminal(q, "no-complete", timeout=30)
        Faults.eval_hooks = []
        check("a result that could not be saved is reported as such, never as completed",
              rec.get("status") == "failed" and code(q, "no-complete") == "result_persistence_unavailable" and
              q.load_result("no-complete") is None and leftovers(q, "no-complete") == [], str(rec.get("failure")))

        # Cancellation after the claim but before the fence: authoritative, nothing runs.
        real_authorize = server.authorize_claimed_job
        gate = threading.Event()

        def slow_authorize(job, cfg_, *, via):
            if job.job_id == "cancel-before-start":
                gate.set()
                time.sleep(0.5)
            return real_authorize(job, cfg_, via=via)
        server.authorize_claimed_job = slow_authorize
        submit("cancel-before-start")
        gate.wait(5)
        answer = orch.request_cancel("cancel-before-start")
        rec = wait_terminal(q, "cancel-before-start")
        server.authorize_claimed_job = real_authorize
        check("a cancellation between claim and start is authoritative",
              answer.get("state") == "requested" and rec.get("status") == "failed" and
              code(q, "cancel-before-start") == "job_cancelled" and
              EXECUTIONS.get("cancel-before-start", 0) == 0, str(rec.get("failure")))

        # Cancellation while executing: completion may win, and the request is kept.
        RELEASE.clear()
        submit("cancel-running", "wait")
        end = time.monotonic() + 5
        while EXECUTIONS.get("cancel-running", 0) == 0 and time.monotonic() < end:
            time.sleep(0.05)
        answer = orch.request_cancel("cancel-running")
        RELEASE.set()
        rec = wait_terminal(q, "cancel-running")
        check("a cancellation during execution is recorded and completion may win",
              answer.get("state") == "requested" and rec.get("status") == "completed" and
              rec.get("cancel_requested") is True)

        # Authorization refused at the execution boundary: rejected, never run.
        def refuse(job, cfg_, *, via):
            from app.orchestrator.orchestrator import _StructuredFailure, _failure
            from schemas.jobs import FailureCategory
            raise _StructuredFailure(_failure(FailureCategory.request_rejected, "capability_on_hold",
                                              "This capability is currently unavailable.", False))
        server.authorize_claimed_job = refuse
        submit("refused")
        rec = wait_terminal(q, "refused")
        server.authorize_claimed_job = real_authorize
        check("a job refused at the execution boundary is rejected and never runs",
              code(q, "refused") == "capability_on_hold" and EXECUTIONS.get("refused", 0) == 0 and
              leftovers(q, "refused") == [])

        from fastapi import HTTPException

        # A duplicate POST while the first is still queued is idempotent: one dispatch, one run.
        real_claim = q.claim_targeted
        held = threading.Event()

        def slow_claim(job_id):
            if job_id == "dup-queued" and not held.is_set():
                held.set()
                time.sleep(0.6)
            return real_claim(job_id)
        q.claim_targeted = slow_claim
        submit("dup-queued")
        held.wait(5)
        answer = submit("dup-queued")
        rec = wait_terminal(q, "dup-queued")
        q.claim_targeted = real_claim
        check("a duplicate of a queued submission is accepted once and runs once",
              answer == {"job_id": "dup-queued"} and rec.get("status") == "completed" and
              EXECUTIONS.get("dup-queued") == 1)

        # A duplicate POST of a running job is a conflict; the running job is unaffected.
        RELEASE.clear()
        submit("dup", "wait")
        end = time.monotonic() + 5
        while EXECUTIONS.get("dup", 0) == 0 and time.monotonic() < end:
            time.sleep(0.05)
        try:
            submit("dup", "wait")
            conflict = False
        except HTTPException as exc:
            conflict = exc.status_code == 409
        RELEASE.set()
        rec = wait_terminal(q, "dup")
        check("a duplicate of a running job is a conflict and the job runs once",
              conflict and rec.get("status") == "completed" and EXECUTIONS.get("dup") == 1)

        # A historical queued ID resubmitted with identical content is refused, not run.
        try:
            server.submit_job(make_job("hist-interactive", instruction="historical"))
            refused_hist = False
        except HTTPException as exc:
            refused_hist = exc.status_code == 409
        check("a historical job ID cannot be dispatched through the targeted path",
              refused_hist and record(q, "hist-interactive").get("status") == "queued" and
              EXECUTIONS.get("hist-interactive", 0) == 0)

        # A worker that stops unexpectedly after claiming leaves nothing stranded.
        real_dispatch = server._dispatch_targeted

        def crash_after_claim(job_id):
            if job_id == "worker-crash":
                q.claim_targeted(job_id)
                raise RuntimeError("injected worker crash")
            return real_dispatch(job_id)
        server._dispatch_targeted = crash_after_claim
        submit("worker-crash")
        rec = wait_terminal(q, "worker-crash")
        server._dispatch_targeted = real_dispatch
        check("a worker crash after the claim is resolved by this process's reconciler",
              rec.get("status") == "failed" and code(q, "worker-crash") == "dispatch_unavailable" and
              leftovers(q, "worker-crash") == [], str(rec.get("failure")))

        # Shutting down: queued work that has not started is resolved as not run.
        lifecycle.stopping.set()
        submit("during-shutdown")
        rec = wait_terminal(q, "during-shutdown")
        lifecycle.stopping.clear()
        check("work that was not started before shutdown is reported as not run",
              code(q, "during-shutdown") == "interrupted_before_start" and
              EXECUTIONS.get("during-shutdown", 0) == 0)

        # A submission lands between the reconciler reading the registry and checking who owns
        # each job. Ownership is reserved before registration and checked live, so it is safe.
        from schemas.jobs import Job  # noqa: F401
        raced = make_job("raced-in", instruction="probe quick")
        raced.input.parameters["alis_provenance"] = {"via": "POST /jobs", "dispatch": "http-targeted-v1"}

        def land_submission():
            lifecycle.reserve("raced-in")
            q.enqueue(raced)
        lifecycle.stop()                      # only this explicit pass reconciles
        Faults.before["hgetall"] = land_submission
        lifecycle.reconcile_once()
        check("a job registered while the reconciler is reading the registry is not resolved",
              record(q, "raced-in").get("status") == "queued" and code(q, "raced-in") is None,
              str(record(q, "raced-in").get("failure")))
        lifecycle.release("raced-in")
        lifecycle.reconcile_once()
        check("once no worker holds it, the same job is resolved truthfully as not run",
              code(q, "raced-in") == "dispatch_unavailable" and leftovers(q, "raced-in") == [])
        lifecycle.start()

        # Upload lane: a run that ends without a terminal state (its fence lapsed and the result
        # was refused) must be requeued, not dropped as "running" forever.
        from app.orchestrator.queue import RedisIngestLane
        from app.uploads.worker import UploadWorker

        class OwnershipLostOrch:
            def __init__(self, queue, outcome):
                self.queue, self.outcome = queue, outcome

            def run_job(self, job):
                job.status = self.outcome

        lane = RedisIngestLane(q)
        for job_id, outcome, expect in (("upload-lost", JobStatus.running, "requeued"),
                                        ("upload-done", JobStatus.completed, "done")):
            upload = make_job(job_id, application="document_ingest", instruction="probe upload")
            lane.enqueue(upload)
            worker = UploadWorker(server.cfg, OwnershipLostOrch(q, outcome), lane, {})
            worker._recovered = True
            worker._tick()
            requeued = OBS.lpos(lane._LANE, job_id) is not None
            active = OBS.lpos(lane._ACTIVE, job_id) is not None
            check(f"an upload whose run ends {outcome.value} is {expect}",
                  (requeued if expect == "requeued" else not requeued) and not active,
                  f"lane={OBS.lrange(lane._LANE, 0, -1)} active={OBS.lrange(lane._ACTIVE, 0, -1)}")
            OBS.lrem(lane._LANE, 0, job_id)

        hist_after = (list(r.lrange(q._INTERACTIVE, 0, -1)), list(r.lrange(q._HEAVY, 0, -1)),
                      r.get(f"{q._JOB_PREFIX}hist-interactive"), r.get(f"{q._JOB_PREFIX}hist-heavy"))
        check("historical entries, order, and payloads are unchanged", hist_after == hist_before,
              str((hist_before[:2], hist_after[:2])))
        check("no targeted job is left registered", r.hlen(q._TARGET_OWNER) == 0,
              str(r.hgetall(q._TARGET_OWNER)))
    except Exception as exc:  # noqa: BLE001 — an unexpected exception is a failed check, never INCOMPLETE
        import traceback
        traceback.print_exc()
        check("suite ran to completion", False, f"{type(exc).__name__}: {exc}")
    finally:
        lifecycle.stop()
        redis.stop()

    if FAILED:
        print(f"\n[FAIL] {len(FAILED)} targeted recovery check(s) failed")
        return 1
    print("\n[PASS] targeted HTTP dispatch recovery")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
