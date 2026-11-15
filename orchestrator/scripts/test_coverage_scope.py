"""Regressions:
a WHOLE-DOCUMENT coverage question (enumerate the document's systems/quantities, or check whether an exact
      model is specified in it) must restrict grounding to the uploaded document: no curated passage is gathered,
      so an other-project record cannot answer a question about THIS document. A plain "summarize the uploaded
      document" is NOT coverage-intent and keeps legitimate reference.
examined_document_answer may claim "examined in full" ONLY when the retrieval actually scanned the whole
      document (whole_document=True). A top-k miss that happens to touch every page must NOT claim "in full".
"""
import os, sys
from pathlib import Path
os.environ.setdefault("ALIS_CONFIG", "spark")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from types import SimpleNamespace as NS
from app.query_scope import document_coverage_intent, document_only_request
from app.agents.tasks.base import examined_document_answer
P, F = [], []
def ck(c, l): (P if c else F).append(l); (print("  [FAIL]", l) if not c else None)

# --- the restriction predicate the orchestrator uses ---
def restricted(instr, app_restricted=False):
    return app_restricted or document_only_request(instr) or document_coverage_intent(instr) is not None
ck(restricted("How many cameras are in the document?") is True, "enumeration question -> restricted (no curated)")
ck(restricted("List all systems in the uploaded document.") is True, "list-all question -> restricted")
ck(restricted("What exact camera model is specified? If not stated, say so.") is True, "spec-presence -> restricted")
ck(bool(restricted("Summarize the uploaded document.")) is False, "plain summarize -> NOT restricted (keeps reference)")
ck(bool(restricted("Tell me about this project.")) is False, "plain question -> NOT restricted")

# --- examined-in-full only on a whole-document scan ---
def passages(pages):
    return [NS(score=0.7, value=NS(value="x", provenance=NS(
                source_scope="session", source_page=p, source_filename="Doc.pdf", source_sheet=None,
                source_relpath=None, source_id="u1", note="n"))) for p in pages]
# monkeypatch coverage to report a 3-sheet document
import app.uploads.sessions as S
S.coverage = lambda cfg, sid: {"sheets_total": 3, "sheets_indexed": 3, "pending": False}
cfg = {}
top_k = examined_document_answer(cfg, "conv-x", passages([1, 2, 3]), "not specified", whole_document=False)
full = examined_document_answer(cfg, "conv-x", passages([1, 2, 3]), "not specified", whole_document=True)
ck(top_k is not None and "in full" not in top_k["answer"], "top-k miss touching all pages does NOT claim 'in full'")
ck(top_k is not None and "examined" in top_k["answer"], "top-k miss still gives a calibrated 'examined' scope")
ck(full is not None and "in full" in full["answer"], "whole-document scan DOES claim 'examined in full'")

total = len(P) + len(F)
print(f"{'FAIL' if F else 'PASS'}: test_coverage_scope ({len(P)}/{total} passed, {len(F)} failed)")
sys.exit(1 if F else 0)
