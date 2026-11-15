"""Document ingest — run one uploaded file through the per-sheet pipeline into its session collection.

Only POST /uploads creates these jobs, and the file must sit inside the uploads area. Reads are
confined the way source_guard confines organization sources.
"""
from __future__ import annotations

from typing import Callable, Optional

from schemas.common import ModelTier
from schemas.jobs import Job

from app.uploads.policy import UploadRejected
from app.uploads.spool import resolve_upload_path

from .base import TaskAgent, TaskResult
from .declare import capability


@capability("document_ingest", tier=ModelTier.vision, created_by="POST /uploads")
class DocumentIngestAgent(TaskAgent):
    name = "document_ingest"
    # Text extraction is CPU-bound; blind-sheet OCR takes the shared model lease inside
    # UploadPipeline.  Marking the whole pipeline as model-backed would self-deadlock that lease.
    uses_model = False
    _publish: Optional[Callable[[], None]] = None

    def bind_job_updates(self, publish: Callable[[], None]) -> None:
        """The orchestrator hands over job persistence, so progress is visible while the job runs."""
        self._publish = publish

    def handle(self, job: Job) -> TaskResult:
        from app.uploads import sessions
        from app.uploads.pipeline import UploadCancelled, UploadPipeline
        p = job.input.parameters
        try:
            job.input.files = [str(resolve_upload_path(job.input.files[0], self.cfg))]
        except (UploadRejected, IndexError) as e:
            # Reconcile the manifest row to a terminal state, like the ValueError/Exception branches below.
            # Without this the row stays "queued" after a refusal, so coverage() reports the conversation
            # "still being read" forever — permanently blocking Plan Review and flagging every later answer as
            # partial for that conversation.
            sid, uid = p.get("session_id"), p.get("upload_id")
            if sid and uid:
                try:
                    sessions.update_upload(self.cfg, sid, uid, state="failed")
                except Exception:  # noqa: BLE001 — manifest cleanup must never mask the refusal
                    pass
            return TaskResult(job.application, output=None, requires_human_review=True,
                              provenance_summary=f"upload refused: {e}", detail="upload_refused")
        pipeline = UploadPipeline(self.cfg, job, on_progress=self._publish or (lambda: None))
        try:
            out = pipeline.run()
        except UploadCancelled:
            return TaskResult(job.application, output={"summary": "Upload discarded."}, requires_human_review=False,
                              provenance_summary="upload discarded while running", detail="cancelled")
        except ValueError as e:  # the file itself: damaged, locked, or over the page limit
            sessions.update_upload(self.cfg, p["session_id"], p["upload_id"], state="failed")
            text = f"Couldn't read {p.get('filename', 'that file')}: {e}."
            job.progress.update(stage="complete", summary=text)
            return TaskResult(job.application, output={"summary": text, "sheets": []}, requires_human_review=True,
                              provenance_summary="file not readable; nothing indexed", detail="unreadable")
        except Exception:
            sessions.update_upload(self.cfg, p["session_id"], p["upload_id"], state="failed")
            raise
        rows = out["sheets"]
        indexed = sum(1 for r in rows if r["state"] == "indexed")
        via_ocr = sum(1 for r in rows if r["method"] == "ocr")
        # Assist, not certify: anything OCR'd or unread goes to a person.
        review = indexed < len(rows) or via_ocr > 0 or pipeline.summary.values_flagged_unverified > 0
        return TaskResult(
            application=job.application, output=out, requires_human_review=review,
            provenance_summary=(f"{indexed} of {len(rows)} sheets indexed to the session collection; "
                                f"{via_ocr} via OCR, {pipeline.summary.values_flagged_unverified} flagged"
                                + _flag_reasons(out.get("flagged") or {})),
            detail="document ingested", log=[f"collection {out['collection']}"])


# What each flag reason means in a line, for the one-line provenance. The full sentence per sheet is in the
# result's `flagged.sheets` and on each row's `flags`.
_REASON_WORDS = {
    "no_fields_text_page": "page(s) of text with no drawing title block or labelled measures to list (expected for a written document)",
    "title_block_not_read": "drawing sheet(s) whose number and title couldn't be read",
    "no_structured_fields": "sheet(s) read with no title block, room area or labelled measure found",
    "not_read": "sheet(s) not read",
    "no_text": "sheet(s) with no text",
    "dxf_review": "layout(s) with something to check",
}


def _flag_reasons(flagged: dict) -> str:
    """' (flagged = the read was limited there, not a problem found: 5 page(s) of text …)', or '' with none."""
    by_reason = flagged.get("by_reason") or {}
    if not by_reason:
        return ""
    parts = [f"{n} {_REASON_WORDS.get(code, code)}" for code, n in sorted(by_reason.items())]
    return " (flagged means the read was limited there, not that a problem was found: " + "; ".join(parts) + ")"
