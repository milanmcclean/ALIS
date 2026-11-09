"""Query grounding across a session's uploads and the curated corpus, kept distinguishable.

Writes go only to the per-session collection. The curated retriever is read-only reference: its
passages keep their own citation form, so an answer shows which facts came from the uploaded document.
"""
from __future__ import annotations

from typing import Callable, Optional

from app.obs import get_logger

from .policy import session_collection, settings

_log = get_logger(__name__)

# In-process stores for the stub backend (local config and offline tests).
_stub_stores: dict[str, object] = {}


def session_store(cfg: dict, session_id: str):
    """The store an upload writes to. There is no parameter that can point it anywhere else."""
    name = session_collection(cfg, session_id)
    if cfg.get("vector_store_backend", "stub") == "qdrant":
        from training.rag.ingestion import QdrantVectorStore
        return QdrantVectorStore(url=cfg["vector_store_url"], collection=name,
                                 dim=int(cfg.get("embedding_dim") or 768))
    from training.rag.ingestion import StubVectorStore
    return _stub_stores.setdefault(name, StubVectorStore())


def drop_session_store(cfg: dict, session_id: str) -> None:
    name = session_collection(cfg, session_id)
    if cfg.get("vector_store_backend", "stub") == "qdrant":
        session_store(cfg, session_id)._ensure().delete_collection(collection_name=name)
    else:
        _stub_stores.pop(name, None)


def delete_upload_points(cfg: dict, session_id: str, upload_id: str) -> None:
    store = session_store(cfg, session_id)
    if cfg.get("vector_store_backend", "stub") == "qdrant":
        from qdrant_client.models import FieldCondition, Filter, MatchValue
        client = store._ensure()
        if client.collection_exists(store.collection):
            client.delete(collection_name=store.collection, points_selector=Filter(
                must=[FieldCondition(key="upload_id", match=MatchValue(value=upload_id))]))
    else:
        store.points[:] = [p for p in store.points if p.payload.get("upload_id") != upload_id]


def session_embed_fn(cfg: dict) -> Callable[[list], list]:
    """Batch embed through the configured embedding backend (kind "embedding")."""
    from app.rag import make_embedder
    embedder = make_embedder(cfg)
    many = getattr(embedder, "embed_many", None)
    return many if many else (lambda texts: [embedder.embed(t) for t in texts])


class SessionRetriever:
    """Same .search() contract as the other retrievers, so every agent works unchanged.

    Session hits come first. A few curated hits follow as reference. Each passage's provenance has
    source_scope "session" or "curated", and the citation note differs between the two.
    """

    def __init__(self, session_retriever, curated, *, curated_k: int = 3, on_search: Optional[Callable] = None):
        self.session = session_retriever
        self.curated = curated
        self.curated_k = curated_k
        self.on_search = on_search

    def search(self, query: str, k: int = 5, min_score: Optional[float] = None) -> list:
        if self.on_search:
            self.on_search()
        try:
            own = self.session.search(query, k=k, min_score=min_score)
        except Exception as e:  # noqa: BLE001 — e.g. nothing indexed yet: answer from what exists, and log it
            _log.warning("session search failed, using curated only: %r", e)
            own = []
        reference = []
        if self.curated is not None:
            reference = self.curated.search(query, k=self.curated_k)
            for p in reference:
                p.value.provenance.source_scope = "curated"
        return own + reference


def make_session_retriever(cfg: dict, session_id: str, curated) -> SessionRetriever:
    from training.rag.retrieval import QdrantRetriever

    from . import sessions
    limits = settings(cfg)
    floor = limits["session_min_score"]
    floor = float(cfg.get("rag_min_score", 0.0) if floor is None else floor)
    own = QdrantRetriever(store=session_store(cfg, session_id), embed_fn=session_embed_fn(cfg), min_score=floor)
    return SessionRetriever(own, curated, curated_k=int(limits["curated_reference_k"]),
                            on_search=lambda: sessions.touch(cfg, session_id))
