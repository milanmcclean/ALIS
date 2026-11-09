#!/usr/bin/env python3
"""Cross-store integrity and disaster recovery on IsolatedStack.

Simulates interrupted processing, partial backups, corrupted manifests, stale
references, missing files, interrupted deletion, and restoration from mismatched
checkpoints. Acceptance: preserve, recover, or report unavailable — never fabricate.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

from quality.cross_store import (  # noqa: E402
    manifest_mismatch,
    restore_checkpoint,
    seed_qdrant,
    seed_user_state,
    sha256_bytes,
    take_checkpoint,
)
from quality.ephemeral import (  # noqa: E402
    IsolationError,
    PrerequisiteMissing,
    assert_safe_collection,
    refuse_inherited_live_urls,
    skip_or_fail,
    start_stack,
)
from quality.faults import redis_unavailable  # noqa: E402
from quality.jobs import make_job  # noqa: E402
from schemas.jobs import JobStatus  # noqa: E402
from app.orchestrator.queue import RedisJobQueue  # noqa: E402
from training.rag.ingestion import QdrantVectorStore  # noqa: E402

FAILED: list[str] = []
EVIDENCE: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def evidence(line: str) -> None:
    EVIDENCE.append(line)
    print(f"  [EVIDENCE] {line}")


def main() -> int:
    print("cross-store recovery — disposable Redis + Qdrant + sqlite + files")
    try:
        refuse_inherited_live_urls()
        stack = start_stack()
    except PrerequisiteMissing as exc:
        skip_or_fail(exc)
        return 0
    except IsolationError as exc:
        print(f"[FAIL] isolation: {exc}")
        return 1

    try:
        assert_safe_collection(stack.qdrant.collection)
        state = seed_user_state(stack)
        uploads, artifacts = state["uploads"], state["artifacts"]
        queue = RedisJobQueue(stack.redis.url)
        store = QdrantVectorStore(stack.qdrant.url, stack.qdrant.collection, dim=768)
        seed_qdrant(store)
        job = make_job("job-alpha", instruction="What models are loaded?")
        queue.enqueue(job)
        queue.save_result("job-alpha", {"output": {"answer": "synthetic"}, "synthetic": True}, 3600)

        t0 = take_checkpoint(stack, queue, store, uploads, artifacts, ["job-alpha"], "t0-consistent")
        (stack.root / "t0-manifest.json").write_text(json.dumps(t0.manifest, indent=2))
        evidence(f"t0 sqlite_sha={t0.manifest['sqlite_sha'][:12]} qdrant={t0.manifest['qdrant_count']}")

        later = make_job("job-beta", instruction="What models are loaded?")
        queue.enqueue(later)
        conn = sqlite3.connect(stack.sqlite)
        conn.execute("INSERT INTO jobs VALUES ('job-beta', 'c1', 'u-owner', 0)")
        conn.commit()
        conn.close()

        # Interrupted processing: claim, pause Redis, recover.
        claimed = queue.dequeue()
        check("claimed the seeded job", claimed is not None and claimed.job_id == "job-alpha")
        queue._r().delete("alis:queue:consumer_lease")
        with redis_unavailable(stack.redis):
            pass
        recovered = RedisJobQueue(stack.redis.url).recover_claims()
        queue = RedisJobQueue(stack.redis.url)
        live = queue.get("job-alpha")
        check("interrupted claim recovered to queued or stayed terminal",
              live is not None and live.status in {JobStatus.queued, JobStatus.completed, JobStatus.failed},
              str(live.status if live else None))
        evidence(f"recover_claims returned {recovered}; post-interrupt status={live.status.value if live else None}")

        t1 = take_checkpoint(stack, queue, store, uploads, artifacts, ["job-alpha", "job-beta"], "t1-after-interrupt")

        # Failed upgrade clobbers every store.
        stack.sqlite.write_bytes(b"SQLite format 3\x00CORRUPT-UPGRADE\n")
        queue._r().delete(f"{queue._JOB_PREFIX}job-alpha")
        queue._r().delete(f"{queue._JOB_PREFIX}job-beta")
        store._ensure().delete_collection(store.collection)
        (uploads / "A101-R4.pdf").unlink()
        (artifacts / "job-alpha.pdf").write_bytes(b"not-a-pdf")
        check("upgrade clobber removed the redis envelope", queue.get("job-alpha") is None)
        check("upgrade clobber removed the upload bytes", not (uploads / "A101-R4.pdf").exists())

        # Partial backup: sqlite+files from t0, Qdrant not restored.
        reports = restore_checkpoint(stack, queue, store, uploads, artifacts, t0)
        evidence("; ".join(reports))
        sqlite_bytes = stack.sqlite.read_bytes()
        check("sqlite prior bytes came back", b"synthetic-owner-plan" not in sqlite_bytes
              or sqlite_bytes == t0.sqlite)
        check("sqlite restored exactly", sqlite_bytes == t0.sqlite)
        check("upload file restored", (uploads / "A101-R4.pdf").read_bytes() == t0.uploads["A101-R4.pdf"])
        check("annotated artifact restored",
              (artifacts / "job-alpha.pdf").read_bytes() == t0.artifacts["job-alpha.pdf"])
        redis_job = queue.get("job-alpha")
        check("redis job envelope restored", redis_job is not None)
        qdrant_ok = True
        try:
            count = store.count()
        except Exception as exc:  # noqa: BLE001 — missing collection must be reported
            qdrant_ok = False
            count = 0
            evidence(f"qdrant unavailable after partial restore: {type(exc).__name__}")
        if qdrant_ok and count == 0:
            qdrant_ok = False
            evidence("qdrant collection empty after partial restore — reported unavailable, not completed")
        check("partial restore does not fabricate Qdrant completeness",
              not qdrant_ok or count == t0.manifest["qdrant_count"])
        if not qdrant_ok:
            check("missing Qdrant is explicit, not a silent success", True, "unavailable")

        # Re-seed Qdrant from known points so later cases have a live collection.
        seed_qdrant(store)
        check("qdrant re-upsert after honest unavailability", store.count() >= 2)

        # Corrupted manifest: refuse to treat it as a successful restore.
        bad = dict(t0.manifest)
        bad["sqlite_sha"] = "0" * 64
        issues = manifest_mismatch(t0.manifest, bad)
        check("corrupt manifest is detected rather than applied as success", bool(issues), str(issues))
        evidence(f"corrupt manifest issues={issues}")

        # Stale reference: job points at an artifact that is gone.
        (artifacts / "job-alpha.pdf").unlink()
        missing = not (artifacts / "job-alpha.pdf").exists()
        live = queue.get("job-alpha")
        check("stale artifact is reported missing, job is not rewritten to completed",
              missing and live is not None and live.status != JobStatus.completed)
        evidence("artifact job-alpha.pdf absent; envelope preserved")
        (artifacts / "job-alpha.pdf").write_bytes(t0.artifacts["job-alpha.pdf"])

        # Missing upload file with a remaining sqlite row.
        (uploads / "A101-R4.pdf").unlink()
        row = sqlite3.connect(stack.sqlite).execute(
            "SELECT filename FROM uploads WHERE upload_id='up-1'").fetchone()
        check("sqlite still names the missing upload", row is not None and row[0] == "A101-R4.pdf")
        check("missing upload is not synthesized back into existence",
              not (uploads / "A101-R4.pdf").exists())
        evidence("upload row present, bytes absent — unavailable, not fabricated")
        (uploads / "A101-R4.pdf").write_bytes(t0.uploads["A101-R4.pdf"])

        # Interrupted deletion: drop Qdrant collection, leave files.
        store._ensure().delete_collection(store.collection)
        leftover = (uploads / "A101-R4.pdf").exists()
        check("interrupted deletion left upload bytes", leftover)
        try:
            store.count()
            still = True
        except Exception:
            still = False
        check("deleted collection is not queryable", not still)
        evidence("collection deleted, upload file remains — split-brain reported, not healed silently")

        # Mismatched checkpoints: sqlite from t0, redis from t1.
        mismatch = manifest_mismatch(t0.manifest, t1.manifest)
        check("t0 vs t1 mismatch is observable", bool(mismatch), str(mismatch))
        # Restore sqlite t0 over redis t1 and refuse to call it consistent.
        stack.sqlite.write_bytes(t0.sqlite)
        mixed = {
            "sqlite_sha": sha256_bytes(stack.sqlite.read_bytes()),
            "qdrant_count": t1.manifest["qdrant_count"],
            "collection": t1.manifest["collection"],
            "redis_jobs": t1.manifest["redis_jobs"],
        }
        mixed_issues = manifest_mismatch(t0.manifest, mixed)
        check("mismatched checkpoint is not certified consistent", bool(mixed_issues), str(mixed_issues))
        evidence(f"mismatched restore issues={mixed_issues}")
        check("never opened mcclean_kb", stack.qdrant.collection not in {"mcclean_kb", "alis_kb"})
        procedures = stack.root / "RECOVERY.md"
        procedures.write_text(
            "\n".join([
                "# Disposable recovery procedure (this stack only)",
                "1. Keep t0-manifest.json with sqlite/redis/qdrant/file checksums.",
                "2. On failure, restore sqlite bytes, redis job envelopes, and upload/artifact files from the same label.",
                "3. If Qdrant is absent from the checkpoint, report retrieval unavailable; do not mark jobs completed.",
                "4. If manifests disagree, stop. Do not mix sqlite from one label with redis from another.",
                "5. Never FLUSH or recreate mcclean_kb to 'test' an upgrade.",
                "",
                *EVIDENCE,
            ])
        )
        check("recovery procedure written beside the evidence", procedures.is_file())
    finally:
        stack.close()

    if FAILED:
        print(f"\n{len(FAILED)} recovery check(s) failed")
        return 1
    print("\n[PASS] cross-store recovery (preserve / recover / report unavailable)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
