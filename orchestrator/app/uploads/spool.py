"""Stream an upload to disk: no buffering, a running checksum, and the size cap enforced mid-stream.

Two ways in. spool_stream takes one POST carrying the whole file. The chunked functions below take
a file in pieces, keeping their state in a manifest beside the .part file so a restart loses nothing.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterable, AsyncIterator, Optional

from .policy import (UploadRejected, kind_of, safe_filename, session_collection, settings, sniff_ok, uploads_root,
                     valid_session)

_SNIFF_BYTES = 8192
_READ_BYTES = 1024 * 1024
_MANIFEST = "resumable.json"
_UPLOAD_ID_RE = re.compile(r"^up-[0-9a-f]{16}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


async def idle_limited(stream: AsyncIterable[bytes], seconds: float) -> AsyncIterator[bytes]:
    """Pass a request body through, giving up if no bytes arrive for this long. A client that vanishes
    without closing its connection sends nothing that would wake a read, and a newer attempt can't either."""
    blocks = stream.__aiter__()
    while True:
        try:
            block = await asyncio.wait_for(blocks.__anext__(), seconds)
        except StopAsyncIteration:
            return
        except asyncio.TimeoutError:
            raise UploadRejected(408, "no data arrived for too long, so the upload was stopped") from None
        yield block


@dataclass
class Spooled:
    upload_id: str
    session_id: str
    filename: str
    kind: str
    path: Path
    size: int
    sha256: str


def _admit(cfg: dict, session_id: str, filename: str, size: Optional[int]) -> tuple[str, str, Path]:
    """The rules every new upload passes, streamed or chunked."""
    limits = settings(cfg)
    max_bytes = int(limits["max_bytes"])
    valid_session(session_id)
    name = safe_filename(filename)
    kind = kind_of(name)
    if size is not None and size > max_bytes:
        raise UploadRejected(413, f"file is larger than the {max_bytes} byte limit")
    root = uploads_root(cfg)
    root.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(root).free - (size or 0) < int(limits["disk_reserve_bytes"]):
        raise UploadRejected(507, "not enough free disk space on the compute node for this upload")
    return name, kind, root


async def spool_stream(cfg: dict, stream: AsyncIterable[bytes], *, session_id: str, filename: str,
                       content_length: Optional[int] = None, expected_sha256: Optional[str] = None) -> Spooled:
    """Write the body to <uploads>/<session>/<upload>/<name>. Nothing partial survives a refusal."""
    max_bytes = int(settings(cfg)["max_bytes"])
    name, kind, root = _admit(cfg, session_id, filename, content_length)

    upload_id = f"up-{uuid.uuid4().hex[:16]}"
    dest_dir = root / session_id / upload_id
    dest_dir.mkdir(parents=True)
    part = dest_dir / (name + ".part")
    digest = hashlib.sha256()
    size = 0
    head = b""
    sniffed = False
    try:
        with open(part, "wb", buffering=1024 * 1024) as out:
            async for chunk in stream:
                if not chunk:
                    continue
                size += len(chunk)
                if size > max_bytes:
                    raise UploadRejected(413, f"file is larger than the {max_bytes} byte limit")
                if not sniffed:
                    head += chunk[:_SNIFF_BYTES - len(head)]
                    if len(head) >= _SNIFF_BYTES:
                        _check_head(name, head)
                        sniffed = True
                digest.update(chunk)
                out.write(chunk)
        if size == 0:
            raise UploadRejected(400, "empty upload")
        if not sniffed:
            _check_head(name, head)
        if content_length is not None and size != content_length:
            raise UploadRejected(400, f"upload ended early: got {size} of {content_length} bytes")
        sha = digest.hexdigest()
        if expected_sha256 and expected_sha256.strip().lower() != sha:
            raise UploadRejected(422, "checksum mismatch: the file changed in transit, so it was discarded")
        final = dest_dir / name
        os.replace(part, final)
    except BaseException:
        shutil.rmtree(dest_dir, ignore_errors=True)
        raise
    return Spooled(upload_id, session_id, name, kind, final, size, sha)


def _check_head(name: str, head: bytes) -> None:
    if not sniff_ok(os.path.splitext(name)[1], head):
        raise UploadRejected(415, "the file's contents don't match its type")


def resolve_upload_path(path, cfg: dict) -> Path:
    """Confine a spool path to the uploads root (symlink-proof), the way source_guard confines
    organization sources to source_root. document_ingest reads only what this returns."""
    root = Path(os.path.realpath(uploads_root(cfg)))
    real = Path(os.path.realpath(str(path)))
    try:
        real.relative_to(root)
    except ValueError:
        raise UploadRejected(400, "path is outside the uploads area") from None
    if not real.is_file():
        raise UploadRejected(404, "uploaded file not found")
    return real


# --- chunked, resumable ---------------------------------------------------------------------------
# Bytes count as received only once a chunk has passed its checksum, reached the disk, and been
# recorded in the manifest. A chunk cut off partway leaves bytes past `received`, which the next
# writer truncates, so a dropped connection costs at most the chunk it was carrying.

class _Slot:
    """In-process state for one upload: the orchestrator runs as a single process."""

    def __init__(self) -> None:
        self.generation = 0  # the newest writer wins: a retry can arrive before the old socket has died
        self.lock = asyncio.Lock()


_slots: dict[str, _Slot] = {}


def _slot(upload_id: str) -> _Slot:
    return _slots.setdefault(upload_id, _Slot())


def resumable_lock(cfg: dict, upload_id: str) -> asyncio.Lock:
    """Held across completion, so a retried complete waits for the first and gets its answer."""
    _locate(cfg, upload_id)
    return _slot(upload_id).lock


def _part(d: Path, m: dict) -> Path:
    return d / (m["filename"] + ".part")


def _save(d: Path, m: dict) -> None:
    m["updated_at"] = time.time()
    tmp = d / (_MANIFEST + ".tmp")
    with open(tmp, "w") as f:
        json.dump(m, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, d / _MANIFEST)


def _locate(cfg: dict, upload_id: str) -> Path:
    gone = UploadRejected(404, "no such upload")
    root = uploads_root(cfg)
    if not _UPLOAD_ID_RE.match(upload_id or "") or not root.is_dir():
        raise gone
    for session in root.iterdir():
        manifest = session / upload_id / _MANIFEST
        if manifest.is_file():
            resolve_upload_path(manifest, cfg)
            return manifest.parent
    raise gone


def _read_manifest(d: Path) -> dict:
    try:
        return json.loads((d / _MANIFEST).read_text())
    except (OSError, ValueError):
        raise UploadRejected(404, "no such upload") from None


def _load(d: Path) -> dict:
    """The manifest, squared with what's on disk after any crash."""
    m = _read_manifest(d)
    if m["state"] == "uploading":
        part, final = _part(d, m), d / m["filename"]
        if not part.exists() and final.exists():  # a crash between the rename and the manifest update
            os.replace(final, part)
        m["received"] = min(m["received"], part.stat().st_size if part.exists() else 0)
    return m


def _public(m: dict) -> dict:
    return {k: m[k] for k in ("upload_id", "session_id", "filename", "kind", "total", "received", "chunk_size", "state")}


def begin_resumable(cfg: dict, *, session_id: str, filename: str, total: int, expected_sha256: Optional[str] = None) -> dict:
    """Open a chunked upload under the same type, size, session, and disk rules as a streamed one."""
    name, kind, root = _admit(cfg, session_id, filename, total)
    session_collection(cfg, session_id)
    if total <= 0:
        raise UploadRejected(400, "empty upload")
    expected = (expected_sha256 or "").strip().lower() or None
    if expected and not _SHA256_RE.match(expected):
        raise UploadRejected(400, "expected sha256 is not a SHA-256 hex digest")
    upload_id = f"up-{uuid.uuid4().hex[:16]}"
    d = root / session_id / upload_id
    d.mkdir(parents=True)
    m = {"upload_id": upload_id, "session_id": session_id, "filename": name, "kind": kind, "total": total, "received": 0,
         "chunk_size": int(settings(cfg)["resumable_chunk_bytes"]), "expected_sha256": expected, "state": "uploading",
         "created_at": time.time()}
    _part(d, m).touch()
    _save(d, m)
    return _public(m)


def resumable_status(cfg: dict, upload_id: str) -> dict:
    return _public(_load(_locate(cfg, upload_id)))


async def _drain(stream: AsyncIterable[bytes], limit: int) -> tuple[str, int]:
    """Read a body we won't write, so a refused client gets a status rather than a reset. Returns its
    checksum and length. A body past the limit is cut off."""
    digest, size = hashlib.sha256(), 0
    async for chunk in stream:
        size += len(chunk)
        if size > limit:
            raise UploadRejected(413, f"a chunk may not be larger than {limit} bytes")
        digest.update(chunk)
    return digest.hexdigest(), size


def _range_sha256(path: Path, start: int, length: int) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        f.seek(start)
        while length > 0:
            block = f.read(min(_READ_BYTES, length))
            if not block:
                break
            digest.update(block)
            length -= len(block)
    return digest.hexdigest()


async def write_chunk(cfg: dict, upload_id: str, offset: int, stream: AsyncIterable[bytes], *,
                      chunk_sha256: Optional[str], content_length: Optional[int] = None) -> dict:
    """Stream one chunk to its offset. Only the next offset is written. A re-send of received bytes
    is checked against the disk and answered without writing, and anything else is refused."""
    d = _locate(cfg, upload_id)
    m = _load(d)
    want = (chunk_sha256 or "").strip().lower()
    limit = m["chunk_size"]
    if content_length is not None and content_length > limit:
        raise UploadRejected(413, f"a chunk may not be larger than {limit} bytes")
    if m["state"] != "uploading":
        await _drain(stream, limit)
        raise UploadRejected(409, "this upload is already complete")
    if not _SHA256_RE.match(want):
        await _drain(stream, limit)
        raise UploadRejected(400, "X-Chunk-SHA256 must be the chunk's SHA-256 hex digest")
    received = m["received"]
    if offset > received:
        await _drain(stream, limit)
        raise UploadRejected(409, f"out of order: expected offset {received}, got {offset}")
    if offset < received:
        return await _resent(d, m, offset, stream, want)

    # Past here the bytes go to disk. Nothing awaits between the load above and taking the generation.
    slot = _slot(upload_id)
    slot.generation += 1
    generation = slot.generation
    room = min(limit, m["total"] - received)
    if shutil.disk_usage(d).free - (m["total"] - received) < int(settings(cfg)["disk_reserve_bytes"]):
        await _drain(stream, limit)
        raise UploadRejected(507, "not enough free disk space on the compute node for this upload")
    part = _part(d, m)
    digest, size = hashlib.sha256(), 0
    # Unbuffered on purpose: a superseded writer must have nothing left to flush over its successor.
    fd = os.open(part, os.O_WRONLY | os.O_CREAT, 0o666)
    try:
        os.ftruncate(fd, received)
        async for chunk in stream:
            if not chunk:
                continue
            if slot.generation != generation:
                raise UploadRejected(409, "superseded by a newer attempt at this offset")
            size += len(chunk)
            if size > room:
                os.ftruncate(fd, received)
                raise UploadRejected(413, f"chunk runs past the file's {m['total']} bytes or the {limit} byte chunk limit")
            digest.update(chunk)
            view = memoryview(chunk)
            position = received + size - len(chunk)
            while view:  # pwrite may take only part of a block
                written = os.pwrite(fd, view, position)
                view, position = view[written:], position + written
        if size == 0 or (content_length is not None and size != content_length):
            raise UploadRejected(400, f"chunk ended early: got {size} bytes")
        if digest.hexdigest() != want:
            raise UploadRejected(422, "chunk checksum mismatch: it changed in transit, so it wasn't kept")
        await asyncio.to_thread(os.fsync, fd)
    finally:
        os.close(fd)
    if slot.generation != generation:
        raise UploadRejected(409, "superseded by a newer attempt at this offset")
    m["received"] = received + size
    if received < _SNIFF_BYTES <= m["received"]:  # no point taking the rest of a file of the wrong type
        _check_or_discard(d, m, upload_id)
    try:
        _save(d, m)
    except FileNotFoundError:  # its session was dropped while this chunk was arriving
        raise UploadRejected(404, "no such upload") from None
    return {**_public(m), "duplicate": False}


async def _resent(d: Path, m: dict, offset: int, stream: AsyncIterable[bytes], want: str) -> dict:
    """The answer to a chunk may have been lost. Same bytes: say so and move on. Otherwise refuse."""
    got, size = await _drain(stream, m["chunk_size"])
    if got != want:
        raise UploadRejected(422, "chunk checksum mismatch: it changed in transit, so it wasn't kept")
    if size == 0 or offset + size > m["received"]:
        raise UploadRejected(409, f"overlap: bytes up to {m['received']} are already received")
    if await asyncio.to_thread(_range_sha256, _part(d, m), offset, size) != want:
        raise UploadRejected(409, "this chunk differs from the bytes already received at that offset")
    return {**_public(m), "duplicate": True}


def _read_head(path: Path) -> bytes:
    with open(path, "rb") as f:
        return f.read(_SNIFF_BYTES)


def _check_or_discard(d: Path, m: dict, upload_id: str) -> None:
    try:
        _check_head(m["filename"], _read_head(_part(d, m)))
    except UploadRejected:
        _forget(d, upload_id)
        raise


def _forget(d: Path, upload_id: str) -> None:
    slot = _slots.pop(upload_id, None)
    if slot:
        slot.generation += 1  # a writer still running stops at its next block
    shutil.rmtree(d, ignore_errors=True)


def resumable_ack(cfg: dict, upload_id: str) -> Optional[dict]:
    """The acknowledgement already given, if this upload was completed before."""
    return _load(_locate(cfg, upload_id)).get("ack")


async def finish_resumable(cfg: dict, upload_id: str) -> Spooled:
    """Check the whole file and move it into place. Bytes missing is refused and can still be sent.
    The wrong type or a whole-file checksum mismatch can't be repaired, so those discard it. The caller
    must not yield to the event loop between this returning and the manifest recording the outcome:
    until then _load would read the moved file as a crash, and move it back."""
    d = _locate(cfg, upload_id)
    m = _load(d)
    part = _part(d, m)
    if m["received"] != m["total"] or part.stat().st_size < m["total"]:
        raise UploadRejected(409, f"upload incomplete: have {m['received']} of {m['total']} bytes")
    _slot(upload_id).generation += 1
    os.truncate(part, m["total"])
    _check_or_discard(d, m, upload_id)
    sha = await asyncio.to_thread(_range_sha256, resolve_upload_path(part, cfg), 0, m["total"])
    if m["expected_sha256"] and m["expected_sha256"] != sha:
        _forget(d, upload_id)
        raise UploadRejected(422, "checksum mismatch: the file changed in transit, so it was discarded")
    final = d / m["filename"]
    os.replace(part, final)
    return Spooled(upload_id, m["session_id"], m["filename"], m["kind"], final, m["total"], sha)


def mark_resumable_complete(cfg: dict, upload_id: str, ack: dict) -> None:
    d = _locate(cfg, upload_id)
    m = _read_manifest(d)
    m["state"], m["ack"] = "complete", ack
    _save(d, m)
    _slots.pop(upload_id, None)


def reopen_resumable(cfg: dict, upload_id: str) -> None:
    """The file was checked but couldn't be queued: put it back, so complete can simply be retried."""
    _load(_locate(cfg, upload_id))


def abandon_resumable(cfg: dict, upload_id: str) -> Optional[dict]:
    """Remove a partial upload. Returns its manifest, or None if there was nothing to remove."""
    try:
        d = _locate(cfg, upload_id)
        m = _load(d)
    except UploadRejected:
        return None
    if m["state"] == "uploading":
        _forget(d, upload_id)
    return m


def sweep_partials(cfg: dict, now: Optional[float] = None) -> set[str]:
    """Remove chunked uploads untouched for resumable_idle_days. Returns the sessions that still have
    a live partial, which the session sweep must leave alone."""
    root = uploads_root(cfg)
    now = time.time() if now is None else now
    ttl = float(settings(cfg)["resumable_idle_days"]) * 86400
    live: set[str] = set()
    for manifest in root.glob(f"*/up-*/{_MANIFEST}"):
        try:
            m = json.loads(manifest.read_text())
            if m["state"] == "complete":
                continue
            last = float(m["updated_at"])
        except (OSError, ValueError, KeyError, TypeError):
            try:
                last = manifest.stat().st_mtime
            except OSError:
                continue
        session = manifest.parent.parent
        if now - last < ttl:
            live.add(session.name)
            continue
        _forget(manifest.parent, manifest.parent.name)
        try:
            session.rmdir()  # succeeds only if that was the last thing in it
        except OSError:
            pass
    return live
