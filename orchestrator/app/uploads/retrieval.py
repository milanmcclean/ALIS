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


class SessionUnavailable(Exception):
    """The uploaded document's index could NOT be searched — its ingestion failed or is still pending, or
    the per-session collection is missing. This is distinct from a search that succeeded and simply found
    nothing: a caller must report "the uploaded document can't be accessed" and never (a) substitute
    unrelated curated-corpus material as the evidentiary basis, nor (b) represent the failure as proof the
    information is absent from the document."""


class SessionRetriever:
    """Same .search() contract as the other retrievers, so every agent works unchanged.

    Session hits come first. A few curated hits follow as reference. Each passage's provenance has
    source_scope "session" or "curated", and the citation note differs between the two.

    If the session search FAILS (the uploaded document is unavailable), this raises SessionUnavailable
    rather than falling back to the curated corpus — a request scoped to an uploaded document must never be
    answered from unrelated organizational documents. Curated hits are added only as separately-attributed
    reference ALONGSIDE a session search that actually succeeded (including one that found nothing).
    """

    def __init__(self, session_retriever, curated, *, curated_k: int = 3, on_search: Optional[Callable] = None,
                 curated_reference: bool = True):
        self.session = session_retriever
        self.curated = curated
        self.curated_k = curated_k
        self.on_search = on_search
        # curated_reference=False means the request is RESTRICTED to the uploaded document: no curated-corpus
        # evidence is added even when a successful session search finds nothing (the capability reports the
        # document does not establish the answer). True keeps curated hits as separately-attributed reference
        # alongside a successful session search — for requests that explicitly allow organizational context.
        self.curated_reference = curated_reference

    def search(self, query: str, k: int = 5, min_score: Optional[float] = None) -> list:
        if self.on_search:
            self.on_search()
        try:
            # A document-wide enumeration / "what is not specified" question must be answered from the WHOLE
            # uploaded document, not a top-k relevance slice that can drop a page holding part of the answer
            # (for example a quantities page that shares none of the question's words). Fall back to top-k if the
            # backend can't enumerate its points.
            from app.query_scope import document_coverage_intent
            own = []
            if document_coverage_intent(query) and hasattr(self.session, "document_passages"):
                own = self.session.document_passages(query)
            if not own:
                own = self.session.search(query, k=k, min_score=min_score)
        except Exception as e:  # noqa: BLE001 — the uploaded document is unavailable (ingest failed/pending)
            # NEVER silently substitute the curated corpus for a document-scoped request. Signal the
            # unavailable document distinctly, so the capability returns an actionable unavailable state.
            _log.warning("session search unavailable (not substituting curated): %r", e)
            raise SessionUnavailable(str(e)) from e
        reference = []
        if self.curated is not None and self.curated_reference:
            reference = self.curated.search(query, k=self.curated_k)
            for p in reference:
                p.value.provenance.source_scope = "curated"
        return own + reference


def make_session_retriever(cfg: dict, session_id: str, curated, *, curated_reference: bool = True) -> SessionRetriever:
    from training.rag.retrieval import QdrantRetriever

    from . import sessions
    limits = settings(cfg)
    floor = limits["session_min_score"]
    floor = float(cfg.get("rag_min_score", 0.0) if floor is None else floor)
    own = QdrantRetriever(store=session_store(cfg, session_id), embed_fn=session_embed_fn(cfg), min_score=floor, cfg=cfg)
    return SessionRetriever(own, curated, curated_k=int(limits["curated_reference_k"]),
                            on_search=lambda: sessions.touch(cfg, session_id),
                            curated_reference=curated_reference)
