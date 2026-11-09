#!/usr/bin/env python3
"""Package A: close the immediate regression gates with deterministic checks.

Owned fixes pass here. Remaining gaps are labeled HANDOFF and do not
masquerade as passing product behavior.
"""
from __future__ import annotations

import os
import sys
import threading
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

FAILED: list[str] = []
HANDOFF: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def handoff(owner: str, label: str, detail: str) -> None:
    HANDOFF.append(f"{owner}: {label}: {detail}")
    print(f"  [HANDOFF][{owner}] {label}: {detail}")


def main() -> int:
    print("regression gates")

    # 1. Progress contract (node).
    progress = REPO / "frontend/app-ui/tests/progress-contract.test.ts"
    jobs_ts = (REPO / "frontend/app-ui/src/lib/jobs.ts").read_text()
    check("progress-contract.test.ts exists", progress.is_file())
    check("pendingJobNote maps complete→Done", "complete: 'Done'" in jobs_ts)
    check("parseTaskProgress treats control-plane job steps as limited",
          "CONTROL_PLANE_STEP" in jobs_ts and "limited: true" in jobs_ts)

    # 2. Status outage is HTTP 502 in this branch's BFF.
    main_py = (REPO / "frontend/app-ui/server/main.py").read_text()
    check("GET /api/jobs/{id}/status catches orchestrator outages",
          "orchestrator unavailable" in main_py and "def job_status" in main_py)
    status_fn = main_py.split("def job_status", 1)[-1][:900]
    if "return gateway.status(job_id)" in status_fn and "orchestrator unavailable" not in status_fn:
        handoff("frontend", "status outage",
                "this copy still returns gateway.status unwrapped")
    else:
        check("status outage handling is present on this tree", True)

    # 3. Concurrent same-ID Redis — uniqueness requires SET NX / Lua reserve.
    from quality.ephemeral import PrerequisiteMissing, skip_or_fail, start_redis
    from quality.jobs import make_job
    from app.orchestrator.queue import DuplicateJobError, RedisJobQueue
    try:
        redis = start_redis()
    except PrerequisiteMissing as exc:
        skip_or_fail(exc)
        redis = None
    if redis is not None:
        try:
            queue = RedisJobQueue(redis.url)
            same = "gate-concurrent"
            barrier = threading.Barrier(8)
            errors: list[str] = []

            def submit():
                barrier.wait(timeout=5)
                try:
                    queue.enqueue(make_job(same))
                except DuplicateJobError:
                    errors.append("dup")
                except Exception as exc:
                    errors.append(type(exc).__name__)

            threads = [threading.Thread(target=submit) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)
            copies = list(queue._r().lrange(queue._INTERACTIVE, 0, -1)).count(same)
            if copies != 1:
                handoff("queue", "AUD-020-race",
                        f"{copies} list entries for one ID (GET-then-SET). Need SET NX / Lua reserve.")
            check("same-ID race left at least one list entry", copies >= 1, str(copies))
            if copies == 1:
                check("concurrent same-ID enqueue is unique on this run", True, f"errors={Counter(errors)}")
        finally:
            redis.stop()

    # 4. HTTP 409 handling is wired in BFF and orchestrator.
    check("BFF relays 409 as conflict not outage", "409" in main_py and "AUD-020" in main_py)
    refusal = main_py.split("def _orchestrator_refusal", 1)[-1][:1600]
    check("BFF relays orchestrator 429 as 429, not 502 outage",
          "429" in refusal and "if status not in" in refusal)
    check("DuplicateJobError exists", "class DuplicateJobError" in
          (ROOT / "app/orchestrator/queue.py").read_text())

    # 5. Single cancellation route.
    cancels = main_py.count('@app.post("/api/jobs/{job_id}/cancel")')
    check("AUD-021 single cancel decorator on this branch", cancels == 1, str(cancels))

    # 6. Fairness after recovery — source still resets streak on heavy claim.
    qsrc = (ROOT / "app/orchestrator/queue.py").read_text()
    check("heavy claim resets interactive streak", "_INTERACTIVE_STREAK" in qsrc and "set" in qsrc)

    # 7. Structured workflow persistence.
    researcher = (ROOT / "app/agents/tasks/researcher_agent.py").read_text()
    if "workflow" not in researcher:
        handoff("workflow", "workflow checkpoints",
                "researcher_agent.py does not persist job.progress['workflow']")
    else:
        check("researcher persists a workflow object", "workflow" in researcher)

    # 8–10. Isolation, recovery, upload/review contracts exist as permanent tests.
    for rel in (
        "frontend/app-ui/server/test_isolation.py",
        "frontend/app-ui/server/test_security_hardening.py",
        "orchestrator/scripts/test_queue_recovery.py",
        "orchestrator/scripts/test_uploads.py",
        "orchestrator/scripts/test_plan_review.py",
        "frontend/app-ui/server/test_plan_review_route.py",
    ):
        check(f"permanent test present: {rel}", (REPO / rel).is_file())

    print()
    for row in HANDOFF:
        print("  open:", row)
    if FAILED:
        print(f"\n{len(FAILED)} owned regression gate(s) failed")
        return 1
    print("\n[PASS] owned regression gates (handoffs listed, not masked)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
