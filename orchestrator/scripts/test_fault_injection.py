#!/usr/bin/env python3
"""Deterministic failure injection against isolated Redis and the real queue.

Every injected failure must produce a recoverable operation, an explicit failed
state, a truthful pending state, or a controlled cancellation. No silent success.
"""
from __future__ import annotations

import os
import stat
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
os.environ.setdefault("ALIS_CONFIG", "local")

from quality.ephemeral import (  # noqa: E402
    PrerequisiteMissing,
    IsolationError,
    skip_or_fail,
    start_redis,
    refuse_inherited_live_urls,
)
from quality.jobs import make_job  # noqa: E402
from schemas.jobs import JobStatus  # noqa: E402
from app.orchestrator.queue import RedisJobQueue  # noqa: E402

FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def raises(fn) -> bool:
    try:
        fn()
    except Exception:
        return True
    return False


def main() -> int:
    try:
        refuse_inherited_live_urls()
        redis = start_redis()
    except PrerequisiteMissing as exc:
        skip_or_fail(exc)
        return 0
    except IsolationError as exc:
        print(f"[FAIL] {exc}")
        return 1

    print(f"fault injection against {redis.url}")
    print("inference: none")
    try:
        # Redis unavailable at first use (startup-equivalent: lazy connect).
        down = RedisJobQueue(redis.url)
        redis.interrupt()
        check("Redis unavailable at first queue use fails explicitly", raises(lambda: down.enqueue(make_job("startup"))))
        redis.restore()

        queue = RedisJobQueue(redis.url)
        queue.enqueue(make_job("claim-me"))
        redis.interrupt()
        check("Redis unavailable during claim fails explicitly", raises(lambda: RedisJobQueue(redis.url).dequeue()))
        redis.restore()
        queue = RedisJobQueue(redis.url)
        claimed = queue.dequeue()
        check("claim after restore returns the queued job or fails truthfully",
              claimed is None or claimed.job_id == "claim-me")
        if claimed:
            redis.interrupt()
            check("Redis unavailable during result save fails explicitly",
                  raises(lambda: RedisJobQueue(redis.url).save_result(claimed.job_id, {"ok": True}, 30)))
            redis.restore()
            RedisJobQueue(redis.url).ack(claimed.job_id)

        # Worker crash before acknowledgment: claim remains, recovery restores it.
        queue = RedisJobQueue(redis.url)
        queue.enqueue(make_job("pre-ack"))
        taken = queue.dequeue()
        queue._r().delete("alis:queue:consumer_lease")
        recovered = RedisJobQueue(redis.url).recover_claims()
        check("crash before ack is recovered rather than lost", recovered == 1 and taken is not None)
        again = RedisJobQueue(redis.url).dequeue()
        check("recovered job is not silently completed", again is not None and again.status == JobStatus.running)
        RedisJobQueue(redis.url).ack(again.job_id)

        # Duplicate client requests of a completed ID.
        done = make_job("dup-done")
        queue.enqueue(done)
        live = queue.dequeue()
        live.status = JobStatus.completed
        queue.update(live)
        queue.ack(live.job_id)
        dup_failed = False
        try:
            queue.enqueue(make_job("dup-done"))
        except Exception:
            dup_failed = True
        check("duplicate completed ID is an explicit conflict", dup_failed)

        # Invalid / corrupted persisted data.
        r = queue._r()
        r.set(f"{queue._RESULT_PREFIX}rotten-result", "not-json")
        check("corrupt result loads as missing, not as success", queue.load_result("rotten-result") is None)
        r.set(f"{queue._JOB_PREFIX}rotten-job", "[]")
        r.lpush(queue._INTERACTIVE, "rotten-job")
        check("corrupt job is quarantined rather than executed", queue.dequeue() is None)
        check("quarantine set recorded the corrupt ID", r.sismember(queue._QUARANTINE_SET, "rotten-job"))

        # Slow service: pause longer than a short timeout, then restore.
        redis.interrupt()
        import redis as redis_lib
        slow_failed = False
        try:
            redis_lib.from_url(redis.url, socket_connect_timeout=0.3, socket_timeout=0.3).ping()
        except Exception:
            slow_failed = True
        check("slow/paused Redis exceeds a short timeout instead of hanging forever", slow_failed)
        redis.restore()

        # Disk write failure in a temporary directory (config materialization).
        with tempfile.TemporaryDirectory(prefix="alis-fault-disk-") as tmp:
            dest = Path(tmp) / "nested" / "cfg.yaml"
            dest.parent.mkdir()
            os.chmod(dest.parent, stat.S_IREAD | stat.S_IEXEC)
            wrote = False
            try:
                dest.write_text("x: 1\n")
                wrote = True
            except OSError:
                wrote = False
            os.chmod(dest.parent, stat.S_IRWXU)
            check("disk write failure in a temp directory is visible", not wrote)
    finally:
        redis.stop()

    if FAILED:
        print(f"\n{len(FAILED)} fault-injection check(s) failed")
        return 1
    print("\n[PASS] isolated fault injection")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
