#!/usr/bin/env python3
"""Targeted HTTP dispatch queue contract on disposable Redis.

Never connects to production Redis and never invokes a model. Proves that the targeted
claim, fence, completion, resolution, and reconciliation primitives act only on the job
they are given, preserve every historical queue entry and the fairness state, enforce
process ownership, and stay exclusive under real same-object concurrency.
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

from quality.ephemeral import (  # noqa: E402
    IsolationError,
    PrerequisiteMissing,
    refuse_inherited_live_urls,
    skip_or_fail,
    start_redis,
)
from quality.jobs import make_job  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from schemas.jobs import FailureCategory, JobFailure, JobStatus  # noqa: E402
from app.orchestrator.queue import ClaimOwnershipLost, InMemoryJobQueue, RedisJobQueue  # noqa: E402
from app.orchestrator.targeted import TARGETED_DISPATCH  # noqa: E402


FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
    else:
        FAILED.append(label)
        print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def targeted_job(job_id: str, **kw):
    job = make_job(job_id, **kw)
    job.input.parameters["alis_provenance"] = {"via": "POST /jobs", "dispatch": TARGETED_DISPATCH}
    return job


def seed_terminal(q: RedisJobQueue, job_id: str, status: JobStatus) -> None:
    job = make_job(job_id, status=status)
    q._r().set(f"{q._JOB_PREFIX}{job_id}", job.model_dump_json())
    q._r().rpush(q._INTERACTIVE, job_id)


def record(q, job_id: str) -> dict:
    raw = q._r().get(f"{q._JOB_PREFIX}{job_id}")
    return json.loads(raw) if raw else {}


def main() -> int:
    try:
        refuse_inherited_live_urls()
        redis = start_redis()
    except (PrerequisiteMissing, IsolationError) as exc:
        skip_or_fail(exc)
        return 0

    q = RedisJobQueue(redis.url)
    other = RedisJobQueue(redis.url)          # a second process: different owner identity
    r = q._r()
    print(f"disposable Redis: {redis.url}")
    print("inference: none")

    try:
        # --- historical isolation -----------------------------------------------------------
        seed_terminal(q, "hist-terminal", JobStatus.completed)
        q.enqueue(make_job("hist-interactive", instruction="historical"))
        q.enqueue(make_job("hist-heavy", tier=ModelTier.heavy, instruction="historical-heavy"))
        target = targeted_job("g1-target", instruction="synthetic-g1")
        check("a new targeted submission reports creation", q.enqueue(target) is True)
        check("an identical retry reports no creation", q.enqueue(targeted_job("g1-target", instruction="synthetic-g1")) is False)
        r.set(q._INTERACTIVE_STREAK, "7")
        check("only the targeted job is registered with its owner",
              q.targeted_owner("g1-target") == q.owner_id and q.targeted_owner("hist-interactive") is None)

        before_i = list(r.lrange(q._INTERACTIVE, 0, -1))
        before_h = list(r.lrange(q._HEAVY, 0, -1))
        before_hist = {jid: r.get(f"{q._JOB_PREFIX}{jid}") for jid in ("hist-interactive", "hist-heavy", "hist-terminal")}
        check("the historical heavy fixture is really on the heavy lane", before_h == ["hist-heavy"], str(before_h))

        outcome, claimed = q.claim_targeted(target.job_id)
        check("only the requested target is claimed", outcome == "claimed" and claimed.job_id == target.job_id)
        check("the claimed state is persisted with the move",
              record(q, target.job_id).get("status") == "running" and
              list(r.lrange(q._ACTIVE_INTERACTIVE, 0, -1)) == [target.job_id])
        after_i = list(r.lrange(q._INTERACTIVE, 0, -1))
        after_h = list(r.lrange(q._HEAVY, 0, -1))
        check("historical interactive order is preserved",
              after_i == [x for x in before_i if x != target.job_id], str((before_i, after_i)))
        check("historical heavy order is preserved", after_h == before_h, str((before_h, after_h)))
        check("fairness state is unchanged", r.get(q._INTERACTIVE_STREAK) == "7")
        check("historical payloads are unchanged",
              all(r.get(f"{q._JOB_PREFIX}{jid}") == raw for jid, raw in before_hist.items()))
        check("the terminal historical entry was not acknowledged", "hist-terminal" in after_i)

        # --- fence, completion, cleanup -----------------------------------------------------
        check("a second process cannot fence a job it does not own",
              other.begin_targeted_execution(target.job_id) == "not_eligible")
        check("the owner fences its claimed job", q.begin_targeted_execution(target.job_id) == "started")
        check("a job cannot be started twice", q.begin_targeted_execution(target.job_id) != "started")
        final = claimed.model_copy(deep=True)
        final.status = JobStatus.completed
        final.output_ref = f"result://{target.job_id}"
        q.complete_execution(final, {"application": "general_assist", "output": "ok",
                                     "requires_human_review": False}, 60)
        check("completion writes the result and the terminal state together",
              record(q, target.job_id).get("status") == "completed" and q.load_result(target.job_id) is not None)
        check("completion releases the ownership registration", q.targeted_owner(target.job_id) is None)
        q.ack(target.job_id)
        check("acknowledgment leaves unrelated queues intact",
              list(r.lrange(q._INTERACTIVE, 0, -1)) == after_i and list(r.lrange(q._HEAVY, 0, -1)) == after_h)

        # --- same-object concurrency (the production shape: one queue, many worker threads) --
        duplicates = 0
        for trial in range(25):
            jid = f"race-{trial}"
            q.enqueue(targeted_job(jid))
            barrier = threading.Barrier(8)
            got: list[str] = []

            def claim(job_id=jid):
                barrier.wait(timeout=5)
                got.append(q.claim_targeted(job_id)[0])
            threads = [threading.Thread(target=claim) for _ in range(8)]
            [t.start() for t in threads]
            [t.join(timeout=10) for t in threads]
            duplicates += got.count("claimed") != 1
        check("8 threads on one queue object claim each job exactly once (25 trials)", duplicates == 0,
              f"trials with a duplicate or missing claim: {duplicates}")

        fence_dupes = 0
        for trial in range(25):
            jid = f"fence-race-{trial}"
            q.enqueue(targeted_job(jid))
            q.claim_targeted(jid)
            barrier = threading.Barrier(8)
            got = []

            def fence(job_id=jid):
                barrier.wait(timeout=5)
                got.append(q.begin_targeted_execution(job_id))
            threads = [threading.Thread(target=fence) for _ in range(8)]
            [t.start() for t in threads]
            [t.join(timeout=10) for t in threads]
            fence_dupes += got.count("started") != 1
        check("8 threads on one queue object fence each claim exactly once (25 trials)", fence_dupes == 0,
              f"trials with a duplicate or missing fence: {fence_dupes}")

        # --- ownership and eligibility ------------------------------------------------------
        mine = targeted_job("owned-elsewhere")
        q.enqueue(mine)
        check("another process cannot claim a job this process owns",
              other.claim_targeted(mine.job_id)[0] == "not_owner")
        check("an unmarked historical queued job is never claimable by the targeted path",
              q.claim_targeted("hist-interactive")[0] == "not_owner" and
              record(q, "hist-interactive").get("status") == "queued")
        cancelled = targeted_job("g1-cancelled", instruction="cancel")
        q.enqueue(cancelled)
        cancelled.status = JobStatus.failed
        cancelled.failure = JobFailure(category=FailureCategory.job_cancelled, code="job_cancelled",
                                       message="cancelled", retryable=False)
        check("a cancelled target is not claimed", q.cancel_queued(cancelled) and
              q.claim_targeted(cancelled.job_id)[0] == "terminal")
        terminal_before = list(r.lrange(q._INTERACTIVE, 0, -1))
        check("a terminal target is not claimed", q.claim_targeted("hist-terminal")[0] == "terminal")
        check("a terminal target remains untouched", list(r.lrange(q._INTERACTIVE, 0, -1)) == terminal_before)
        check("an absent target is a non-claim", q.claim_targeted("does-not-exist")[0] == "missing")

        flagged = targeted_job("flagged-before-fence")
        q.enqueue(flagged)
        q.claim_targeted(flagged.job_id)
        q.flag_cancel(flagged.job_id)
        check("a cancellation requested after the claim stops the fence",
              q.begin_targeted_execution(flagged.job_id) == "cancelled")
        check("resolving it records an authoritative cancellation",
              q.resolve_targeted(flagged.job_id, reason="dispatch_unavailable", expected_owner=q.owner_id) == "resolved"
              and record(q, flagged.job_id)["failure"]["code"] == "job_cancelled"
              and record(q, flagged.job_id)["failure"]["retryable"] is False)

        # --- the shared scheduler never executes targeted work -------------------------------
        shared = RedisJobQueue(redis.url)
        leftover = targeted_job("runner-leftover")
        q.enqueue(leftover)
        seen = []
        while True:
            job = shared.dequeue()
            if job is None:
                break
            seen.append(job.job_id)
            shared.ack(job.job_id)
        check("the shared scheduler never returns a registered targeted job",
              "runner-leftover" not in seen and record(q, "runner-leftover")["status"] == "queued", str(seen))
        check("the shared scheduler still serves unmarked work as before", "hist-interactive" in seen, str(seen))

        # --- startup recovery leaves targeted claims to their owner --------------------------
        abandoned = targeted_job("abandoned-claim")
        q.enqueue(abandoned)
        q.claim_targeted(abandoned.job_id)          # claimed, never fenced, owner "dies"
        recoverer = RedisJobQueue(redis.url)
        recoverer.acquire_lease()
        while not recoverer.acquire_lease():
            time.sleep(0.2)
        recoverer.recover_claims()
        check("shared recovery never requeues a targeted claim into a shared lane",
              abandoned.job_id not in r.lrange(q._INTERACTIVE, 0, -1) and
              record(q, abandoned.job_id)["status"] == "running")
        check("the targeted reconciler waits while the owner is alive",
              recoverer.reconcile_targeted(frozenset())["skipped"] >= 1 if r.exists(f"{q._PROCESS_PREFIX}{q.owner_id}")
              else True)
        outcome = recoverer.resolve_targeted(abandoned.job_id, reason="restart", expected_owner=q.owner_id)
        rec = record(q, abandoned.job_id)
        check("a claimed but never-started job resolves as not run and safe to retry",
              outcome == "resolved" and rec["status"] == "failed" and
              rec["failure"]["code"] == "interrupted_before_start" and rec["failure"]["retryable"] is True,
              str(rec.get("failure")))
        check("its active entry is removed", abandoned.job_id not in r.lrange(q._ACTIVE_INTERACTIVE, 0, -1))

        # --- recovery classification --------------------------------------------------------
        def started_job(jid: str, application: str = "general_assist"):
            job = targeted_job(jid, application=application)
            q.enqueue(job)
            q.claim_targeted(jid)
            q.begin_targeted_execution(jid)
            r.delete(q._execution_key(jid), q._claim_key(jid))   # the owner died; fence expired
            q.ack(jid)
            return job

        started_job("persisted-result")
        r.set(f"{q._RESULT_PREFIX}persisted-result",
              json.dumps({"application": "general_assist", "output": "done", "requires_human_review": True,
                          "provenance_summary": "from the durable result"}), ex=60)
        q.resolve_targeted("persisted-result", reason="restart", expected_owner=q.owner_id)
        rec = record(q, "persisted-result")
        check("a persisted result is finalized, never reported as a failure",
              rec["status"] == "needs_review" and rec["failure"] is None and
              rec["output_ref"] == "result://persisted-result", str(rec.get("status")))

        started_job("interrupted-compute")
        q.resolve_targeted("interrupted-compute", reason="restart", expected_owner=q.owner_id)
        rec = record(q, "interrupted-compute")
        check("an interrupted compute job is reported uncertain and retryable",
              rec["failure"]["code"] == "interrupted_by_restart" and rec["failure"]["retryable"] is True)

        started_job("interrupted-render", application="rendering_refinement")
        q.resolve_targeted("interrupted-render", reason="restart", expected_owner=q.owner_id)
        rec = record(q, "interrupted-render")
        check("an interrupted side-effecting job is not presented as safe to retry",
              rec["failure"]["code"] == "interrupted_by_restart" and rec["failure"]["retryable"] is False)

        live = targeted_job("live-fence")
        q.enqueue(live)
        q.claim_targeted(live.job_id)
        q.begin_targeted_execution(live.job_id)
        check("a live execution fence is never resolved by another actor",
              recoverer.resolve_targeted(live.job_id, reason="restart", expected_owner=q.owner_id) == "fenced" and
              record(q, live.job_id)["status"] == "running")
        check("a non-owner cannot resolve a job it does not own",
              recoverer.resolve_targeted(live.job_id, reason="restart", expected_owner="someone-else") == "not_owner")

        # --- completion guards --------------------------------------------------------------
        stale = targeted_job("stale-worker")
        q.enqueue(stale)
        _, stale_claim = q.claim_targeted(stale.job_id)
        q.begin_targeted_execution(stale.job_id)
        r.delete(q._execution_key(stale.job_id), q._claim_key(stale.job_id))
        recoverer.resolve_targeted(stale.job_id, reason="restart", expected_owner=q.owner_id)
        done = stale_claim.model_copy(deep=True)
        done.status = JobStatus.completed
        done.output_ref = f"result://{stale.job_id}"
        try:
            q.complete_execution(done, {"output": "late"}, 60)
            refused = False
        except ClaimOwnershipLost:
            refused = True
        check("a stale worker cannot overwrite a newer terminal state",
              refused and record(q, stale.job_id)["status"] == "failed" and q.load_result(stale.job_id) is None)

        lapsed = targeted_job("lapsed-fence")
        q.enqueue(lapsed)
        _, lapsed_claim = q.claim_targeted(lapsed.job_id)
        q.begin_targeted_execution(lapsed.job_id)
        r.delete(q._execution_key(lapsed.job_id), q._claim_key(lapsed.job_id))   # long stall
        finished = lapsed_claim.model_copy(deep=True)
        finished.status = JobStatus.completed
        finished.output_ref = f"result://{lapsed.job_id}"
        try:
            q.complete_execution(finished, {"output": "kept"}, 60)
            lapsed_error = ""
        except ClaimOwnershipLost as exc:
            lapsed_error = str(exc)
        check("the owner may still finish after its fence lapsed when nobody else acted",
              not lapsed_error and record(q, lapsed.job_id)["status"] == "completed" and
              q.load_result(lapsed.job_id) is not None, lapsed_error)

        # --- cancellation persistence -------------------------------------------------------
        running = targeted_job("cancel-flag")
        q.enqueue(running)
        q.claim_targeted(running.job_id)
        before = record(q, running.job_id)
        q.flag_cancel(running.job_id)
        after = record(q, running.job_id)
        check("a cancellation request changes only the cancellation fields",
              after["cancel_requested"] is True and after["status"] == before["status"] and after["log"] == before["log"])
        check("a cancellation request never overwrites a terminal record",
              q.flag_cancel("hist-terminal").status == JobStatus.completed and
              record(q, "hist-terminal").get("cancel_requested") in (False, None))

        # --- result guard matches the cancellation code, not a substring ---------------------
        # A clean database, so this queue owns the consumer lease and the fence is real.
        clean = RedisJobQueue(redis.url.rsplit("/", 1)[0] + "/1")
        cr = clean._r()
        cr.flushdb()

        def fenced_shared(jid: str, instruction: str):
            clean.enqueue(make_job(jid, instruction=instruction))
            job = clean.dequeue()
            fenced = job is not None and job.job_id == jid and clean.begin_execution(jid)
            return job, fenced

        _, fenced = fenced_shared("substring", "explain what job_cancelled means")
        check("the substring fixture holds a real execution fence", fenced)
        try:
            clean.save_result("substring", {"output": "fine"}, 60)
            saved = clean.load_result("substring") is not None
        except ClaimOwnershipLost:
            saved = False
        check("a job whose text mentions job_cancelled can still save its result", saved)
        clean.ack("substring")

        cancelled_job, fenced = fenced_shared("really-cancelled", "plain")
        check("the cancellation fixture holds a real execution fence", fenced)
        cancelled_job.status = JobStatus.failed
        cancelled_job.failure = JobFailure(category=FailureCategory.job_cancelled, code="job_cancelled",
                                           message="cancelled", retryable=False)
        cr.set(f"{clean._JOB_PREFIX}really-cancelled", cancelled_job.model_dump_json())
        try:
            clean.save_result("really-cancelled", {"output": "late"}, 60)
            blocked = False
        except ClaimOwnershipLost:
            blocked = True
        check("control: a genuinely cancelled job still refuses a late result",
              blocked and clean.load_result("really-cancelled") is None)
        clean.ack("really-cancelled")

        # --- requeue releases the real claim key --------------------------------------------
        claimed_rq, fenced = fenced_shared("requeue-keys", "plain")
        check("the requeue fixture holds a real execution fence", fenced)
        check("the fence set both keys",
              bool(cr.exists(clean._claim_key("requeue-keys"))) and bool(cr.exists(clean._execution_key("requeue-keys"))))
        clean.requeue_unstarted(claimed_rq)
        check("requeue removes both the claim and the execution keys",
              not cr.exists(clean._claim_key("requeue-keys")) and not cr.exists(clean._execution_key("requeue-keys")))
        cr.flushdb()

        # --- in-memory parity -----------------------------------------------------------------
        mem = InMemoryJobQueue(interactive_burst=2)
        mi, mh, mt = make_job("mem-i"), make_job("mem-h", tier=ModelTier.heavy), targeted_job("mem-target")
        mem.enqueue(mi)
        mem.enqueue(mh)
        mem.enqueue(mt)
        mem._interactive_streak = 4
        mem_before = list(mem._interactive)
        check("in-memory unmarked work is not targeted-claimable", mem.claim_targeted("mem-i")[0] == "not_owner")
        check("in-memory target is claimed", mem.claim_targeted(mt.job_id) == ("claimed", mt))
        check("in-memory unrelated order is preserved",
              list(mem._interactive) == [x for x in mem_before if x != mt.job_id])
        check("in-memory fairness is unchanged", mem._interactive_streak == 4)
        check("in-memory shared scheduling skips targeted work", mem.dequeue() is not mt)

        # --- Redis failure is a non-claim and never a fallback --------------------------------
        failed_closed = False
        try:
            RedisJobQueue("redis://127.0.0.1:1/0").claim_targeted("anything")
        except Exception:
            failed_closed = True
        check("an unreachable Redis raises instead of claiming anything", failed_closed)
    except Exception as exc:  # noqa: BLE001 — an unexpected exception is a failed check, never INCOMPLETE
        import traceback
        traceback.print_exc()
        check("suite ran to completion", False, f"{type(exc).__name__}: {exc}")
    finally:
        redis.stop()

    if FAILED:
        print(f"\n[FAIL] {len(FAILED)} targeted-dispatch check(s) failed")
        return 1
    print("\n[PASS] targeted HTTP dispatch isolation")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
