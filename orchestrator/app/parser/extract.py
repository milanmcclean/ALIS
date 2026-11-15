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

# Blind-page raster settings. A blind page is handed to the vision model as a rendered PNG, so
# it MUST actually be rendered here (without this, image_png stays None and the vision backend
# short-circuits — the model is never called). Resolution is bounded: the long edge is scaled
# toward a legible target, clamped so a small scanned page is upsized enough to read while a
# large-format sheet is not rendered into an enormous image the model would only downscale.
_VISION_TARGET_LONG_EDGE_PX = 2200
_VISION_MIN_ZOOM = 1.0
_VISION_MAX_ZOOM = 4.0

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


def _sheet_number_from_stem(stem):
    """Discipline-prefixed sheet-number token from a single-sheet PDF's filename. Conservative:
    requires a real discipline letter + digits; returns the trailing match (sheet numbers trail).
    Used ONLY as a fallback for a single-page PDF whose title block yielded no sheet number."""
    ms = re.findall(r'(?<![A-Za-z0-9])([ASMEPCLVTD]{1,3}-?\d{1,3}(?:\.\d{1,2})?)(?![A-Za-z0-9])',
                    stem or "", re.I)
    return ms[-1].upper() if ms else None


# Multi-sheet title-block sheet-number recovery. On a combined scanned set, Nemotron-Parse emits
# the title block as a table, so the "SHEET NO." label and its value land in ADJACENT cells — on
# different lines, or split by a `&`/`\\` table delimiter. The same-line _LABELS["sheet_number"]
# pattern misses that layout, so those sheets lose their number and fall to type "other". These
# two anchors recover it WITHOUT guessing (measured against stored OCR text):
#   * label: "SHEET NO."/"SHEET NUMBER". The trailing (?![A-Za-z]) rejects "SHEET NOTES" (NO is a
#     prefix of NOTES); the bare "SHEET #" column-header form is deliberately NOT matched, so a
#     sheet-INDEX row is never read as the page's own number.
#   * value: a discipline-prefixed token, including multi-part forms (L1-4, S-4.2, A1.1) — the
#     earlier single-group form truncated "L1-4" to "L1".
_SHEET_NUM_LABEL_RE = re.compile(r"sheet\s*(?:number|no\.?)(?![A-Za-z])", re.I)
_SHEET_NUM_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])([A-Za-z]{1,3}-?\d{1,3}(?:[.\-]\d{1,3})*)(?![A-Za-z0-9])")
# How far past the label to look for the value: the adjacent title-block cell, not the whole sheet.
_SHEET_NUM_WINDOW = 40


def _sheet_number_near_label(text: str) -> Optional[str]:
    """Recover a sheet number whose 'SHEET NO.' label and value sit in ADJACENT title-block cells
    (different lines, or split by a table delimiter) — the common scanned-set layout the same-line
    label patterns miss. Never-fabricate: the label MUST be present AND a sheet-number-shaped token
    must fall within a short window after it; otherwise None (an honest 'other' beats a guessed
    value). This reads the value the label points at — not a bare-token guess anywhere on the page."""
    m = _SHEET_NUM_LABEL_RE.search(text or "")
    if not m:
        return None
    tok = _SHEET_NUM_TOKEN_RE.search(text[m.end(): m.end() + _SHEET_NUM_WINDOW])
    return tok.group(1).upper() if tok else None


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


def _extract_title_block(
    text: str,
    page_no: int,
    method: ExtractionMethod = ExtractionMethod.vector,
    conf_scale: float = 1.0,
) -> tuple[TitleBlock, bool]:
    """Populate a TitleBlock from labelled lines. A field is set ONLY on a real match;
    unmatched fields stay None (never-fabricate).

    `method`/`conf_scale` let the same label matchers read an OCR-recovered text layer (from the
    vision fallback) and stamp the values as method=vision with a scaled-down confidence, rather
    than misrepresenting an OCR read as a deterministic vector extraction."""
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
            setattr(tb, field_name,
                    _pv(value, sheet=None, page=page_no, conf=0.9 * conf_scale, method=method))
            found = True
            break
    # Multi-sheet fallback: the same-line pass above misses the scanned-set layout where the
    # "SHEET NO." label and its value are in adjacent title-block cells. Recover it (label-anchored,
    # never-fabricate) so combined-set sheets get their discipline instead of falling to "other".
    # Only when the same-line pass found no sheet number, so an already-extracted value is untouched.
    if tb.sheet_number is None:
        sn = _sheet_number_near_label(text)
        if sn:
            tb.sheet_number = _pv(
                sn, sheet=None, page=page_no, conf=0.75 * conf_scale, method=method,
                note="sheet number from adjacent title-block cell (multi-sheet title block)")
            found = True
    # Stamp/seal: only assert True when the keyword is actually present. Absence is NOT evidence
    # of absence, so we never set this to False (that would be fabricating a negative finding).
    if re.search(r"\b(stamp|seal)\b", text, re.I):
        tb.stamp_present = _pv(
            True, sheet=None, page=page_no, conf=0.6 * conf_scale, method=method,
            note="keyword 'stamp/seal' present in text layer",
        )
    return tb, found


def _extract_spaces(
    text: str,
    sheet_number: str,
    page_no: int,
    method: ExtractionMethod = ExtractionMethod.vector,
    conf_scale: float = 1.0,
) -> list[Space]:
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
                name=_pv(name, sheet=sheet_number, page=page_no, conf=0.85 * conf_scale, method=method),
                area_sqft=_pv(area, sheet=sheet_number, page=page_no, conf=0.85 * conf_scale, method=method),
            )
        )
    return spaces


def _extract_callouts(
    text: str,
    page,
    sheet_number: str,
    page_no: int,
    method: ExtractionMethod = ExtractionMethod.vector,
    conf_scale: float = 1.0,
) -> list[Callout]:
    callouts: list[Callout] = []
    for kind, rx in _CALLOUTS:
        for m in rx.finditer(text):
            value = _clean(m.group(m.lastindex))
            if not value or not re.search(r"[0-9A-Za-z]", value):
                continue  # never-fabricate: skip empty / punctuation-only captures
            callouts.append(
                Callout(
                    kind=kind,
                    value=_pv(value, sheet=sheet_number, page=page_no, conf=0.8 * conf_scale, method=method),
                    # An OCR'd (image) page has no searchable text layer, so no reliable bbox.
                    location_on_sheet=_bbox_for(page, value, page_no) if page is not None else None,
                )
            )
    return callouts


def _render_page_png(
    page,
    long_edge_px: int = _VISION_TARGET_LONG_EDGE_PX,
    max_zoom: float = _VISION_MAX_ZOOM,
) -> Optional[bytes]:
    """Render a blind page to a bounded PNG raster for the vision model.

    This is the render the vision fallback needs: BlindPage.image_png. Without it the model is
    never called (a real backend returns unresolved on a missing image). The stub backend ignores
    the image, so rendering is harmless there — the file stays identical across trees.

    Resolution is config-driven: a document-OCR backend (Nemotron-Parse) crops title-block edge
    strips from this raster, so a large plotted sheet must be rendered big enough that the small
    title-block text survives in the strip crop (measured: too small -> Parse reads nothing). Small
    scans are still upsized (min zoom 1.0) and a page is never blown past max_zoom.

    Never-fabricate: a failed render returns None (no image), and the backend then flags the page
    rather than inventing content. It never substitutes a placeholder image."""
    try:
        long_pt = max(float(page.rect.width), float(page.rect.height)) or 1.0
        zoom = long_edge_px / long_pt
        zoom = max(_VISION_MIN_ZOOM, min(max_zoom, zoom))
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        return pix.tobytes("png")
    except Exception:
        return None


def _apply_vision(sheet: Sheet, res, page_no: int) -> None:
    """Map a RESOLVED vision result onto the sheet (method=vision). Only reached when a real
    model returned content; the stub never resolves, so on this bench nothing is written here."""
    tb = sheet.title_block
    for field_name, (value, conf) in res.title_block_fields.items():
        if hasattr(tb, field_name) and value not in (None, ""):
            setattr(tb, field_name, _pv(value, sheet=sheet.sheet_number, page=page_no,
                                        conf=conf, method=ExtractionMethod.vision))
    for name, area_sqft, conf in res.spaces:
        # area_sqft is carried only when the vision read produced a legible positive number;
        # an absent/unreadable area stays None (never fabricated).
        area_pv = _pv(area_sqft, sheet=sheet.sheet_number, page=page_no, conf=conf,
                      method=ExtractionMethod.vision) if area_sqft is not None else None
        sheet.spaces.append(Space(
            name=_pv(name, sheet=sheet.sheet_number, page=page_no,
                     conf=conf, method=ExtractionMethod.vision),
            area_sqft=area_pv))


def extract_document_set(
    pdf_path: Union[str, Path],
    project_id: Optional[str] = None,
    vision: Optional[VisionFallback] = None,
    cfg: Optional[dict] = None,
) -> DocumentSet:
    """Read a PDF into a validated DocumentSet. Vector-first; blind pages route to
    the (Spark-deferred) vision fallback. Never fabricates."""
    # HARD read-only-source confinement — cfg is REQUIRED (no bypass). An unconfined read into
    # arbitrary paths on a box holding client data is an EXFILTRATION path, not just a write risk.
    from app.security import resolve_source_path, SourceAccessError
    if cfg is None:
        raise SourceAccessError("extract_document_set requires cfg for source confinement (no bypass).")
    pdf_path = resolve_source_path(pdf_path, cfg)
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

    # Blind-page render resolution (config-driven). A document-OCR backend crops title-block edge
    # strips from this raster, so a large plotted sheet is rendered big enough for the small
    # title-block text to survive the crop. Defaults preserve the original render for other trees.
    render_long_edge = int(cfg.get("vision_render_long_edge_px", _VISION_TARGET_LONG_EDGE_PX))
    render_max_zoom = float(cfg.get("vision_render_max_zoom", _VISION_MAX_ZOOM))
    # Blind-page detection: route to vision when the page has NO extractable text but DOES have
    # renderable content — raster image OR real vector linework (a plotted/exported sheet with the
    # text converted to curves has neither a text layer nor a raster, and the old images>0 test
    # dropped it silently from BOTH the text and blind paths). This is a coverage guarantee, not a
    # feature: a sheet we cannot read must SURFACE for review, never vanish. Config-gated; default on.
    include_vector = bool(cfg.get("vision_blind_include_vector", True))
    vector_min_paths = int(cfg.get("vision_blind_vector_min_paths", 50))

    for i, page in enumerate(doc):
        page_no = i + 1
        text = page.get_text("text") or ""

        # Cross-check with pdfplumber before declaring the text layer unusable.
        if len(text.strip()) < MIN_TEXT_CHARS:
            recovered = _plumber_text(plumber, i)
            if len(recovered.strip()) >= MIN_TEXT_CHARS:
                text = recovered

        low_text = len(text.strip()) < MIN_TEXT_CHARS
        has_raster = len(page.get_images(full=True)) > 0
        # Only probe vector content when it could change the decision (no text, no raster) — and
        # only if enabled. get_drawings() is materialized, so this avoids paying for it otherwise.
        has_vector = False
        if low_text and not has_raster and include_vector:
            try:
                has_vector = len(page.get_drawings()) >= vector_min_paths
            except Exception:
                has_vector = False  # never-fabricate: if we cannot tell, do not invent a blind page
        is_blind = low_text and (has_raster or has_vector)

        if is_blind:
            # Route to the vision fallback. The stub refuses to fabricate, so the page is flagged.
            # Render the page to a raster so the vision model actually has an image to read — this
            # is the feed the real backend needs (without image_png it is never called). fitz renders
            # vector content to pixels too, so a vector-only sheet rasterizes the same as any other.
            bp = BlindPage(
                page_number=page_no,
                image_png=_render_page_png(page, render_long_edge, render_max_zoom),
                width=float(page.rect.width),
                height=float(page.rect.height),
                reason="image_dominant_no_text_layer" if has_raster else "vector_no_text_layer",
            )
            res = vision.read_blind_page(bp)
            summary.sheets_via_vision += 1
            ocr_text = getattr(res, "ocr_text", "") or ""

            if res.resolved and ocr_text.strip():
                # OCR/parse backend recovered the page's text layer: read it with the SAME
                # never-fabricate extractors as a real text page, stamped method=vision (a
                # recovered-then-read value, not a deterministic vector extraction), and keep the
                # full transcription as raw_text (audit + RAG-ingestable).
                tb, tb_found = _extract_title_block(
                    ocr_text, page_no, method=ExtractionMethod.vision, conf_scale=0.8)
                sn_val = tb.sheet_number.value if tb.sheet_number else None
                sheet_number = sn_val or f"p{page_no}"
                if sn_val is None and doc.page_count == 1:
                    _fn_sn = _sheet_number_from_stem(pdf_path.stem)
                    if _fn_sn:
                        sn_val = _fn_sn
                        sheet_number = _fn_sn
                        # DERIVED from the filename, not read from the image — so method=generated, NOT vision
                        # (no vision model produced this value). The note states the real source.
                        tb.sheet_number = _pv(_fn_sn, sheet=None, page=page_no, conf=0.7,
                                              method=ExtractionMethod.generated,
                                              note="sheet number inferred from filename (single-page PDF)")
                spaces = _extract_spaces(
                    ocr_text, sheet_number, page_no, method=ExtractionMethod.vision, conf_scale=0.8)
                callouts = _extract_callouts(
                    ocr_text, None, sheet_number, page_no,
                    method=ExtractionMethod.vision, conf_scale=0.8)
                sheet = Sheet(
                    sheet_number=sheet_number, sheet_type=_infer_type(sn_val),
                    title_block=tb, spaces=spaces, callouts=callouts, raw_text=ocr_text,
                )
                sheet_index[sheet_number] = (
                    tb.sheet_title.value if tb.sheet_title else "vision")
                # Text recovered but nothing labelled matched -> raw_text stands; still flag so a
                # human reviews what the labels could not structure (never-fabricate).
                if not tb_found and not spaces and not callouts:
                    summary.values_flagged_unverified += 1
            elif res.resolved:
                # Structured-tuple backend (qwen3vl): map fields/spaces directly.
                sheet_number = f"p{page_no}"
                sheet = Sheet(sheet_number=sheet_number, sheet_type=SheetType.other, raw_text=None)
                _apply_vision(sheet, res, page_no)
                sheet_index[sheet_number] = "vision"
            else:
                # never-fabricate: nothing invented for an unreadable page; flag for attention.
                sheet_number = f"p{page_no}"
                sheet = Sheet(sheet_number=sheet_number, sheet_type=SheetType.other, raw_text=None)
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
        # FILENAME FALLBACK (never-fabricate, audited): single-page PDF whose title block yielded
        # no sheet number -> the per-sheet export's filename is authoritative for that one sheet.
        if sheet_number_val is None and doc.page_count == 1:
            _fn_sn = _sheet_number_from_stem(pdf_path.stem)
            if _fn_sn:
                sheet_number = _fn_sn
                sheet_number_val = _fn_sn
                sheet_type = _infer_type(_fn_sn)
                # DERIVED from the filename on the text/vector path (no vision model ran) — so method=generated,
                # NOT vision. Labelling a filename-derived value as a vision read misrepresents its provenance.
                tb.sheet_number = _pv(_fn_sn, sheet=None, page=page_no, conf=0.7,
                                      method=ExtractionMethod.generated,
                                      note="sheet number inferred from filename (single-page PDF)")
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
