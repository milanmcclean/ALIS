"""Shared platform foundation: provenance, verification, and model-tier primitives.

These types are used by EVERY application. Two platform principles are encoded here at
the data level:
  * Never fabricate — every extracted or generated value is wrapped in ProvenancedValue,
    so no value can exist without a source + confidence + verification state.
  * Assist, not certify — values start `unverified` and only a human moves them to
    confirmed/corrected.
"""
from enum import Enum
from typing import Generic, Optional, TypeVar

from pydantic import BaseModel, Field


class ExtractionMethod(str, Enum):
    """How a value came to exist."""
    vector = "vector"        # text layer extracted from the PDF (PyMuPDF/pdfplumber)
    vision = "vision"        # read from a rendered image by a vision model
    ocr = "ocr"              # optical character recognition
    generated = "generated"  # produced by a model (drafting, rendering, summaries)
    manual = "manual"        # entered/edited by a human


class VerificationState(str, Enum):
    """Human review state of a value. Nothing is authoritative until confirmed."""
    unverified = "unverified"
    human_confirmed = "human_confirmed"
    human_corrected = "human_corrected"
    flagged = "flagged"


class ModelTier(str, Enum):
    """Which class of Spark model a task needs; drives orchestrator routing."""
    everyday = "everyday"  # general assistant / lightweight reasoning
    heavy = "heavy"        # large reasoning model
    vision = "vision"      # multimodal image understanding
    image = "image"        # image generation / refinement


class Provenance(BaseModel):
    """The audit trail for a single value: where it came from and how sure we are."""
    source_sheet: Optional[str] = None
    source_page: Optional[int] = None
    method: ExtractionMethod
    confidence: float = Field(ge=0.0, le=1.0)
    verification: VerificationState = VerificationState.unverified
    note: Optional[str] = None


T = TypeVar("T")


class ProvenancedValue(BaseModel, Generic[T]):
    """A value that always travels with its Provenance. The never-fabricate primitive."""
    value: T
    provenance: Provenance
