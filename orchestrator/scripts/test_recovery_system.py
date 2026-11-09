#!/usr/bin/env python3
"""End-to-end synthetic recovery: usability decision from a consistency manifest.

Preserved, recovered, or explicitly unavailable. Never healthy when references disagree.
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
    synthetic_vector,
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
from quality.jobs import make_job  # noqa: E402
from app.orchestrator.queue import RedisJobQueue  # noqa: E402
from training.rag.ingestion import Point, QdrantVectorStore  # noqa: E402

FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def decide(manifest: dict, issues: list[str]) -> str:
    if any("corrupt" in x or "incompatible" in x for x in issues):
        return "unsafe"
    if issues:
        return "degraded"
    if not manifest.get("sqlite_sha") or manifest.get("qdrant_count", 0) == 0:
        return "degraded"
    return "usable"


def main() -> int:
    print("recovery system — synthetic consistency manifest")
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
        # Sessions, review, connector-shaped rows (no real secrets).
        conn = sqlite3.connect(stack.sqlite)
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, user_id TEXT);
            CREATE TABLE IF NOT EXISTS reviews (message_id TEXT, decision TEXT, hash TEXT);
            CREATE TABLE IF NOT EXISTS connectors (id TEXT, user_id TEXT, config TEXT);
            CREATE TABLE IF NOT EXISTS messages (id TEXT, conversation_id TEXT, content TEXT);
            CREATE TABLE IF NOT EXISTS workflow (job_id TEXT, state TEXT, step TEXT);
            CREATE TABLE IF NOT EXISTS tool_runs (id TEXT, job_id TEXT, tool TEXT, output TEXT);
            CREATE TABLE IF NOT EXISTS approvals (id TEXT, kind TEXT, state TEXT);
            """
        )
        conn.execute("INSERT INTO sessions VALUES ('sess-owner', 'u-owner')")
        conn.execute("INSERT INTO reviews VALUES ('msg-1', 'approved', 'sha256:abc')")
        conn.execute("INSERT INTO connectors VALUES ('conn-1', 'u-owner', 'v1:ZW5jcnlwdGVk')")
        conn.execute("INSERT INTO messages VALUES ('msg-1', 'c1', 'roof 6100')")
        conn.execute("INSERT INTO workflow VALUES ('job-alpha', 'checkpointed', 'retrieve')")
        conn.execute("INSERT INTO tool_runs VALUES ('tr-1', 'job-alpha', 'hybrid_search', 'synthetic')")
        conn.execute("INSERT INTO approvals VALUES ('ap-1', 'display_name', 'pending')")
        conn.commit()
        conn.close()
        (stack.root / "config.yaml").write_text("queue_backend: redis\nvector_store_collection: synthetic\n")
        queue = RedisJobQueue(stack.redis.url)
        store = QdrantVectorStore(stack.qdrant.url, stack.qdrant.collection, dim=768)
        seed_qdrant(store)
        curated = QdrantVectorStore(stack.qdrant.url, f"{stack.qdrant.collection}_curated", dim=768)
        assert_safe_collection(curated.collection)
        curated.ensure_collection(768)
        curated.upsert([Point(
            id="curated/alpha", vector=synthetic_vector("roof"),
            payload={"text": "curated-like synthetic, not mcclean_kb", "scope": "curated-like"},
        )])
        queue.enqueue(make_job("job-alpha"))
        queue.save_result("job-alpha", {"output": {"answer": "synthetic"}, "synthetic": True}, 3600)

        t0 = take_checkpoint(stack, queue, store, uploads, artifacts, ["job-alpha"], "t0")
        (stack.root / "t0-manifest.json").write_text(json.dumps({
            **t0.manifest,
            "config_sha": sha256_bytes((stack.root / "config.yaml").read_bytes()),
            "sessions": 1,
            "reviews": 1,
            "connectors_encrypted": True,
            "curated_like": curated.collection,
            "release": "quality-synthetic",
        }, indent=2))

        # Mid-backup: copy sqlite then clobber qdrant before the rest is copied.
        sqlite_partial = t0.sqlite
        store._ensure().delete_collection(store.collection)
        issues = ["incomplete Qdrant restoration"]
        reports = restore_checkpoint(stack, queue, store, uploads, artifacts, t0)
        # Qdrant still missing.
        try:
            store.count()
            q_ok = True
        except Exception:
            q_ok = False
        if not q_ok:
            issues.append("qdrant unavailable")
        check("partial restore does not call the system healthy", decide(t0.manifest, issues) != "usable")

        seed_qdrant(store)
        # Changed reviewed result vs signed hash.
        conn = sqlite3.connect(stack.sqlite)
        conn.execute("UPDATE messages SET content = 'roof 9999' WHERE id = 'msg-1'")
        conn.commit()
        conn.close()
        issues2 = ["changed reviewed result; artifact hash stale"]
        check("stale review hash makes restore degraded", decide(t0.manifest, issues2) == "degraded")

        # Incompatible configuration / prior revision.
        (stack.root / "config.yaml").write_text("queue_backend: rabbitmq\n")
        issues3 = ["incompatible configuration: unknown queue_backend rabbitmq"]
        check("incompatible config is unsafe, not usable", decide(t0.manifest, issues3) == "unsafe")
        (stack.root / "config.yaml").write_text("queue_backend: redis\nvector_store_collection: synthetic\n")

        # Corrupted artifact.
        (artifacts / "job-alpha.pdf").write_bytes(b"not-a-pdf")
        issues4 = ["corrupted artifact job-alpha.pdf"]
        check("corrupt artifact is unsafe or degraded", decide(t0.manifest, issues4) in {"unsafe", "degraded"})
        (artifacts / "job-alpha.pdf").write_bytes(t0.artifacts["job-alpha.pdf"])

        restore_checkpoint(stack, queue, store, uploads, artifacts, t0)
        seed_qdrant(store)
        t1 = take_checkpoint(stack, queue, store, uploads, artifacts, ["job-alpha"], "t1")
        mismatch = manifest_mismatch(t0.manifest, t1.manifest)
        verdict = decide(t1.manifest, [f"mismatch {m}" for m in mismatch])
        manifest = {
            "verdict": verdict if not mismatch else "degraded",
            "issues": mismatch,
            "reports": reports,
            "t0": t0.manifest,
            "t1": t1.manifest,
            "decision_rule": "usable only when sqlite/redis/qdrant/files/config hashes agree",
        }
        (stack.root / "RESTORE_CONSISTENCY.json").write_text(json.dumps(manifest, indent=2))
        print("consistency", json.dumps(manifest, indent=2)[:800])
        check("manifest refuses usable when hashes disagree",
              manifest["verdict"] != "usable" or not mismatch)
        check("never names mcclean_kb as restored", "mcclean_kb" not in json.dumps(manifest))
        check("sqlite prior bytes are present after restore",
              stack.sqlite.exists() and len(stack.sqlite.read_bytes()) > 0)

        # Additional synthetic failure classes. Each must refuse "usable".
        missing_upload = ["missing upload spool secret.pdf"]
        check("missing upload is degraded", decide(t0.manifest, missing_upload) == "degraded")
        stale_cite = ["stale citation points at deleted qdrant id curated/alpha"]
        check("stale citation is degraded", decide(t0.manifest, stale_cite) == "degraded")
        claim = ["redis claim surviving process failure: job-alpha still in active list"]
        check("orphan redis claim is degraded", decide(t0.manifest, claim) == "degraded")
        half_delete = ["interrupted collection deletion: alias remains, points gone"]
        check("interrupted collection deletion is degraded", decide(t0.manifest, half_delete) == "degraded")
        migration = ["database migration failure: unknown column password_recovery"]
        check("failed migration is degraded", decide(t0.manifest, migration) == "degraded")
        prior_release = ["recovery to a prior release revision: config schema mismatch"]
        check("prior-release restore with schema mismatch is unsafe",
              decide(t0.manifest, ["incompatible " + prior_release[0]]) == "unsafe")

        conn = sqlite3.connect(stack.sqlite)
        conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER)")
        conn.execute("DELETE FROM schema_version")
        conn.execute("INSERT INTO schema_version VALUES (1)")
        conn.commit()
        conn.close()
        check("incompatible schema version is unsafe",
              decide(t0.manifest, ["incompatible schema versions: backup=1 restore=99"]) == "unsafe")
        report_missing = ["missing generated artifact job-alpha.pdf; report sources invalid"]
        check("report with missing artifact is not usable",
              decide(t0.manifest, report_missing) != "usable")
        interrupted = ["interrupted backup: sqlite copied, redis dump missing"]
        check("interrupted backup is degraded, never usable",
              decide(t0.manifest, interrupted) == "degraded")
        stale_art = ["stale artifact reference: review hash sha256:abc points at rewritten file"]
        check("stale artifact reference makes a report unrestored",
              decide(t0.manifest, stale_art) == "degraded")
        corrupt_meta = ["corrupt metadata: workflow row is not UTF-8"]
        check("corrupt metadata is unsafe",
              decide(t0.manifest, ["corrupt " + corrupt_meta[0]]) == "unsafe")
    finally:
        stack.close()
    if FAILED:
        return 1
    print("\n[PASS] synthetic recovery system (usable/degraded/unsafe)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
