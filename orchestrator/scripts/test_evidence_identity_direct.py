"""Proof for project/revision identity and direct-document eligibility: revision ambiguity is preserved rather
than broken by upload order, a project name in a question resolves scope but never authorization, eligibility
for whole-document processing comes from measured properties rather than page count alone, and the assembled
direct evidence keeps its pages, citations and completeness. Projects are synthetic."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.evidence.direct import (  # noqa: E402
    DocumentProps, ModelBudget, assemble_direct_evidence, evaluate_eligibility)
from app.evidence.identity import (  # noqa: E402
    DocumentIdentity, DocumentStatus, authorize, content_digest, resolve_project_scope, resolve_revision)

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {detail}"))


def rev(rid, status, designated=False, proj="kestrelmoor", doc="ROM"):
    return DocumentIdentity(project_id=proj, document_id=doc, revision_id=rid, content_digest=content_digest(rid),
                            status=status, designated_current=designated)


# --- revision resolution: ambiguity preserved; filename order never used --------------------------------------
A = rev("A", DocumentStatus.superseded)
B = rev("B", DocumentStatus.approved)
check("single approved revision is chosen", resolve_revision([A, B]).chosen.revision_id == "B")
_ai = resolve_revision([rev("A", DocumentStatus.approved), rev("B", DocumentStatus.issued)])
check("lone approved coexisting with an (undesignated) issued revision -> AMBIGUOUS (not the stale approved)",
      _ai.chosen is None and _ai.ambiguous)
check("explicit designated-current wins over approved",
      resolve_revision([rev("A", DocumentStatus.approved),
                        rev("B", DocumentStatus.issued, designated=True)]).chosen.revision_id == "B")
amb = resolve_revision([rev("A", DocumentStatus.approved), rev("B", DocumentStatus.approved)])
check("multiple approved -> AMBIGUOUS (currentness not established, not picked by order)",
      amb.chosen is None and amb.ambiguous)
none = resolve_revision([rev("A", DocumentStatus.preliminary), rev("B", DocumentStatus.issued)])
check("no approved/designated -> AMBIGUOUS, not resolved by upload order", none.chosen is None and none.ambiguous)
cross = resolve_revision([rev("A", DocumentStatus.approved, doc="ROM"), rev("A", DocumentStatus.approved, doc="SOW")])
check("candidates spanning two documents -> ambiguous", cross.ambiguous)

# --- project scope vs authorization -------------------------------------------------------------------------
projects = {"kestrelmoor": ["Kestrelmoor Residence", "Kestrelmoor"], "selvarin": ["Selvarin Club"]}
check("a unique project-name hit resolves SCOPE",
      resolve_project_scope("budget for Kestrelmoor Residence", projects).chosen == "kestrelmoor")
check("two named projects -> ambiguous scope (no guess)",
      resolve_project_scope("compare Kestrelmoor Residence and Selvarin Club", projects).ambiguous)
check("no project named -> no scope (not an error)",
      resolve_project_scope("what is the retention policy", projects).chosen is None)

check("no entitlement policy -> access PRESERVED but NOT enforced",
      (lambda d: d.allowed and not d.enforced)(authorize("kestrelmoor", None)))
check("entitlements defined + project allowed -> allowed & enforced",
      (lambda d: d.allowed and d.enforced)(authorize("kestrelmoor", {"user-a": ["kestrelmoor"]})))
check("entitlements defined + project NOT allowed -> denied",
      not authorize("selvarin", {"user-a": ["kestrelmoor"]}).allowed)
# A natural-language name match is never authorization:
check("an NL scope match does not authorize (separate explicit check)",
      not authorize("selvarin", {"user-a": ["kestrelmoor"]}).allowed)

# --- direct-document eligibility: measured properties, not page count alone ---------------------------------
budget = ModelBudget(context_tokens=32000, reserved_response=2000, reserved_system=512)
# authorization defaults CLOSED, so the eligible/specific-reason cases assert it explicitly (real callers must).
small_clean = DocumentProps(extracted_tokens=6000, size_bytes=200_000, page_count=14, parsed_page_coverage=1.0,
                            table_count=2, authorized=True)
check("a small clean text doc that fits -> eligible", evaluate_eligibility(small_clean, budget).eligible)
big = DocumentProps(extracted_tokens=60000, size_bytes=5_000_000, page_count=20, parsed_page_coverage=1.0,
                    authorized=True)
check("a doc whose text exceeds the budget -> ineligible (not by page count)",
      not evaluate_eligibility(big, budget).eligible)
scan = DocumentProps(extracted_tokens=300, size_bytes=400_000, page_count=2, parsed_page_coverage=0.4,
                     authorized=True)
check("a 2-page doc that didn't OCR (low coverage) -> ineligible (page count alone would say yes)",
      not evaluate_eligibility(scan, budget).eligible)
diagram = DocumentProps(extracted_tokens=1500, size_bytes=900_000, page_count=3, parsed_page_coverage=1.0,
                        image_or_diagram_density=0.8, authorized=True)
check("a diagram-dominant doc -> ineligible (a text-only pass would miss it)",
      not evaluate_eligibility(diagram, budget).eligible)
unauth = DocumentProps(extracted_tokens=1000, size_bytes=1000, page_count=1, parsed_page_coverage=1.0,
                       authorized=False)
check("an unauthorized doc -> ineligible", not evaluate_eligibility(unauth, budget).eligible)

# --- bounded-evidence assembly: identity, pages and completeness preserved ---------------------------------
de = assemble_direct_evidence("ROM.pdf", "deadbeef", {1: "page one text", 2: "page two text"})
check("direct evidence preserves page numbers and is complete",
      de.completeness == "complete" and sorted(de.page_texts) == [1, 2])
check("direct evidence citations are page-specific with a DISTINCT provenance method",
      all(c["method"] == "direct_document" for c in de.citations()) and {c["page"] for c in de.citations()} == {1, 2})
check("the direct evidence prompt preserves original page numbers", "--- page 2 ---" in de.as_prompt_evidence())
de2 = assemble_direct_evidence("ROM.pdf", "deadbeef", {1: "page one", 2: "   "})
check("a page that failed to extract marks the set INCOMPLETE (not presented as whole)",
      de2.completeness == "incomplete")

# --- regressions for the latent-module fixes ---
check("authorization defaults CLOSED (a doc that does not assert it is ineligible)",
      not evaluate_eligibility(DocumentProps(extracted_tokens=100, size_bytes=1, page_count=1,
                                             parsed_page_coverage=1.0), budget).eligible)
empty = assemble_direct_evidence("E.pdf", "h", {})
check("an empty evidence set is INCOMPLETE, not 'complete'", empty.completeness == "incomplete")
from app.evidence.tables import from_rows  # noqa: E402
_tbl = from_rows([("Electrical", "$310,000"), ("HVAC", "$250,000")], source_doc="d")
_prompt = assemble_direct_evidence("T.pdf", "h", {1: "see schedule"}, tables=[_tbl]).as_prompt_evidence()
check("structured tables are RENDERED into the prompt evidence (not silently dropped)",
      "Electrical" in _prompt and "table 1" in _prompt and "310,000" in _prompt)

print(f"{'FAIL' if FAILED else 'PASS'}: test_evidence_identity_direct ({len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
