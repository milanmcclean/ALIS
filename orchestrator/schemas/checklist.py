"""Checklist schemas — ONE consumer of the document substrate.

Checklists are declarative data (config/checklists on the orchestrator, plus a deployment's own
directory); a ComplianceReport is the result of checking a DocumentSet against a Checklist. Supporting
evidence carries provenance, and every report requires human review (assist, not certify).
"""
from datetime import date, datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, field_validator

from .common import ProvenancedValue, VerificationState
from .document import SheetType, TitleBlock


class RequirementCategory(str, Enum):
    sheet_required = "sheet_required"
    data_required = "data_required"
    form_required = "form_required"
    calculation_required = "calculation_required"
    other = "other"


class ChecklistItem(BaseModel):
    requirement_id: str
    description: str
    category: RequirementCategory
    # What satisfies it, all checked deterministically. A matching sheet is one of these types, OR one whose
    # extracted title contains one of these words. Every listed title-block field must be found on some sheet.
    satisfied_by_sheet_types: list[SheetType] = Field(default_factory=list)
    satisfied_by_sheet_titles: list[str] = Field(default_factory=list)
    satisfied_by_fields: list[str] = Field(default_factory=list)
    mandatory: bool = True
    reference: Optional[str] = None

    @field_validator("satisfied_by_fields")
    @classmethod
    def _known_fields(cls, names: list[str]) -> list[str]:
        unknown = sorted(set(names) - set(TitleBlock.model_fields))
        if unknown:
            raise ValueError(f"not a title-block field: {', '.join(unknown)}")
        return names


class Checklist(BaseModel):
    checklist_id: Optional[str] = None   # how a job names it; required of a checklist file
    title: Optional[str] = None          # what the UI shows; required of a checklist file
    description: Optional[str] = None
    example: bool = False                # shown labelled as an example, not a real requirement set
    authority_name: str
    authority_id: str
    checklist_type: str
    version: Optional[str] = None
    effective_date: Optional[date] = None
    items: list[ChecklistItem] = Field(default_factory=list)


class ItemStatus(str, Enum):
    satisfied = "satisfied"
    missing = "missing"
    needs_review = "needs_review"
    not_applicable = "not_applicable"


class ComplianceResultItem(BaseModel):
    requirement_id: str
    description: Optional[str] = None    # the requirement's wording, so a report reads on its own
    status: ItemStatus
    satisfied_by: list[ProvenancedValue[str]] = Field(default_factory=list)  # evidence + source
    confidence: float = Field(ge=0.0, le=1.0)
    reviewer_note: Optional[str] = None
    verification: VerificationState = VerificationState.unverified


class ComplianceReport(BaseModel):
    project_id: str
    authority_id: str
    items: list[ComplianceResultItem] = Field(default_factory=list)
    summary: dict[str, int] = Field(default_factory=dict)  # counts by ItemStatus
    generated_at: datetime
    requires_human_review: bool = True
    checklist_id: Optional[str] = None
    checklist_title: Optional[str] = None
    example: bool = False
    sheets_checked: Optional[int] = None
    notes: list[str] = Field(default_factory=list)  # what limits this report: unread sheets, a failed draft
    narrative: Optional[ProvenancedValue[str]] = None  # model-drafted text, method=generated and unverified

    @field_validator("requires_human_review", mode="before")
    @classmethod
    def _always_review(cls, _value: object) -> bool:
        return True  # assist, not certify: no caller can turn this off
