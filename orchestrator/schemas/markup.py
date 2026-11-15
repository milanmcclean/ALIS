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


class RelatedLocation(BaseModel):
    """The other note a finding compares against, which may be on another sheet."""
    file: str
    page: int                          # 1-based, in its file
    sheet: Optional[str] = None
    sheet_index: int
    location: BoundingBox
    placed: bool = True
    quote: str = ""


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
    checks: list[str] = Field(default_factory=list)       # the CheckRecord id(s) that raised it
    sheet_title: Optional[str] = None
    related: list[RelatedLocation] = Field(default_factory=list)  # the note(s) it's compared against


class CheckRecord(BaseModel):
    """One check on one sheet: whether it ran, what it had to work on, and what it found."""
    check: str                         # stable id, e.g. "stair_counts", "vision_read"
    label: str                         # what it is, in plain words
    basis: str                         # "rule" or "vision"
    scope: str                         # "sheet": this sheet alone; "set": this sheet against the others
    # "completed": it ran and had something on this sheet to examine. "nothing_to_check": it ran, and nothing on
    # this sheet is the kind of thing it examines. "skipped": it did not run. "failed": it started and broke.
    status: str
    examined: int = 0                  # how many notes or values on this sheet the check applied to
    findings: int = 0
    reason: Optional[str] = None       # why it was skipped or failed


class SheetCoverage(BaseModel):
    """What the review did with one sheet. Indexed, examined and checked are three different things."""
    sheet_index: int                   # 0-based, among the sheets submitted
    file: str
    page: int                          # 1-based, in its file
    sheet: Optional[str] = None        # the sheet's own number; None when it couldn't be read
    sheet_title: Optional[str] = None
    category: str = "unknown"          # discipline from the sheet number's prefix; "unknown" without one
    extraction_method: str = "none"    # "text_layer" | "ocr_text" | "none"
    indexed: Optional[bool] = None     # the upload's read made this page searchable; None when not known
    examined: bool = False             # the review had this sheet's text in front of it
    checked: bool = False              # every check that applies ran to completion on it
    notes_read: int = 0
    checks: list[CheckRecord] = Field(default_factory=list)
    checks_attempted: int = 0
    checks_completed: int = 0
    checks_nothing_to_check: int = 0
    checks_skipped: int = 0
    checks_failed: int = 0
    limitations: list[str] = Field(default_factory=list)
    result: str = "not_reviewed"       # "findings" | "no_findings" | "partly_checked" | "not_examined" | "not_reviewed"
    finding_ids: list[str] = Field(default_factory=list)


class RejectedCandidate(BaseModel):
    """A possible issue the vision read raised and the review did not keep. Diagnostic only: it was not confirmed,
    is not a finding, and is never promoted to one. Kept so a reviewer can see what was discarded and why."""
    candidate_id: str
    file: str
    page: int                          # 1-based, in its file
    sheet: Optional[str] = None
    sheet_index: int
    claim: str                         # the model's own sentence, unverified
    quote: Optional[str] = None        # the words it said it was reading
    second_quote: Optional[str] = None
    reason: str                        # "not_on_sheet" | "named_a_code" | "not_confirmed"
    reason_text: str
    verifier_note: Optional[str] = None  # the second look's own one-line reason, when there was a second look
    location: Optional[BoundingBox] = None  # where the quoted words are, when they were found on the sheet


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
    # ── added 2026-11; every field below has a default, so results saved before it still load ──
    # What the exported file is. "annotated_plan": the sheets with each finding marked. "report_only": nothing was
    # marked, so the file is the written report alone and holds no drawing sheets. "report_with_clean_copy": the
    # report, then unmarked copies of the sheets, when a copy was asked for.
    export_kind: Optional[str] = None
    annotations_added: int = Field(default=0, ge=0)       # review marks placed on drawing sheets
    sheets_indexed: Optional[int] = None                  # sheets the upload's read made searchable
    sheets_examined: Optional[int] = None                 # sheets whose text the review had in front of it
    sheets_checked: Optional[int] = None                  # sheets on which every applicable check completed
    sheet_coverage: list[SheetCoverage] = Field(default_factory=list)
    not_checked: list[str] = Field(default_factory=list)  # what this review does not do, stated every time
    vision: dict = Field(default_factory=dict)            # the vision read's tally: raised and each kind of drop
    # Review/debug data, not conversation text: candidates the vision read raised that were NOT kept.
    rejected_candidates: list[RejectedCandidate] = Field(default_factory=list)
