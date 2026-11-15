"""RAG retrieval — search the Qdrant knowledge base, return provenanced Passages.

QdrantRetriever implements the same .search() interface as the lexical Retriever in
app.agents.core.researcher, so the Researcher agent accepts it via duck typing. It searches by meaning and by
the question's own words (training/rag/hybrid.py), then asks the model which candidates answer the question.

make_retriever(cfg) is the factory the orchestrator/server use to inject the right backend.
"""
from __future__ import annotations

import logging
import math
import re
import threading
import time
from typing import Callable, Optional

from schemas.common import ExtractionMethod, Provenance, ProvenancedValue, VerificationState
from training.rag.hybrid import Doc, LexicalIndex, hybrid_rank

_log = logging.getLogger("alis.retrieval")

# What the search considers before narrowing to k: candidates from each list, and how many the model is shown.
CANDIDATE_POOL = 50
RERANK_CANDIDATES = 40
RERANK_MAX_PICKS = 3
RERANK_PASSAGE_CHARS = 500
# A document-wide coverage scan (enumeration / "what is not specified") returns the whole uploaded document
# rather than a top-k relevance slice, bounded so the grounding prompt stays sane. A session upload is small;
# this comfortably covers a full ROM, and the orchestrator still discloses any sheets that were not indexed.
DOCUMENT_SCAN_MAX = 120
# A curated reference beside an upload's own passages asks for fewer than this, and doesn't need the model's time.
RERANK_MIN_K = 5
# A passage below the cosine floor still counts as relevant if it holds this share of the question's terms,
# weighted by rarity. Off-topic questions measure about 0.25 at their best.
LEXICAL_RELEVANCE = 0.6
# Inside a project the question names, that match has already said much of what relevance means. A one-line note on
# a long sheet scores low on cosine, and it's what the question is after.
LEXICAL_RELEVANCE_IN_PROJECT = 0.4
LEXICAL_INDEX_TTL_S = 30.0


def _project_of(relpath):
    """First path component of a relpath (the legible project), or None."""
    if not relpath:
        return None
    parts = str(relpath).replace("\\", "/").strip("/").split("/")
    return parts[0] if parts and parts[0] else None


def _filename_of(relpath):
    """Basename of a relpath, or None."""
    if not relpath:
        return None
    return str(relpath).replace("\\", "/").rstrip("/").split("/")[-1] or None


def make_retriever(cfg: dict, embed_fn: Optional[Callable] = None):
    """Return a QdrantRetriever (when vector_store_backend=qdrant) or the stub Retriever."""
    backend = cfg.get("vector_store_backend", "stub")
    if backend == "qdrant":
        from training.rag.ingestion import QdrantVectorStore, make_embed_fn as _make_ef
        store = QdrantVectorStore(url=cfg["vector_store_url"],
                                  collection=cfg.get("vector_store_collection", "alis_kb"))
        # Ensure the collection exists so an EMPTY knowledge base returns [] (-> graceful refuse)
        # rather than a "collection not found" error. Idempotent; dim must match the embedder (768).
        store.ensure_collection()
        ef = embed_fn or _make_ef(cfg)
        min_score = float(cfg.get("rag_min_score", 0.55))
        return QdrantRetriever(store=store, embed_fn=ef, min_score=min_score, rerank_fn=make_llm_rerank(cfg), cfg=cfg)
    # stub path — lexical retriever over an empty store (safe default)
    from app.agents.core.researcher import Retriever
    return Retriever()


def make_llm_rerank(cfg: dict) -> Optional[Callable]:
    """The model picks which candidates answer the question. None when no model is configured."""
    if not cfg.get("rag_llm_rerank", True) or not cfg.get("model_endpoint"):
        return None
    from app.agents.core.base import LLMClient
    llm = LLMClient(cfg, timeout=30.0)

    def rerank(query: str, candidates: list) -> list:
        listing = "\n\n".join(
            f"[{n}] ({name}) {text}" for n, (name, text) in enumerate(candidates))
        reply = llm.complete(
            f"Question: {query}\n\nPassages:\n{listing}\n\nWhich passages directly answer the question? Reply with "
            f"only a JSON list of passage numbers, best first, at most {RERANK_MAX_PICKS}. Reply [] if none do.",
            max_tokens=60, temperature=0.0)  # the same question gets the same sources
        found = re.search(r"\[[\d,\s]*\]", reply)
        return [int(n) for n in re.findall(r"\d+", found.group(0))] if found else []
    return rerank


def _cosine(a: list, b: list) -> float:
    return sum(x * y for x, y in zip(a, b)) / ((math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))) or 1.0)


class QdrantRetriever:
    """Hybrid retriever backed by the live Qdrant collection.

    Candidates come from the vector search, a lexical search, and a vector search of any file the question
    names. They are merged and reranked, the model picks from the best of them, and each passage goes out with
    method=retrieval provenance, so every surfaced fact carries its source — the same never-fabricate guarantee
    as the lexical stub. A store without all_payloads (the in-memory stub) gets the vector search alone.
    """

    def __init__(self, store, embed_fn: Callable[[list], list], min_score: float = 0.0,
                 rerank_fn: Optional[Callable] = None, cfg: Optional[dict] = None):
        self.store = store
        self.embed_fn = embed_fn
        # Kept so the default-off evidence flags (e.g. lexical_mutation_aware) can be read from the loaded
        # config, not only the environment — flag(cfg, ...) checks the cfg key first. Without this the cfg-key
        # mechanism documented in app.evidence.config was silently inert (self.cfg was never set).
        self.cfg = cfg
        # Relevance floor: a cosine hit below this is treated as NO match, so an off-topic query
        # returns [] and the grounding layer REFUSES rather than surfacing weak, irrelevant chunks.
        # Measured on nomic-embed: on-topic tops ~0.62-0.69, off-topic ~0.44-0.52.
        self.min_score = min_score
        self.rerank_fn = rerank_fn
        self._index: Optional[LexicalIndex] = None
        self._index_ids: dict = {}
        self._index_count = -1
        self._index_sig = None
        self._index_session = False
        self._index_checked = 0.0
        self._index_lock = threading.Lock()

    def _mutation_aware(self) -> bool:
        """Whether to use the content-aware invalidation signal (default-off flag). Never let the flag lookup
        break retrieval — any failure falls back to the legacy count-only signal."""
        try:
            from app.evidence.config import flag
            return flag(getattr(self, "cfg", None), "lexical_mutation_aware")
        except Exception:  # noqa: BLE001 — invalidation policy must not crash a search
            return False

    def _lexical_index(self) -> Optional[LexicalIndex]:
        """The lexical index, rebuilt when the collection changes. The legacy signal is the point count; with
        the mutation-aware flag on, it is a CONTENT signature (id + text + scope metadata over every point),
        which also catches same-count mutations — content replaced in place, a point swapped, or revision/scope
        metadata changed. Stale entries still can't reach an answer, because search re-reads every candidate
        from the store, but the correct candidates are now selected after such a mutation."""
        if not hasattr(self.store, "all_payloads"):
            return None
        with self._index_lock:
            now = time.monotonic()
            if self._index is None or now - self._index_checked >= LEXICAL_INDEX_TTL_S:
                self._index_checked = now
                if self._mutation_aware():
                    points = self.store.all_payloads()
                    from app.evidence.lexical_cache import content_signature
                    sig = ("content", len(points), content_signature(points))
                else:
                    points = None
                    sig = ("count", self.store.count())
                if sig != self._index_sig:
                    if points is None:
                        points = self.store.all_payloads()
                    self._index = LexicalIndex(Doc(pid, p.get("text") or "", p.get("source_relpath") or p.get("source") or "")
                                               for pid, p in points)
                    self._index_ids = {pid: i for i, (pid, _) in enumerate(points)}
                    # A collection holding only a conversation's own uploads (every point is session-scoped). The
                    # curated collection never is, so nothing about curated retrieval depends on this.
                    self._index_session = bool(points) and all(
                        (p or {}).get("source_scope") == "session" for _pid, p in points)
                    self._index_sig = sig
                    self._index_count = len(points)
            return self._index

    def project_terms(self, query: str) -> set:
        """What the projects named in a question are matched on. Empty without a lexical index."""
        index = self._lexical_index()
        return index.project_terms(query) if index else set()

    def document_passages(self, query: str, limit: int = DOCUMENT_SCAN_MAX) -> list:
        """Whole-document coverage: EVERY stored chunk as a Passage, in document order (source_page, then
        chunk_index), bounded by `limit`. For a document-wide enumeration / "what is not specified" question,
        where a top-k relevance slice silently drops a page that holds part of the answer (e.g. a quantities
        page that doesn't share the question's 'systems' vocabulary). Returns [] if the store can't enumerate
        its points (the in-memory stub) — the caller then falls back to the normal top-k search."""
        if not hasattr(self.store, "all_payloads"):
            return []
        from training.rag.hybrid import query_terms, tokens as _toks
        points = self.store.all_payloads()

        def _order(item):
            _pid, pl = item
            page = pl.get("source_page")
            chunk = pl.get("chunk_index")
            return (page if isinstance(page, int) else 1_000_000_000,
                    chunk if isinstance(chunk, int) else 0)

        points = sorted(points, key=_order)[: max(1, int(limit))]
        qt = set(query_terms(query))
        out = []
        for _pid, pl in points:
            held = (len(qt & set(_toks(pl.get("text") or ""))) / len(qt)) if qt else 0.0
            out.append(self._passage(pl, round(max(held, 0.0), 4)))
        return out

    def search(self, query: str, k: int = 5, min_score: Optional[float] = None):
        """Return up to k list[Passage] for the query, best first, with provenance.

        The effective relevance floor is the per-call min_score when given, else self.min_score
        (the configured default). A passage below it stays only if it holds most of the question's terms, or the
        model picked it, so an off-topic query yields no passages.
        """
        threshold = self.min_score if min_score is None else min_score
        vector = self.embed_fn([query])[0]
        index = self._lexical_index()
        if not index:
            return [self._passage(hit.payload or {}, float(hit.score))
                    for hit in self.store.search(vector, k=k) if float(hit.score) >= threshold]
        return self._hybrid_search(query, vector, k, threshold, index)

    def _hybrid_search(self, query: str, vector: list, k: int, threshold: float, index: LexicalIndex) -> list:
        def known(hits):
            return [(self._index_ids[h.id], float(h.score)) for h in hits if h.id in self._index_ids]

        dense = known(self.store.search(vector, k=CANDIDATE_POOL))
        # A named project narrows this list to that project. Otherwise, to any file sharing a rare term with the question.
        names = index.project_terms(query)
        named = sorted(i for i in range(len(index)) if index.names_any(i, names)) if names else sorted(index.named_docs(query))
        named_dense = known(self.store.search(vector, k=CANDIDATE_POOL, ids=[index.docs[i].id for i in named])) if named else []
        # Asked about a named project, a passage that never mentions it isn't evidence, however well it fits:
        # another project's "main level: 5,800 SF" answers the words of the question and is simply wrong.
        within = set(named) if names and named else None
        # In a conversation's own upload, a word of the question that occurs nowhere in the upload (typically the
        # user's name for the document: "the ROM", "the proposal") must not sink every passage below the lexical
        # floor: the uploaded document would then drop out of its own conversation whenever the short question
        # also scores under the cosine floor. The share is measured over the terms the upload does contain. A
        # question none of whose terms occur in the upload still returns nothing.
        ranked = hybrid_rank(query, dense, index, pool=CANDIDATE_POOL, named_dense=named_dense, within=within,
                             known_only=self._index_session)
        # Always the store's current copy: a point removed since the index was built isn't returned here.
        wanted = ranked[:max(RERANK_CANDIDATES, k * 2)]
        current = {p.id: p for p in self.store.fetch([index.docs[r["i"]].id for r in wanted])}
        live = [r for r in wanted if index.docs[r["i"]].id in current]
        picks = self._model_picks(query, live, current, index) if k >= RERANK_MIN_K else []
        picked = [live[n] for n in picks]
        ordered = picked + [r for r in live if r not in picked]

        lexical_floor = LEXICAL_RELEVANCE_IN_PROJECT if within else LEXICAL_RELEVANCE
        passages = []
        for rank in ordered:
            point = current[index.docs[rank["i"]].id]
            cosine = rank["cosine"] if rank["cosine"] is not None else _cosine(vector, point.vector)
            if cosine >= threshold or rank["held"] >= lexical_floor or rank in picked:
                passages.append(self._passage(point.payload or {}, cosine))
            if len(passages) == k:
                break
        return passages

    def _model_picks(self, query: str, live: list, current: dict, index: LexicalIndex) -> list:
        """Positions in `live` the model chose, best first. If it can't answer, the hybrid order stands."""
        if not self.rerank_fn or not live:
            return []
        shown = live[:RERANK_CANDIDATES]
        points = [current[index.docs[r["i"]].id] for r in shown]
        try:
            picks = self.rerank_fn(query, [((p.payload or {}).get("source_filename") or index.docs[r["i"]].name,
                                            index.best_window(query, (p.payload or {}).get("text") or "", RERANK_PASSAGE_CHARS))
                                           for p, r in zip(points, shown)])
        except Exception as e:  # noqa: BLE001 — a rerank is an improvement, never a requirement
            _log.warning("model rerank failed, keeping the hybrid order: %r", e)
            return []
        return list(dict.fromkeys(n for n in picks if 0 <= n < len(shown)))[:RERANK_MAX_PICKS]

    def _passage(self, payload: dict, score: float):
        from app.agents.core.researcher import Passage
        scope = payload.get("source_scope") or "curated"
        note = (
            f"retrieved-from-kb: {payload.get('source', 'unknown')}"
            f"#chunk{payload.get('chunk_index', '?')}"
        )
        if scope == "session":
            sheet = payload.get("source_sheet")
            kind = {"ocr": " (OCR)", "dxf_geometry": f" (method {payload.get('value_method')}: {payload.get('value_note')})"}
            note = (f"uploaded-document: {payload.get('source_filename', 'unknown')} p.{payload.get('source_page', '?')}"
                    + (f" sheet {sheet}" if sheet else "") + kind.get(payload.get("content_kind"), ""))
        prov = Provenance(
            method=ExtractionMethod.retrieval,
            confidence=round(max(0.0, min(score, 1.0)), 4),
            verification=VerificationState.unverified,
            # Structured source identity, straight from the stored payload — a citation is
            # machine-traceable without parsing `note`. Falls back to deriving project/filename
            # from the relpath for rows ingested before these fields were stamped.
            source_project=payload.get("source_project") or _project_of(payload.get("source")),
            source_relpath=payload.get("source_relpath") or payload.get("source"),
            source_filename=payload.get("source_filename") or _filename_of(payload.get("source")),
            source_page=payload.get("source_page"),
            source_chunk=payload.get("source_chunk", payload.get("chunk_index")),
            source_sheet=payload.get("source_sheet"),
            source_scope=scope,
            note=note,
        )
        return Passage(
            value=ProvenancedValue(value=payload.get("text", ""), provenance=prov),
            score=score,
        )
