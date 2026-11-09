"""The job/task envelope — the multipurpose routing core of the platform.

Every unit of work, for every application type, is wrapped as a Job. That is what lets
one queue and one orchestrator serve drafting, document reading, markup, rendering,
and general assistant work alike. The Job carries the ModelTier it needs so the
orchestrator can route it to the right model on the Spark.
"""
from datetime import datetime
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator

from .common import ModelTier

# The shape of an application name. WHICH names exist is the orchestrator's registry, not this schema:
# it refuses an unregistered name at POST /jobs. So adding a capability doesn't edit this file twice.
APPLICATION_NAME_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"


class ApplicationType(str, Enum):
    """The applications that ship with the platform, as names for code to refer to. Not a closed set:
    a Job carries any name, and app/agents/tasks/registry.py decides whether it is registered."""
    checklist_check = "checklist_check"
    checklist_draft = "checklist_draft"
    document_read = "document_read"
    document_markup = "document_markup"
    rendering_refinement = "rendering_refinement"
    general_assist = "general_assist"
    document_ingest = "document_ingest"


class JobStatus(str, Enum):
    queued = "queued"
    running = "running"
    needs_review = "needs_review"
    completed = "completed"
    failed = "failed"


class FailureCategory(str, Enum):
    temporary_resource_contention = "temporary_resource_contention"
    model_unavailable = "model_unavailable"
    request_rejected = "request_rejected"
    job_timed_out = "job_timed_out"
    dependency_unavailable = "dependency_unavailable"
    job_cancelled = "job_cancelled"
    internal_execution_failure = "internal_execution_failure"
    result_expired_or_unavailable = "result_expired_or_unavailable"


class JobFailure(BaseModel):
    """Safe, stable failure information suitable for persistence and user display."""
    category: FailureCategory
    code: str = Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")
    message: str = Field(min_length=1, max_length=500)
    retryable: bool = False


class JobInput(BaseModel):
    """Free-form typed inputs for any application."""
    files: list[str] = Field(default_factory=list)
    parameters: dict[str, Any] = Field(default_factory=dict)
    instruction: Optional[str] = None  # markup / refinement / drafting prompts


class Job(BaseModel):
    """The work envelope routed through one orchestrator + queue."""
    job_id: str
    application: str = Field(pattern=APPLICATION_NAME_PATTERN,
                             description="A registered application name; GET /capabilities on the orchestrator lists them.")
    status: JobStatus = JobStatus.queued
    model_tier: ModelTier
    input: JobInput
    created_at: datetime
    updated_at: datetime
    output_ref: Optional[str] = None          # pointer to the result artifact
    requires_human_review: bool = False
    provenance_summary: Optional[str] = None  # short audit summary of the result
    log: list[str] = Field(default_factory=list)
    progress: Optional[dict[str, Any]] = None  # live per-sheet progress for long-running ingest jobs
    failure: Optional[JobFailure] = None
    cancel_requested: bool = False
    cancel_requested_at: Optional[datetime] = None
    # Durable recovery budget. Kept on the envelope so a process crash cannot reset it.
    claim_attempts: int = Field(default=0, ge=0)

    @field_validator("application", mode="before")
    @classmethod
    def _application_name(cls, value: Any) -> Any:
        """Code may pass an ApplicationType. It's held, compared, and sent as its plain name."""
        return value.value if isinstance(value, Enum) else value
