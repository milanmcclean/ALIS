"""RAG ingestion — seed the knowledge base from the organization's 25 years of records.

Pipeline: documents -> chunks -> embeddings (the manifest's embedding model) -> upsert into the
vector store (Qdrant, arriving in the later container phase). The Qdrant client is hidden behind
a VectorStore interface so this runs and validates WITHOUT Qdrant present (StubVectorStore), and
embeddings are produced by an injected embed_fn so the dry-run needs no live endpoint either.

Provenance is captured on every chunk (source document, chunk index, method, ingest run), so a
retrieved fact can always be traced to its origin — the RAG counterpart of the parser's
never-fabricate guarantee.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Protocol


@dataclass
class Chunk:
    text: str
    provenance: dict  # {source, doc_type, chunk_index, method, ingest_run}


@dataclass
class Point:
    id: str
    vector: list
    payload: dict  # text + provenance, stored alongside the vector for traceable retrieval


class VectorStore(Protocol):
    def upsert(self, points: list) -> int: ...
    def count(self) -> int: ...


@dataclass
class StubVectorStore:
    """In-memory stand-in for Qdrant — used for dry-run and tests (no Qdrant required)."""
    points: list = field(default_factory=list)

    def upsert(self, points: list) -> int:
        self.points.extend(points)
        return len(points)

    def count(self) -> int:
        return len(self.points)

    def search(self, query_vector: list, k: int = 5) -> list:
        """Cosine top-k with the same hit shape as Qdrant (.score, .payload). Upserts replace by id."""
        from types import SimpleNamespace
        qn = sum(x * x for x in query_vector) ** 0.5 or 1.0
        latest = {p.id: p for p in self.points}
        hits = []
        for p in latest.values():
            pn = sum(x * x for x in p.vector) ** 0.5 or 1.0
            score = sum(a * b for a, b in zip(query_vector, p.vector)) / (qn * pn)
            hits.append(SimpleNamespace(score=score, payload=p.payload))
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:k]


def _point_uuid(point_id: str) -> str:
    """Deterministic UUID from a human-readable point ID (source::chunk_index)."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, point_id))


class QdrantVectorStore:
    """Real Qdrant-backed store — live when the container stack is up."""

    def __init__(self, url: str, collection: str = "alis_kb", dim: int = 768):
        self.url = url
        self.collection = collection
        self.dim = dim
        self._client = None

    def _ensure(self):
        if self._client is None:
            from qdrant_client import QdrantClient
            self._client = QdrantClient(url=self.url, check_compatibility=False)
        return self._client

    def ensure_collection(self, dim: Optional[int] = None) -> None:
        """Create the collection if it does not already exist."""
        from qdrant_client.models import Distance, VectorParams
        client = self._ensure()
        existing = {c.name for c in client.get_collections().collections}
        if self.collection not in existing:
            client.create_collection(
                collection_name=self.collection,
                vectors_config=VectorParams(size=dim or self.dim, distance=Distance.COSINE),
            )

    def upsert(self, points: list) -> int:
        from qdrant_client.models import PointStruct
        client = self._ensure()
        client.upsert(
            collection_name=self.collection,
            points=[
                PointStruct(
                    id=_point_uuid(p.id),
                    vector=p.vector,
                    payload={**p.payload, "_original_id": p.id},
                )
                for p in points
            ],
        )
        return len(points)

    def search(self, query_vector: list, k: int = 5, ids: Optional[list] = None) -> list:
        """Return up to k scored hits (ScoredPoint objects with .id, .score and .payload), from `ids` if given."""
        query_filter = None
        if ids is not None:
            from qdrant_client.models import Filter, HasIdCondition
            query_filter = Filter(must=[HasIdCondition(has_id=ids)])
        result = self._ensure().query_points(
            collection_name=self.collection,
            query=query_vector,
            query_filter=query_filter,
            limit=k,
            with_payload=True,
        )
        return result.points

    def all_payloads(self) -> list:
        """Every point's (id, payload), read-only, for the lexical index."""
        out, offset = [], None
        while True:
            points, offset = self._ensure().scroll(
                collection_name=self.collection, limit=500, offset=offset, with_payload=True, with_vectors=False)
            out += [(p.id, p.payload or {}) for p in points]
            if offset is None:
                return out

    def fetch(self, ids: list) -> list:
        """The points as the store holds them right now, with vectors. An id it no longer has is simply absent."""
        return self._ensure().retrieve(collection_name=self.collection, ids=ids, with_payload=True, with_vectors=True)

    def count(self) -> int:
        return self._ensure().count(self.collection).count


def chunk_document(text: str, *, source: str, doc_type: str, ingest_run: str,
                   chunk_chars: int = 1200, overlap: int = 150,
                   start_index: int = 0, extra_provenance: Optional[dict] = None) -> list[Chunk]:
    """Split text into overlapping character windows, each carrying full provenance.

    start_index continues chunk numbering across calls for the SAME source (e.g. one call per PDF
    page) so chunk_index — and the point id derived from it — stays unique within a document.
    extra_provenance is merged into every chunk's provenance (structured source identity:
    source_project / source_relpath / source_filename / source_page) and NEVER overrides a base key.
    Both are optional, so existing callers are unaffected.
    """
    text = text.strip()
    if not text:
        return []
    extra = extra_provenance or {}
    chunks: list[Chunk] = []
    start = 0
    idx = start_index
    step = max(1, chunk_chars - overlap)
    while start < len(text):
        piece = text[start:start + chunk_chars]
        prov = {
            "source": source, "doc_type": doc_type, "chunk_index": idx,
            "source_chunk": idx, "method": "rag_ingest", "ingest_run": ingest_run,
        }
        for k, v in extra.items():
            prov.setdefault(k, v)  # structured extras never clobber the base keys
        chunks.append(Chunk(text=piece, provenance=prov))
        idx += 1
        start += step
    return chunks


def embed_chunks(chunks: list, embed_fn: Callable[[list], list]) -> list:
    """Embed chunk texts via the injected embed_fn."""
    if not chunks:
        return []
    vectors = embed_fn([c.text for c in chunks])
    points = []
    for i, (c, v) in enumerate(zip(chunks, vectors)):
        points.append(Point(
            id=f'{c.provenance["source"]}::{c.provenance["chunk_index"]}',
            vector=v,
            payload={"text": c.text, **c.provenance},
        ))
    return points


def ingest_documents(docs: list, embed_fn: Callable[[list], list], store: VectorStore,
                     *, ingest_run: str) -> dict:
    """Ingest [{source, doc_type, text}, ...] into the store. Returns a summary."""
    total_chunks = 0
    total_points = 0
    for d in docs:
        chunks = chunk_document(
            d["text"], source=d["source"], doc_type=d.get("doc_type", "unknown"),
            ingest_run=ingest_run,
        )
        total_chunks += len(chunks)
        points = embed_chunks(chunks, embed_fn)
        total_points += store.upsert(points)
    return {
        "documents": len(docs),
        "chunks": total_chunks,
        "points_upserted": total_points,
        "store_count": store.count(),
    }


def make_embed_fn(cfg: dict) -> Callable[[list], list]:
    """Production embed_fn backed by the embedding endpoint from config (OpenAI-compatible)."""
    from openai import OpenAI
    client = OpenAI(base_url=cfg["embedding_endpoint"], api_key="spark")
    model = cfg["embedding_model"]

    def embed(texts: list) -> list:
        resp = client.embeddings.create(model=model, input=texts)
        return [d.embedding for d in resp.data]

    return embed


# --- dry-run ---------------------------------------------------------------------------------

def _sample_docs() -> list:
    return [
        {"source": "sample_reference_package.txt", "doc_type": "reference_package",
         "text": "Project: Sample Project. Reference 420. Review date 2026-01-01. " * 60},
        {"source": "sample_standard_notes.txt", "doc_type": "standard_detail",
         "text": "General note: all values in this sample are illustrative unless noted otherwise. " * 60},
    ]


def dry_run(docs: Optional[list] = None) -> dict:
    """Validate the pipeline end to end WITHOUT Qdrant or a live embedder."""
    docs = docs if docs is not None else _sample_docs()
    store = StubVectorStore()

    def fake_embed(texts: list) -> list:
        return [[0.0] * 768 for _ in texts]

    summary = ingest_documents(docs, fake_embed, store, ingest_run="dryrun")
    summary["provenance_ok"] = all(
        all(k in p.payload for k in ("source", "doc_type", "chunk_index", "method"))
        for p in store.points
    )
    summary["vector_dim"] = len(store.points[0].vector) if store.points else 0
    return summary


if __name__ == "__main__":
    import json
    print(json.dumps(dry_run(), indent=2))
