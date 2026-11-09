#!/usr/bin/env python3
"""Independent qualification of Lua atomic Redis job registration.

Loads the candidate queue implementation from HEAD (or ALIS_QE_QUEUE_SHA).
Repeats the concurrent same-ID case; one clean run is not evidence against a race.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
import threading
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
_candidate_env = os.environ.get("ALIS_QE_QUEUE_SHA")
if _candidate_env:
    CANDIDATE = _candidate_env
else:
    # Qualify the checked-out integration candidate by default.  A historical
    # SHA remains available through ALIS_QE_QUEUE_SHA for explicit comparison.
    CANDIDATE = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip()
ROUNDS = int(os.environ.get("ALIS_QE_ATOMIC_ROUNDS", "20"))
CLIENTS = int(os.environ.get("ALIS_QE_ATOMIC_CLIENTS", "12"))


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def load_candidate_queue(sha: str):
    src = subprocess.check_output(
        ["git", "show", f"{sha}:orchestrator/app/orchestrator/queue.py"], cwd=REPO)
    path = Path(tempfile.mkdtemp(prefix="alis-qe-queue-")) / "candidate_queue.py"
    path.write_bytes(src)
    spec = importlib.util.spec_from_file_location("alis_qe_candidate_queue", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["alis_qe_candidate_queue"] = mod
    spec.loader.exec_module(mod)
    return mod


def list_ids(r, key) -> list[str]:
    return [x.decode() if isinstance(x, bytes) else x for x in (r.lrange(key, 0, -1) or [])]


def concurrent_same_id(Queue, Dup, url: str, job_id: str, n: int) -> dict:
    barrier = threading.Barrier(n)
    outcomes: list[str] = []

    def submit() -> None:
        q = Queue(url)
        barrier.wait(timeout=10)
        try:
            q.enqueue(make_job(job_id, instruction="atomic-a"))
            outcomes.append("ok")
        except Dup:
            outcomes.append("dup")
        except Exception as exc:  # noqa: BLE001
            outcomes.append(type(exc).__name__)

    threads = [threading.Thread(target=submit) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    q = Queue(url)
    r = q._r()
    copies = list_ids(r, q._INTERACTIVE).count(job_id)
    return {"outcomes": Counter(outcomes), "list_copies": copies,
            "hash": r.get(f"{q._JOB_PREFIX}{job_id}") is not None}


def main() -> int:
    print(f"atomic Redis submission — candidate {CANDIDATE} rounds={ROUNDS} clients={CLIENTS}")
    try:
        src_head = subprocess.check_output(
            ["git", "log", "-1", "--format=%h %s", CANDIDATE], cwd=REPO, text=True).strip()
        print(f"  loaded queue.py from {src_head}")
    except subprocess.CalledProcessError:
        print(f"[FAIL] cannot read {CANDIDATE}")
        return 1
    mod = load_candidate_queue(CANDIDATE)
    Queue, Dup = mod.RedisJobQueue, mod.DuplicateJobError
    src = (REPO / "orchestrator/app/orchestrator/queue.py").read_text()
    check("candidate enqueue contains Lua SET reserve",
          "redis.call('SET'" in Path(mod.__file__).read_text() or "redis.call('SET'" in
          subprocess.check_output(["git", "show", f"{CANDIDATE}:orchestrator/app/orchestrator/queue.py"],
                                  cwd=REPO, text=True))
    if "redis.call('SET'" not in src:
        print("  [INFO] working-tree queue.py is still GET-then-SET; testing candidate SHA, not this copy")
    cand_queue = subprocess.check_output(
        ["git", "show", f"{CANDIDATE}:orchestrator/app/orchestrator/queue.py"], cwd=REPO)
    successor = os.environ.get("ALIS_QE_SUCCESSOR_SHA")
    if successor:
        suc_queue = subprocess.check_output(
            ["git", "show", f"{successor}:orchestrator/app/orchestrator/queue.py"], cwd=REPO)
        check(f"successor {successor} queue.py retains the prior Lua reserve",
              b"redis.call('SET'" in suc_queue)
    check("candidate adds immutable submission fingerprinting",
          b"submission_fingerprint" in cand_queue and b":fingerprint" in cand_queue)

    try:
        redis = start_redis()
    except PrerequisiteMissing as exc:
        skip_or_fail(exc)
        return 0
    except IsolationError as exc:
        print(f"[FAIL] {exc}")
        return 1

    try:
        race_fail = 0
        for i in range(ROUNDS):
            jid = f"race-{i}"
            result = concurrent_same_id(Queue, Dup, redis.url, jid, CLIENTS)
            if result["list_copies"] != 1 or not result["hash"]:
                race_fail += 1
                print(f"  [FAIL] round {i}: {result}")
        check(f"concurrent same-ID: exactly one list entry in all {ROUNDS} rounds",
              race_fail == 0, f"failed_rounds={race_fail}")

        q = Queue(redis.url)
        r = q._r()
        retry = make_job("queued-retry", instruction="first")
        q.enqueue(retry)
        q.enqueue(make_job("queued-retry", instruction="first"))
        check("identical queued retry does not duplicate the list",
              list_ids(r, q._INTERACTIVE).count("queued-retry") == 1)

        try:
            q.enqueue(make_job("queued-retry", instruction="DIFFERENT"))
            conflicted = False
        except Dup:
            conflicted = True
        copies = list_ids(r, q._INTERACTIVE).count("queued-retry")
        check("conflicting queued payload raises DuplicateJobError", conflicted)
        check("conflicting payload did not add a second list entry", copies == 1)
        stored = q.get("queued-retry")
        check("queued hash still holds the first instruction",
              stored is not None and stored.input.instruction == "first",
              stored.input.instruction if stored else None)

        while True:
            leftover = q.dequeue()
            if leftover is None:
                break
            leftover.status = JobStatus.completed
            q.update(leftover)
            q.ack(leftover.job_id)
        done = make_job("terminal-reuse")
        q.enqueue(done)
        taken = q.dequeue()
        check("terminal-reuse was the claimed job", taken is not None and taken.job_id == "terminal-reuse")
        taken.status = JobStatus.completed
        q.update(taken)
        q.ack(taken.job_id)
        try:
            q.enqueue(make_job("terminal-reuse"))
            terminal_dup = False
        except Dup:
            terminal_dup = True
        check("terminal ID reuse raises DuplicateJobError", terminal_dup)
        check("terminal ID is not re-listed", "terminal-reuse" not in list_ids(r, q._INTERACTIVE))

        r.set(f"{q._JOB_PREFIX}corrupt-reuse", "{not-json")
        try:
            q.enqueue(make_job("corrupt-reuse"))
            corrupt_dup = False
        except Dup:
            corrupt_dup = True
        check("corrupt ID reuse is refused", corrupt_dup)

        q.enqueue(make_job("conn-loss"))
        q._client = None
        q2 = Queue(redis.url)
        check("job hash survives client disconnect after submit",
              q2.get("conn-loss") is not None and q2.get("conn-loss").status == JobStatus.queued)

        crash = make_job("worker-crash")
        q2.enqueue(crash)
        claimed = q2.dequeue()
        check("worker crash after claim leaves the ID on the active list",
              claimed is not None and claimed.job_id in list_ids(r, q2._ACTIVE_INTERACTIVE))
        q2.save_result(crash.job_id, {"output": {"answer": "synthetic"}, "synthetic": True}, 60)
        persisted = q2.load_result(crash.job_id)
        check("result persisted before ack is readable", persisted is not None)
        q2._r().delete("alis:queue:consumer_lease")
        recovered = Queue(redis.url).recover_claims()
        check("worker crash recovers the unacked claim", recovered >= 1, str(recovered))

        # Competing workers: each ID claimed once. Drain leftovers from earlier cases first.
        while True:
            leftover = q2.dequeue()
            if leftover is None:
                break
            q2.ack(leftover.job_id)
        for i in range(8):
            q2.enqueue(make_job(f"comp-{i}"))
        claimed_ids: list[str] = []
        lock = threading.Lock()

        def worker() -> None:
            local = Queue(redis.url)
            while True:
                job = local.dequeue()
                if job is None:
                    return
                with lock:
                    claimed_ids.append(job.job_id)
                local.ack(job.job_id)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        check("competing workers claimed each ID once",
              sorted(claimed_ids) == [f"comp-{i}" for i in range(8)],
              str(sorted(claimed_ids)))

        # Heavy fairness: after interactive_burst, a heavy job is claimed.
        fair = Queue(redis.url, interactive_burst=2)
        for i in range(4):
            fair.enqueue(make_job(f"fair-i-{i}"))
        fair.enqueue(make_job("fair-heavy", tier=ModelTier.heavy))
        order = []
        for _ in range(5):
            job = fair.dequeue()
            if job is None:
                break
            order.append((job.job_id, job.model_tier.value))
            fair.ack(job.job_id)
        heavy_at = next((i for i, row in enumerate(order) if row[0] == "fair-heavy"), None)
        check("heavy job is claimed before the interactive lane is empty",
              heavy_at is not None and heavy_at < 4, str(order))

        # Ambiguous retry after a new client: queued job remains unique.
        q2.enqueue(make_job("ambiguous"))
        try:
            Queue(redis.url).enqueue(make_job("ambiguous"))
        except Dup:
            pass
        check("retry after new process does not duplicate queued ID",
              list_ids(r, q2._INTERACTIVE).count("ambiguous") == 1)

        while True:
            leftover = q2.dequeue()
            if leftover is None:
                break
            q2.ack(leftover.job_id)
        hist = make_job("historical-set")
        hist.status = JobStatus.queued
        r.set(f"{q2._JOB_PREFIX}historical-set", hist.model_dump_json())
        r.rpush(q2._INTERACTIVE, "historical-set")
        revived = q2.dequeue()
        check("Lua queue still claims a historically SET+RPUSH job",
              revived is not None and revived.job_id == "historical-set")
        if revived:
            q2.ack("historical-set")

        restarted = Queue(redis.url)
        check("new process sees remaining queued hashes",
              restarted.get("conn-loss") is not None)
    finally:
        redis.stop()

    if FAILED:
        print(f"\n{len(FAILED)} atomic Redis check(s) failed")
        return 1
    print(f"\n[PASS] atomic Redis submission on {CANDIDATE} ({ROUNDS} concurrent rounds)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
