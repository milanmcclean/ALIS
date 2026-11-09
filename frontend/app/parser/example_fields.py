"""The default field pack: an example, for sheets with title blocks and labelled measurements.

The extractors in extract.py are general: they apply these patterns to text from any source, and set a
field only on a real match. The patterns themselves are specific to one document class. A deployment
adds its own through config/extraction_labels.local.yaml. A document class with no match here still
gets its text indexed and searched, and just yields no structured fields.
"""
from __future__ import annotations

import re

from schemas.document import CalloutKind, SheetType

# Leading sheet-number letter -> discipline.
_SHEET_PREFIX = {
    "A": SheetType.building,
    "S": SheetType.structural,
    "M": SheetType.mechanical,
    "E": SheetType.electrical,
    "P": SheetType.plumbing,
    "C": SheetType.civil,
    "L": SheetType.landscape,
    "V": SheetType.survey,
    "T": SheetType.title,
    "D": SheetType.detail,
}

# Title-block fields -> ordered candidate label patterns (most specific first). Each captures
# the value in its LAST group. Matching is single-line (no DOTALL) so a value never bleeds
# across lines.
_LABELS: dict[str, list[str]] = {
    "project_name": [r"project\s*name\s*[:\-]\s*(.+)", r"\bproject\s*[:\-]\s*(.+)"],
    "project_address": [r"(?:project\s*)?address\s*[:\-]\s*(.+)"],
    "parcel_apn": [r"(?:apn|parcel(?:\s*(?:no\.?|#))?)\s*[:\-#]?\s*([\w\-]+)"],
    "sheet_number": [r"sheet\s*(?:no\.?|number|#)?\s*[:\-]?\s*([A-Za-z]{1,2}-?\d+[\w.]*)"],
    "sheet_title": [r"sheet\s*title\s*[:\-]\s*(.+)"],
    "document_date": [r"\bdate\s*[:\-]\s*(.+)"],
    "revision_id": [r"\brev(?:ision)?\s*[:\-]?\s*([\w.\-]+)"],
    "designer_org": [r"(?:company|designer|prepared\s*by)\s*[:\-]\s*(.+)"],
}

# A room/area line, e.g. "LIVING ROOM      320 SF".
_SPACE_RE = re.compile(
    r"^\s*([A-Za-z][A-Za-z0-9 /&'.\-]{1,40}?)\s+([\d,]{1,7})\s*"
    r"(?:s\.?\s?f\.?|sq\.?\s*ft\.?|square\s*feet)\b",
    re.I,
)

# Labelled measurements. Each value is captured in the LAST group; value classes deliberately
# exclude newline so a match stays on its own line.
_CALLOUTS: list[tuple[CalloutKind, re.Pattern]] = [
    (CalloutKind.setback,
     re.compile(r"((?:front|rear|side|interior\s*side|street\s*side)?\s*set\s?back)\s*[:\-]?\s*([0-9'\"\-. ]+)", re.I)),
    (CalloutKind.building_height,
     re.compile(r"((?:building|max(?:imum)?|overall)?\s*height)\s*[:\-]?\s*([0-9'\"\-. ]+(?:\s*(?:ft|feet))?)", re.I)),
    (CalloutKind.occupancy,
     re.compile(r"occupancy(?:\s*(?:group|classification|class))?\s*[:\-]?\s*([A-Za-z0-9\-/]+)", re.I)),
    (CalloutKind.parking,
     re.compile(r"parking(?:\s*(?:spaces|stalls|count|required|provided))?\s*[:\-]?\s*([0-9]+)", re.I)),
    (CalloutKind.lot_coverage,
     re.compile(r"(?:lot\s*)?coverage\s*[:\-]?\s*([0-9.]+\s*%?)", re.I)),
    (CalloutKind.square_footage,
     re.compile(r"(?:total|gross|building|floor)\s*(?:area|floor\s*area|s\.?f\.?)\s*[:\-]?\s*([0-9,]+)", re.I)),
]
