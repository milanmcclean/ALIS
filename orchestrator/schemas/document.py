"""Document-understanding substrate — the SHARED structured representation of a document set.

This is where document-reading accuracy lives. It is produced by the document-reading capability
and consumed by checklist checking, markup, and drafting alike. It is deliberately named
generically (document understanding): checklist logic is just one
consumer. Every extracted field is a ProvenancedValue, so nothing exists without a source.
"""
from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field

from .common import ProvenancedValue


class SheetType(str, Enum):
    building = "building"
    structural = "structural"
    mechanical = "mechanical"
    electrical = "electrical"
    plumbing = "plumbing"
    civil = "civil"
    landscape = "landscape"
    survey = "survey"
    title = "title"
    detail = "detail"
    other = "other"


class BoundingBox(BaseModel):
    """A location on a sheet (PDF user-space coords). Lets markup place annotations and
    lets any consumer point back at exactly where a value was found."""
    x: float
    y: float
    width: float
    height: float
    page: Optional[int] = None


class TitleBlock(BaseModel):
    """The sheet's title block. Each field is provenanced; absent fields are None."""
    project_name: Optional[ProvenancedValue[str]] = None
    project_address: Optional[ProvenancedValue[str]] = None
    parcel_apn: Optional[ProvenancedValue[str]] = None
    sheet_number: Optional[ProvenancedValue[str]] = None
    sheet_title: Optional[ProvenancedValue[str]] = None
    document_date: Optional[ProvenancedValue[str]] = None
    revision_id: Optional[ProvenancedValue[str]] = None
    stamp_present: Optional[ProvenancedValue[bool]] = None
    designer_org: Optional[ProvenancedValue[str]] = None


class Space(BaseModel):
    """A room / area on a sheet."""
    name: ProvenancedValue[str]
    area_sqft: Optional[ProvenancedValue[float]] = None
    occupancy_classification: Optional[ProvenancedValue[str]] = None
    dimensions: Optional[ProvenancedValue[str]] = None
    notes: Optional[ProvenancedValue[str]] = None


class CalloutKind(str, Enum):
    setback = "setback"
    building_height = "building_height"
    square_footage = "square_footage"
    occupancy = "occupancy"
    egress = "egress"
    parking = "parking"
    lot_coverage = "lot_coverage"
    fire_rating = "fire_rating"
    dimension = "dimension"
    annotation = "annotation"
    other = "other"


class Callout(BaseModel):
    """Any notable document element worth capturing.

    One callout is one kind, label and value on one sheet. Written at several places on that sheet, it is still
    one callout: `occurrences` counts the places and `locations` keeps each. Records saved before these fields
    existed load with their defaults."""
    kind: CalloutKind
    value: ProvenancedValue[str]
    location_on_sheet: Optional[BoundingBox] = None
    label: Optional[str] = None        # the words the value belongs to, as written ("REAR YARD SETBACK")
    occurrences: int = 1               # how many places on the sheet carry this label and value
    locations: list[BoundingBox] = Field(default_factory=list)


class SheetFlag(BaseModel):
    """Why a sheet is counted as flagged, in words a person can act on. A limitation of the read, never a verdict."""
    code: str                          # not_read | no_text | title_block_not_read | no_fields_text_page | no_structured_fields | dxf_review
    message: str


class Sheet(BaseModel):
    sheet_number: str
    sheet_type: SheetType
    title_block: TitleBlock = Field(default_factory=TitleBlock)
    spaces: list[Space] = Field(default_factory=list)
    callouts: list[Callout] = Field(default_factory=list)
    raw_text: Optional[str] = None  # extracted text layer, kept for audit / fallback
    page: Optional[int] = None      # 1-based position in its file, kept even when the sheet's own number is unknown
    flags: list[SheetFlag] = Field(default_factory=list)  # why this sheet counts in values_flagged_unverified


class ExtractionSummary(BaseModel):
    """Roll-up of how the set was read — feeds never-fabricate review triage.

    `values_flagged_unverified` counts SHEETS, not values: a sheet that could not be read at all, or whose text
    was read but yielded no title-block field, room area or labelled measure. It says the read was limited
    there. It is not a finding about the document. Each such sheet carries its reason in `Sheet.flags`."""
    sheets_parsed: int = 0
    sheets_via_vision: int = 0
    values_flagged_unverified: int = 0


class DocumentSet(BaseModel):
    """Top-level shared understanding of a document set."""
    project_id: str
    sheets: list[Sheet] = Field(default_factory=list)
    sheet_index: dict[str, str] = Field(default_factory=dict)  # sheet_number -> title/type
    extraction_timestamp: datetime
    extraction_summary: ExtractionSummary = Field(default_factory=ExtractionSummary)
