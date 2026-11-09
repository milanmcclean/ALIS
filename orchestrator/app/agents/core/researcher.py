"""Researcher — retrieve relevant context from the RAG knowledge base, WITH provenance.

Retrieval runs over the vector store from training/rag (Qdrant in production, StubVectorStore
now — the Qdrant container phase is later). Every returned passage carries its real source from
the stored payload. The Researcher NEVER fabricates a citation: if nothing relevant is found, it
returns no passages and flags the result for review rather than inventing a source.

On the PC bench the stub store is seeded in-process (or left empty); on the Spark it binds to the
seeded Qdrant collection. Retrieval scoring here is a lightweight lexical overlap so it runs with
no live embedder; the production path swaps in vector search behind the same interface.
"""
from __future__ import annotations

from dataclasses import dataclass

from schemas.common import (
    ExtractionMethod,
    Provenance,
    ProvenancedValue,
    VerificationState,
)
from schemas.common import ModelTier

from .base import Agent, AgentResult

try:  # the rag package lives in the tree; import is best-effort so core stays importable
    from training.rag.ingestion import StubVectorStore
except Exception:  # pragma: no cover
    StubVectorStore = None  # type: ignore


@dataclass
class Passage:
    """A retrieved passage as a provenanced value — text + where it came from + relevance."""
    value: ProvenancedValue  # value=text, provenance carries the source (method=retrieval)
    score: float


def _score(query: str, text: str) -> float:
    """Lexical overlap in [0,1] — a stand-in for vector similarity that needs no embedder."""
    q = {w for w in query.lower().split() if len(w) > 2}
    if not q:
        return 0.0
    t = text.lower()
    return sum(1 for w in q if w in t) / len(q)


class Retriever:
    """Wraps a vector store and turns hits into provenanced Passages. Stub-backed by default."""

    def __init__(self, store=None):
        self.store = store

    def search(self, query: str, k: int = 3, min_score: float = 0.34) -> list[Passage]:
        if self.store is None or not getattr(self.store, "points", None):
            return []
        scored = []
        for p in self.store.points:
            text = p.payload.get("text", "")
            s = _score(query, text)
            if s >= min_score:
                prov = Provenance(
                    method=ExtractionMethod.retrieval,
                    confidence=round(s, 3),
                    verification=VerificationState.unverified,
                    note=f"retrieved-from-kb: {p.payload.get('source', 'unknown')}"
                         f"#chunk{p.payload.get('chunk_index', '?')}",
                )
                scored.append(Passage(value=ProvenancedValue(value=text, provenance=prov), score=s))
        scored.sort(key=lambda x: x.score, reverse=True)
        return scored[:k]


class Researcher(Agent):
    name = "researcher"
    model_tier = ModelTier.everyday

    def __init__(self, cfg: dict, retriever: Retriever | None = None, llm=None):
        super().__init__(cfg, llm=llm)
        self.retriever = retriever or Retriever()

    def run(self, task: str, context: dict | None = None) -> AgentResult:
        k = (context or {}).get("k")
        passages = self.retriever.search(task, k=k) if k else self.retriever.search(task)
        found = bool(passages)
        prov = self._prov(
            method=ExtractionMethod.retrieval,
            confidence=passages[0].score if found else 0.0,
            note=f"{len(passages)} passage(s) for query" if found
                 else "no relevant passage in KB — not fabricating a citation",
            verification=VerificationState.unverified if found else VerificationState.flagged,
        )
        return AgentResult(
            output=passages,
            provenance=prov,
            requires_human_review=not found,  # nothing found => a human should look
            detail=f"{len(passages)} passage(s)",
        )
