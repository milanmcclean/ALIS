"""Upload rules: size cap, type allowlist, naming, and session identity. Stdlib only."""
from __future__ import annotations

import os
import re
from pathlib import Path

SESSION_PREFIX = "alis_session_"
_SESSION_RE = re.compile(r"^[a-z0-9][a-z0-9-]{3,63}$")

DEFAULTS = {
    "max_bytes": 5 * 1024 ** 3,          # one file; document sets run to the low gigabytes
    "disk_reserve_bytes": 20 * 1024 ** 3,  # refuse an upload that would leave less free than this
    "max_pages": 2000,
    "dxf_max_bytes": 1024 ** 3,          # ezdxf loads the whole file into the worker's memory
    "dxf_read_timeout_s": 1800,
    "dxf_max_items": 1000,               # DXF items kept per type, per layout; totals keep counting past it
    "retain_days": 14,                   # idle sessions are dropped after this, unless retained
    "resumable_chunk_bytes": 32 * 1024 ** 2,  # the largest chunk a chunked upload may send
    "resumable_idle_days": 3,            # a partial chunked upload untouched this long is removed
    "stream_idle_timeout_s": 300,        # a request body with no bytes for this long is given up on
    "extract_workers": 0,                # 0 = one per CPU, leaving two free, at most 8
    "extract_stall_timeout_s": 600,      # no sheet finishing for this long stops the read, so the lane moves on
    "text_recheck_timeout_s": 30,        # a low-text sheet's slower second look; past this it goes to OCR
    "ocr_workers": 1,                    # Nemotron-Parse serves one model on one GPU
    "curated_reference_k": 3,            # curated passages added beside the session's own
    "session_min_score": None,           # None = use rag_min_score
    "vllm_guard_endpoint": "http://localhost:8000/v1",
    "vllm_guard_wait_s": 900,            # how long OCR waits for the heavy model to stop
    "vllm_guard_poll_s": 15,
}

# Extension -> kind. Anything else is refused. `reader` says how the pipeline handles the kind.
KINDS = {
    ".pdf": "pdf", ".png": "image", ".jpg": "image", ".jpeg": "image", ".tif": "image", ".tiff": "image",
    ".dxf": "dxf", ".dwg": "dwg",
}


class UploadRejected(Exception):
    """A refused upload. Carries the HTTP status and a message safe to show the user."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def settings(cfg: dict) -> dict:
    return {**DEFAULTS, **(cfg.get("upload") or {})}


def uploads_root(cfg: dict) -> Path:
    configured = (cfg.get("paths") or {}).get("uploads")
    return Path(configured or Path(cfg.get("_project_root") or ".") / "data" / "uploads")


def extract_workers(cfg: dict) -> int:
    n = int(settings(cfg)["extract_workers"])
    return n if n > 0 else max(1, min(8, (os.cpu_count() or 3) - 2))


def valid_session(session_id: str) -> str:
    if not _SESSION_RE.match(session_id or ""):
        raise UploadRejected(400, "invalid session id")
    return session_id


def session_collection(cfg: dict, session_id: str) -> str:
    """The session's own collection. The prefix plus this check is what keeps an upload out of the
    curated index: no code path writes an upload anywhere else."""
    name = SESSION_PREFIX + valid_session(session_id)
    if name == cfg.get("vector_store_collection", "alis_kb"):
        raise UploadRejected(400, "session collection collides with the curated collection")
    return name


def safe_filename(name: str) -> str:
    """Basename only, restricted charset, no leading dots, bounded length, extension kept."""
    base = re.sub(r"[^A-Za-z0-9._ -]", "_", Path(str(name).replace("\\", "/")).name).strip().lstrip(".")
    if not base:
        raise UploadRejected(400, "missing filename")
    stem, ext = os.path.splitext(base)
    return stem[:120] + ext[:10]


def kind_of(filename: str) -> str:
    kind = KINDS.get(os.path.splitext(filename)[1].lower())
    if kind is None:
        raise UploadRejected(415, "unsupported file type: upload a PDF, DWG, DXF, PNG, JPEG, or TIFF")
    return kind


def sniff_ok(ext: str, head: bytes) -> bool:
    """The first bytes must match the claimed type. A renamed file is refused, not guessed at."""
    ext = ext.lower()
    if ext == ".pdf":
        return b"%PDF-" in head[:1024]
    if ext == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if ext in (".tif", ".tiff"):
        return head[:4] in (b"II*\x00", b"MM\x00*")
    if ext == ".dwg":
        return head[:2] == b"AC" and head[2:6].isdigit()
    if ext == ".dxf":
        return head.startswith(b"AutoCAD Binary DXF") or re.match(rb"\s*0\s+SECTION\b", head) is not None \
            or re.match(rb"(\s*999\s[^\n]*\n)+\s*0\s+SECTION\b", head) is not None
    return False
