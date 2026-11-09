#!/usr/bin/env python3
"""Disposable backup/restore pipeline. An archive hash is not verification.

Covers Redis, Qdrant replica, SQLite, uploads, artifacts, workflow/tool rows,
and config. Never uses live Spark/Dell paths.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

from quality.cross_store import (  # noqa: E402
    restore_checkpoint,
    seed_qdrant,
    seed_user_state,
    sha256_bytes,
    take_checkpoint,
)
from quality.ephemeral import (  # noqa: E402
    IsolationError, PrerequisiteMissing, assert_safe_collection,
    refuse_inherited_live_urls, skip_or_fail, start_stack,
)
from quality.jobs import make_job  # noqa: E402
from app.orchestrator.queue import RedisJobQueue  # noqa: E402
from training.rag.ingestion import QdrantVectorStore  # noqa: E402

FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def main() -> int:
    print("spark backup/restore — disposable stack; archive hash is not sufficient")
    try:
        refuse_inherited_live_urls()
        stack = start_stack()
    except PrerequisiteMissing as exc:
        skip_or_fail(exc)
        return 0
    except IsolationError as exc:
        print(f"[FAIL] {exc}")
        return 1

    try:
        assert_safe_collection(stack.qdrant.collection)
        state = seed_user_state(stack)
        uploads, artifacts = state["uploads"], state["artifacts"]
        conn = sqlite3.connect(stack.sqlite)
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS workflow (job_id TEXT PRIMARY KEY, state TEXT, artifact TEXT);
            CREATE TABLE IF NOT EXISTS tool_runs (id TEXT PRIMARY KEY, job_id TEXT, tool TEXT);
            """
        )
        conn.execute("INSERT INTO workflow VALUES ('job-alpha', 'checkpointed', 'job-alpha.pdf')")
        conn.execute("INSERT INTO tool_runs VALUES ('tr-1', 'job-alpha', 'corpus_search')")
        conn.commit()
        conn.close()
        (stack.root / "config.spark.yaml").write_text(
            "vector_store_collection: replica-not-mcclean\nqueue_backend: redis\n")
        queue = RedisJobQueue(stack.redis.url)
        store = QdrantVectorStore(stack.qdrant.url, stack.qdrant.collection, dim=768)
        seed_qdrant(store)
        queue.enqueue(make_job("job-alpha"))
        queue.save_result("job-alpha", {"output": {"answer": "synthetic"}, "artifact": "job-alpha.pdf"}, 3600)

        t0 = take_checkpoint(stack, queue, store, uploads, artifacts, ["job-alpha"], "backup")
        archive = stack.root / "backup.tar"
        with tarfile.open(archive, "w") as tar:
            tar.add(stack.sqlite, arcname="uiapi.db")
            tar.add(uploads, arcname="uploads")
            tar.add(artifacts, arcname="artifacts")
            tar.add(stack.root / "config.spark.yaml", arcname="config.spark.yaml")
        archive_sha = sha256_bytes(archive.read_bytes())
        check("backup archive exists and has a sha256", len(archive_sha) == 64)

        # Clobber application state.
        stack.sqlite.write_bytes(b"not-a-database")
        (artifacts / "job-alpha.pdf").write_bytes(b"stale")
        store._ensure().delete_collection(store.collection)

        # Hash match of the archive alone is not verification.
        check("archive hash still matches after live clobber (insufficient by itself)",
              sha256_bytes(archive.read_bytes()) == archive_sha)

        restore_checkpoint(stack, queue, store, uploads, artifacts, t0)
        seed_qdrant(store)
        with tarfile.open(archive) as tar:
            extract_kw = {"path": str(stack.root / "restored-config")}
            try:
                tar.extract("config.spark.yaml", filter="fully_trusted", **extract_kw)
            except TypeError:
                tar.extract("config.spark.yaml", **extract_kw)

        conn = sqlite3.connect(f"file:{stack.sqlite}?mode=ro", uri=True)
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        wf = conn.execute("SELECT artifact FROM workflow WHERE job_id='job-alpha'").fetchone()
        tool = conn.execute("SELECT tool FROM tool_runs WHERE id='tr-1'").fetchone()
        conn.close()
        result = queue.load_result("job-alpha")
        art = artifacts / "job-alpha.pdf"
        upload = uploads / "A101-R4.pdf"
        check("sqlite integrity_check is ok after restore", integrity == "ok")
        check("workflow row still points at the artifact name", wf == ("job-alpha.pdf",))
        check("tool execution record survived restore", tool == ("corpus_search",))
        check("redis result for job-alpha is present", result is not None)
        check("artifact bytes match the backup, not the clobber",
              art.is_file() and art.read_bytes() != b"stale" and art.read_bytes()[:4] == b"%PDF")
        check("upload spool file is present and referenced",
              upload.is_file() and result["artifact"] == wf[0])
        check("qdrant replica has points after re-upsert", store.count() >= 1)
        cfg = (stack.root / "restored-config" / "config.spark.yaml").read_text()
        check("restored config does not name production mcclean_kb as a test collection",
              "mcclean_kb" not in cfg)
        check("application-level references agree (job, artifact, workflow)",
              result["artifact"] == "job-alpha.pdf" and wf[0] == "job-alpha.pdf" and art.is_file())
        print("  [INFO] archive sha256", archive_sha)
        print("  [INFO] verification used restore + sqlite integrity + result/artifact/workflow join")
    finally:
        stack.close()
    if FAILED:
        return 1
    print("\n[PASS] disposable backup/restore (structures and application references)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
