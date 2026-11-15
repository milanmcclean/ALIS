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
#
# Page text is untrusted input, so every pattern in this file is written to cost time proportional to the text:
# an optional separator carries its own leading whitespace, "(?:\s*[:\-])?\s*", and is never written as
# "\s*[:\-]?\s*", where two (or, after an optional word, three) whitespace runs sit side by side and a long run of
# spaces that ends in no value is split between them in every possible way. No pattern starts with an unanchored
# whitespace run, and a repeated word is repeated a bounded number of times. Both forms accept the same text and
# capture the same value; scripts/test_field_pattern_bounds.py compares them and times them.
_LABELS: dict[str, list[str]] = {
    "project_name": [r"project\s*name\s*[:\-]\s*(.+)", r"\bproject\s*[:\-]\s*(.+)"],
    "project_address": [r"(?:project\s*)?address\s*[:\-]\s*(.+)"],
    "parcel_apn": [r"(?:apn|parcel(?:\s*(?:no\.?|#))?)(?:\s*[:\-#])?\s*([\w\-]+)"],
    "sheet_number": [r"sheet(?:\s*(?:no\.?|number|#))?(?:\s*[:\-])?\s*([A-Za-z]{1,2}-?\d+[\w.]*)"],
    "sheet_title": [r"sheet\s*title\s*[:\-]\s*(.+)"],
    "document_date": [r"\bdate\s*[:\-]\s*(.+)"],
    "revision_id": [r"\brev(?:ision)?(?:\s*[:\-])?\s*([\w.\-]+)"],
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
MAX_HEIGHT_QUALIFIERS = 8
_CALLOUTS: list[tuple[CalloutKind, re.Pattern]] = [
    (CalloutKind.setback,
     re.compile(r"((?:(?:front|rear|side|interior\s*side|street\s*side)\s*)?set\s?back)(?:\s*[:\-])?\s*([0-9'\"\-. ]+)", re.I)),
    # The building's height: "height" qualified as the building's, the maximum or the overall, or the bare word
    # opening a line. Any other word in front of it (ceiling, plate, sill, guardrail, clear, mounting) makes it
    # some other height, and "MAX CEILING HEIGHT" is still a ceiling's. Those are not captured as callouts at all.
    # At most MAX_HEIGHT_QUALIFIERS further qualifying words are read between the first and "height" ("MAXIMUM
    # ALLOWABLE BUILDING HEIGHT" has two), so a page of one such word repeated costs a bounded amount per word.
    (CalloutKind.building_height,
     re.compile(r"((?:\b(?:building|max(?:imum|\.)?|overall)\s+(?:(?:allowable|allowed|building)\s+){0,%d}|^[ \t]*)height)"
                r"(?:\s*[:\-])?\s*([0-9'\"\-. ]+(?:\s*(?:ft|feet))?)" % MAX_HEIGHT_QUALIFIERS, re.I | re.M)),
    (CalloutKind.occupancy,
     re.compile(r"occupancy(?:\s*(?:group|classification|class))?(?:\s*[:\-])?\s*([A-Za-z0-9\-/]+)", re.I)),
    (CalloutKind.parking,
     re.compile(r"parking(?:\s*(?:spaces|stalls|count|required|provided))?(?:\s*[:\-])?\s*([0-9]+)", re.I)),
    (CalloutKind.lot_coverage,
     re.compile(r"(?:lot\s*)?coverage(?:\s*[:\-])?\s*([0-9.]+\s*%?)", re.I)),
    (CalloutKind.square_footage,
     re.compile(r"(?:total|gross|building|floor)\s*(?:area|floor\s*area|s\.?f\.?)(?:\s*[:\-])?\s*([0-9,]+)", re.I)),
]
