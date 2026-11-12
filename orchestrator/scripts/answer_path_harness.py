"""Offline harness for the uploaded-document answer path.

It drives the real answer path (QdrantRetriever in hybrid mode, SessionRetriever, grounded_answer and the
Executor) over a controllable in-memory store, with no network and no model. The fixtures are synthetic
documents for the made-up Kestrelmoor project, shaped like a rough-order-of-magnitude (ROM) estimate: a
systems narrative over the early pages, the device quantities concentrated on one later page, and a budget
table last. A second made-up project, Selvarin, supplies an unrelated curated document.

FakeStore implements exactly the VectorStore surface the retriever uses: search(ids=), all_payloads(),
fetch() and count(). Vectors are deterministic bag-of-words over a shared vocabulary, so cosine tracks term
overlap, which is the same signal a real embedder gives.
"""
from __future__ import annotations

import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from training.rag.hybrid import tokens  # noqa: E402  (the product tokenizer, so the vocabulary matches the lexical index)


# ---------------------------------------------------------------- deterministic embedder
def _vocab(texts):
    v = {}
    for t in texts:
        for w in tokens(t):
            v.setdefault(w, len(v))
    return v


class Embedder:
    """Bag-of-words term-frequency vectors, L2-normalized, over a fixed shared vocabulary, plus one bias
    dimension so an empty or out-of-vocabulary text is still a unit vector. Cosine ~ shared-term overlap."""

    def __init__(self, corpus_texts, queries=()):
        self.vocab = _vocab(list(corpus_texts) + list(queries))
        self.dim = len(self.vocab) + 1

    def embed(self, text):
        vec = [0.0] * self.dim
        vec[-1] = 0.15  # a small bias, so cosine is defined and unknown words aren't orthogonal to everything
        for w in tokens(text):
            j = self.vocab.get(w)
            if j is not None:
                vec[j] += 1.0
        n = sum(x * x for x in vec) ** 0.5 or 1.0
        return [x / n for x in vec]

    def many(self, texts):
        return [self.embed(t) for t in texts]


# ---------------------------------------------------------------- in-memory, Qdrant-shaped store
class _Pt:
    __slots__ = ("id", "vector", "payload")

    def __init__(self, pid, vector, payload):
        self.id = pid
        self.vector = vector
        self.payload = payload


class FakeStore:
    """In-memory store with the same method surface QdrantRetriever uses on the Qdrant store."""

    def __init__(self):
        self._pts = []

    def add(self, pid, vector, payload):
        self._pts.append(_Pt(pid, vector, payload))

    @staticmethod
    def _cos(a, b):
        return sum(x * y for x, y in zip(a, b)) / ((math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))) or 1.0)

    def search(self, query_vector, k=5, ids=None):
        pool = self._pts if ids is None else [p for p in self._pts if p.id in set(ids)]
        hits = [SimpleNamespace(id=p.id, score=self._cos(query_vector, p.vector), payload=p.payload) for p in pool]
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:k]

    def all_payloads(self):
        return [(p.id, p.payload) for p in self._pts]

    def fetch(self, ids):
        want = set(ids)
        return [SimpleNamespace(id=p.id, payload=p.payload, vector=p.vector) for p in self._pts if p.id in want]

    def count(self):
        return len(self._pts)


# ---------------------------------------------------------------- synthetic fixtures (ROM-shaped)
# Each entry is (page, text). The systems narrative is spread over pages 1-3 in several chunks, each holding the
# "low-voltage / systems" vocabulary. The enumerated QUANTITIES sit on ONE later page whose chunk holds the
# "quantities" vocabulary but little of the "systems" vocabulary, so a top-k relevance slice for a document-wide
# question can leave it out. A Low/High budget summary (no currency symbols) is last.
SYNTH_PAGES = [
    (1, "Kestrelmoor Residence — low-voltage systems overview. This residence integrates a structured "
        "network backbone, lighting control, and distributed audio as the core low-voltage systems."),
    (1, "The documented low-voltage systems include a managed network, enterprise wireless, and a lighting "
        "control system serving every room. Each low-voltage system is engineered for reliability."),
    (2, "Distributed audio and video systems: the low-voltage audio system provides whole-home music, and the "
        "video system distributes sources to displays. These systems are documented at a schematic level."),
    (2, "Security and surveillance systems: the low-voltage security system covers entry points, and the "
        "surveillance system provides camera coverage. The access-control system is a documented low-voltage system."),
    (3, "Motorized shading and environmental systems: the shading control system operates motorized shades, and "
        "the climate interface system coordinates with HVAC. These low-voltage systems are documented here."),
    (3, "Network and infrastructure systems: the low-voltage structured-cabling system and the equipment-rack "
        "system support all other systems. The documented systems share a common low-voltage backbone."),
    # The quantities page: the enumeration answer. It holds 'quantities' but not the 'low-voltage / systems' terms.
    (4, "Device quantities and counts. Music: 28 audio zones total, made up of 8 high-fidelity zones and 20 "
        "background zones. Video: 11 displays, 10 large-format and 1 compact. Cameras: approximately 18 "
        "surveillance cameras. Shades: 52 motorized shade units across the residence."),
    # The budget summary: Low/High columns, no '$', the largest high value mid-table and the second largest last.
    (5, "Budget summary by category. Low High\nStructured Network Cabling 64,500 118,200\n"
        "Architectural Lighting Controls 231,000 249,800\nMotorized Window Shading 268,000 341,600\n"
        "Whole House Audio 187,500 254,300\nVideo Distribution 88,400 132,700\n"
        "Custom Millwork and Equipment Enclosures 214,500 297,400\nHigh-end total 1,620,700"),
]

# An unrelated curated document (a lighting takeoff from the Selvarin project) that lexically matches the
# 'lighting / low-voltage' words. It must not appear when a request is restricted to the uploaded document.
CURATED_PAGES = [
    (1, "Lighting takeoff — fixture schedule. Low-voltage lighting control panels and dimming modules for "
        "the Selvarin project. Lighting zones and systems per the electrical drawings."),
    (2, "Lighting load schedule: documented low-voltage lighting systems, dimmer counts, and panel systems for "
        "the Selvarin residence. Quantities of lighting fixtures per room."),
]

CURATED_FILENAME = "Selvarin lighting takeoff.pdf"
CURATED_RELPATH = "Org/Selvarin lighting takeoff.pdf"
SESSION_FILENAME = "Kestrelmoor ROM.pdf"
SESSION_RELPATH = "Kestrelmoor ROM.pdf"

ENUM_QUERY = ("Using only the uploaded Kestrelmoor ROM, identify the documented low-voltage systems and their "
              "stated quantities. Separately identify which major design decisions remain unspecified. Cite the "
              "uploaded document's page numbers. Do not use other projects or organizational reference documents.")

FOCUSED_QUERY = "What does the uploaded Kestrelmoor ROM say about the motorized shading control system?"

RANK_QUERY = ("Using only page 5 of the uploaded Kestrelmoor ROM, rank the top 3 budget categories by their "
              "high-end estimate as a percentage of the high-end total. Cite page 5.")

MISSING_SPEC_QUERY = ("From the uploaded Kestrelmoor ROM only, give the exact automation processor model number, "
                      "the motorized shade motor model, and the security camera part numbers. If a part number is "
                      "not stated in the document, say so — do not guess.")


def _payload(scope, page, text, chunk, filename, relpath):
    return {
        "text": text, "source_scope": scope, "source_page": page, "chunk_index": chunk,
        "source_filename": filename, "source_relpath": relpath, "source": relpath,
        "source_project": relpath.split("/")[0],
    }


def build_session_store(embedder, pages=SYNTH_PAGES):
    st = FakeStore()
    for i, (page, text) in enumerate(pages):
        st.add(f"sess::{i}", embedder.embed(text),
               _payload("session", page, text, i, SESSION_FILENAME, SESSION_RELPATH))
    return st


def build_curated_store(embedder, pages=CURATED_PAGES):
    st = FakeStore()
    for i, (page, text) in enumerate(pages):
        st.add(f"cur::{i}", embedder.embed(text),
               _payload("curated", page, text, i, CURATED_FILENAME, CURATED_RELPATH))
    return st


def make_embedder(session_pages=SYNTH_PAGES, curated_pages=CURATED_PAGES):
    texts = [t for _, t in session_pages] + [t for _, t in curated_pages]
    queries = [ENUM_QUERY, FOCUSED_QUERY, RANK_QUERY, MISSING_SPEC_QUERY]
    return Embedder(texts, queries)


def make_retrievers(cfg=None, session_pages=SYNTH_PAGES, curated_reference=True, with_curated=True):
    """Build the real SessionRetriever over the real QdrantRetriever, as make_session_retriever does: the
    session retriever has no rerank_fn, and the curated retriever has a lexical stand-in for the model rerank."""
    from training.rag.retrieval import QdrantRetriever
    from app.uploads.retrieval import SessionRetriever
    emb = make_embedder(session_pages)
    sess_store = build_session_store(emb, session_pages)
    session_retr = QdrantRetriever(store=sess_store, embed_fn=emb.many, min_score=0.0)
    curated = None
    if with_curated:
        cur_store = build_curated_store(emb)
        curated = QdrantRetriever(store=cur_store, embed_fn=emb.many, min_score=0.0,
                                  rerank_fn=_lexical_rerank)
    sr = SessionRetriever(session_retr, curated, curated_k=3, curated_reference=curated_reference)
    return sr, emb


def _lexical_rerank(query, candidates):
    """A stand-in for the model reranker that picks by term overlap with the question, which is what the
    model does on the curated side: choose the passages whose words best match the question."""
    from training.rag.hybrid import query_terms, tokens as _tok
    qt = set(query_terms(query))
    scored = []
    for n, (_name, text) in enumerate(candidates):
        overlap = len(qt & set(_tok(text)))
        scored.append((overlap, -n, n))
    scored.sort(reverse=True)
    return [n for ov, _, n in scored if ov > 0][:3]


def pages_of(passages):
    return sorted({p.value.provenance.source_page for p in passages})


def scopes_of(passages):
    return [p.value.provenance.source_scope for p in passages]


def curated_notes(passages):
    return [p.value.provenance.note for p in passages if p.value.provenance.source_scope == "curated"]


# ---------------------------------------------------------------- grounded stub model
class StubLLM:
    """A model whose only knowledge is the grounding passages placed in the prompt. It reports facts actually
    present in the prompt and emits the NOT_IN_SOURCES marker when the requested specifics are absent, which
    is the contract the Executor asks a real model to honor. It never invents."""

    def __init__(self, marker="NOT_IN_SOURCES"):
        self.marker = marker
        self.last_prompt = None

    def _answer(self, prompt: str) -> str:
        self.last_prompt = prompt
        low = prompt.lower()
        grounding = prompt.split("Grounding passages", 1)[-1]
        # Missing-specification question: these synthetic documents state no model or part numbers -> decline.
        if "part number" in low or "model number" in low:
            return ("The automation processor model, the motorized shade motor model, and the security camera "
                    "part numbers are each not stated in the uploaded document. " + self.marker)
        # Enumeration/quantities question: report whichever quantities are actually present in the grounding.
        if "quantities" in low or "low-voltage systems" in low:
            facts = []
            for needle, label in (("28 audio zones", "28 audio zones"), ("11 displays", "11 displays"),
                                  ("18 surveillance", "~18 cameras"), ("52 motorized shade", "52 motorized shades")):
                if needle in grounding:
                    facts.append(label)
            if facts:
                return "Documented low-voltage systems and their stated quantities: " + "; ".join(facts) + "."
            return ("The documented low-voltage systems are described, but their stated quantities (audio/video "
                    "and camera counts) are not specified in the retrieved text. " + self.marker)
        return "Summary of the uploaded document's systems, grounded in the retrieved passages."

    def complete_meta(self, prompt, *, system=None, tier=None, max_tokens=512, temperature=0.3):
        from app.agents.core.base import CompletionResult
        text = self._answer(prompt)
        return CompletionResult(text=text, finish_reason="stop", empty=not text.strip(), truncated=False)

    def complete(self, prompt, *, system=None, tier=None, max_tokens=512, temperature=0.3):
        return self._answer(prompt)


CFG = {"vector_store_backend": "fake", "model_endpoint": None}


def make_job(instruction, *, session_id="conv-x", mode="knowledge_qa", application="general_assist"):
    from schemas.common import ModelTier
    from schemas.jobs import Job
    now = datetime.now(timezone.utc)
    params = {"mode": mode}
    if session_id is not None:
        params["session_id"] = session_id
    return Job(job_id="t-" + mode, application=application, model_tier=ModelTier.everyday,
               created_at=now, updated_at=now,
               input={"instruction": instruction, "parameters": params})
