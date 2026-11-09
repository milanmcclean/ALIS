"""Tools task agents can call from their own code (TaskAgent.tool). Each one registers on import.

corpus_search is read-only: it goes through the job's retriever, which is confined to the session and the
curated corpus and has no write path. Nothing here adds a tool-calling loop to the model layer.
"""
from __future__ import annotations

from app.plugins import register_tool

from .base import citations

_MAX_K = 20


def corpus_search(cfg: dict, *, retriever=None, query: str = "", k: int = 5) -> dict:
    """Search the corpus and return passages with their citations. `found` is False, with a `reason`, when
    there's nothing to return, so a caller can decline rather than answer from nothing. A passage is
    retrieved text, not a verified fact: an agent that uses one still decides requires_human_review."""
    if retriever is None:
        return {"query": query, "found": False, "reason": "no retriever is configured", "passages": []}
    if not query.strip():
        return {"query": query, "found": False, "reason": "empty query", "passages": []}
    hits = retriever.search(query, k=max(1, min(int(k), _MAX_K)))
    if not hits:
        return {"query": query, "found": False, "reason": "no passage matched", "passages": []}
    return {"query": query, "found": True, "reason": None,
            "passages": [{"text": p.value.value, **c} for p, c in zip(hits, citations(hits))],
            # Internal only: task agents may continue with the provenanced objects without
            # performing a second, potentially divergent search. This is removed from public
            # progress and final results.
            "_passages": hits}


register_tool("corpus_search", corpus_search,
              "Read-only search of the session and curated corpus. Returns passages with citations.",
              schema={"type": "object", "properties": {
                  "query": {"type": "string"}, "k": {"type": "integer"}},
                  "required": ["query"], "additionalProperties": False},
              permissions=["read:documents"])


def source_compare(cfg: dict, *, retriever=None, queries: list[str] | None = None,
                   evidence: list[dict] | None = None, k: int = 8) -> dict:
    """Read-only source inventory for a set of questions, with no claim that values agree."""
    if evidence is not None:
        sources: dict[str, set[str]] = {}
        clean = []
        for row in evidence[:8]:
            query = row.get("query", "") if isinstance(row, dict) else ""
            if not isinstance(query, str) or not query.strip():
                continue
            clean.append(query)
            for note in row.get("sources", []) if isinstance(row, dict) else []:
                if isinstance(note, str) and note:
                    sources.setdefault(note, set()).add(query)
        return {"queries": clean,
                "sources": [{"note": note, "queries": sorted(used)} for note, used in sources.items()],
                "conflicts": [], "reason": None}
    if retriever is None:
        return {"queries": [], "sources": [], "conflicts": [], "reason": "no retriever is configured"}
    clean = [q.strip() for q in (queries or []) if isinstance(q, str) and q.strip()][:8]
    sources: dict[str, set[str]] = {}
    for query in clean:
        for hit in retriever.search(query, k=max(1, min(int(k), _MAX_K))):
            note = hit.value.provenance.note or hit.value.provenance.source_filename or "unknown source"
            sources.setdefault(note, set()).add(query)
    return {"queries": clean, "sources": [{"note": note, "queries": sorted(used)} for note, used in sources.items()],
            "conflicts": [], "reason": None}


register_tool("source_compare", source_compare,
              "Read-only inventory of sources returned for multiple questions; it does not certify agreement.",
              schema={"type": "object", "properties": {
                  "queries": {"type": "array"}, "evidence": {"type": "array"},
                  "k": {"type": "integer"}}, "additionalProperties": False},
              permissions=["read:documents"])
