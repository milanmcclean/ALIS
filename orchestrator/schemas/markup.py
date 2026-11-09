"""Markup application schema — lean but real.

Ties annotations to precise document locations so they can be rendered back onto the sheets.
Reuses BoundingBox from the document substrate and Provenance from the foundation.
"""
from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field

from .common import Provenance
from .document import BoundingBox


class AnnotationType(str, Enum):
    note = "note"
    flag = "flag"
    dimension = "dimension"
    correction = "correction"
    highlight = "highlight"
    stamp = "stamp"


class Annotation(BaseModel):
    annotation_id: str
    sheet_number: str
    location: BoundingBox
    type: AnnotationType
    text: Optional[str] = None
    author: str  # "human:<name>" or "system:<component>"
    provenance: Provenance


class MarkupSet(BaseModel):
    project_id: str
    source_document_ref: str            # pointer to the DocumentSet / source document this marks up
    annotations: list[Annotation] = Field(default_factory=list)
    output_ref: Optional[str] = None  # rendered marked-up document artifact
    created_at: datetime


class RecordQuote(BaseModel):
    """A line from the organization's own documents, word for word, shown beside a finding for comparison."""
    filename: Optional[str] = None
    page: Optional[str | int] = None
    quote: str


class PlanFinding(BaseModel):
    """One possible issue on a plan, and exactly where it is. A suggestion for a person to check, never a ruling."""
    finding_id: str
    file: str
    page: int                          # 1-based, in its file
    sheet: Optional[str] = None
    sheet_index: int                   # 0-based, among the sheets reviewed
    location: BoundingBox              # PDF points; the whole page when only the sheet is known
    placed: bool = True                # False: on this sheet, but not at a spot
    basis: str                         # what found it: a rule, or the vision read confirmed on a second look
    issue: str
    quotes: list[str] = Field(default_factory=list)       # the words on the sheet it's about
    records: list[RecordQuote] = Field(default_factory=list)


class PlanReview(BaseModel):
    files: list[str]
    sheets_submitted: int = Field(ge=0)
    sheets_reviewed: int
    sheets_skipped: int = Field(ge=0)
    findings: list[PlanFinding] = Field(default_factory=list)
    limits: list[str] = Field(default_factory=list)
    coverage_limitations: list[str] = Field(default_factory=list)
    precise_location_findings: int = Field(ge=0)
    sheet_level_findings: int = Field(ge=0)
    completion_state: str  # "complete" or "partial"; truthful coverage, never a quality verdict
    annotated_file: Optional[str] = None
    summary: str
    created_at: datetime
