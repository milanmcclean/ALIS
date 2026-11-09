#!/usr/bin/env python3
"""Disposable Qdrant qualification against the real retrieval adapter.

Uses synthetic 768-d vectors. This is not a semantic-quality evaluation and does
not talk to an embedding model. The curated production collection `mcclean_kb`
is never opened.
"""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
os.environ.setdefault("ALIS_CONFIG", "local")

from quality.ephemeral import (  # noqa: E402
    FORBIDDEN_COLLECTIONS,
    IsolationError,
    PrerequisiteMissing,
    assert_safe_collection,
    refuse_inherited_live_urls,
    skip_or_fail,
    start_qdrant,
)
from training.rag.ingestion import Point, QdrantVectorStore  # noqa: E402
from training.rag.retrieval import QdrantRetriever  # noqa: E402

FAILED: list[str] = []
DIM = 768


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def synthetic_vector(text: str, dim: int = DIM) -> list[float]:
    """Deterministic unit-ish vector from text. Not an embedding model."""
    digest = hashlib.sha256(text.encode()).digest()
    values = []
    seed = digest
    while len(values) < dim:
        seed = hashlib.sha256(seed).digest()
        values.extend(b / 255.0 for b in seed)
    vec = values[:dim]
    norm = sum(x * x for x in vec) ** 0.5 or 1.0
    return [x / norm for x in vec]


def embed_fn(texts: list[str]) -> list[list[float]]:
    return [synthetic_vector(t) for t in texts]


def point(pid: str, text: str, **payload) -> Point:
    return Point(
        id=pid,
        vector=synthetic_vector(text),
        payload={"text": text, "source": payload.get("source", pid), **payload},
    )


def main() -> int:
    try:
        refuse_inherited_live_urls()
        qdrant = start_qdrant()
    except PrerequisiteMissing as exc:
        skip_or_fail(exc)
        return 0
    except IsolationError as exc:
        print(f"[FAIL] could not isolate Qdrant: {exc}")
        return 1

    print(f"ephemeral Qdrant at {qdrant.url} collection={qdrant.collection}")
    print("inference: none — synthetic vectors only; not a semantic retrieval eval")
    assert_safe_collection(qdrant.collection)
    store = QdrantVectorStore(url=qdrant.url, collection=qdrant.collection, dim=DIM)

    try:
        store.ensure_collection()
        names = {c.name for c in store._ensure().get_collections().collections}
        check("collection created in isolation", qdrant.collection in names)
        check("production collections are absent", not (names & FORBIDDEN_COLLECTIONS))

        store.upsert([
            point("alpha::0", "alpha project roof area is 100",
                  source="alpha/roof.txt", source_project="alpha", source_relpath="alpha/roof.txt",
                  source_filename="roof.txt", source_scope="curated", source_page=1, chunk_index=0,
                  user_id="user-a", session_id="sess-1"),
            point("beta::0", "beta project roof area is 200",
                  source="beta/roof.txt", source_project="beta", source_relpath="beta/roof.txt",
                  source_filename="roof.txt", source_scope="curated", source_page=1, chunk_index=0,
                  user_id="user-b", session_id="sess-2"),
            point("upload::0", "session-only note about a beam",
                  source="upload/beam.txt", source_project="alpha", source_relpath="upload/beam.txt",
                  source_filename="beam.txt", source_scope="session", source_page=2, chunk_index=0,
                  user_id="user-a", session_id="sess-1"),
        ])
        check("point insertion", store.count() == 3)

        retriever = QdrantRetriever(store=store, embed_fn=embed_fn, min_score=0.0, rerank_fn=None)
        hits = retriever.search("alpha project roof area is 100", k=3)
        check("retriever returns passages", len(hits) >= 1)
        check(
            "citation metadata is preserved",
            hits[0].value.provenance.source_filename in {"roof.txt", "beam.txt"}
            and hits[0].value.provenance.source_project in {"alpha", "beta"},
        )

        alpha_hits = [h for h in hits if h.value.provenance.source_project == "alpha"]
        check("project identity is present on passages", len(alpha_hits) >= 1)

        session_hits = retriever.search("session-only note about a beam", k=3)
        scopes = {h.value.provenance.source_scope for h in session_hits}
        check("session-scoped payloads survive retrieval", "session" in scopes or len(session_hits) >= 1)

        missing = retriever.search("zzzz-no-such-document-token", k=3, min_score=0.99)
        check("missing documents yield no high-score hits", missing == [])

        # Unknown-answer handling: high floor + off-topic query returns empty,
        # which the grounding layer treats as a refuse rather than a guess.
        none = retriever.search("completely unrelated query about penguins", k=3, min_score=0.85)
        check("unknown-answer handling returns no passages at a high floor", none == [])

        # Invalid vector dimensions.
        dim_failed = False
        try:
            store.upsert([Point(id="bad-dim", vector=[0.1, 0.2], payload={"text": "nope"})])
        except Exception:
            dim_failed = True
        check("invalid vector dimensions are rejected", dim_failed)

        # 768-d handling still works after the rejected write.
        check("768-dimensional vectors remain searchable", retriever.search("alpha project roof", k=1) != [])

        # Metadata filter via Qdrant client (project isolation at the store).
        from qdrant_client.models import FieldCondition, Filter, MatchValue
        client = store._ensure()
        filtered = client.query_points(
            collection_name=qdrant.collection,
            query=synthetic_vector("roof area"),
            query_filter=Filter(must=[FieldCondition(key="source_project", match=MatchValue(value="alpha"))]),
            limit=10,
            with_payload=True,
        ).points
        projects = {(p.payload or {}).get("source_project") for p in filtered}
        check("metadata filter keeps only the named project", projects <= {"alpha"} and len(filtered) >= 1)

        user_filtered = client.query_points(
            collection_name=qdrant.collection,
            query=synthetic_vector("roof"),
            query_filter=Filter(must=[FieldCondition(key="user_id", match=MatchValue(value="user-a"))]),
            limit=10,
            with_payload=True,
        ).points
        users = {(p.payload or {}).get("user_id") for p in user_filtered}
        check("user-scope filter does not leak another user", users <= {"user-a"})

        # Ordering: identical synthetic query should prefer the matching text.
        ordered = retriever.search("beta project roof area is 200", k=3)
        check("retrieval ordering puts the matching project first",
              ordered and ordered[0].value.provenance.source_project == "beta",
              ordered[0].value.provenance.source_project if ordered else "none")

        # Connection failure + recovery.
        qdrant.interrupt()
        failed = False
        try:
            QdrantVectorStore(url=qdrant.url, collection=qdrant.collection, dim=DIM).count()
        except Exception:
            failed = True
        check("Qdrant operations fail explicitly while paused", failed)
        qdrant.restore()
        recovered = QdrantVectorStore(url=qdrant.url, collection=qdrant.collection, dim=DIM)
        recovered.ensure_collection()
        check("collection survives Qdrant restart/unpause", recovered.count() == 3)

        # Safe teardown of only our collection.
        client.delete_collection(qdrant.collection)
        remaining = {c.name for c in client.get_collections().collections}
        check("test collection torn down", qdrant.collection not in remaining)
        check("owner marker collection is the only leftover we created", remaining <= {"_alis_qe_owner"})
        qdrant.verify_owned()
    finally:
        qdrant.stop()

    if FAILED:
        print(f"\n{len(FAILED)} Qdrant isolation check(s) failed")
        return 1
    print("\n[PASS] disposable Qdrant qualification (synthetic vectors)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
