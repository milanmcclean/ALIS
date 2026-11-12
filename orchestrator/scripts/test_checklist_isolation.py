#!/usr/bin/env python3
"""Checklist drafting keeps two conflicting synthetic projects apart, through the real ChecklistDrafterAgent.

Project A (kestrelmoor) is the uploaded session document set under review. Project B (selvarin-club) is another
project's material that must never appear in A's checklist report.

The compliance check is deterministic and reads only the session's parsed DocumentSet, so vector-corpus content
can't reach it. These checks prove that, prove the statuses it reports (satisfied / missing / needs_review), and
prove the only retriever-touching part, the optional cover-note narrative, stays source-isolated whether the
session is available, unavailable, or searched with no result.

Negative control: the real SessionRetriever over a failed session raises SessionUnavailable, so the unavailable
narrative branch is reachable. It must then add the distinct "couldn't be accessed" note and must not draft from
project B. A solve shim with the core solve contract drives that branch.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.tasks.checklist_drafter import ChecklistDrafterAgent  # noqa: E402
from app.uploads.retrieval import SessionRetriever, SessionUnavailable  # noqa: E402
from schemas.checklist import Checklist, ChecklistItem, ComplianceReport, ItemStatus, RequirementCategory  # noqa: E402
from schemas.common import ExtractionMethod, Provenance, ProvenancedValue, VerificationState  # noqa: E402
from schemas.document import DocumentSet, Sheet, SheetType, TitleBlock  # noqa: E402

CFG = {"vector_store_backend": "stub"}
RESULTS: list[bool] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + ("" if ok else f"  -- {detail}"))


def pv(text):
    return ProvenancedValue(value=text, provenance=Provenance(method=ExtractionMethod.vector, confidence=0.9,
                                                              verification=VerificationState.unverified, note="A"))


PROJECT_A = "kestrelmoor"
AUTHORITY = "example-design"

# --- project A: the session document set under review ---
A = DocumentSet(project_id=PROJECT_A, extraction_timestamp=datetime.now(timezone.utc), sheets=[
    Sheet(sheet_number="E-1", sheet_type=SheetType.electrical,
          title_block=TitleBlock(sheet_number=pv("E-1"), sheet_title=pv("Low Voltage Plan"))),
    Sheet(sheet_number="M-1", sheet_type=SheetType.mechanical,
          title_block=TitleBlock(sheet_number=pv("M-1"), sheet_title=pv("Mechanical Plan"))),
])
# --- checklist C: one satisfiable (electrical), one mandatory and missing (fire alarm), one not machine-checkable ---
C = Checklist(checklist_id="lv-coord", title="Low-Voltage Coordination", authority_name="Example Design Group",
              authority_id=AUTHORITY, checklist_type="coordination", items=[
                  ChecklistItem(requirement_id="R1", description="Electrical/low-voltage sheet present",
                                category=RequirementCategory.sheet_required,
                                satisfied_by_sheet_types=[SheetType.electrical], mandatory=True),
                  ChecklistItem(requirement_id="R2", description="Fire alarm riser sheet present",
                                category=RequirementCategory.sheet_required,
                                satisfied_by_sheet_titles=["Fire Alarm"], mandatory=True),
                  ChecklistItem(requirement_id="R3", description="Client sign-off attached (manual)",
                                category=RequirementCategory.form_required, mandatory=False),
              ])


# --- project B material that must never leak into A's report ---
class _Prov:
    def __init__(self):
        self.source_scope = "curated"
        self.note = "curated: selvarin-club/MEP Checklist.pdf"


class _Val:
    def __init__(self, t):
        self.value = t
        self.provenance = _Prov()


class BP:
    def __init__(self, t):
        self.value = _Val(t)
        self.score = 0.9


class CuratedB:
    def search(self, q, k=3):
        return [BP("Selvarin Club: squash court, steam room, rooftop observatory; client contact A. Example")]


class FailingSession:
    def search(self, q, k=5, min_score=None):
        raise RuntimeError("Qdrant 500: collection unavailable")


class EmptySession:
    def search(self, q, k=5, min_score=None):
        return []


B_MARKERS = ("selvarin", "squash court", "steam room", "rooftop observatory", "A. Example")


def no_b(blob):
    low = blob.lower()
    return not any(m.lower() in low for m in B_MARKERS)


def job(app="checklist_check", draft_narrative=False):
    return SimpleNamespace(application=app, job_id="job-ck-1", progress=None,
                           input=SimpleNamespace(instruction="", parameters={
                               "document_set": A, "checklist": C, "draft_narrative": draft_narrative}))


def fresh_report(report: ComplianceReport) -> ComplianceReport:
    return ComplianceReport(project_id=PROJECT_A, authority_id=AUTHORITY,
                            items=list(report.items), summary=dict(report.summary), requires_human_review=True,
                            generated_at=datetime.now(timezone.utc))


# ---------------------------------------------------------------------------
# Case 1 (available): the deterministic check reads only project A; statuses kept; no B leak.
# ---------------------------------------------------------------------------
agent = ChecklistDrafterAgent(CFG, retriever=SessionRetriever(EmptySession(), CuratedB(), curated_reference=False))
res = agent.handle(job())
report: ComplianceReport = res.output
by_id = {i.requirement_id: i for i in report.items}
check("R1 (electrical sheet present) -> SATISFIED from Project A's E-1", by_id["R1"].status == ItemStatus.satisfied,
      f"status={by_id['R1'].status}")
check("R2 (fire alarm) -> MISSING (mandatory, absent in A, not back-filled)", by_id["R2"].status == ItemStatus.missing,
      f"status={by_id['R2'].status}")
check("R3 (manual) -> NEEDS_REVIEW (not machine-checkable)", by_id["R3"].status == ItemStatus.needs_review,
      f"status={by_id['R3'].status}")
check("report is scoped to Project A (project_id)", report.project_id == PROJECT_A, report.project_id)
check("all three statuses preserved in summary", {"satisfied", "missing", "needs_review"} <= set(report.summary),
      str(report.summary))
check("NO Project B content anywhere in the deterministic report (source isolation)",
      no_b(json.dumps(report.model_dump(mode="json"))))


# ---------------------------------------------------------------------------
# Case 2 (unavailable narrative): the real SessionRetriever over a FAILED session, through a solve shim with the
# core contract. The report stands; the cover note is skipped with the distinct reason; no B leak.
# ---------------------------------------------------------------------------
def solve_like_core(goal, *, cfg, retriever):
    """The core solve contract: a retrieval failure -> document_unavailable, never a curated substitute."""
    try:
        retriever.search(goal, k=5)
    except SessionUnavailable:
        return SimpleNamespace(answer="", document_unavailable=True)
    return SimpleNamespace(answer="", document_unavailable=False)


# CONTROL: the real retriever over a failed session raises SessionUnavailable (the narrative hazard is real)
ctl_raised = False
try:
    SessionRetriever(FailingSession(), CuratedB(), curated_reference=False).search("cover note", k=5)
except SessionUnavailable:
    ctl_raised = True
check("CONTROL: failed session raises SessionUnavailable (narrative hazard is real)", ctl_raised)

rep2 = fresh_report(report)
ag2 = ChecklistDrafterAgent(CFG, solve=solve_like_core,
                            retriever=SessionRetriever(FailingSession(), CuratedB(), curated_reference=False))
log2: list = []
ag2._draft_narrative(rep2, log2)
check("unavailable: narrative NOT drafted (report stands)", rep2.narrative is None)
check("unavailable: distinct 'couldn't be accessed' note present",
      any("couldn't be accessed" in n for n in rep2.notes), str(rep2.notes))
check("unavailable: NO Project B leak in notes/narrative",
      no_b(json.dumps(rep2.model_dump(mode="json")) + " ".join(log2)))

# ---------------------------------------------------------------------------
# Case 3 (searched-empty narrative): the session was searched and returned nothing; no curated substitute; no B leak.
# ---------------------------------------------------------------------------
rep3 = fresh_report(report)
ag3 = ChecklistDrafterAgent(CFG, solve=solve_like_core,
                            retriever=SessionRetriever(EmptySession(), CuratedB(), curated_reference=False))
log3: list = []
ag3._draft_narrative(rep3, log3)
check("searched-empty: narrative NOT drafted from unrelated records", rep3.narrative is None)
check("searched-empty: NO Project B leak", no_b(json.dumps(rep3.model_dump(mode="json")) + " ".join(log3)))


# ---------------------------------------------------------------------------
# Case 4 (available narrative, positive control): a grounded answer is drafted, still with no B leak.
# ---------------------------------------------------------------------------
def solve_ok(goal, *, cfg, retriever):
    return SimpleNamespace(answer="Cover note: the package was checked against the low-voltage coordination "
                                  "checklist; one item is satisfied and one mandatory item is missing.",
                           document_unavailable=False)


rep4 = fresh_report(report)
ag4 = ChecklistDrafterAgent(CFG, solve=solve_ok,
                            retriever=SessionRetriever(EmptySession(), CuratedB(), curated_reference=False))
ag4._draft_narrative(rep4, [])
check("available: narrative IS drafted (positive control)", rep4.narrative is not None and bool(rep4.narrative.value))
check("available: drafted narrative carries no Project B content",
      rep4.narrative is not None and no_b(rep4.narrative.value))

failed = RESULTS.count(False)
print(f"\n{'FAIL' if failed else 'PASS'}: test_checklist_isolation ({failed} failed)")
sys.exit(1 if failed else 0)
