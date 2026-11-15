"""Session records and the drop/retain policy.

A session is one conversation's uploads: the spool files, a per-session collection, this manifest,
and the DocumentSet read from them, saved beside it without raw text. Sessions are dropped when idle for retain_days unless marked retained. Nothing is ever
promoted into the curated index automatically; docs/WORKFLOWS.md has the deliberate path.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Optional

from app.obs import get_logger
from schemas.document import DocumentSet

from .policy import SESSION_PREFIX, session_collection, settings, uploads_root, valid_session
from .spool import sweep_partials

_log = get_logger(__name__)
_lock = threading.Lock()


def _manifest(cfg: dict, session_id: str) -> Path:
    return uploads_root(cfg) / valid_session(session_id) / "session.json"


def read(cfg: dict, session_id: str) -> Optional[dict]:
    try:
        return json.loads(_manifest(cfg, session_id).read_text())
    except (OSError, ValueError):
        return None


def _write(cfg: dict, session_id: str, record: dict) -> None:
    p = _manifest(cfg, session_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(f".{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(record))
    os.replace(tmp, p)


def _update(cfg: dict, session_id: str, mutate) -> dict:
    with _lock:
        now = time.time()
        rec = read(cfg, session_id) or {"session_id": session_id, "created_at": now, "retain": False,
                                        "collection": session_collection(cfg, session_id), "uploads": {}}
        mutate(rec)
        rec["last_used"] = now
        _write(cfg, session_id, rec)
        return rec


def add_upload(cfg: dict, spooled, job_id: str) -> dict:
    def mutate(rec):
        rec["uploads"][spooled.upload_id] = {
            "filename": spooled.filename, "kind": spooled.kind, "size": spooled.size, "sha256": spooled.sha256,
            "job_id": job_id, "sheets_total": None, "sheets_indexed": 0, "state": "queued"}
    return _update(cfg, spooled.session_id, mutate)


def update_upload(cfg: dict, session_id: str, upload_id: str, **fields) -> None:
    def mutate(rec):
        if upload_id in rec["uploads"]:
            rec["uploads"][upload_id].update(fields)
    if read(cfg, session_id) is not None:  # a late write can't bring a dropped session back
        _update(cfg, session_id, mutate)


def touch(cfg: dict, session_id: str) -> None:
    """A query used this session: restart its idle clock."""
    if read(cfg, session_id) is not None:
        _update(cfg, session_id, lambda rec: None)


def set_retain(cfg: dict, session_id: str, retain: bool) -> Optional[dict]:
    if read(cfg, session_id) is None:
        return None
    return _update(cfg, session_id, lambda rec: rec.__setitem__("retain", bool(retain)))


def coverage(cfg: dict, session_id: str) -> Optional[dict]:
    """How much of this session is searchable right now, so an answer can say it was partial."""
    rec = read(cfg, session_id)
    if not rec:
        return None
    ups = rec["uploads"].values()
    pending = [u for u in ups if u.get("state") in ("queued", "running")]
    return {"uploads": len(rec["uploads"]), "pending": len(pending),
            "sheets_indexed": sum(u.get("sheets_indexed") or 0 for u in ups),
            "sheets_total": sum(u.get("sheets_total") or 0 for u in ups)}


# ---- the session's DocumentSet --------------------------------------------------------------------
# One file beside the manifest, holding each upload's own set. Consumers get them merged, and keeping them
# apart is what lets a discarded upload take exactly its sheets away, and a re-run replace its own.
def _document_set_file(cfg: dict, session_id: str) -> Path:
    return uploads_root(cfg) / valid_session(session_id) / "document_set.json"


def _read_parts(cfg: dict, session_id: str) -> dict:
    try:
        return json.loads(_document_set_file(cfg, session_id).read_text())["uploads"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}  # a missing or damaged file reads as "no set", which a consumer reports


def _write_parts(cfg: dict, session_id: str, parts: dict) -> None:
    p = _document_set_file(cfg, session_id)
    if not parts:
        p.unlink(missing_ok=True)
        return
    tmp = p.with_suffix(f".{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps({"uploads": parts}))
    os.replace(tmp, p)


def save_document_set(cfg: dict, session_id: str, upload_id: str, document_set: DocumentSet, unread: list) -> bool:
    """Save one upload's set. The raw per-sheet text is kept OUT of the stored ``document_set`` (so the merged
    set that ``documents()`` builds stays lean) but is preserved in a compact side-map ``sheet_texts`` keyed by
    1-based sheet index. Plan review reads that map (via ``upload_texts``) to get the OCR'd text of image-only
    sheets — without it, a scanned plan's rule checks run on an empty text layer and silently flag nothing.
    False if the session or upload has since been discarded: a late write can't bring it back. ``unread`` lists
    {sheet, note} for the sheets that weren't read."""
    sheet_texts = {str(n): s.raw_text for n, s in enumerate(document_set.sheets, 1) if s.raw_text}
    part = {"document_set": document_set.model_dump(mode="json", exclude={"sheets": {"__all__": {"raw_text"}}}),
            "sheet_texts": sheet_texts,
            "unread": unread}
    with _lock:
        rec = read(cfg, session_id)
        if not rec or upload_id not in rec["uploads"]:
            return False
        _write_parts(cfg, session_id, {**_read_parts(cfg, session_id), upload_id: part})
    return True


def documents(cfg: dict, session_id: str) -> Optional[dict]:
    """The session's merged DocumentSet and what limits it, or None for an unknown session.

    `document_set` is None until something has been read. `pending` holds files still being read,
    `unavailable` files that finished with no saved set, and `unread` the sheets that couldn't be read."""
    with _lock:
        rec = read(cfg, session_id)
        parts = _read_parts(cfg, session_id)
    if not rec:
        return None
    pending, unavailable, unread, sets, flags = [], [], [], [], []
    for upload_id, upload in rec["uploads"].items():
        name = upload.get("filename") or upload_id
        if upload.get("state") in ("queued", "running"):
            pending.append(name)
            continue
        try:
            part = parts[upload_id]
            sets.append((name, DocumentSet.model_validate(part["document_set"])))
        except (KeyError, TypeError, ValueError):
            unavailable.append(name)
            continue
        unread.extend({"filename": name, "sheet": u.get("sheet"), "note": u.get("note")} for u in part.get("unread") or [])
        flags.extend(sheet_flags(name, sets[-1][1], part.get("unread") or []))
    return {"document_set": _merge(session_id, sets), "pending": pending, "unavailable": unavailable, "unread": unread,
            "flags": flags, "uploads": len(rec["uploads"])}


def sheet_flags(filename: str, document_set: DocumentSet, unread: list) -> list:
    """Why each flagged sheet of one upload is flagged: [{filename, page, sheet, code, message}].

    A set saved since flags were recorded carries each sheet's own reasons. An older set carries only the count,
    so its reasons are worked out from what was saved, by the rule the count was made with: a sheet that wasn't
    read, or a sheet with no title-block field, no room area and no callout. That reproduces the saved count for
    PDFs and images. It can't recover a DXF layout's geometry warnings, which older sets didn't keep."""
    notes = {u.get("sheet"): u.get("note") for u in unread}
    out = []
    for n, sheet in enumerate(document_set.sheets, 1):
        page = sheet.page or n
        if sheet.flags:
            out.extend({"filename": filename, "page": page, "sheet": sheet.sheet_number, "code": f.code,
                        "message": f.message} for f in sheet.flags)
        elif sheet.page is not None:
            continue  # saved with flags recorded, and this sheet has none
        elif sheet.sheet_number in notes:
            note = (notes[sheet.sheet_number] or "it could not be read").rstrip(".")
            out.append({"filename": filename, "page": page, "sheet": sheet.sheet_number, "code": "not_read",
                        "message": f"This sheet was not read: {note}. Nothing on it was extracted."})
        elif not sheet.spaces and not sheet.callouts and not any(sheet.title_block.model_dump().values()):
            out.append({"filename": filename, "page": page, "sheet": sheet.sheet_number, "code": "no_structured_fields",
                        "message": "The text on this page was read and can be searched, but no title-block field, room "
                                   "area or labelled measure was found on it. This limits what could be listed from the "
                                   "page; it is not a problem found in the document."})
    return out


def upload_texts(cfg: dict, session_id: str) -> dict:
    """{upload_id: {page: text}} from each upload's saved read, for pages with no text layer of their own."""
    with _lock:
        parts = _read_parts(cfg, session_id)
    out: dict = {}
    for upload_id, part in parts.items():
        # Preferred: the compact side-map written by save_document_set (keys are JSON strings -> int).
        sheet_texts = part.get("sheet_texts")
        if sheet_texts:
            page_map = {}
            for k, v in sheet_texts.items():
                try:
                    if v:
                        page_map[int(k)] = v
                except (TypeError, ValueError):
                    continue
            if page_map:
                out[upload_id] = page_map
            continue
        # Backward-compat: an older part may still carry raw_text inside the stored document_set.
        try:
            doc_set = DocumentSet.model_validate(part["document_set"])
        except (KeyError, TypeError, ValueError):
            continue
        for n, sheet in enumerate(doc_set.sheets, 1):
            if sheet.raw_text:
                out.setdefault(upload_id, {})[n] = sheet.raw_text
    return out


def _merge(session_id: str, sets: list) -> Optional[DocumentSet]:
    if not sets:
        return None
    merged = DocumentSet(project_id=session_id, extraction_timestamp=max(s.extraction_timestamp for _, s in sets))
    for name, s in sets:
        merged.sheets.extend(s.sheets)
        merged.extraction_summary.sheets_parsed += s.extraction_summary.sheets_parsed
        merged.extraction_summary.sheets_via_vision += s.extraction_summary.sheets_via_vision
        merged.extraction_summary.values_flagged_unverified += s.extraction_summary.values_flagged_unverified
        for number, title in s.sheet_index.items():  # two files can both have a sheet with one number
            merged.sheet_index[f"{number} ({name})" if number in merged.sheet_index else number] = title
    return merged


def _drop_collection(cfg: dict, session_id: str) -> None:
    name = session_collection(cfg, session_id)
    if not name.startswith(SESSION_PREFIX):  # belt and braces: this path only ever deletes session data
        raise ValueError(f"refusing to drop {name}")
    from .retrieval import drop_session_store
    drop_session_store(cfg, session_id)


def drop(cfg: dict, session_id: str) -> bool:
    """Delete a session's collection, spool files, and manifest. Never touches the curated index."""
    root = uploads_root(cfg) / valid_session(session_id)
    existed = root.exists()
    _drop_collection(cfg, session_id)
    with _lock:  # the saved set and manifest first, so a save finishing right now finds nothing to write to
        _document_set_file(cfg, session_id).unlink(missing_ok=True)
        _manifest(cfg, session_id).unlink(missing_ok=True)
    shutil.rmtree(root, ignore_errors=True)
    return existed


def drop_upload(cfg: dict, session_id: str, upload_id: str) -> bool:
    """Discard one upload's spool. The pipeline stops at its next sheet when the file is gone, and
    points already written are removed."""
    if not upload_id.startswith("up-") or "/" in upload_id:
        return False
    d = uploads_root(cfg) / valid_session(session_id) / upload_id
    existed = d.exists()
    shutil.rmtree(d, ignore_errors=True)
    from .retrieval import delete_upload_points
    delete_upload_points(cfg, session_id, upload_id)
    forget_upload(cfg, session_id, upload_id)
    return existed


def forget_upload(cfg: dict, session_id: str, upload_id: str) -> None:
    """Remove an upload from the session record and its saved set, leaving its spool alone."""
    with _lock:
        rec = read(cfg, session_id)
        if rec and upload_id in rec["uploads"]:
            del rec["uploads"][upload_id]
            _write(cfg, session_id, rec)
        parts = _read_parts(cfg, session_id)
        if parts.pop(upload_id, None) is not None:
            _write_parts(cfg, session_id, parts)


def sweep(cfg: dict, now: Optional[float] = None) -> list:
    """Drop every idle, unretained session, and any partial chunked upload left behind, retained
    session or not. Returns the session ids dropped."""
    root = uploads_root(cfg)
    if not root.is_dir():
        return []
    now = time.time() if now is None else now
    ttl = float(settings(cfg)["retain_days"]) * 86400
    uploading = sweep_partials(cfg, now)
    dropped = []
    for entry in list(root.iterdir()):
        if not entry.is_dir() or entry.name in uploading:
            continue
        try:
            rec = read(cfg, entry.name)
        except Exception:  # noqa: BLE001 — a stray directory name must not stop the sweep
            continue
        if rec is None:
            # A spool with no READABLE manifest: a crash during a first upload, or a corrupt session.json. Age it
            # out — but also drop any per-session Qdrant collection. Its name is derived deterministically from
            # the session id (the manifest is not needed to name it), so without this the collection is orphaned
            # in Qdrant forever while only the on-disk spool is removed.
            try:
                if now - entry.stat().st_mtime >= ttl:
                    try:
                        _drop_collection(cfg, entry.name)
                    except Exception:  # noqa: BLE001 — the collection may never have been created; don't block cleanup
                        pass
                    shutil.rmtree(entry, ignore_errors=True)
            except OSError:
                pass
            continue
        if rec.get("retain"):
            continue
        if now - float(rec.get("last_used", now)) < ttl:
            continue
        if any(u.get("state") in ("queued", "running") for u in rec["uploads"].values()):
            continue
        try:
            drop(cfg, entry.name)
            dropped.append(entry.name)
            _log.info("upload session %s dropped: idle past retain_days", entry.name)
        except Exception as e:  # noqa: BLE001 — retried at the next sweep
            _log.error("upload session %s not dropped: %r", entry.name, e)
    return dropped
