"""Plan review: flag what might be wrong on an uploaded plan, marked where it is, for a person to check.

The work is in app/review/plan.py. This agent finds the conversation's PDFs, runs the review with the vision model, and
writes the annotated plan beside the session's files. Every result goes to review, whatever it found.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable, Optional

import requests
from schemas.common import ModelTier
from schemas.jobs import Job
from schemas.markup import PlanFinding, PlanReview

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
        sheets = []
        for uid, u in uploads:
            path = root / uid / u["filename"]
            if not path.is_file():
                continue
            import fitz
            with fitz.open(path) as d:
                count = d.page_count
            sheets += [plan.Sheet(u["filename"], path, p, texts.get(uid, {}).get(p + 1, "")) for p in range(count)]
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
        findings = []
        for n, f in enumerate(result["findings"], 1):
            s = sheets[f.page]
            r = f.rect
            findings.append(PlanFinding(
                finding_id=f"F{n}", file=s.file, page=s.page + 1, sheet=result["ids"].get(f.page), sheet_index=f.page,
                location={"x": r.x0, "y": r.y0, "width": r.width, "height": r.height, "page": s.page + 1}, placed=f.placed,
                basis=f.basis + (f" ({'; '.join(f.also)})" if f.also else ""), issue=f.issue,
                quotes=[x.text for x in f.notes if x.placed], records=f.records))
        tally = result["vision"]
        dropped = tally["not_on_sheet"] + tally["named_a_code"] + tally["not_confirmed"]
        if tally["raised"]:
            limits.append(f"The vision read raised {tally['raised']} possible issue(s); {dropped} were dropped because the words "
                          "weren't on the sheet, they named a code, or a second look didn't agree.")
        summary = _summary(sheets, findings, limits)
        out = review_path(self.cfg, session_id, job.job_id)
        progress("Marking up the plan")
        plan.annotate(sheets, [f.model_dump() for f in findings], _pdf_lines(sheets, findings, limits), out)
        precise = sum(1 for f in findings if f.placed)
        report = PlanReview(
            files=sorted({s.file for s in sheets}), sheets_submitted=len(sheets) + len(skipped),
            sheets_reviewed=len(sheets), sheets_skipped=len(skipped), findings=findings, limits=limits,
            coverage_limitations=limits, precise_location_findings=precise,
            sheet_level_findings=len(findings) - precise,
            completion_state="partial" if skipped else "complete", annotated_file=out.name,
            summary=summary, created_at=datetime.now(timezone.utc))
        return TaskResult(job.application, output=report.model_dump(mode="json"), requires_human_review=True,
                          provenance_summary=f"plan review: {len(findings)} possible issue(s) on {len(sheets)} sheet(s), each "
                                             "marked where it is; for a person to check, not a ruling",
                          detail="plan review", log=[f"vision: {tally}"])


def _where(f: PlanFinding) -> str:
    sheet = f"sheet {f.sheet}" if f.sheet else f"page {f.page}"
    return f"{f.file}, {sheet}" + ("" if f.placed else " (on the sheet, spot not known)")


def _summary(sheets, findings, limits) -> str:
    if findings:
        lines = [f"{len(findings)} possible issue(s) on {len(sheets)} sheet(s). Each is marked on the annotated plan; check each one."]
    else:
        lines = [f"Nothing was flagged on {len(sheets)} sheet(s). That isn't a clean bill: it only means these checks found nothing."]
    for f in findings:
        lines.append(f"\n{f.finding_id}. {_where(f)}: {f.issue}")
        for q in f.quotes:
            lines.append(f'   On the sheet: "{q[:240]}"')
        for r in f.records:
            lines.append(f'   In the firm\'s records, for comparison: "{r.quote}" ({r.filename}, p.{r.page})')
        lines.append(f"   Found by: {f.basis}")
    lines.append("\nLimits:")
    lines += [f"- {x}" for x in limits]
    return "\n".join(lines)


def _pdf_lines(sheets, findings, limits) -> list:
    out = [("Plan review", 18.0, True), (plan.STAMP, 10.0, False),
           (f"Files: {', '.join(sorted({s.file for s in sheets}))}. Sheets reviewed: {len(sheets)}. Possible issues: {len(findings)}.", 10.0, False)]
    for f in findings:
        out.append((f"{f.finding_id}. {_where(f)}", 11.0, True))
        out.append((f.issue, 10.0, False))
        out += [(f'On the sheet: "{q[:300]}"', 9.0, False) for q in f.quotes]
        out += [(f'In the firm\'s records, for comparison: "{r.quote}" ({r.filename}, p.{r.page})', 9.0, False) for r in f.records]
        out.append((f"Found by: {f.basis}", 9.0, False))
    out.append(("Limits", 11.0, True))
    out += [(x, 9.0, False) for x in limits]
    return out
