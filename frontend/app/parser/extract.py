"""Vector-first document reading: a PDF in, a validated DocumentSet out, never fabricating.

Strategy, in priority order:
  1. VECTOR (PyMuPDF/pdfplumber) — pull the real text layer, geometry, and tables. Every
     value produced is wrapped in a ProvenancedValue(method=vector) carrying a confidence and
     verification=unverified. It is real extracted text, never a guess.
  2. VISION FALLBACK for 'blind' pages — a page with no usable text layer that is image-
     dominant (scanned / fully rastered) cannot be read deterministically. It is routed to a
     VisionFallback. On this bench that is a stub which refuses to invent content, so the page
     is marked requires_vision and flagged. The real Spark vision model fills it in later.

Never-fabricate is enforced structurally: a field is populated ONLY when a pattern actually
matches real extracted text. If nothing matches, the field is left None; for a page that could
not be read at all, the flagged counter is incremented. No code path writes a placeholder or a
default data value. (Search this file for "never-fabricate" to see each population guard.)
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Optional, Union

import fitz  # PyMuPDF
import pdfplumber

from schemas.common import (
    ExtractionMethod,
    Provenance,
    ProvenancedValue,
    VerificationState,
)
from schemas.document import (
    BoundingBox,
    Callout,
    CalloutKind,
    ExtractionSummary,
    DocumentSet,
    Sheet,
    SheetType,
    Space,
    TitleBlock,
)

from .example_fields import _CALLOUTS, _LABELS, _SHEET_PREFIX, _SPACE_RE
from .vision import BlindPage, StubVisionFallback, VisionFallback

# A page with fewer than this many characters of real text is treated as having no usable
# text layer (a candidate for the vision fallback).
MIN_TEXT_CHARS = 15

# A deployment can add label patterns for its own documents without changing code: an optional,
# untracked config/extraction_labels.local.yaml of {field: [pattern, ...]}, tried before these.
_LOCAL_LABELS = Path(__file__).resolve().parents[2] / "config" / "extraction_labels.local.yaml"
if _LOCAL_LABELS.is_file():
    import yaml
    for _field, _patterns in (yaml.safe_load(_LOCAL_LABELS.read_text()) or {}).items():
        _LABELS[_field] = list(_patterns) + _LABELS.get(_field, [])

def _pv(
    value,
    *,
    sheet: Optional[str],
    page: Optional[int],
    conf: float,
    method: ExtractionMethod = ExtractionMethod.vector,
    verification: VerificationState = VerificationState.unverified,
    note: Optional[str] = None,
) -> ProvenancedValue:
    """Wrap a REAL extracted value in its provenance. Only ever called with a value that was
    actually found in the document — that is the never-fabricate contract at the type level."""
    return ProvenancedValue(
        value=value,
        provenance=Provenance(
            source_sheet=sheet,
            source_page=page,
            method=method,
            confidence=conf,
            verification=verification,
            note=note,
        ),
    )


def _clean(raw: str) -> str:
    """Trim a captured value to a single tidy token/phrase."""
    return re.sub(r"\s+", " ", raw).strip().strip(":-").strip()


def _bbox_for(page, needle: str, page_no: int) -> Optional[BoundingBox]:
    """Best-effort location of an extracted string on the page, for markup/audit back-pointers."""
    try:
        rects = page.search_for(needle)
    except Exception:
        rects = None
    if rects:
        r = rects[0]
        return BoundingBox(x=float(r.x0), y=float(r.y0), width=float(r.width), height=float(r.height), page=page_no)
    return None


def _infer_type(sheet_number: Optional[str]) -> SheetType:
    if not sheet_number:
        return SheetType.other
    return _SHEET_PREFIX.get(sheet_number.strip()[:1].upper(), SheetType.other)


def _plumber_text(plumber, idx: int) -> str:
    """Secondary text extraction via pdfplumber — a real cross-check before declaring a page
    blind (pdfplumber sometimes recovers a text layer PyMuPDF returns empty for)."""
    if not plumber:
        return ""
    try:
        return plumber.pages[idx].extract_text() or ""
    except Exception:
        return ""


def _extract_title_block(text: str, page_no: int) -> tuple[TitleBlock, bool]:
    """Populate a TitleBlock from labelled lines. A field is set ONLY on a real match;
    unmatched fields stay None (never-fabricate)."""
    tb = TitleBlock()
    found = False
    for field_name, patterns in _LABELS.items():
        for pat in patterns:
            m = re.search(pat, text, re.I | re.M)
            if not m:
                continue
            value = _clean(m.group(m.lastindex))
            if not value:
                continue  # never-fabricate: empty capture is not a value
            setattr(tb, field_name, _pv(value, sheet=None, page=page_no, conf=0.9))
            found = True
            break
    # Stamp/seal: only assert True when the keyword is actually present. Absence is NOT evidence
    # of absence, so we never set this to False (that would be fabricating a negative finding).
    if re.search(r"\b(stamp|seal)\b", text, re.I):
        tb.stamp_present = _pv(
            True, sheet=None, page=page_no, conf=0.6,
            note="keyword 'stamp/seal' present in text layer",
        )
    return tb, found


def _extract_spaces(text: str, sheet_number: str, page_no: int) -> list[Space]:
    spaces: list[Space] = []
    for line in text.splitlines():
        m = _SPACE_RE.match(line)
        if not m:
            continue
        name = _clean(m.group(1))
        try:
            area = float(m.group(2).replace(",", ""))
        except ValueError:
            continue  # never-fabricate: unparseable number => no Space, not a guessed area
        if not name:
            continue
        spaces.append(
            Space(
                name=_pv(name, sheet=sheet_number, page=page_no, conf=0.85),
                area_sqft=_pv(area, sheet=sheet_number, page=page_no, conf=0.85),
            )
        )
    return spaces


def _extract_callouts(text: str, page, sheet_number: str, page_no: int) -> list[Callout]:
    callouts: list[Callout] = []
    for kind, rx in _CALLOUTS:
        for m in rx.finditer(text):
            value = _clean(m.group(m.lastindex))
            if not value or not re.search(r"[0-9A-Za-z]", value):
                continue  # never-fabricate: skip empty / punctuation-only captures
            callouts.append(
                Callout(
                    kind=kind,
                    value=_pv(value, sheet=sheet_number, page=page_no, conf=0.8),
                    location_on_sheet=_bbox_for(page, value, page_no),
                )
            )
    return callouts


def _apply_vision(sheet: Sheet, res, page_no: int) -> None:
    """Map a RESOLVED vision result onto the sheet (method=vision). Only reached when a real
    model returned content; the stub never resolves, so on this bench nothing is written here."""
    tb = sheet.title_block
    for field_name, (value, conf) in res.title_block_fields.items():
        if hasattr(tb, field_name) and value not in (None, ""):
            setattr(tb, field_name, _pv(value, sheet=sheet.sheet_number, page=page_no,
                                        conf=conf, method=ExtractionMethod.vision))
    for name, conf in res.spaces:
        sheet.spaces.append(Space(name=_pv(name, sheet=sheet.sheet_number, page=page_no,
                                           conf=conf, method=ExtractionMethod.vision)))


def extract_document_set(
    pdf_path: Union[str, Path],
    project_id: Optional[str] = None,
    vision: Optional[VisionFallback] = None,
) -> DocumentSet:
    """Read a PDF into a validated DocumentSet. Vector-first; blind pages route to
    the (Spark-deferred) vision fallback. Never fabricates."""
    pdf_path = Path(pdf_path)
    if project_id is None:
        project_id = pdf_path.stem
    if vision is None:
        vision = StubVisionFallback()

    doc = fitz.open(pdf_path)
    try:
        plumber = pdfplumber.open(str(pdf_path))
    except Exception:
        plumber = None

    sheets: list[Sheet] = []
    sheet_index: dict[str, str] = {}
    summary = ExtractionSummary()

    for i, page in enumerate(doc):
        page_no = i + 1
        text = page.get_text("text") or ""

        # Cross-check with pdfplumber before declaring the text layer unusable.
        if len(text.strip()) < MIN_TEXT_CHARS:
            recovered = _plumber_text(plumber, i)
            if len(recovered.strip()) >= MIN_TEXT_CHARS:
                text = recovered

        images = page.get_images(full=True)
        is_blind = len(text.strip()) < MIN_TEXT_CHARS and len(images) > 0

        if is_blind:
            # Route to the vision fallback. The stub refuses to fabricate, so the page is flagged.
            bp = BlindPage(
                page_number=page_no,
                width=float(page.rect.width),
                height=float(page.rect.height),
                reason="image_dominant_no_text_layer",
            )
            res = vision.read_blind_page(bp)
            summary.sheets_via_vision += 1
            sheet_number = f"p{page_no}"
            sheet = Sheet(sheet_number=sheet_number, sheet_type=SheetType.other, raw_text=None)
            if res.resolved:
                _apply_vision(sheet, res, page_no)
                sheet_index[sheet_number] = "vision"
            else:
                # never-fabricate: nothing invented for an unreadable page; flag for attention.
                summary.values_flagged_unverified += 1
                sheet_index[sheet_number] = "requires_vision"
            sheets.append(sheet)
            summary.sheets_parsed += 1
            continue

        # ---- VECTOR PATH ----
        tb, tb_found = _extract_title_block(text, page_no)
        sheet_number_val = tb.sheet_number.value if tb.sheet_number else None
        sheet_number = sheet_number_val or f"p{page_no}"  # structural id, not a data value
        sheet_type = _infer_type(sheet_number_val)
        spaces = _extract_spaces(text, sheet_number, page_no)
        callouts = _extract_callouts(text, page, sheet_number, page_no)

        sheet = Sheet(
            sheet_number=sheet_number,
            sheet_type=sheet_type,
            title_block=tb,
            spaces=spaces,
            callouts=callouts,
            raw_text=text or None,
        )
        sheets.append(sheet)
        sheet_index[sheet_number] = (
            tb.sheet_title.value if tb.sheet_title else sheet_type.value
        )
        summary.sheets_parsed += 1
        # A vector page that yielded nothing usable is flagged for human attention.
        if not tb_found and not spaces and not callouts:
            summary.values_flagged_unverified += 1

    doc.close()
    if plumber:
        plumber.close()

    return DocumentSet(
        project_id=project_id,
        sheets=sheets,
        sheet_index=sheet_index,
        extraction_timestamp=datetime.now(),
        extraction_summary=summary,
    )
