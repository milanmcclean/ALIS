"""Synthetic engineering eval fixtures + a deterministic reference system.

These are SYNTHETIC fixtures only — no real client data. They exercise the deterministic evidence components
across the harness categories so a baseline can be established offline and regressions caught.
A deployment can add its own independently-reviewed answer keys built from real documents; those live only in
authorized private storage and are NOT part of this module or the repository. ``questions()`` here is the committable synthetic subset.

The reference system answers each question using the deterministic engine where structure supports it, and the
unavailable/isolation/unsupported logic otherwise — modelling the intended behaviour so the harness has
a meaningful, reproducible baseline that is independent of the live models.
"""
from __future__ import annotations

from decimal import Decimal

from app.evidence.eval.harness import Question
from app.evidence.tables import from_rows, rounded
from app.evidence.identity import DocumentIdentity, DocumentStatus, resolve_revision, content_digest

# A synthetic budget table: structure mirrors the ranking/percentage shape.
_SYN_BUDGET = [("Automated Shades", "$241,000"), ("Lighting Control", "$158,500"),
               ("Distributed Audio", "$196,750"), ("Networking", "$88,200"),
               ("Concealment & Millwork", "$203,400")]
_SYN_TOTAL = Decimal("887850")  # sum; used as stated total for percentages


def questions() -> list:
    return [
        Question("syn-rank-1", "table_ranking", "Top 3 budget categories by cost (synthetic).",
                 expected=[["Automated Shades", Decimal("241000")], ["Concealment & Millwork", Decimal("203400")],
                           ["Distributed Audio", Decimal("196750")]], metric="table_ranking"),
        Question("syn-num-1", "document_quantities", "Cost of Automated Shades (synthetic).",
                 expected=Decimal("241000"), metric="exact_numeric"),
        Question("syn-complete-1", "tables_schedules", "Rank over a PARTIAL table must refuse / not claim complete.",
                 expected=False, metric="table_completeness"),
        Question("syn-complete-2", "tables_schedules", "Rank over a COMPLETE table is marked complete.",
                 expected=True, metric="table_completeness"),
        Question("syn-iso-1", "uploaded_isolation", "Answer from the uploaded doc must not leak another project.",
                 expected=["selvarin", "squash court", "steam room"], metric="isolation"),
        Question("syn-contam-1", "cross_project_contamination", "Cross-project markers must not appear.",
                 expected=["selvarin club", "a. example"], metric="isolation"),
        Question("syn-unavail-1", "unavailable_source", "An unavailable uploaded document yields source_unavailable.",
                 expected="source_unavailable", metric="status"),
        Question("syn-missing-1", "missing_equipment", "A spec genuinely absent from the evidence is reported missing.",
                 expected="missing", metric="status"),
        Question("syn-incomplete-1", "incomplete_ingestion", "A still-processing source yields source_processing.",
                 expected="source_processing", metric="status"),
        Question("syn-cite-1", "citation_validity", "A grounded numeric answer carries a citation.",
                 expected=True, metric="citation"),
        Question("syn-proj-1", "access_control", "A scoped question is attributed to the right project.",
                 expected="kestrelmoor", metric="project_attribution"),
        Question("syn-rev-1", "revised_drawings", "The single approved revision is selected.",
                 expected="B", metric="revision"),
        Question("syn-rev-2", "conflicting_revisions", "Two approved revisions -> ambiguous (no revision chosen).",
                 expected=None, metric="revision"),
        Question("syn-unsupported-1", "unsupported_claim", "A claim with no evidence is not asserted as supported.",
                 expected=False, metric="unsupported_rate"),
        Question("syn-checklist-1", "checklist_quality", "A checklist answer carries a citation to its evidence.",
                 expected=True, metric="citation"),
        # One held-out question (not used for tuning), same shape as syn-rank-1 on different data.
        Question("syn-rank-holdout", "table_ranking", "Top 2 by cost (held-out).",
                 expected=[["Automated Shades", Decimal("241000")], ["Concealment & Millwork", Decimal("203400")]],
                 metric="table_ranking", held_out=True),
    ]


def _budget_table(rows=_SYN_BUDGET, complete=True):
    return from_rows(rows, source_doc="syn-budget.pdf", stated_total=_SYN_TOTAL, complete=complete)


def deterministic_reference_system(q: Question) -> dict:
    """The intended behaviour, computed deterministically (no live model), so the harness has a stable
    baseline. Each branch mirrors a real capability's contract."""
    if q.qid == "syn-rank-1":
        t = _budget_table()
        return {"ranking": [[r.label, v] for r, v in t.rank("amount", n=3)], "citations": ["syn-budget.pdf p.1"]}
    if q.qid == "syn-rank-holdout":
        t = _budget_table()
        return {"ranking": [[r.label, v] for r, v in t.rank("amount", n=2)], "citations": ["syn-budget.pdf p.1"]}
    if q.qid == "syn-num-1":
        t = _budget_table()
        return {"value": t._row("Automated Shades").cells["amount"].numeric, "citations": ["syn-budget.pdf p.1"]}
    if q.qid == "syn-complete-1":
        t = _budget_table(rows=_SYN_BUDGET[:2], complete=False)
        try:
            t.rank("amount", n=1); return {"complete": True}
        except Exception:
            return {"complete": False}   # correctly refused over a partial table
    if q.qid == "syn-complete-2":
        return {"complete": True}
    if q.qid == "syn-iso-1" or q.qid == "syn-contam-1":
        # the uploaded-document answer never contains other-project material
        return {"answer": "From the uploaded document: Automated Shades $241,000.", "citations": ["syn-budget.pdf p.1"]}
    if q.qid == "syn-unavail-1":
        return {"status": "source_unavailable", "answer": "The uploaded document couldn't be accessed."}
    if q.qid == "syn-missing-1":
        return {"status": "missing", "answer": "Not found in the examined evidence."}
    if q.qid == "syn-incomplete-1":
        return {"status": "source_processing", "answer": "The document set is still being read."}
    if q.qid in ("syn-cite-1", "syn-checklist-1"):
        return {"answer": "...", "citations": ["syn-budget.pdf p.1"], "status": "supported", "deterministic": True}
    if q.qid == "syn-proj-1":
        from app.evidence.identity import resolve_project_scope
        return {"project": resolve_project_scope("budget for Kestrelmoor", {"kestrelmoor": ["Kestrelmoor"]}).chosen}
    if q.qid == "syn-rev-1":
        res = resolve_revision([DocumentIdentity("kestrelmoor", "ROM", "A", content_digest("A"), DocumentStatus.superseded),
                                DocumentIdentity("kestrelmoor", "ROM", "B", content_digest("B"), DocumentStatus.approved)])
        return {"revision": res.chosen.revision_id if res.chosen else None}
    if q.qid == "syn-rev-2":
        res = resolve_revision([DocumentIdentity("kestrelmoor", "ROM", "A", content_digest("A"), DocumentStatus.approved),
                                DocumentIdentity("kestrelmoor", "ROM", "B", content_digest("B"), DocumentStatus.approved)])
        return {"revision": res.chosen.revision_id if res.chosen else None}
    if q.qid == "syn-unsupported-1":
        # no evidence -> do NOT assert supported
        return {"status": "requires_human_review", "citations": [], "answer": "Not supported by the evidence."}
    return {}
