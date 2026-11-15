"""What part of an uploaded document the retrieved passages actually cover.

An uploaded page is stored as overlapping character windows (training.rag.ingestion.chunk_document). Two
questions depend on knowing whether those windows add up to the whole page:

  - a table can only be called complete when every chunk of its page is in hand (a top-k slice can hold the first
    half of a budget table and look perfectly well-formed);
  - "this is not specified anywhere in the document" is only a document-wide statement when every readable page
    was examined in full.

Both are decided here from the passages themselves - their page, chunk position and length - never from how the
passages were asked for.
"""
from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import Optional


def _chunk_params() -> tuple:
    try:
        from training.rag.ingestion import chunk_document
        sig = inspect.signature(chunk_document).parameters
        return int(sig["chunk_chars"].default), int(sig["overlap"].default)
    except Exception:  # noqa: BLE001 - the documented defaults
        return 1200, 150


CHUNK_CHARS, CHUNK_OVERLAP = _chunk_params()
STEP = max(1, CHUNK_CHARS - CHUNK_OVERLAP)       # how far each window starts after the one before it


@dataclass
class PageText:
    """One uploaded page as reassembled from its retrieved chunks."""
    doc: str
    page: Optional[int]
    text: str
    complete: bool                     # every chunk of the page is present and they join exactly
    why: str = ""                      # when not complete: what is missing
    notes: list = field(default_factory=list)   # the passages' citation notes, in chunk order


def session_passages(passages: list) -> list:
    return [p for p in passages or [] if getattr(p.value.provenance, "source_scope", None) == "session"]


def _doc_of(prov) -> str:
    return (getattr(prov, "source_relpath", None) or getattr(prov, "source_filename", None)
            or "the uploaded document")


def _chunk_of(p):
    return getattr(p.value.provenance, "source_chunk", None)


def _note_of(p):
    return getattr(p.value.provenance, "note", None)


def page_texts(passages: list) -> list:
    """The uploaded pages the passages cover, each reassembled and marked complete or not. Document order."""
    groups: dict = {}
    for p in session_passages(passages):
        prov = p.value.provenance
        groups.setdefault((_doc_of(prov), getattr(prov, "source_page", None)), []).append(p)
    out = []
    for (doc, page), ps in groups.items():
        chunks: dict = {}
        unknown = False
        notes: list = []
        for p in ps:
            idx = _chunk_of(p)
            if not isinstance(idx, int):
                unknown = True
                continue
            chunks.setdefault(idx, p.value.value or "")
        for p in sorted(ps, key=lambda q: _chunk_of(q) if isinstance(_chunk_of(q), int) else 0):
            if _note_of(p) and _note_of(p) not in notes:
                notes.append(_note_of(p))
        name = getattr(ps[0].value.provenance, "source_filename", None) or doc
        best_effort = "\n".join(chunks[i] for i in sorted(chunks)) or "\n".join(p.value.value or "" for p in ps)
        if unknown or not chunks:
            out.append(PageText(name, page, best_effort, False, "the position of this text within its page is unknown", notes))
            continue
        order = sorted(chunks)
        if order != list(range(len(order))):
            out.append(PageText(name, page, best_effort, False, "only part of this page's text was retrieved", notes))
            continue
        # Window i holds page characters [STEP*i, STEP*i + CHUNK_CHARS), cut short where the page ends. So the last
        # window in hand fixes the page length, unless it is full-length (then the page runs on past it) or long
        # enough that another window must follow it.
        last = order[-1]
        if len(chunks[last]) >= CHUNK_CHARS or len(chunks[last]) > STEP:
            if not (len(order) == 1 and len(chunks[0]) > CHUNK_CHARS):      # a page stored whole, never windowed
                out.append(PageText(name, page, best_effort, False,
                                    "only part of this page's text was retrieved", notes))
                continue
        length = STEP * last + len(chunks[last])
        text = chunks[0]
        joined = True
        for i in order:
            piece = chunks[i]
            expected = len(piece) if len(order) == 1 else min(CHUNK_CHARS, length - STEP * i)
            if len(piece) != expected:
                joined = False
                break
            if i == 0:
                continue
            have = len(text) - STEP * i                     # characters of this window already in hand
            if have < 0 or text[STEP * i:] != piece[:have]:
                joined = False
                break
            text += piece[have:]
        if not joined or len(text) != length:
            out.append(PageText(name, page, best_effort, False, "this page's text could not be reassembled", notes))
            continue
        out.append(PageText(name, page, text, True, "", notes))
    out.sort(key=lambda t: (t.doc, t.page if isinstance(t.page, int) else 1_000_000_000))
    return out


@dataclass
class DocumentCoverage:
    """How much of the session's uploaded material the passages cover."""
    documents: list
    pages_complete: list               # [(doc, page)] examined in full
    pages_partial: list                # [(doc, page)] only partly in hand
    sheets_total: Optional[int]        # pages in the upload(s), when the session record is readable
    sheets_indexed: Optional[int]      # pages that could be read at ingest
    pending: int = 0

    @property
    def full(self) -> bool:
        """Every page of the upload(s) was readable and every one was examined in full."""
        return bool(self.sheets_total and not self.pending and not self.pages_partial
                    and self.sheets_indexed == self.sheets_total
                    and len(self.pages_complete) >= int(self.sheets_total))


def document_coverage(cfg: dict, session_id, passages: list) -> Optional[DocumentCoverage]:
    """Coverage of the session's uploads by these passages; None when no uploaded passage is present."""
    pages = page_texts(passages)
    if not pages:
        return None
    total = indexed = None
    pending = 0
    if session_id:
        try:
            from app.uploads import sessions
            cov = sessions.coverage(cfg, session_id) or {}
            total, indexed, pending = cov.get("sheets_total"), cov.get("sheets_indexed"), int(cov.get("pending") or 0)
        except Exception:  # noqa: BLE001 - without the session record nothing is claimed about the whole document
            total = indexed = None
    return DocumentCoverage(
        documents=sorted({t.doc for t in pages}),
        pages_complete=[(t.doc, t.page) for t in pages if t.complete],
        pages_partial=[(t.doc, t.page) for t in pages if not t.complete],
        sheets_total=total, sheets_indexed=indexed, pending=pending)
