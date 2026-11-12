"""Checklist drafter (an example module) — check a DocumentSet against a Checklist and draft from it.

ASSIST, NOT CERTIFY: the ComplianceReport always sets requires_human_review. The compliance check
is DETERMINISTIC (no model): each checklist item is satisfied only by REAL evidence found in the
DocumentSet (a matching sheet, or extracted title-block fields). A missing item is reported `missing`,
never back-filled with an invented value. An optional narrative is drafted by the core and returned
marked unverified; it has no part in the check.

A job names a saved session and a checklist by id (session_id, checklist_id), or carries both inline
(document_set, checklist). A session that's missing or still being read gets a plain answer and no report:
checking part of a set would report as missing whatever simply hasn't been read yet.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Optional

from schemas.common import (
    ExtractionMethod,
    ModelTier,
    Provenance,
    ProvenancedValue,
    VerificationState,
)
from schemas.jobs import ApplicationType, Job
from schemas.checklist import (
    ChecklistItem,
    ComplianceReport,
    ComplianceResultItem,
    ItemStatus,
    Checklist,
)
from schemas.document import DocumentSet, Sheet

from app import checklists
from app.uploads import sessions
from app.uploads.policy import UploadRejected

from .base import TaskAgent, TaskResult
from .declare import UIMode, capability

from app.obs import get_logger
_log = get_logger(__name__)

_MAX_UNREAD_LISTED = 12


def _evidence(text: str, conf: float) -> ProvenancedValue:
    return ProvenancedValue(
        value=text,
        provenance=Provenance(method=ExtractionMethod.vector, confidence=conf,
                              verification=VerificationState.unverified,
                              note="evidence from parsed DocumentSet"),
    )


def _sheet_evidence(sheet: Sheet) -> ProvenancedValue:
    """A matching sheet, with the provenance of what was read from it, so an OCR read stays marked as one."""
    tb = sheet.title_block
    text = f"sheet {sheet.sheet_number}" + (f' "{tb.sheet_title.value}"' if tb.sheet_title else "")
    source = tb.sheet_title or tb.sheet_number
    if source is None:
        return _evidence(text, 0.8)
    return ProvenancedValue(value=text, provenance=source.provenance.model_copy(update={"source_sheet": sheet.sheet_number}))


def _field_evidence(name: str, hits: list) -> ProvenancedValue:
    """A title-block field as read: the first sheet it appears on, its value, and how many others have it."""
    sheet, value = hits[0]
    more = f", and {len(hits) - 1} more" if len(hits) > 1 else ""
    return ProvenancedValue(value=f"{name.replace('_', ' ')}: {value.value} (sheet {sheet}{more})",
                            provenance=value.provenance.model_copy(update={"source_sheet": sheet}))


def _title_has(sheet: Sheet, phrases: list[str]) -> bool:
    title = sheet.title_block.sheet_title
    return bool(title) and any(re.search(rf"(?<!\w){re.escape(p)}(?!\w)", title.value, re.I) for p in phrases)


def _check_item(item: ChecklistItem, sheets: list[Sheet], unread: int) -> ComplianceResultItem:
    wants_sheet = bool(item.satisfied_by_sheet_types or item.satisfied_by_sheet_titles)
    if not wants_sheet and not item.satisfied_by_fields:
        return ComplianceResultItem(requirement_id=item.requirement_id, description=item.description,
                                    status=ItemStatus.needs_review, confidence=0.0,
                                    reviewer_note="this can't be checked from extracted data, so a person has to check it")

    matched = [s for s in sheets if s.sheet_type in item.satisfied_by_sheet_types
               or _title_has(s, item.satisfied_by_sheet_titles)]
    found = {name: [(s.sheet_number, getattr(s.title_block, name)) for s in sheets if getattr(s.title_block, name) is not None]
             for name in item.satisfied_by_fields}
    absent = [name.replace("_", " ") for name, hits in found.items() if not hits]
    evidence = [_sheet_evidence(s) for s in matched] + [_field_evidence(n, h) for n, h in found.items() if h]

    if (matched or not wants_sheet) and not absent:
        status, note = ItemStatus.satisfied, None
    else:
        status = ItemStatus.missing if item.mandatory else ItemStatus.needs_review  # report the gap, don't invent
        parts = []
        if wants_sheet and not matched:
            parts.append("no matching sheet found")
        if absent:
            parts.append(f"not found on any sheet: {', '.join(absent)}")
        if unread:
            parts.append(f"{unread} sheet{'s' if unread != 1 else ''} couldn't be read, and it may be there")
        note = "; ".join(parts)
    return ComplianceResultItem(
        requirement_id=item.requirement_id, description=item.description, status=status, satisfied_by=evidence,
        confidence=min(e.provenance.confidence for e in evidence) if status == ItemStatus.satisfied else 0.0,
        reviewer_note=note, verification=VerificationState.unverified,
    )


def check_compliance(document_set: DocumentSet, checklist: Checklist, *, unread: Optional[list] = None) -> ComplianceReport:
    """Deterministically map each checklist item to evidence in the DocumentSet. Never fabricates.

    `unread` lists the sheets that couldn't be read. An unread sheet holds no evidence of anything, even
    of its placeholder type, and each gap says one of them may hold what wasn't found."""
    labels = {u.get("sheet") for u in unread or []}
    sheets = [s for s in document_set.sheets
              if not (s.sheet_number in labels and not s.spaces and not s.callouts
                      and not any(s.title_block.model_dump().values()))]
    unread_count = len(unread or [])
    items = [_check_item(item, sheets, unread_count) for item in checklist.items]
    counts: dict[str, int] = {}
    for result in items:
        counts[result.status.value] = counts.get(result.status.value, 0) + 1

    return ComplianceReport(
        project_id=document_set.project_id, authority_id=checklist.authority_id,
        items=items, summary=counts, generated_at=datetime.now(timezone.utc),
        requires_human_review=True,  # assist, not certify — always
        checklist_id=checklist.checklist_id, checklist_title=checklist.title or checklist.checklist_type,
        example=checklist.example, sheets_checked=len(sheets),
    )


def _limits(docs: dict) -> list[str]:
    """What a person reading the report needs to know about the set it was checked against."""
    notes = []
    if docs["unavailable"]:
        notes.append(f"Nothing from {', '.join(docs['unavailable'])} was checked, because it has no readable document "
                     "set. It either couldn't be read or was uploaded before sets were saved. Upload it again to include it.")
    if docs["unread"]:
        shown = "; ".join(f"{u['sheet']} in {u['filename']}" + (f" ({u['note'].rstrip('.')})" if u.get("note") else "")
                          for u in docs["unread"][:_MAX_UNREAD_LISTED])
        rest = len(docs["unread"]) - _MAX_UNREAD_LISTED
        notes.append(f"Not read, so not checked: {shown}" + (f"; and {rest} more." if rest > 0 else "."))
    return notes


@capability("checklist_draft", tier=ModelTier.heavy,
            mode=UIMode(label="Checklist Drafting", blurb="Check a document set against a checklist and draft from it.",
                        order=40))
@capability("checklist_check", tier=ModelTier.heavy)
class ChecklistDrafterAgent(TaskAgent):
    name = "checklist_drafter"

    def _plain(self, job: Job, text: str, detail: str) -> TaskResult:
        """No report to give. It says why, and a person sees it."""
        return TaskResult(job.application, output={"summary": text}, requires_human_review=True,
                          provenance_summary="checklist not run, so no report", detail=detail)

    def _session_documents(self, job: Job) -> tuple[Optional[dict], Optional[TaskResult]]:
        """The session's documents, or the plain answer when there's nothing complete to check."""
        session_id = job.input.parameters.get("session_id")
        try:
            docs = sessions.documents(self.cfg, session_id) if session_id else None
        except UploadRejected:
            docs = None
        if not docs or not docs["uploads"]:
            return None, self._plain(job, "There's no document set to check. Upload the documents to this conversation, "
                                          "then run the checklist.", "no_document_set")
        sessions.touch(self.cfg, session_id)
        if docs["pending"]:
            cov = sessions.coverage(self.cfg, session_id) or {}
            return None, self._plain(
                job, f"The document set is still being read ({cov.get('sheets_indexed', 0)} of "
                     f"{cov.get('sheets_total') or '?'} sheets so far), so the checklist wasn't run. Checking part of a set "
                     "would report items as missing that just haven't been read yet. Run it again when reading finishes.",
                "document_set_still_reading")
        doc_set, unread = docs["document_set"], docs["unread"]
        if doc_set is None or len(unread) >= len(doc_set.sheets):
            why = next((u["note"] for u in unread if u.get("note")), "They couldn't be read, or were uploaded before "
                                                                     "document sets were saved, so upload them again")
            return None, self._plain(job, "Nothing in this conversation's documents could be checked, so the checklist "
                                          f"wasn't run. {why[0].upper()}{why[1:].rstrip('.')}.", "document_set_unreadable")
        return docs, None

    def _draft_narrative(self, report: ComplianceReport, log: list) -> None:
        """Optional, and never part of the check. A draft that fails leaves the report standing, and says so."""
        def named(status: ItemStatus) -> str:
            return "; ".join(i.description or i.requirement_id for i in report.items if i.status == status) or "none"
        goal = (f"Draft a brief cover note for this document package, checked against {report.checklist_title}. "
                f"State only what these results support, and do not claim the package is complete or approved. "
                f"Found: {named(ItemStatus.satisfied)}. Not found: {named(ItemStatus.missing)}. "
                f"Needs a person to check: {named(ItemStatus.needs_review)}.")
        failed = "A cover note was requested, but it couldn't be drafted."
        try:
            res = self.solve(goal, cfg=self.cfg, retriever=self.retriever)
        except Exception as e:  # noqa: BLE001 — the deterministic report still stands
            log.append(f"narrative draft FAILED: {e!r}")
            _log.error("narrative failed for %s: %r", report.project_id, e, exc_info=True)
            report.notes.append(failed)
            return
        if getattr(res, "document_unavailable", False):
            # The uploaded document's index was unreachable for the optional cover note. The deterministic
            # report above already stands (it reads the session's own parsed sheets, not the vector index),
            # so say the cover note was skipped for that specific reason — never substitute other records' prose.
            log.append("narrative draft SKIPPED: uploaded document unavailable (report unaffected)")
            report.notes.append("A cover note was requested, but the uploaded document couldn't be accessed to "
                                "draft one. The checklist results above are unaffected. Nothing was drafted from "
                                "other documents.")
            return
        if not (res.answer and res.answer.strip()):
            log.append("narrative draft returned EMPTY - not drafted")
            _log.warning("narrative empty for project %s", report.project_id)
            report.notes.append(failed)
            return
        log.append("drafted narrative via core")
        report.narrative = ProvenancedValue(value=res.answer.strip(), provenance=Provenance(
            method=ExtractionMethod.generated, confidence=0.0, verification=VerificationState.unverified,
            note="drafted by a model after the check. Nothing has verified it, and it isn't part of the check"))

    def handle(self, job: Job) -> TaskResult:
        params = job.input.parameters
        document_set = DocumentSet.model_validate(params["document_set"]) if isinstance(params.get("document_set"), dict) \
            else params.get("document_set")
        checklist = Checklist.model_validate(params["checklist"]) \
            if isinstance(params.get("checklist"), dict) else params.get("checklist")
        if checklist is None:
            checklist_id = params.get("checklist_id")
            if checklist_id is None:
                return self._plain(job, "No checklist was chosen. Choose one from the list, then run it.", "no_checklist")
            checklist = checklists.get(self.cfg, checklist_id)
            if checklist is None:
                return self._plain(job, f"There's no checklist called {checklist_id!r} here. "
                                        "Choose one from the list.", "unknown_checklist")
        docs = None
        if document_set is None:
            docs, answer = self._session_documents(job)
            if answer:
                return answer
            document_set = docs["document_set"]

        report = check_compliance(document_set, checklist, unread=docs["unread"] if docs else None)
        if docs:
            report.notes.extend(_limits(docs))
        missing = report.summary.get("missing", 0)
        summary = (f"compliance: {report.summary} — assist-only, human review required"
                   f"{f'; {missing} mandatory item(s) missing' if missing else ''}")
        log = [f"checked {len(checklist.items)} requirements against {report.sheets_checked} sheets"]

        # checklist_draft also drafts a short narrative via the core (optional, grounded)
        if job.application == ApplicationType.checklist_draft and params.get("draft_narrative"):
            self._draft_narrative(report, log)
            if report.narrative:
                summary += " | narrative drafted (unverified)"

        return TaskResult(
            application=job.application, output=report, requires_human_review=True,
            provenance_summary=summary, detail="compliance report generated", log=log,
        )
