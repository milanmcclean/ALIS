"""Plan review: flag what might be wrong on an uploaded plan, marked where it is, for a person to check.

The work is in app/review/plan.py. This agent finds the conversation's PDFs, runs the review with the vision model, and
writes the annotated plan beside the session's files. Every result goes to review, whatever it found.

What the result carries beyond the findings, for whatever shows it:
- `sheet_coverage`: one record per sheet submitted, with every check's status on that sheet. `sheets_indexed`,
  `sheets_examined` and `sheets_checked` count three different things and are never interchangeable.
- `not_checked`: what this review does not do, stated every time.
- `rejected_candidates`: what the vision read raised and the review did not keep, with the reason for each. This
  is review/debug data. It is deliberately absent from `summary`, the text shown in the conversation, and
  nothing in it is a finding.
- `export_kind` and `annotations_added`: what the exported file is. With no findings it is the written report
  alone, not a copy of the drawings that looks marked up and isn't. A job parameter `include_clean_copy: true`
  appends unmarked copies of the sheets, labelled as such.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable, Optional

import requests
from schemas.common import ModelTier
from schemas.jobs import Job
from schemas.markup import PlanFinding, PlanReview, RejectedCandidate, SheetCoverage

from app.agents.core.base import resolve_tier
from app.review import plan
from app.uploads import sessions
from app.uploads.policy import UploadRejected, uploads_root, valid_session

from .base import TaskAgent, TaskResult
from .declare import UIMode, capability

MAX_SHEETS = 40


def review_path(cfg: dict, session_id: str, job_id: str):
    return uploads_root(cfg) / valid_session(session_id) / "reviews" / f"{job_id}.pdf"


@capability("plan_review", tier=ModelTier.vision,
            mode=UIMode(label="Plan Review", blurb="Flags possible problems on an uploaded plan, marked where they are, for you to check.",
                        order=45))
class PlanReviewAgent(TaskAgent):
    name = "plan_review"
    _publish: Callable[[], None] = staticmethod(lambda: None)

    def bind_job_updates(self, publish: Callable[[], None]) -> None:
        self._publish = publish

    def _plain(self, job: Job, text: str, detail: str) -> TaskResult:
        return TaskResult(job.application, output={"summary": text}, requires_human_review=True,
                          provenance_summary="plan review not run", detail=detail)

    def _ask(self) -> Callable[[list, int], str]:
        endpoint, model = resolve_tier(self.cfg, ModelTier.vision)

        def ask(content: list, max_tokens: int) -> str:
            res = requests.post(f"{str(endpoint).rstrip('/')}/chat/completions", timeout=600, json={
                "model": model, "temperature": 0, "max_tokens": max_tokens, "messages": [{"role": "user", "content": content}]})
            res.raise_for_status()
            return res.json()["choices"][0]["message"]["content"] or ""
        return ask

    def handle(self, job: Job, ask: Optional[Callable[[list, int], str]] = None) -> TaskResult:
        session_id = job.input.parameters.get("session_id")
        try:
            rec = sessions.read(self.cfg, session_id) if session_id else None
            docs = sessions.documents(self.cfg, session_id) if rec else None
        except UploadRejected:
            rec = docs = None
        uploads = [(uid, u) for uid, u in (rec or {}).get("uploads", {}).items() if u.get("kind") == "pdf"]
        if not uploads:
            return self._plain(job, "There's no plan to review. Upload the plan as a PDF to this conversation, then run the review.", "no_plan")
        if docs and docs["pending"]:
            return self._plain(job, "The plan is still being read, so the review wasn't run. Run it again when reading finishes.", "plan_still_reading")
        sessions.touch(self.cfg, session_id)
        root = uploads_root(self.cfg) / valid_session(session_id)
        texts = sessions.upload_texts(self.cfg, session_id)
        # A page the upload's read could not index is listed as unread under its page label. Known only when the
        # upload's saved read is there to ask.
        unread = {(u.get("filename"), u.get("sheet")) for u in (docs or {}).get("unread") or []}
        read_known = bool(docs) and docs.get("document_set") is not None
        sheets = []
        for uid, u in uploads:
            path = root / uid / u["filename"]
            if not path.is_file():
                continue
            import fitz
            with fitz.open(path) as d:
                count = d.page_count
            known = read_known and u["filename"] not in (docs.get("unavailable") or [])
            sheets += [plan.Sheet(u["filename"], path, p, texts.get(uid, {}).get(p + 1, ""),
                                  indexed=((u["filename"], f"p{p + 1}") not in unread) if known else None)
                       for p in range(count)]
        if not sheets:
            return self._plain(job, "The plan's file is no longer here, so it couldn't be reviewed. Upload it again.", "plan_gone")
        skipped = sheets[MAX_SHEETS:]
        sheets = sheets[:MAX_SHEETS]

        def progress(note: str) -> None:
            job.progress = {"stage": "reviewing", "note": note}
            self._publish()
        progress(f"Checking {len(sheets)} sheet(s)")
        from app.uploads.retrieval import SessionUnavailable
        try:
            result = plan.review(sheets, ask=ask or self._ask(), retriever=self.retriever, progress=progress)
        except SessionUnavailable:
            # The uploaded plan's session index couldn't be reached. Fail closed with an actionable message
            # rather than 500 or reviewing against unrelated records.
            return self._plain(job, "The uploaded plan couldn't be accessed for review — its processing may have "
                                    "failed or is still in progress. Nothing was reviewed against other documents. "
                                    "Re-upload or retry, then run the review again.", "plan_unavailable")
        limits = result["limits"] + ([f"Only the first {MAX_SHEETS} sheets were reviewed; {len(skipped)} more weren't."] if skipped else [])
        limits.append("Nothing here was checked against building codes. Notes from the firm's records are for comparison, not requirements.")
        ids, titles = result["ids"], result["titles"]

        def box(r, page: int) -> dict:
            return {"x": r.x0, "y": r.y0, "width": r.width, "height": r.height, "page": page}
        findings = []
        for n, f in enumerate(result["findings"], 1):
            s = sheets[f.page]
            related = [{"file": sheets[x.page].file, "page": sheets[x.page].page + 1, "sheet": ids.get(x.page),
                        "sheet_index": x.page, "location": box(x.rect, sheets[x.page].page + 1), "placed": x.placed,
                        "quote": x.text[:300]} for x in f.notes[1:]]
            findings.append(PlanFinding(
                finding_id=f"F{n}", file=s.file, page=s.page + 1, sheet=ids.get(f.page), sheet_index=f.page,
                location=box(f.rect, s.page + 1), placed=f.placed,
                basis=f.basis + (f" ({'; '.join(f.also)})" if f.also else ""), issue=f.issue,
                quotes=[x.text for x in f.notes if x.placed], records=f.records, checks=list(f.checks),
                sheet_title=titles.get(f.page), related=related))
        tally = result["vision"]
        dropped = tally["not_on_sheet"] + tally["named_a_code"] + tally["not_confirmed"]
        if tally["raised"]:
            limits.append(f"The vision read raised {tally['raised']} possible issue(s); {dropped} were dropped because the words "
                          "weren't on the sheet, they named a code, or a second look didn't agree.")
        rejected = [RejectedCandidate(
            candidate_id=f"C{n}", file=sheets[c["page"]].file, page=sheets[c["page"]].page + 1, sheet=ids.get(c["page"]),
            sheet_index=c["page"], claim=c["claim"], quote=c["quote"], second_quote=c["second_quote"], reason=c["reason"],
            reason_text=c["reason_text"], verifier_note=c["verifier_note"],
            location=box(c["rect"], sheets[c["page"]].page + 1) if c["rect"] is not None else None)
            for n, c in enumerate(result["rejected"], 1)]
        coverage = [SheetCoverage(**c, finding_ids=[f.finding_id for f in findings if f.sheet_index == c["sheet_index"]])
                    for c in result["coverage"]]
        coverage += [SheetCoverage(sheet_index=len(sheets) + n, file=s.file, page=s.page + 1, indexed=s.indexed,
                                   limitations=[f"Not reviewed: a review covers the first {MAX_SHEETS} sheets."])
                     for n, s in enumerate(skipped)]
        everything = sheets + skipped
        indexed = sum(1 for s in everything if s.indexed) if all(s.indexed is not None for s in everything) else None
        checked = _checked_lines(coverage, len(everything), indexed, tally, bool(rejected))
        summary = _summary(sheets, findings, limits, checked)
        out = review_path(self.cfg, session_id, job.job_id)
        # With nothing found there is nothing to mark, and a copy of the drawings would read as a marked-up set
        # that isn't one. The file is then the written report alone, unless a clean copy was asked for.
        clean_copy = bool(job.input.parameters.get("include_clean_copy"))
        with_sheets = bool(findings) or clean_copy
        export_kind = "annotated_plan" if findings else "report_with_clean_copy" if clean_copy else "report_only"
        progress("Marking up the plan" if findings else "Writing the report")
        plan.annotate(sheets, [f.model_dump() for f in findings],
                      _pdf_lines(sheets, findings, limits, checked, coverage, export_kind), out, with_sheets=with_sheets)
        precise = sum(1 for f in findings if f.placed)
        report = PlanReview(
            files=sorted({s.file for s in sheets}), sheets_submitted=len(sheets) + len(skipped),
            sheets_reviewed=len(sheets), sheets_skipped=len(skipped), findings=findings, limits=limits,
            coverage_limitations=limits, precise_location_findings=precise,
            sheet_level_findings=len(findings) - precise,
            completion_state="partial" if skipped else "complete", annotated_file=out.name,
            summary=summary, created_at=datetime.now(timezone.utc),
            export_kind=export_kind,
            annotations_added=len(findings) + sum(1 for f in findings for r in f.related if r.placed),
            sheets_indexed=indexed, sheets_examined=sum(1 for c in coverage if c.examined),
            sheets_checked=sum(1 for c in coverage if c.checked), sheet_coverage=coverage,
            not_checked=list(plan.NOT_CHECKED), vision=dict(tally), rejected_candidates=rejected)
        marked = ("each marked where it is" if findings else "nothing was marked on the drawings")
        return TaskResult(job.application, output=report.model_dump(mode="json"), requires_human_review=True,
                          provenance_summary=f"plan review: {len(findings)} possible issue(s) on {len(sheets)} sheet(s), "
                                             f"{report.sheets_checked} fully checked; {marked}; for a person to check, "
                                             "not a ruling",
                          detail="plan review", log=[f"vision: {tally}"])


def _where(f: PlanFinding) -> str:
    sheet = f"sheet {f.sheet}" if f.sheet else f"page {f.page}"
    return f"{f.file}, {sheet}" + ("" if f.placed else " (on the sheet, spot not known)")


def _checked_lines(coverage: list, submitted: int, indexed, tally: dict, any_rejected: bool) -> list:
    """What was and wasn't checked, in a few lines, from the per-sheet coverage. This is what keeps "nothing was
    flagged" from reading as "everything was checked"."""
    reviewed = [c for c in coverage if c.result != "not_reviewed"]
    examined = [c for c in reviewed if c.examined]
    lines = [f"{len(examined)} of {submitted} sheet(s) had readable text and were examined"
             + (f"; the upload's read had indexed {indexed}." if indexed is not None else ".")]
    named = [c.sheet for c in reviewed if c.sheet]
    if named:
        lines.append(f"Sheet numbers read on {len(named)} of {len(reviewed)}: {', '.join(named[:40])}{'…' if len(named) > 40 else ''}.")
    else:
        lines.append("No sheet numbers could be read, so sheets are referred to by page.")
    worked, idle = [], []
    for check, basis, _scope, label in plan.CHECKS:
        if basis != "rule":
            continue
        on = [c for c in reviewed for k in c.checks if k.check == check and k.status == "completed"]
        (worked.append(f"{label} ({len(on)} sheet(s))") if on else idle.append(label))
    if worked:
        lines.append("Rule checks that had something to examine: " + "; ".join(worked) + ".")
    if idle:
        lines.append("Rule checks that ran and found nothing of their kind on any sheet, so they examined nothing: "
                     + "; ".join(idle) + ".")
    states = [k.status for c in reviewed for k in c.checks if k.check == "vision_read"]
    done, failed = states.count("completed"), states.count("failed")
    if done or failed:
        kept = tally["raised"] - tally["not_on_sheet"] - tally["named_a_code"] - tally["not_confirmed"]
        line = (f"Vision read: completed on {done} sheet(s)" + (f", failed on {failed}" if failed else "")
                + f". It raised {tally['raised']} possible issue(s) and {kept} passed the second look.")
        if any_rejected:
            line += " The ones not kept are recorded with the reason for each, for a reviewer; they are not findings."
        lines.append(line)
    else:
        lines.append("Vision read: not run.")
    partly = [c for c in reviewed if c.examined and not c.checked]
    if partly:
        lines.append(f"{len(partly)} sheet(s) were examined but not fully checked; the per-sheet record says which checks didn't run.")
    return lines


def _summary(sheets, findings, limits, checked=()) -> str:
    if findings:
        lines = [f"{len(findings)} possible issue(s) on {len(sheets)} sheet(s). Each is marked on the annotated plan; check each one."]
    else:
        lines = [f"Nothing was flagged on {len(sheets)} sheet(s). That isn't a clean bill: it only means these checks found nothing."]
    for f in findings:
        lines.append(f"\n{f.finding_id}. {_where(f)}: {f.issue}")
        for q in f.quotes:
            lines.append(f'   On the sheet: "{q[:240]}"')
        for r in f.related:
            if r.sheet_index != f.sheet_index and r.quote:
                lines.append(f'   Compared against, on {"sheet " + r.sheet if r.sheet else "page " + str(r.page)}: "{r.quote[:240]}"')
        for r in f.records:
            lines.append(f'   In the firm\'s records, for comparison: "{r.quote}" ({r.filename}, p.{r.page})')
        lines.append(f"   Found by: {f.basis}")
    if checked:
        lines.append("\nWhat was checked:")
        lines += [f"- {x}" for x in checked]
        lines.append("\nNot checked:")
        lines += [f"- {x}" for x in plan.NOT_CHECKED]
    # "Limits:" stays the last section: older clients read everything after it as the list of limits.
    lines.append("\nLimits:")
    lines += [f"- {x}" for x in limits]
    return "\n".join(lines)


_EXPORT_NOTE = {
    "annotated_plan": "The reviewed sheets follow this report, with each possible issue boxed and numbered where it is.",
    "report_only": "No possible issues were raised, so nothing was marked and this file holds no drawing sheets. "
                   "The drawings are unchanged; use the original file.",
    "report_with_clean_copy": "No possible issues were raised. The sheets that follow are unmarked copies of the "
                              "originals: the review added nothing to them.",
}
_RESULT_WORDS = {"findings": "possible issue(s) raised", "no_findings": "checked, nothing raised",
                 "partly_checked": "examined, not fully checked", "not_examined": "not examined: no readable text",
                 "not_reviewed": "not reviewed"}
_METHOD_WORDS = {"text_layer": "text layer", "ocr_text": "OCR text", "none": "no text"}


def _pdf_lines(sheets, findings, limits, checked=(), coverage=(), export_kind="annotated_plan") -> list:
    out = [("Plan review", 18.0, True), (plan.STAMP, 10.0, False),
           (f"Files: {', '.join(sorted({s.file for s in sheets}))}. Sheets reviewed: {len(sheets)}. Possible issues: {len(findings)}.", 10.0, False),
           (_EXPORT_NOTE[export_kind], 10.0, False)]
    for f in findings:
        out.append((f"{f.finding_id}. {_where(f)}", 11.0, True))
        out.append((f.issue, 10.0, False))
        out += [(f'On the sheet: "{q[:300]}"', 9.0, False) for q in f.quotes]
        out += [(f'Compared against, on {"sheet " + r.sheet if r.sheet else "page " + str(r.page)}: "{r.quote[:300]}"', 9.0, False)
                for r in f.related if r.sheet_index != f.sheet_index and r.quote]
        out += [(f'In the firm\'s records, for comparison: "{r.quote}" ({r.filename}, p.{r.page})', 9.0, False) for r in f.records]
        out.append((f"Found by: {f.basis}", 9.0, False))
    if checked:
        out.append(("What was checked", 11.0, True))
        out += [(x, 9.0, False) for x in checked]
        out.append(("Not checked", 11.0, True))
        out += [(x, 9.0, False) for x in plan.NOT_CHECKED]
    out.append(("Limits", 11.0, True))
    out += [(x, 9.0, False) for x in limits]
    if coverage:
        out.append(("Sheet by sheet", 11.0, True))
        out.append(("Indexed: the upload's read made the page searchable. Examined: the review had its text. Checked: every "
                    "check ran to completion on it. A check that had nothing of its kind on a sheet examined nothing there.", 9.0, False))
    for c in coverage:
        name = " ".join(x for x in (c.sheet or "sheet number not read", c.sheet_title or "") if x)
        indexed = "not known" if c.indexed is None else "yes" if c.indexed else "no"
        out.append((f"p.{c.page}  {name}  ({c.file})", 9.0, True))
        out.append((f"{c.category}; {_METHOD_WORDS.get(c.extraction_method, c.extraction_method)}; indexed: {indexed}; "
                    f"examined: {'yes' if c.examined else 'no'}; checked: {'yes' if c.checked else 'no'}. Checks: "
                    f"{c.checks_completed} examined something, {c.checks_nothing_to_check} had nothing of their kind, "
                    f"{c.checks_skipped} skipped, {c.checks_failed} failed. Result: {_RESULT_WORDS.get(c.result, c.result)}"
                    + (f" ({', '.join(c.finding_ids)})" if c.finding_ids else "") + ".", 9.0, False))
        did = [f"{k.label} ({k.examined})" for k in c.checks if k.status == "completed" and k.basis == "rule"]
        if did:
            out.append(("Examined: " + "; ".join(did) + ".", 8.0, False))
        out += [(x, 8.0, False) for x in c.limitations]
    return out
