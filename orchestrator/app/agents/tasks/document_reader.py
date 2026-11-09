"""Document reader — orchestrate the parser + vision fallback into a DocumentSet.

The mechanics (vector extraction, blind-page detection) live in app/parser. This agent adds the
orchestration: pick the file from the Job, build the configured vision backend (stub on PC,
Qwen3-VL on the Spark via `vision_backend`), run the parser, and set review posture from the
extraction summary (any flagged value or vision-routed page => human review).
"""
from __future__ import annotations

from schemas.common import ModelTier
from schemas.jobs import Job

from app.parser import extract_document_set, make_vision_fallback

from .base import TaskAgent, TaskResult
from .declare import UIMode, capability


@capability("document_read", tier=ModelTier.vision,
            mode=UIMode(label="Document Extraction", blurb="Ingest documents and extract structured fields, sheet by sheet.",
                        input="file", order=50))
class DocumentReaderAgent(TaskAgent):
    name = "document_reader"

    def handle(self, job: Job) -> TaskResult:
        if not job.input.files:
            return TaskResult(job.application, output=None, requires_human_review=True,
                              provenance_summary="no input PDF supplied", detail="missing file")
        from app.security import resolve_source_path, SourceAccessError
        try:
            pdf = resolve_source_path(job.input.files[0], self.cfg)  # HARD confinement (no bypass)
        except SourceAccessError as e:
            return TaskResult(job.application, output=None, requires_human_review=True,
                              provenance_summary="SOURCE ACCESS DENIED: %s" % e,
                              detail="source_access_denied", log=["source_access_denied: %s" % e])
        vision = make_vision_fallback(self.cfg)  # stub on PC, qwen3vl on Spark
        document_set = extract_document_set(pdf, project_id=job.input.parameters.get("project_id"),
                                    vision=vision, cfg=self.cfg)
        s = document_set.extraction_summary
        needs_review = (s.values_flagged_unverified > 0) or (s.sheets_via_vision > 0)
        summary = (f"parsed {s.sheets_parsed} sheet(s); {s.sheets_via_vision} via vision, "
                   f"{s.values_flagged_unverified} flagged — vision_backend={vision.name}")
        return TaskResult(
            application=job.application, output=document_set, requires_human_review=needs_review,
            provenance_summary=summary, detail="DocumentSet produced",
            log=[f"vision backend: {vision.name}", summary],
        )
