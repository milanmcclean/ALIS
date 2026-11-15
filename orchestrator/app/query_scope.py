"""Query-scope intent detectors — generic, data-free NL signals the retrieval/answer path reads.

These answer two questions about a user's request, from its words alone (no project facts hardcoded):

  document_coverage_intent(q)  -> "enumeration" | "specification" | None
      The request is about the WHOLE of an uploaded document (list/enumerate every system or quantity,
      say what remains unspecified, or confirm whether specific models/part numbers are stated anywhere),
      so answering it from a top-k relevance slice is wrong — it needs document-wide coverage, and a
      "not specified" conclusion must rest on having seen the whole document.

  document_only_request(q)     -> bool
      The request EXPLICITLY restricts the evidence to the uploaded document (e.g. "using only the
      uploaded ROM", "do not use other projects or organizational reference documents"). The source
      boundary is then enforced before retrieval — no curated-corpus passages are gathered at all — not
      merely by asking the model to ignore them.

Both are deliberately conservative: a ranking question stays with the deterministic table engine, and a
plain "summarize the uploaded document" (no explicit exclusion) keeps legitimate, separately-attributed
organization reference. Nothing here mentions any specific project, document, or fact.
"""
from __future__ import annotations

import re

# Enumeration / listing / quantity / "what remains unspecified" — a request to account for the document's
# full contents of a kind, where a missing item is itself the answer.
_ENUM = re.compile(
    r"\b(list|enumerate|inventory)\b"
    r"|\b(all|each|every)\b[^.?!]{0,48}\b(system|systems|item|items|device|devices|component|components|"
    r"page|pages|quantit(?:y|ies)|counts?|decision|decisions|section|sections)\b"
    r"|\bhow many\b"
    r"|\b(quantit(?:y|ies)|number of)\b"
    r"|\bidentif(?:y|ies|ied)\b[^.?!]{0,70}\b(system|systems|item|items|device|devices|quantit(?:y|ies)|"
    r"count|counts|unspecified|undocumented|missing|documented|decision|decisions)\b"
    r"|\bwhich\b[^.?!]{0,70}\b(remain|remains|are|is)\b[^.?!]{0,36}\b(unspecified|undocumented|specified|"
    r"documented|missing|included|listed)\b"
    r"|\bwhat\b[^.?!]{0,70}\bare\b[^.?!]{0,36}\b(documented|included|listed|specified|unspecified)\b",
    re.I,
)

# Specification-presence lookups — "the exact X model/part number ... if not stated, say so". A reliable
# "not specified" answer to these also needs whole-document coverage.
_SPEC = re.compile(
    r"\b(model|part|serial|catalog|sku)\s+numbers?\b"
    r"|\bexact\b[^.?!]{0,48}\b(model|part|processor|product|motor|camera|panel|module)\b"
    r"|\bif\b[^.?!]{0,36}\bnot\b[^.?!]{0,24}\b(stated|specified|given|listed|in the (?:document|rom|upload))\b",
    re.I,
)

# Ranking / aggregation cues belong to the deterministic table engine, not document-wide enumeration.
_RANK_CUE = re.compile(
    r"\b(top\s+\d+|rank|ranked|ranking|highest|largest|biggest|greatest|most expensive|costliest|"
    r"lowest|smallest|cheapest|by cost|percentage of the\b.{0,20}\btotal)\b",
    re.I,
)

# Explicit restriction of the evidence to the uploaded document / exclusion of other projects & the corpus.
# Covers the explicit-restriction phrasings a user actually types. Each alternative is a clear restriction
# signal, so broadening never trips a plain "summarize the uploaded document" or a comparison request (which
# must keep legitimate, separately-attributed organization reference). Word order is not assumed: the
# only/alone/exclusively qualifier is matched on EITHER side of the document noun.
_DOC_ONLY = re.compile(
    r"\busing only\b[^.?!]{0,48}\b(uploaded|document|rom|file|pdf|page)\b"
    r"|\b(only|solely|exclusively)\b[^.?!]{0,40}\b(uploaded|attached|this)\b[^.?!]{0,20}\b(document|doc|file|rom|upload|pdf)\b"
    r"|\bfrom the uploaded\b"
    r"|\b(in|within) the uploaded\b[^.?!]{0,20}\b(document|rom|file|pdf)\b[^.?!]{0,20}\bonly\b"
    r"|\bdo ?n[o']?t use\b[^.?!]{0,70}\b(other project|other projects|organization|organisation|organizational|"
    r"organisational|reference document|reference documents|curated|knowledge ?base|corpus|kb)\b"
    r"|\bno (?:other|another) project"
    # a document noun qualified by only/alone/exclusively/solely AFTER it ("this document alone", "the ROM only")
    r"|\b(uploaded|attached|this|that|the|my|our)\b[^.?!]{0,16}\b(document|doc|file|rom|pdf|upload|attachment)\b"
    r"[^.?!]{0,24}\b(only|alone|exclusively|solely)\b"
    # explicit restriction verbs: "restrict/confine ... to <the uploaded document>"
    r"|\b(restrict|confine)\b[^.?!]{0,40}\bto\b[^.?!]{0,24}\b(this|that|the|uploaded|attached|my|our)\b"
    r"[^.?!]{0,16}\b(document|doc|file|rom|pdf|upload|attachment)\b"
    # "just/strictly/purely from|using <the uploaded document>"
    r"|\b(just|strictly|purely|simply)\b[^.?!]{0,16}\b(from|using|with|per)\b[^.?!]{0,24}"
    r"\b(uploaded|attached|document|doc|file|rom|pdf|upload|attachment)\b"
    # broadened corpus/other-project exclusion verbs ("ignore the knowledge base", "without referencing other projects")
    r"|\b(ignore|exclude|skip|avoid|disregard|without (?:using|referencing|consulting|considering)|"
    r"do ?n[o']?t (?:use|consult|reference|include|consider|rely on))\b[^.?!]{0,40}\b(other project|other projects|"
    r"organization|organisation|organizational|organisational|reference document|reference documents|curated|"
    r"knowledge ?base|corpus|kb)\b",
    re.I,
)


def document_coverage_intent(question: str):
    """Return 'enumeration', 'specification', or None (see module docstring)."""
    t = question or ""
    if _ENUM.search(t) and not _RANK_CUE.search(t):
        return "enumeration"
    if _SPEC.search(t):
        return "specification"
    return None


def document_only_request(question: str) -> bool:
    """True when the request explicitly restricts the evidence to the uploaded document."""
    return bool(_DOC_ONLY.search(question or ""))
