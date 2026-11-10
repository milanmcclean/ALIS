#!/usr/bin/env python3
"""Cross-process resolution must check the recorded owner's heartbeat atomically.

Two RedisJobQueue instances act as two processes with distinct owner identities on a
disposable, password-protected Redis. Heartbeat expiry is real (millisecond TTLs). A hook
runs immediately before the resolver's resolution script so that a heartbeat renewal lands
between any preliminary liveness check and the state transition. Never touches production.
"""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import redis as redislib  # noqa: E402

from quality.ephemeral import (  # noqa: E402
    IsolationError,
    PrerequisiteMissing,
    refuse_inherited_live_urls,
    skip_or_fail,
    start_redis,
)
from quality.jobs import make_job  # noqa: E402
from schemas.jobs import JobStatus  # noqa: E402
from app.orchestrator.queue import ClaimOwnershipLost, RedisJobQueue  # noqa: E402
from app.orchestrator.targeted import TARGETED_DISPATCH  # noqa: E402

FAILED: list[str] = []
RESOLVE_SIG = "redis.call('HDEL', KEYS[7], ARGV[1])"


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f": {detail}" if detail else ""), flush=True)
    if not ok:
        FAILED.append(label)


class HookedClient:
    """A real Redis client with two injection points: a callback run just before the
    resolution script executes, and a window in which heartbeat writes stall (fail)."""

    def __init__(self, real):
        object.__setattr__(self, "_real", real)
        object.__setattr__(self, "before_resolve", None)
        object.__setattr__(self, "heartbeat_stall_until", 0.0)

    def __getattr__(self, name):
        attr = getattr(self._real, name)
        if not callable(attr):
            return attr

        def call(*a, **k):
            if name == "eval" and a and RESOLVE_SIG in a[0] and self.before_resolve is not None:
                hook = self.before_resolve
                object.__setattr__(self, "before_resolve", None)
                hook()
            if (name == "set" and a and str(a[0]).startswith("alis:queue:process:")
                    and time.monotonic() < self.heartbeat_stall_until):
                raise redislib.TimeoutError("injected heartbeat stall")
            return attr(*a, **k)
        return call


def process(url: str) -> RedisJobQueue:
    q = RedisJobQueue(url)
    q._r()
    q._client = HookedClient(q._client)
    return q


def targeted(job_id: str):
    job = make_job(job_id, instruction="heartbeat race")
    job.input.parameters["alis_provenance"] = {"via": "POST /jobs", "dispatch": TARGETED_DISPATCH}
    return job


def record(r, job_id: str) -> dict:
    raw = r.get(f"alis:job:{job_id}")
    return json.loads(raw) if raw else {}


def registered(r, job_id: str) -> bool:
    return bool(r.hexists("alis:queue:http:owner", job_id))


def expire_heartbeat(owner: RedisJobQueue, obs) -> None:
    """Let the owner's heartbeat genuinely expire by TTL (no DEL)."""
    obs.set(f"alis:queue:process:{owner.owner_id}", "1", px=150)
    time.sleep(0.25)
    assert not obs.exists(f"alis:queue:process:{owner.owner_id}")


def main() -> int:
    try:
        refuse_inherited_live_urls()
        redis = start_redis()
    except (PrerequisiteMissing, IsolationError) as exc:
        skip_or_fail(exc)
        return 0
    obs = redislib.from_url(redis.url, decode_responses=True)
    print(f"disposable Redis: {redis.host}:{redis.port}")
    try:
        owner = process(redis.url)       # process A: accepted the jobs
        other = process(redis.url)       # process B: a live peer running reconciliation
        owner.heartbeat()

        # 1. Heartbeat expires, is observed absent, then returns before resolution.
        owner.enqueue(targeted("renewed-submitted"))
        expire_heartbeat(owner, obs)
        other._client.before_resolve = owner.heartbeat
        outcome = other.reconcile_targeted(frozenset())
        rec = record(obs, "renewed-submitted")
        check("1. a heartbeat renewed between the liveness check and resolution prevents it",
              rec.get("status") == "queued" and registered(obs, "renewed-submitted") and outcome["resolved"] == 0,
              f"{outcome} status={rec.get('status')} code={(rec.get('failure') or {}).get('code')}")

        # 2. Submitted job whose owner heartbeat is alive: direct resolution fails closed.
        owner.heartbeat()
        owner.enqueue(targeted("alive-submitted"))
        result = other.resolve_targeted("alive-submitted", reason="restart", expected_owner=owner.owner_id)
        check("2. a submitted job of a live owner cannot be resolved by another process",
              result not in ("resolved", "cleaned") and record(obs, "alive-submitted").get("status") == "queued"
              and registered(obs, "alive-submitted"), result)

        # 3. Claimed but unfenced job: renewed heartbeat, and alive heartbeat.
        owner.enqueue(targeted("claimed-unfenced"))
        owner.claim_targeted("claimed-unfenced")
        expire_heartbeat(owner, obs)
        other._client.before_resolve = owner.heartbeat
        other.reconcile_targeted(frozenset())
        rec = record(obs, "claimed-unfenced")
        check("3a. a claimed, unfenced job whose heartbeat returns before resolution is untouched",
              rec.get("status") == "running" and registered(obs, "claimed-unfenced"), str(rec.get("failure")))
        result = other.resolve_targeted("claimed-unfenced", reason="restart", expected_owner=owner.owner_id)
        check("3b. ...and direct resolution while the heartbeat is alive fails closed",
              result not in ("resolved", "cleaned") and record(obs, "claimed-unfenced").get("status") == "running", result)
        check("3c. the owner can still start and finish that job",
              owner.begin_targeted_execution("claimed-unfenced") == "started")
        done = owner.get("claimed-unfenced")
        done.status = JobStatus.completed
        done.output_ref = "result://claimed-unfenced"
        owner.complete_execution(done, {"output": "ok"}, 60)
        owner.ack("claimed-unfenced")
        check("3d. ...and its completion stands", record(obs, "claimed-unfenced").get("status") == "completed")

        # 4. Concurrent worker completion and cross-process reconciliation, owner truly expired
        #    and fence lapsed: exactly one outcome, never contradictory. Then with a live owner.
        contradictions, outcomes = 0, {"completed": 0, "failed": 0}
        for trial in range(30):
            jid = f"race-{trial}"
            owner.enqueue(targeted(jid))
            owner.claim_targeted(jid)
            ready, go = threading.Barrier(2), threading.Barrier(2)
            result_box: dict = {}

            def finisher(job_id=jid):
                assert owner.begin_targeted_execution(job_id) == "started"
                ready.wait(5)
                go.wait(5)
                job = owner.get(job_id)
                job.status = JobStatus.completed
                job.output_ref = f"result://{job_id}"
                try:
                    owner.complete_execution(job, {"output": job_id}, 60)
                    result_box["complete"] = "ok"
                except ClaimOwnershipLost:
                    result_box["complete"] = "refused"
            t = threading.Thread(target=finisher)
            t.start()
            ready.wait(5)
            obs.delete(f"alis:queue:execution:{jid}", f"alis:queue:claim:{jid}")   # long stall: fence lapsed
            expire_heartbeat(owner, obs)
            go.wait(5)
            result_box["resolve"] = other.resolve_targeted(jid, reason="restart", expected_owner=owner.owner_id)
            t.join(10)
            rec = record(obs, jid)
            has_result = obs.exists(f"alis:result:{jid}") == 1
            status = rec.get("status")
            ok = (status == "completed" and has_result) or (status == "failed" and not has_result)
            contradictions += not ok or registered(obs, jid)
            outcomes[status] = outcomes.get(status, 0) + 1
        check("4a. completion racing cross-process resolution never yields a contradictory state (30 trials)",
              contradictions == 0, f"outcomes={outcomes} contradictions={contradictions}")
        owner.heartbeat()
        owner.enqueue(targeted("race-live"))
        owner.claim_targeted("race-live")
        assert owner.begin_targeted_execution("race-live") == "started"
        obs.delete("alis:queue:execution:race-live", "alis:queue:claim:race-live")
        result = other.resolve_targeted("race-live", reason="restart", expected_owner=owner.owner_id)
        job = owner.get("race-live")
        job.status = JobStatus.completed
        job.output_ref = "result://race-live"
        owner.complete_execution(job, {"output": "live"}, 60)
        check("4b. with the owner alive, resolution refuses and the owner's completion stands",
              result not in ("resolved", "cleaned") and record(obs, "race-live").get("status") == "completed"
              and obs.exists("alis:result:race-live") == 1, result)

        # 5. Two live processes; the owner's heartbeat writes stall past the TTL.
        owner._PROCESS_TTL_S = 1
        owner.heartbeat()
        owner.enqueue(targeted("stall-exec"))
        owner.claim_targeted("stall-exec")
        assert owner.begin_targeted_execution("stall-exec") == "started"   # fenced, 15 s
        owner._client.heartbeat_stall_until = time.monotonic() + 1.6
        stop = threading.Event()

        def beat():
            while not stop.wait(0.2):
                try:
                    owner.heartbeat()
                except redislib.RedisError:
                    pass
        beater = threading.Thread(target=beat, daemon=True)
        beater.start()
        time.sleep(1.2)
        absent = not obs.exists(f"alis:queue:process:{owner.owner_id}")
        other.reconcile_targeted(frozenset())
        fenced_kept = record(obs, "stall-exec").get("status") == "running"
        time.sleep(0.8)          # the stall ends; the beater renews the heartbeat
        renewed = bool(obs.exists(f"alis:queue:process:{owner.owner_id}"))
        owner.enqueue(targeted("after-stall"))
        other._client.before_resolve = None
        other.reconcile_targeted(frozenset())
        stop.set()
        beater.join(2)
        check("5a. during the stall the owner's heartbeat really lapsed", absent)
        check("5b. a fenced execution of the stalled owner is never resolved", fenced_kept)
        check("5c. once the heartbeat is renewed, no further job of that owner is resolved",
              renewed and record(obs, "after-stall").get("status") == "queued" and registered(obs, "after-stall"))
        job = owner.get("stall-exec")
        job.status = JobStatus.completed
        job.output_ref = "result://stall-exec"
        owner.complete_execution(job, {"output": "after stall"}, 60)
        check("5d. the owner completes its fenced job after the stall",
              record(obs, "stall-exec").get("status") == "completed")
        owner._PROCESS_TTL_S = RedisJobQueue._PROCESS_TTL_S
        owner.heartbeat()

        # 6. Truly expired owner, no heartbeat, no valid fence: genuinely abandoned work recovers.
        dead = process(redis.url)
        dead.heartbeat()
        dead.enqueue(targeted("dead-submitted"))
        dead.enqueue(targeted("dead-claimed"))
        dead.claim_targeted("dead-claimed")
        dead.enqueue(targeted("dead-executing"))
        dead.claim_targeted("dead-executing")
        assert dead.begin_targeted_execution("dead-executing") == "started"
        dead.enqueue(targeted("dead-with-result"))
        dead.claim_targeted("dead-with-result")
        assert dead.begin_targeted_execution("dead-with-result") == "started"
        obs.set("alis:result:dead-with-result", json.dumps({"output": "kept", "requires_human_review": False}), ex=60)
        for jid in ("dead-executing", "dead-with-result"):
            obs.delete(f"alis:queue:execution:{jid}", f"alis:queue:claim:{jid}")   # fence expired
        expire_heartbeat(dead, obs)
        other.reconcile_targeted(frozenset())
        codes = {jid: ((record(obs, jid).get("failure") or {}).get("code"), record(obs, jid).get("status"))
                 for jid in ("dead-submitted", "dead-claimed", "dead-executing", "dead-with-result")}
        check("6. a genuinely dead owner's unfenced work is recovered truthfully",
              codes == {"dead-submitted": ("interrupted_before_start", "failed"),
                        "dead-claimed": ("interrupted_before_start", "failed"),
                        "dead-executing": ("interrupted_by_restart", "failed"),
                        "dead-with-result": (None, "completed")}
              and not any(registered(obs, j) for j in codes), str(codes))

        # 7. Cancellation and terminal states.
        gone = process(redis.url)
        gone.heartbeat()
        gone.enqueue(targeted("cancel-dead"))
        gone.claim_targeted("cancel-dead")
        gone.flag_cancel("cancel-dead")
        owner.enqueue(targeted("cancel-alive"))
        owner.claim_targeted("cancel-alive")
        owner.flag_cancel("cancel-alive")
        terminal = targeted("terminal-left")
        gone.enqueue(terminal)
        terminal_live = targeted("terminal-live")
        owner.enqueue(terminal_live)
        for jid in ("terminal-left", "terminal-live"):
            job = owner.get(jid)
            job.status = JobStatus.completed
            obs.set(f"alis:job:{jid}", job.model_dump_json())
        before_left, before_live = obs.get("alis:job:terminal-left"), obs.get("alis:job:terminal-live")
        expire_heartbeat(gone, obs)
        other.reconcile_targeted(frozenset())
        rec = record(obs, "cancel-dead")
        check("7a. a dead owner's cancelled job becomes job_cancelled, not retryable",
              (rec.get("failure") or {}).get("code") == "job_cancelled" and rec["failure"]["retryable"] is False)
        rec = record(obs, "cancel-alive")
        check("7b. a live owner's cancelled job is left to its owner, flag intact",
              rec.get("status") == "running" and rec.get("cancel_requested") is True and registered(obs, "cancel-alive"))
        check("7c. a dead owner's terminal job is only cleaned up, its record unchanged",
              obs.get("alis:job:terminal-left") == before_left and not registered(obs, "terminal-left"))
        check("7d. a live owner's terminal job is not touched by another process",
              obs.get("alis:job:terminal-live") == before_live and registered(obs, "terminal-live"))

        # 8. The resolver cannot substitute another heartbeat key for the recorded owner's.
        owner.heartbeat()
        owner.enqueue(targeted("substitute"))
        raw = obs.get("alis:job:substitute")
        keys = ["alis:job:substitute", other._INTERACTIVE, other._HEAVY, other._ACTIVE_INTERACTIVE,
                other._ACTIVE_HEAVY, other._TARGET_OWNER, other._TARGET_PHASE,
                other._execution_key("substitute"), other._claim_key("substitute"),
                "alis:queue:process:not-the-owner"]
        forged = json.loads(raw)
        forged["status"] = "failed"
        # The same call shape resolve_targeted() uses, but with a heartbeat key that is not the
        # recorded owner's. Both when that forged key is absent and when it exists.
        verdicts = []
        for forged_key in ("alis:queue:process:not-the-owner", f"alis:queue:process:{other.owner_id}"):
            other.heartbeat()                        # the resolver's own heartbeat exists
            keys[9] = forged_key
            verdicts.append(int(obs.eval(other._RESOLVE_TARGETED_LUA, len(keys), *keys, "substitute", raw,
                                         json.dumps(forged), owner.owner_id, "", other.owner_id,
                                         other._PROCESS_PREFIX)))
        check("8. a substituted heartbeat key is rejected; the recorded owner decides",
              all(v == -8 for v in verdicts) and record(obs, "substitute").get("status") == "queued"
              and registered(obs, "substitute"), f"script returned {verdicts}")

        # 9. Same-owner reconciliation is unchanged: a process resolves its own abandoned job.
        owner.enqueue(targeted("own-abandoned"))
        owner.reconcile_targeted(frozenset())
        check("9. a live process still resolves its own abandoned job",
              (record(obs, "own-abandoned").get("failure") or {}).get("code") == "dispatch_unavailable"
              and not registered(obs, "own-abandoned"))

        # 10. Historical, unmarked work is never in the registry and never touched.
        hist = make_job("hist-queued", instruction="historical")
        owner.enqueue(hist)
        before = obs.get("alis:job:hist-queued")
        other.reconcile_targeted(frozenset())
        owner.reconcile_targeted(frozenset())
        check("10. historical unmarked work is untouched by cross- and same-process reconciliation",
              obs.get("alis:job:hist-queued") == before and not registered(obs, "hist-queued"))
    except Exception as exc:  # noqa: BLE001 — an unexpected exception is a failed check
        import traceback
        traceback.print_exc()
        check("suite ran to completion", False, f"{type(exc).__name__}: {exc}")
    finally:
        redis.stop()

    if FAILED:
        print(f"\n[FAIL] {len(FAILED)} heartbeat reconciliation check(s) failed")
        return 1
    print("\n[PASS] cross-process reconciliation checks the owner heartbeat atomically")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
