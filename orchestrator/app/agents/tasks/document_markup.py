"""Document markup — thin contract handler for the document_markup ApplicationType.

The markup RENDERING engine (annotating and re-emitting documents) is a later build. This agent
stages the contract: it assembles an empty, review-flagged MarkupSet referencing the source document,
so the orchestrator can route document_markup Jobs today. It never invents annotations.
"""
from __future__ import annotations

from datetime import datetime, timezone

from schemas.common import ModelTier
from schemas.jobs import Job
from schemas.markup import MarkupSet

from .base import TaskAgent, TaskResult
from .declare import capability


@capability("document_markup", tier=ModelTier.heavy)  # markup needs the bigger model
class DocumentMarkupAgent(TaskAgent):
    name = "document_markup"

    def handle(self, job: Job) -> TaskResult:
        source = (job.input.files[0] if job.input.files
                  else job.input.parameters.get("source_document_ref", "unknown"))
        markup = MarkupSet(
            project_id=job.input.parameters.get("project_id", job.job_id),
            source_document_ref=source, annotations=[], output_ref=None,
            created_at=datetime.now(timezone.utc),
        )
        return TaskResult(
            application=job.application, output=markup, requires_human_review=True,
            provenance_summary="markup contract staged; rendering engine pending (later build)",
            detail="markup stub", log=["document_markup: contract only, no annotations invented"],
        )
