"""Cross-store disaster-recovery scenarios on a disposable IsolatedStack.

Covers SQLite, Redis, Qdrant, uploaded documents, processing manifests, generated
artifacts, and user-owned state. Never opens Spark, Dell, or mcclean_kb.

Acceptance: data is preserved, safely recovered, or explicitly reported unavailable.
No fabricated completion. No silent data loss.
"""
from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from quality.ephemeral import IsolatedStack, assert_safe_collection
from app.orchestrator.queue import RedisJobQueue
from training.rag.ingestion import Point, QdrantVectorStore


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def synthetic_vector(text: str, dim: int = 768) -> list[float]:
    digest = hashlib.sha256(text.encode()).digest()
    values: list[float] = []
    seed = digest
    while len(values) < dim:
        seed = hashlib.sha256(seed).digest()
        values.extend(b / 255.0 for b in seed)
    vec = values[:dim]
    norm = sum(x * x for x in vec) ** 0.5 or 1.0
    return [x / norm for x in vec]


def _dir_bytes(directory: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in directory.glob("*") if p.is_file()}


def _write_dir(directory: Path, files: dict[str, bytes]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (directory / name).write_bytes(data)


@dataclass
class Checkpoint:
    label: str
    sqlite: bytes
    redis_jobs: dict[str, str]
    qdrant_points: list[dict]
    uploads: dict[str, bytes]
    artifacts: dict[str, bytes]
    manifest: dict[str, Any]


def take_checkpoint(stack: IsolatedStack, queue: RedisJobQueue, store: QdrantVectorStore,
                    uploads_dir: Path, artifacts_dir: Path, job_ids: list[str],
                    label: str) -> Checkpoint:
    assert_safe_collection(store.collection)
    client = queue._r()
    redis_jobs = {}
    for jid in job_ids:
        raw = client.get(f"{queue._JOB_PREFIX}{jid}")
        if raw:
            redis_jobs[jid] = raw
    qdrant_points = [{"id": str(pid), "payload": payload} for pid, payload in store.all_payloads()]
    uploads = _dir_bytes(uploads_dir)
    artifacts = _dir_bytes(artifacts_dir)
    sqlite = stack.sqlite.read_bytes() if stack.sqlite.exists() else b""
    manifest = {
        "label": label,
        "sqlite_sha": sha256_bytes(sqlite) if sqlite else None,
        "redis_jobs": sorted(redis_jobs),
        "qdrant_count": len(qdrant_points),
        "upload_names": sorted(uploads),
        "artifact_names": sorted(artifacts),
        "collection": store.collection,
    }
    return Checkpoint(label, sqlite, redis_jobs, qdrant_points, uploads, artifacts, manifest)


def restore_checkpoint(stack: IsolatedStack, queue: RedisJobQueue, store: QdrantVectorStore,
                       uploads_dir: Path, artifacts_dir: Path, checkpoint: Checkpoint) -> list[str]:
    """Restore what the checkpoint holds. Report, do not invent, anything it does not hold."""
    reports: list[str] = []
    if checkpoint.sqlite:
        stack.sqlite.write_bytes(checkpoint.sqlite)
        reports.append("sqlite restored from checkpoint bytes")
    else:
        reports.append("sqlite unavailable in this checkpoint")
    client = queue._r()
    for jid, raw in checkpoint.redis_jobs.items():
        client.set(f"{queue._JOB_PREFIX}{jid}", raw)
    reports.append(f"redis restored {len(checkpoint.redis_jobs)} job envelope(s)")
    _write_dir(uploads_dir, checkpoint.uploads)
    _write_dir(artifacts_dir, checkpoint.artifacts)
    if checkpoint.qdrant_points:
        reports.append(
            f"qdrant payload inventory recorded ({len(checkpoint.qdrant_points)}); "
            "vectors are re-upserted only when the caller supplies them"
        )
    else:
        reports.append("qdrant points unavailable in this checkpoint")
    return reports


def manifest_mismatch(a: dict, b: dict) -> list[str]:
    issues = []
    for key in ("sqlite_sha", "qdrant_count", "collection"):
        if a.get(key) != b.get(key):
            issues.append(f"{key}: {a.get(key)!r} vs {b.get(key)!r}")
    if set(a.get("redis_jobs") or []) != set(b.get("redis_jobs") or []):
        issues.append("redis job set differs")
    return issues


def seed_user_state(stack: IsolatedStack) -> dict[str, Any]:
    """Write a synthetic sqlite + upload + artifact tree. Not a live BFF."""
    stack.sqlite.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(stack.sqlite)
    conn.executescript(
        """
        CREATE TABLE users (id TEXT PRIMARY KEY, username TEXT);
        CREATE TABLE conversations (id TEXT PRIMARY KEY, user_id TEXT, title TEXT);
        CREATE TABLE jobs (job_id TEXT PRIMARY KEY, conversation_id TEXT, user_id TEXT, saved INTEGER);
        CREATE TABLE uploads (upload_id TEXT PRIMARY KEY, conversation_id TEXT, user_id TEXT,
                              job_id TEXT, filename TEXT, size INTEGER, sha256 TEXT);
        """
    )
    conn.execute("INSERT INTO users VALUES ('u-owner', 'owner')")
    conn.execute("INSERT INTO conversations VALUES ('c1', 'u-owner', 'alpha')")
    conn.execute("INSERT INTO jobs VALUES ('job-alpha', 'c1', 'u-owner', 0)")
    conn.execute(
        "INSERT INTO uploads VALUES ('up-1', 'c1', 'u-owner', 'job-alpha', 'A101-R4.pdf', 12, 'deadbeef')"
    )
    conn.commit()
    conn.close()
    uploads = stack.root / "uploads"
    artifacts = stack.root / "artifacts"
    uploads.mkdir(parents=True, exist_ok=True)
    artifacts.mkdir(parents=True, exist_ok=True)
    pdf = b"%PDF-1.4\n%synthetic-owner-plan\n"
    (uploads / "A101-R4.pdf").write_bytes(pdf)
    (artifacts / "job-alpha.pdf").write_bytes(b"%PDF-1.4\n%annotated-synthetic\n")
    return {"uploads": uploads, "artifacts": artifacts, "pdf": pdf}


def seed_qdrant(store: QdrantVectorStore) -> None:
    assert_safe_collection(store.collection)
    store.ensure_collection(768)
    store.upsert([
        Point(id="alpha/A101-R4", vector=synthetic_vector("roof 6100"),
              payload={"text": "Building Alpha main roof area is 6,100 SF.", "source": "A101-R4.pdf"}),
        Point(id="alpha/A201", vector=synthetic_vector("pool fence"),
              payload={"text": "MIN. 5'-0\" HIGH POOL SECURITY FENCE", "source": "A201-notes.pdf"}),
    ])
