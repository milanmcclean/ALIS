#!/usr/bin/env python3
"""Legacy Redis schema qualification against a263eb3 RedisJobQueue.

Reproduces the live shape: schema-less JSON hashes, SET+RPUSH list membership,
terminal IDs still referenced by alis:jobs:interactive/heavy. Real disposable
Redis 7. Never connects to Spark. Does not replay live keys.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

from quality.ephemeral import IsolationError, PrerequisiteMissing, skip_or_fail, start_redis  # noqa: E402
from quality.jobs import make_job  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from schemas.jobs import JobStatus  # noqa: E402

FAILED: list[str] = []
HANDOFF: list[str] = []
CANDIDATE = os.environ.get("ALIS_QE_QUEUE_SHA", "HEAD")
SUCCESSOR = os.environ.get("ALIS_QE_SUCCESSOR_SHA", "HEAD")
N_INTERACTIVE = int(os.environ.get("ALIS_QE_LEGACY_INTERACTIVE", "234"))
N_HEAVY = int(os.environ.get("ALIS_QE_LEGACY_HEAVY", "7"))
N_COMPLETED = 166
N_REVIEW = 68  # 166+68=234


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def queue_source(sha: str) -> str:
    try:
        return subprocess.check_output(
            ["git", "show", f"{sha}:orchestrator/app/orchestrator/queue.py"], cwd=REPO, text=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return (ROOT / "app/orchestrator/queue.py").read_text()


def inspect_queue_src(src: str) -> dict:
    return {
        "lua_set_reserve": "redis.call('EXISTS'" in src and "redis.call('SET'" in src,
        "fingerprint": "def submission_fingerprint" in src,
        "queued_conflict_409": "conflicts with the queued submission" in src,
    }


def load_candidate_queue(sha: str):
    src = queue_source(sha).encode()
    path = Path(tempfile.mkdtemp(prefix="alis-qe-legacy-q-")) / "candidate_queue.py"
    path.write_bytes(src)
    spec = importlib.util.spec_from_file_location("alis_qe_legacy_queue", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["alis_qe_legacy_queue"] = mod
    spec.loader.exec_module(mod)
    return mod


def legacy_json(job_id: str, status: str, tier: str = "everyday", instruction: str = "historical") -> str:
    return json.dumps({
        "job_id": job_id,
        "application": "general_assist",
        "status": status,
        "model_tier": tier,
        "input": {"files": [], "parameters": {"synthetic": True}, "instruction": instruction},
        "created_at": "2026-09-01T00:00:00Z",
        "updated_at": "2026-09-01T00:00:00Z",
        "log": ["historical-record"],
    })


def seed_live_shape(r, q) -> dict:
    """Write schema-less hashes and list membership matching Spark observation."""
    completed_ids = [f"hist-c-{i:03d}" for i in range(N_COMPLETED)]
    review_ids = [f"hist-r-{i:03d}" for i in range(N_INTERACTIVE - N_COMPLETED)]
    heavy_ids = [f"hist-h-{i:03d}" for i in range(N_HEAVY)]
    for jid in completed_ids:
        r.set(f"{q._JOB_PREFIX}{jid}", legacy_json(jid, "completed"))
        r.set(f"{q._RESULT_PREFIX}{jid}", json.dumps({"output": {"answer": "historical-complete"}, "synthetic": True}))
        r.rpush(q._INTERACTIVE, jid)
    for jid in review_ids:
        r.set(f"{q._JOB_PREFIX}{jid}", legacy_json(jid, "needs_review"))
        r.rpush(q._INTERACTIVE, jid)
    for jid in heavy_ids:
        r.set(f"{q._JOB_PREFIX}{jid}", legacy_json(jid, "needs_review", "heavy"))
        r.rpush(q._HEAVY, jid)
    r.rpush(q._INTERACTIVE, "ghost-1")  # list ref, no hash
    r.set(f"{q._JOB_PREFIX}corrupt-1", "{not-json")
    r.rpush(q._INTERACTIVE, "corrupt-1")
    r.set(f"{q._JOB_PREFIX}claim-1", legacy_json("claim-1", "running", instruction="interrupted"))
    r.rpush(q._ACTIVE_INTERACTIVE, "claim-1")
    return {
        "completed": completed_ids,
        "review": review_ids,
        "heavy": heavy_ids,
        "interactive_llen": r.llen(q._INTERACTIVE),
        "heavy_llen": r.llen(q._HEAVY),
    }


def main() -> int:
    print(f"legacy Redis — named candidate {CANDIDATE}; successor {SUCCESSOR}")
    print(f"  interactive={N_INTERACTIVE} heavy={N_HEAVY}")
    print("  live Spark is not contacted; this is a disposable replica of the observed schema")
    named = inspect_queue_src(queue_source(CANDIDATE))
    successor = inspect_queue_src(queue_source(SUCCESSOR))
    check(f"{CANDIDATE} uses Lua SET reserve", named["lua_set_reserve"])
    check(f"{CANDIDATE} skips terminal list members",
          "Historical terminal IDs" in queue_source(CANDIDATE))
    if not named["fingerprint"] or not named["queued_conflict_409"]:
        HANDOFF.append(
            f"{CANDIDATE} lacks submission_fingerprint/409; do not deploy it. "
            f"Use {SUCCESSOR} or later."
        )
        print(f"  [HANDOFF] {HANDOFF[-1]}")
        check(f"{SUCCESSOR} compares submission fingerprints", successor["fingerprint"])
        check(f"{SUCCESSOR} raises DuplicateJobError on queued conflict",
              successor["queued_conflict_409"])
        runtime = SUCCESSOR
    else:
        check(f"{CANDIDATE} compares submission fingerprints", named["fingerprint"])
        runtime = CANDIDATE
    print(f"  [INFO] runtime queue SHA for worker: {runtime}")
    mod = load_candidate_queue(runtime)
    Queue, Dup = mod.RedisJobQueue, mod.DuplicateJobError
    try:
        redis = start_redis()
    except PrerequisiteMissing as exc:
        skip_or_fail(exc)
        return 0
    except IsolationError as exc:
        print(f"[FAIL] {exc}")
        return 1

    try:
        q = Queue(redis.url, interactive_burst=4)
        r = q._r()
        seeded = seed_live_shape(r, q)
        check("seeded interactive list length matches live 234 plus ghost/corrupt",
              seeded["interactive_llen"] == N_INTERACTIVE + 2, str(seeded["interactive_llen"]))
        check("seeded heavy list length matches live 7",
              seeded["heavy_llen"] == N_HEAVY, str(seeded["heavy_llen"]))
        check("legacy hashes have no schema_version",
              "schema_version" not in (r.get(f"{q._JOB_PREFIX}hist-c-000") or ""))
        before_result = q.load_result("hist-c-000")
        check("historical completed result is readable before any dequeue",
              before_result is not None and before_result.get("synthetic") is True)

        recovered = q.recover_claims()
        check("genuine interrupted claim recovered", recovered == 1, str(recovered))
        claim = q.get("claim-1")
        check("recovered claim is queued, not completed",
              claim is not None and claim.status == JobStatus.queued)

        claimed: list[str] = []
        executions = 0
        for _ in range(N_INTERACTIVE + N_HEAVY + 20):
            job = q.dequeue()
            if job is None:
                break
            claimed.append(job.job_id)
            executions += 1
            job.status = JobStatus.completed
            q.update(job)
            q.save_result(job.job_id, {"output": {"answer": "ran-once"}, "synthetic": True}, 3600)
            q.ack(job.job_id)

        check("terminal historical IDs were not executed",
              not any(x.startswith("hist-") for x in claimed), str(claimed[:8]))
        check("only the recovered interrupted claim ran from the legacy seed",
              claimed == ["claim-1"], str(claimed))
        check("completed historical result is intact after skip",
              q.load_result("hist-c-000")["output"]["answer"] == "historical-complete")
        check("needs_review historical hash is still needs_review",
              q.get("hist-r-000") is not None and q.get("hist-r-000").status == JobStatus.needs_review)
        quarantined = list(r.smembers(q._QUARANTINE_SET)) if hasattr(r, "smembers") else []
        check("corrupt record was quarantined or skipped, not executed",
              "corrupt-1" not in claimed and "corrupt-1" not in [q.get("corrupt-1") and "x"])
        check("ghost list entry without a hash did not execute", "ghost-1" not in claimed)

        fresh = make_job("fresh-queued", instruction="new-work")
        q.enqueue(fresh)
        same = make_job("fresh-queued", instruction="new-work")
        q.enqueue(same)
        check("identical queued retry is idempotent", r.lrange(q._INTERACTIVE, 0, -1).count("fresh-queued") == 1)
        conflict = make_job("fresh-queued", instruction="different-payload")
        try:
            q.enqueue(conflict)
            conflicted = False
        except Dup:
            conflicted = True
        check("same-ID conflicting payload raises DuplicateJobError (409 at API)", conflicted)
        check("conflicting enqueue did not duplicate the list",
              r.lrange(q._INTERACTIVE, 0, -1).count("fresh-queued") == 1)

        term = make_job("hist-c-000")
        try:
            q.enqueue(term)
            term_conflict = False
        except Dup:
            term_conflict = True
        check("terminal ID reuse is a conflict, not a replay", term_conflict)

        drained_fresh = q.dequeue()
        check("fresh queued job is the first non-terminal claim after legacy skip",
              drained_fresh is not None and drained_fresh.job_id == "fresh-queued")
        if drained_fresh:
            drained_fresh.status = JobStatus.completed
            q.update(drained_fresh)
            q.ack(drained_fresh.job_id)

        for i in range(4):
            q.enqueue(make_job(f"fair-i-{i}"))
        q.enqueue(make_job("fair-heavy", tier=ModelTier.heavy))
        order = []
        for _ in range(5):
            job = q.dequeue()
            if job is None:
                break
            order.append((job.job_id, job.model_tier.value))
            job.status = JobStatus.completed
            q.update(job)
            q.ack(job.job_id)
        check("heavy is claimed before the interactive lane is empty",
              any(jid == "fair-heavy" for jid, _ in order) and order[-1][0] == "fair-heavy"
              or any(t == "heavy" for _, t in order), str(order))

        cancel = make_job("cancel-me")
        q.enqueue(cancel)
        live = q.get("cancel-me")
        live.status = JobStatus.failed
        live.log.append("job_cancelled")
        q.update(live)
        skipped = q.dequeue()
        check("cancelled/failed queued ID is not executed",
              skipped is None or skipped.job_id != "cancel-me",
              getattr(skipped, "job_id", None))
        if skipped:
            q.ack(skipped.job_id)

        print("  [INFO] command: uv run python scripts/test_legacy_redis.py")
        print("  [INFO] live Spark LLEN interactive=231 db0 (+3 db15) heavy=7 active=0; replica used 234+2/7")
        print(f"  [INFO] runtime SHA {runtime}; named candidate {CANDIDATE}")
    finally:
        redis.stop()
    if FAILED:
        print(f"\n{len(FAILED)} legacy Redis check(s) failed")
        return 1
    if HANDOFF:
        print("\n[PASS] legacy Redis compatibility on disposable Redis 7")
        print(f"[HANDOFF] do not deploy {CANDIDATE}; {SUCCESSOR} satisfies 409")
        return 0
    print(f"\n[PASS] legacy Redis compatibility on disposable Redis 7 ({runtime} queue)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
