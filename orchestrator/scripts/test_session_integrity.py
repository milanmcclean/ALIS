#!/usr/bin/env python3
"""Session retrieval integrity and cross-project isolation, through the real SessionRetriever.

Two deliberately different made-up projects: A (Kestrelmoor) is the uploaded session document, and B (Selvarin) is
an unrelated curated document with conflicting content. A request scoped to the uploaded document must never use B
as its evidence when A can't be searched. The negative controls fail against a retriever that falls back to the
curated corpus when the session search fails, or that reports a failed search as an empty one.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.uploads.retrieval import SessionRetriever, SessionUnavailable  # noqa: E402

RESULTS: list[bool] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + ("" if ok else f"  -- {detail}"))


# ---- minimal Passage doubles with the real shape (p.value.value, p.value.provenance.source_scope) ----
class _Prov:
    def __init__(self, scope):
        self.source_scope = scope


class _Val:
    def __init__(self, text, scope):
        self.value = text
        self.provenance = _Prov(scope)


class P:
    def __init__(self, text, scope="session"):
        self.value = _Val(text, scope)
        self.score = 0.9


class FailingSession:   # the session index can't be searched (ingest failed, collection missing)
    def search(self, q, k=5, min_score=None):
        raise RuntimeError("Qdrant 500: collection unavailable")


class EmptySession:     # indexed, and the search ran, but nothing matched
    def search(self, q, k=5, min_score=None):
        return []


class OkSession:        # project A content
    def search(self, q, k=5, min_score=None):
        return [P("Project A Kestrelmoor: Motorized Window Shading $341,600", "session")]


class Curated:          # project B: unrelated, conflicting
    def search(self, q, k=3):
        return [P("Project B Selvarin: squash court, steam room, rooftop observatory", "curated")]


B = Curated()


def texts(ps):
    return [p.value.value for p in ps]


def has_b(ps):
    return any("Project B" in t or "squash" in t for t in texts(ps))


# NEGATIVE CONTROL 1: an unavailable session must not yield the curated project B as grounding.
sr = SessionRetriever(FailingSession(), B)
contaminated = None
try:
    res = sr.search("low-voltage coordination checklist for Kestrelmoor (Project A)", k=5)
    contaminated = has_b(res)   # a curated fallback returns [Project B] here
except Exception:  # noqa: BLE001 — nothing was returned, so nothing was substituted
    contaminated = False
check("unavailable session does NOT substitute curated (no cross-project contamination)", not contaminated,
      "returned Project B as grounding for a Project A request")

# NEGATIVE CONTROL 2: the unavailable state must be distinguishable from 'no match', not a silent empty list.
sr2 = SessionRetriever(FailingSession(), None)   # no curated corpus at all
signalled = False
try:
    sr2.search("anything", k=5)
except Exception as e:  # noqa: BLE001
    signalled = isinstance(e, SessionUnavailable)
check("session failure raises a distinct SessionUnavailable (not a silent empty = 'absent')", signalled,
      "no SessionUnavailable raised; a failed search looks like 'information absent'")

# NEGATIVE CONTROL 3: a request RESTRICTED to the uploaded document, with a successful but EMPTY session search,
# must not introduce curated project B as evidence.
try:
    sr_restricted = SessionRetriever(EmptySession(), B, curated_reference=False)
except TypeError:
    sr_restricted = None   # no curated_reference restriction: a restricted request can't be kept isolated
if sr_restricted is None:
    check("document-restricted empty session does NOT introduce curated evidence", False,
          "no curated_reference restriction mechanism exists; a restricted request still pulls in curated")
else:
    res = sr_restricted.search("q", k=5)
    check("document-restricted empty session does NOT introduce curated evidence", not has_b(res),
          "introduced Project B into a request restricted to the uploaded document")

# POSITIVE 1: a request that allows organization context, with a successful but empty session search, may still use
# curated passages as separately-attributed reference.
sr3 = SessionRetriever(EmptySession(), B)   # default curated_reference=True (organization context allowed)
try:
    res = sr3.search("q", k=5)
    ok_empty = has_b(res) and all(p.value.provenance.source_scope == "curated" for p in res)
except Exception:  # noqa: BLE001
    ok_empty = False
check("org-context-allowed empty session still allows curated reference (separately attributed)", ok_empty)

# POSITIVE 2: a session with results returns the uploaded document (A) first, curated only as reference.
sr4 = SessionRetriever(OkSession(), B)
try:
    res = sr4.search("q", k=5)
    ok_results = any("Project A" in t for t in texts(res)) and res[0].value.provenance.source_scope == "session"
except Exception:  # noqa: BLE001
    ok_results = False
check("available session returns the uploaded document first (A), curated as reference", ok_results)

failed = RESULTS.count(False)
print(f"\n{'FAIL' if failed else 'PASS'}: test_session_integrity ({failed} failed)")
sys.exit(1 if failed else 0)
