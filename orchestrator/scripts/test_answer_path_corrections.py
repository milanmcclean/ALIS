#!/usr/bin/env python3
"""Uploaded-document answer path, end to end over synthetic Kestrelmoor fixtures: QdrantRetriever, SessionRetriever,
grounded_answer, the Executor, the orchestrator's retriever choice and the deterministic table engine.

- A document-wide enumeration reads every page of the upload, not a top-k slice, whatever the ingest order.
- An explicit "only the uploaded document" request gathers no curated passage at all.
- A detail the examined document doesn't state is reported as "not specified in it", distinct from a retrieval miss.
- An uploaded document that can't be searched is refused, never answered from other records.
- The deterministic budget ranking is unchanged and shows each division against the stated total.
"""
from __future__ import annotations

import random
import sys
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import answer_path_harness as H  # noqa: E402

RESULTS: list[bool] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f"  -- {detail}" if detail and not ok else ""))


def session_only(passages: list) -> list:
    return [p for p in passages if p.value.provenance.source_scope == "session"]


# ============================================================ document-wide enumeration coverage
print("== a document-wide enumeration reaches every page ==")
sr, _ = H.make_retrievers(curated_reference=False)   # a document-only request: curated reference off
ps = sr.search(H.ENUM_QUERY, k=5)
sess = session_only(ps)
pages = H.pages_of(sess)
check("enumeration query reaches page 4 (quantities)", 4 in pages, f"pages={pages}")
check("enumeration query reaches every page 1-5", set(pages) == {1, 2, 3, 4, 5}, f"pages={pages}")
check("enumeration returns the whole document (all 8 session chunks)", len(sess) == 8, f"n={len(sess)}")

# reordered fixture: coverage must not depend on chunk or ingest order
shuffled = list(H.SYNTH_PAGES)
random.Random(7).shuffle(shuffled)
sr2, _ = H.make_retrievers(curated_reference=False, session_pages=shuffled)
pages2 = H.pages_of(session_only(sr2.search(H.ENUM_QUERY, k=5)))
check("reordered fixture still reaches every page (order-independent)", set(pages2) == {1, 2, 3, 4, 5}, f"pages={pages2}")

# negative control: a focused question must not trigger the whole-document scan
from app.query_scope import document_coverage_intent  # noqa: E402

check("focused question is not a coverage question", document_coverage_intent(H.FOCUSED_QUERY) is None)
focused = session_only(sr.search(H.FOCUSED_QUERY, k=5))
check("focused question uses top-k (<= k session passages), not the whole document", len(focused) <= 5, f"n={len(focused)}")

# ============================================================ explicit document-only restriction
print("\n== an explicit document-only restriction is enforced before retrieval ==")
# (a) the orchestrator's decision: an explicit document-only instruction -> curated_reference=False
import app.uploads.retrieval as ur  # noqa: E402
from app.orchestrator.orchestrator import Orchestrator  # noqa: E402

captured: dict = {}
_orig_make = ur.make_session_retriever


def _spy(cfg, sid, curated, *, curated_reference=True):
    captured["cr"] = curated_reference
    return ("SR", curated_reference)


class FakeOrch:
    cfg = {"vector_store_backend": "stub"}
    retriever = object()
    _DOCUMENT_RESTRICTED = Orchestrator._DOCUMENT_RESTRICTED
    _retriever_for = Orchestrator._retriever_for


ur.make_session_retriever = _spy
try:
    FakeOrch()._retriever_for(H.make_job(H.ENUM_QUERY, session_id="conv-x", mode="knowledge_qa"))
    check("explicit 'do not use other projects' -> curated_reference=False", captured.get("cr") is False,
          f"cr={captured.get('cr')}")
    FakeOrch()._retriever_for(H.make_job("Summarize the uploaded document.", session_id="conv-x", mode="knowledge_qa"))
    check("a non-restrictive request keeps curated reference (curated_reference=True)", captured.get("cr") is True,
          f"cr={captured.get('cr')}")
    FakeOrch()._retriever_for(H.make_job("draft the checklist", session_id="conv-x", mode="general",
                                         application="checklist_draft"))
    check("document-scoped capability stays restricted (curated_reference=False)", captured.get("cr") is False,
          f"cr={captured.get('cr')}")
finally:
    ur.make_session_retriever = _orig_make
# (b) enforcement: curated_reference=False yields no curated passage even though the curated corpus matches
check("restricted retrieval gathers NO curated passages", len(H.curated_notes(ps)) == 0, f"curated={H.curated_notes(ps)}")
# (c) legitimate reference is kept when the request is not restricted
sr_open, _ = H.make_retrievers(curated_reference=True)
open_focus = sr_open.search(H.FOCUSED_QUERY, k=5)
check("unrestricted request still gets separately-attributed curated reference", len(H.curated_notes(open_focus)) > 0)

# ============================================================ examined-document negative vs retrieval miss
print("\n== an examined document that lacks the detail is distinct from a retrieval miss ==")
import app.agents.tasks.knowledge_qa as kq  # noqa: E402
from app.agents.tasks.base import grounded_answer as _grounded_answer  # noqa: E402

stub = H.StubLLM()
_orig_grounded = kq.grounded_answer
kq.grounded_answer = lambda cfg, retr, q: _grounded_answer(cfg, retr, q, llm=stub)
try:
    res = kq.KnowledgeQAAgent(H.CFG, retriever=sr).handle(H.make_job(H.MISSING_SPEC_QUERY, session_id="conv-x"))
    ans = res.output["answer"]
    check("examined-document answer names the uploaded document", H.SESSION_FILENAME in ans, ans[:80])
    check("says 'not specified in it' (examined, not retrieval failure)", "not specified in it" in ans.lower())
    check("does NOT use the generic 'organization's records' wording", "organization's records" not in ans.lower())
    check("cites only the uploaded document (no curated citation)",
          all(c.get("scope") == "session" for c in res.output["citations"]) and len(res.output["citations"]) > 0)
    check("still flagged for human review", res.requires_human_review is True)

    # negative control: no uploaded document examined -> the generic retrieval-failure message is kept
    sr_corpus, _ = H.make_retrievers(curated_reference=True, with_curated=True)

    class CuratedOnly:
        """A corpus question with no session: only curated passages come back."""

        def __init__(self, inner):
            self.inner = inner

        def search(self, q, k=5, min_score=None):
            return [p for p in self.inner.search(q, k=k) if p.value.provenance.source_scope == "curated"]

    res2 = kq.KnowledgeQAAgent(H.CFG, retriever=CuratedOnly(sr_corpus.curated)).handle(
        H.make_job(H.MISSING_SPEC_QUERY, session_id=None))
    ans2 = res2.output["answer"]
    check("no uploaded document examined -> generic retrieval-failure message retained",
          "organization's records" in ans2.lower() or "there is no grounded answer" in ans2.lower(), ans2[:80])

    # ============================================================ unavailable uploaded document
    print("\n== an unavailable uploaded document is refused, never substituted ==")
    from app.uploads.retrieval import SessionRetriever, SessionUnavailable  # noqa: E402

    class FailSession:
        def search(self, q, k=5, min_score=None):
            raise RuntimeError("ingest pending")

    sr_fail = SessionRetriever(FailSession(), sr_open.curated, curated_reference=False)
    try:
        sr_fail.search(H.ENUM_QUERY, k=5)
        check("unavailable session raises SessionUnavailable", False, "no raise")
    except SessionUnavailable:
        check("unavailable session raises SessionUnavailable (no curated substitution)", True)
    res3 = kq.KnowledgeQAAgent(H.CFG, retriever=sr_fail).handle(H.make_job(H.ENUM_QUERY, session_id="conv-x"))
    check("knowledge_qa returns the actionable 'couldn't be accessed' message, not a curated answer",
          "couldn't be accessed" in res3.output["answer"] and res3.requires_human_review)
finally:
    kq.grounded_answer = _orig_grounded

# ============================================================ deterministic ranking
print("\n== deterministic budget ranking is unchanged and shows its division equations ==")
from app.evidence.integrate import deterministic_augment, ranking_intent  # noqa: E402

FLAGS = {"evidence_tables_enabled": True, "evidence_contract_enabled": True}
# A ranking is still not an enumeration, but it is its own coverage intent
# ("calculation"), so the table engine is given the WHOLE uploaded document instead of a top-k slice - whether the
# budget page is found, and whether its table is complete, must not depend on relevance scoring.
check("ranking question is NOT treated as enumeration", document_coverage_intent(H.RANK_QUERY) != "enumeration")
check("ranking question is given the whole uploaded document (coverage intent 'calculation')",
      document_coverage_intent(H.RANK_QUERY) == "calculation")
check("ranking question still detected by the deterministic engine", ranking_intent(H.RANK_QUERY) is not None)

# A page-5 budget table as a ROM's text layer extracts it: no currency symbols on the rows, Low and High on their
# own header lines, section headings, single-figure project facts that are not category rows, each category label
# followed by its Low and High figures, one label carrying its Low figure inline, and a total line (Low and High
# totals, with '$') that must not be taken as a row. The largest High value is mid-table, the second largest is
# the last row, and ranking by the Low column would pick a different top 3.
PAGE5_TABLE = """
Kestrelmoor Residence Systems Budget Summary




Scope

Interior Floor Area 11,850
Exterior Area 14,600
Year 2026

Low
High
Infrastructure


Structured Network Cabling
64,500
118,200
Equipment Racks and Power
8,750
14,900



Lighting Shading and Climate Control


Architectural Lighting Controls
231,000
249,800
Motorized Window Shading
268,000
341,600



Monitoring and Safety


Thermostat and Climate Control Interface
31,200
46,800
Water Leak Detection
12,600
19,300
Pool and Spa Control Interface Wiring
4,200
7,900



Entertainment


Whole House Audio
187,500
254,300
Video Distribution
88,400
132,700
Home Theater Seating
54,000
79,600



Outdoor Audio and Landscape Speaker Package
36,900
58,200
Custom Millwork and Equipment Enclosures 214,500
297,400
High-end Total
$1,201,550 $1,620,700
"""

# Expected values, worked out here from the figures above (never from the engine):
# High column, document order: 118,200 + 14,900 + 249,800 + 341,600 + 46,800 + 19,300 + 7,900 + 254,300
#                              + 132,700 + 79,600 + 58,200 + 297,400 = 1,620,700 = the stated High total.
# Top 3 by High: Motorized Window Shading 341,600; Custom Millwork and Equipment Enclosures 297,400;
#                Whole House Audio 254,300. (By Low it would be 268,000; 231,000; 214,500 - a different set.)
# Share of the first: 341,600 / 1,620,700 x 100 = 21.077...% -> 21.1% to one decimal place.
_HIGHS = ("118,200", "14,900", "249,800", "341,600", "46,800", "19,300", "7,900", "254,300",
          "132,700", "79,600", "58,200", "297,400")
STATED_HIGH_TOTAL = Decimal("1620700")
EXPECTED_TOP3 = ("341,600", "297,400", "254,300")
EXPECTED_SHARE = (Decimal("341600") / STATED_HIGH_TOTAL * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
if (sum(Decimal(h.replace(",", "")) for h in _HIGHS) != STATED_HIGH_TOTAL or EXPECTED_SHARE != Decimal("21.1")
        or tuple(sorted(_HIGHS, key=lambda h: -Decimal(h.replace(",", "")))[:3]) != EXPECTED_TOP3):
    raise SystemExit("FAIL: the page-5 fixture arithmetic is inconsistent")

# source_chunk=0: a real session passage always carries its chunk position, and the engine only calls a table
# complete when every chunk of its page is in hand.
prov = SimpleNamespace(source_scope="session", source_page=5, source_chunk=0, source_filename="Kestrelmoor ROM.pdf",
                       source_relpath="Kestrelmoor ROM.pdf",
                       note="uploaded-document: Kestrelmoor ROM.pdf p.5 sheet p5")
p5 = SimpleNamespace(value=SimpleNamespace(value=PAGE5_TABLE, provenance=prov), provenance=prov, score=1.0)
rank_q = "Rank the top 3 high-end budget categories by cost with each category's percentage of the high-end total."
aug = deterministic_augment(FLAGS, rank_q, [p5])
# The engine no longer builds an instruction block for the model (that block was the text that leaked into
# answers). Its result is `aug.answer`: the user-visible text the program renders from the computed values.
ok_vals = aug is not None and not aug.refused and all(v in aug.answer for v in EXPECTED_TOP3)
check("engine computes the correct top-3 from the page-5 table", ok_vals,
      (aug.reason if aug and aug.refused else (aug.answer[:80] if aug else "None")))
check("the rendered answer shows the explicit division equations (÷ and =)",
      aug is not None and not aug.refused and "÷" in aug.answer and f"= {EXPECTED_SHARE}%" in aug.answer,
      (aug.answer if aug else ""))
check("the engine's result carries no instruction text for the model",
      aug is not None and not hasattr(aug, "block") and "EXACTLY" not in aug.answer
      and "do not recompute" not in aug.answer and "EXACTLY" not in (aug.fact or ""))

failed = RESULTS.count(False)
print(f"\n{'FAIL' if failed else 'PASS'}: test_answer_path_corrections ({failed} failed)")
sys.exit(1 if failed else 0)
