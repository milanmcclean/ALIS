"""Sheet work done in separate processes.

PyMuPDF doesn't support multithreaded use, so parallelism across sheets means processes. That also
contains a crash from a malformed uploaded file: the job fails, the orchestrator doesn't.
Every function here takes plain values and returns plain values.
"""
from __future__ import annotations

import signal

from .policy import DEFAULTS

_doc_cache: tuple = (None, None)


class _RecheckTimeout(BaseException):
    """Not an Exception, so a parser's own broad except can't swallow it and carry on."""


def _recheck_text(path: str, index: int, seconds: float) -> str:
    """A low-text sheet's second look, with a time limit.

    pdfplumber's parser is pure Python, and its time grows with the square of any junk after the end of a
    file, so a damaged file can take it hours. It runs on this process's main thread, where a signal can stop it.
    """
    import pdfplumber

    def out_of_time(*_):
        raise _RecheckTimeout()

    previous = signal.signal(signal.SIGALRM, out_of_time)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        with pdfplumber.open(path) as pl:
            return pl.pages[index].extract_text() or ""
    except _RecheckTimeout:
        return ""
    except Exception:  # noqa: BLE001 — a failed cross-check just leaves the page low-text
        return ""
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def _open(path: str):
    global _doc_cache
    import fitz
    if _doc_cache[0] != path:
        if _doc_cache[1] is not None:
            _doc_cache[1].close()
        _doc_cache = (path, fitz.open(path))
    return _doc_cache[1]


def page_count(path: str) -> int:
    doc = _open(path)
    if doc.needs_pass:
        raise ValueError("the file is password protected")
    return doc.page_count


def extract_page(path: str, index: int, *, force_blind: bool, include_vector: bool, vector_min_paths: int,
                 recheck_timeout_s: float = DEFAULTS["text_recheck_timeout_s"]) -> dict:
    """The same page classification as app.parser.extract: text layer, then blind-page detection."""
    from app.parser.extract import MIN_TEXT_CHARS
    page = _open(path)[index]
    text = "" if force_blind else (page.get_text("text") or "")
    if not force_blind and len(text.strip()) < MIN_TEXT_CHARS:
        recovered = _recheck_text(path, index, recheck_timeout_s)
        if len(recovered.strip()) >= MIN_TEXT_CHARS:
            text = recovered
    low_text = len(text.strip()) < MIN_TEXT_CHARS
    has_raster = force_blind or len(page.get_images(full=True)) > 0
    has_vector = False
    if low_text and not has_raster and include_vector:
        try:
            has_vector = len(page.get_drawings()) >= vector_min_paths
        except Exception:  # noqa: BLE001 — never-fabricate: can't tell, so don't invent a blind page
            has_vector = False
    blind = low_text and (has_raster or has_vector)
    layout = None
    if not blind and text.strip():
        # Where the text sits: the title block's number and title, and each labelled measure with its dimension.
        try:
            from app.parser.sheet_layout import read_sheet
            layout = read_sheet(page)
        except Exception:  # noqa: BLE001 — the text is still indexed; the sheet is reported as not identified
            layout = None
    return {"page": index + 1, "text": text, "blind": blind, "layout": layout,
            "reason": "image_dominant_no_text_layer" if has_raster else "vector_no_text_layer",
            "width": float(page.rect.width), "height": float(page.rect.height)}


def render_page(path: str, index: int, long_edge: int, max_zoom: float, out_png: str) -> bool:
    from app.parser.extract import _render_page_png
    png = _render_page_png(_open(path)[index], long_edge, max_zoom)
    if not png:
        return False
    with open(out_png, "wb") as f:
        f.write(png)
    return True


def read_dxf(path: str, max_items: int = DEFAULTS["dxf_max_items"]) -> list:
    """Each layout's entities and measures as plain values. See app/uploads/dxf.py for what's read."""
    from .dxf import read_layouts
    return read_layouts(path, max_items)
