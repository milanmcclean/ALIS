"""The BFF side of document upload: stream the body straight to the orchestrator, adding the service token.

Nothing is buffered or written here, so a multi-gigabyte set costs this process one chunk of memory
at a time. The orchestrator is the authority on every rule. These prechecks only give the user
a clean message, because a server that refuses mid-send usually just resets the connection.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
from typing import AsyncIterator, Optional

import httpx
from starlette.requests import ClientDisconnect

log = logging.getLogger("uvicorn.error")

MAX_BYTES = int(os.getenv("ALIS_UPLOAD_MAX_BYTES", str(5 * 1024 ** 3)))
EXTENSIONS = (".pdf", ".dwg", ".dxf", ".png", ".jpg", ".jpeg", ".tif", ".tiff")
_TIMEOUT = httpx.Timeout(connect=4.0, read=600.0, write=600.0, pool=10.0)
_IDLE_S = float(os.environ.get("ALIS_UPLOAD_IDLE_S", "300"))


class Refused(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _sniff_ok(ext: str, head: bytes) -> bool:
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
    return head.startswith(b"AutoCAD Binary DXF") or re.match(rb"(\s*999\s[^\n]*\n)*\s*0\s+SECTION\b", head) is not None


async def idle_limited(stream: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """Pass a request body through, giving up if no bytes arrive for this long. A browser that vanishes
    without closing its connection sends nothing that would wake a read. Giving up here drops the
    connection to the orchestrator too, which frees what it holds for this upload."""
    blocks = stream.__aiter__()
    while True:
        try:
            block = await asyncio.wait_for(blocks.__anext__(), _IDLE_S)
        except StopAsyncIteration:
            return
        except asyncio.TimeoutError:
            raise Refused(408, "No data arrived for too long, so the upload was stopped.") from None
        yield block


class _Body:
    """The request stream, with its already-read first chunk put back."""

    def __init__(self, first: bytes, rest: AsyncIterator[bytes]):
        self.first, self.rest = first, rest
        self.digest, self.size = hashlib.sha256(), 0

    async def __aiter__(self):
        chunk = self.first
        self.first = b""
        if chunk:
            self.digest.update(chunk)
            self.size += len(chunk)
            yield chunk
        async for chunk in self.rest:
            self.digest.update(chunk)
            self.size += len(chunk)
            yield chunk


def check_name_and_size(filename: str, size: Optional[int]) -> str:
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in EXTENSIONS:
        raise Refused(415, "Upload a PDF, DWG, DXF, PNG, JPEG, or TIFF.")
    if size is not None and size > MAX_BYTES:
        raise Refused(413, f"That file is over the {MAX_BYTES // 1024 ** 3} GB limit.")
    return ext


async def precheck(stream: AsyncIterator[bytes], filename: str, content_length: Optional[int]) -> _Body:
    """Refuse what the orchestrator would refuse, before opening a connection to it."""
    ext = check_name_and_size(filename, content_length)
    it = stream.__aiter__()
    first = b""
    try:
        while len(first) < 8192:
            try:
                first += await it.__anext__()
            except StopAsyncIteration:
                break
    except ClientDisconnect:
        raise Refused(400, "The upload was interrupted.") from None
    if not first:
        raise Refused(400, "That file is empty.")
    if not _sniff_ok(ext, first):
        raise Refused(415, "That file's contents don't match its type.")
    return _Body(first, it)


def _auth() -> dict:
    return {"Authorization": f"Bearer {(os.getenv('ALIS_ORCH_TOKEN') or '').strip()}"}


def archive_documents(orch_url: str, q: str) -> Optional[list]:
    """The archive's documents whose names match, or None if the compute node can't say."""
    try:
        resp = httpx.get(f"{orch_url.rstrip('/')}/archive/documents", params={"q": q[:200]}, headers=_auth(), timeout=20.0)
        return resp.json()["documents"] if resp.status_code == 200 else None
    except (httpx.HTTPError, ValueError, KeyError):
        return None


def node_models(orch_url: str) -> Optional[dict]:
    """The compute node's models and memory, or None if it can't say."""
    try:
        resp = httpx.get(f"{orch_url.rstrip('/')}/models", headers=_auth(), timeout=20.0)
        return resp.json() if resp.status_code == 200 else None
    except httpx.HTTPError:
        return None


def _node_model_op(orch_url: str, op: str, name: str, timeout: float) -> tuple[bool, str]:
    """Relay a model load/unload to the node. (accepted, detail). The caller confirms residency
    separately from /models — a node that accepts the request has not necessarily finished."""
    try:
        resp = httpx.post(f"{orch_url.rstrip('/')}/models/{op}", json={"model": name}, headers=_auth(), timeout=timeout)
    except httpx.HTTPError as error:
        return False, f"unreachable: {type(error).__name__}"
    if resp.status_code == 404:
        return False, "unsupported"   # this node has no such endpoint
    if resp.status_code >= 400:
        try:
            detail = str(resp.json().get("detail", resp.text))
        except ValueError:
            detail = resp.text
        return False, (detail or f"HTTP {resp.status_code}")[:200]
    return True, "accepted"


def node_model_load(orch_url: str, name: str) -> tuple[bool, str]:
    return _node_model_op(orch_url, "load", name, timeout=300.0)


def node_model_unload(orch_url: str, name: str) -> tuple[bool, str]:
    return _node_model_op(orch_url, "unload", name, timeout=120.0)


def node_load_model(orch_url: str, model: str) -> dict:
    """Load a model on the compute node. This can take minutes, and the answer says how many."""
    try:
        resp = httpx.post(f"{orch_url.rstrip('/')}/models/load", json={"model": model}, headers=_auth(), timeout=330.0)
    except httpx.HTTPError as e:
        raise Refused(502, f"The compute node couldn't be reached: {type(e).__name__}") from None
    if resp.status_code != 200:
        detail = resp.json().get("detail") if resp.headers.get("content-type", "").startswith("application/json") else None
        raise Refused(409 if resp.status_code == 409 else 502, detail or f"The compute node answered {resp.status_code}.")
    return resp.json()


def node_services(orch_url: str) -> list:
    """The compute node's own services the console may read and restart."""
    try:
        resp = httpx.get(f"{orch_url.rstrip('/')}/ops/services", headers=_auth(), timeout=15.0)
        return resp.json().get("services", []) if resp.status_code == 200 else []
    except httpx.HTTPError:
        return []


def node_logs(orch_url: str, key: str, lines: int) -> dict:
    try:
        resp = httpx.get(f"{orch_url.rstrip('/')}/ops/logs", params={"service": key, "lines": lines}, headers=_auth(), timeout=30.0)
    except httpx.HTTPError as e:
        return {"service": f"node:{key}", "lines": [], "note": f"The compute node couldn't be reached: {type(e).__name__}"}
    if resp.status_code != 200:
        return {"service": f"node:{key}", "lines": [], "note": f"The compute node answered {resp.status_code}."}
    return {**resp.json(), "service": f"node:{key}"}


def node_restart(orch_url: str, key: str) -> dict:
    try:
        resp = httpx.post(f"{orch_url.rstrip('/')}/ops/restart", json={"service": key}, headers=_auth(), timeout=30.0)
    except httpx.HTTPError as e:
        return {"service": f"node:{key}", "ok": False, "detail": f"The compute node couldn't be reached: {type(e).__name__}"}
    if resp.status_code != 200:
        return {"service": f"node:{key}", "ok": False, "detail": f"The compute node answered {resp.status_code}."}
    return {**resp.json(), "service": f"node:{key}"}


def render_source(orch_url: str, data: bytes) -> str:
    """Send an image to the compute node, which keeps it, and return its reference."""
    try:
        resp = httpx.post(f"{orch_url.rstrip('/')}/renders/sources", content=data, headers=_auth(), timeout=120.0)
    except httpx.HTTPError as e:
        raise Refused(502, f"The compute node couldn't be reached: {type(e).__name__}") from None
    if resp.status_code == 404:
        raise Refused(404, "Not Found")
    if resp.status_code in (413, 415):
        raise Refused(resp.status_code, resp.json().get("detail", "That image was refused."))
    if resp.status_code != 201:
        raise Refused(502, f"The compute node answered {resp.status_code}.")
    return resp.json()["ref"]


def render_image(orch_url: str, job_id: str) -> Optional[bytes]:
    try:
        resp = httpx.get(f"{orch_url.rstrip('/')}/renders/{job_id}/image", headers=_auth(), timeout=60.0)
    except httpx.HTTPError as e:
        raise Refused(502, f"The compute node couldn't be reached: {type(e).__name__}") from None
    return resp.content if resp.status_code == 200 else None


def review_file(orch_url: str, job_id: str, session_id: str) -> Optional[bytes]:
    try:
        resp = httpx.get(f"{orch_url.rstrip('/')}/reviews/{job_id}", params={"session_id": session_id}, headers=_auth(), timeout=60.0)
    except httpx.HTTPError as e:
        raise Refused(502, f"The compute node couldn't be reached: {type(e).__name__}") from None
    return resp.content if resp.status_code == 200 else None


def delete_render(orch_url: str, job_id: str) -> None:
    try:
        httpx.delete(f"{orch_url.rstrip('/')}/renders/{job_id}", headers=_auth(), timeout=30.0)
    except httpx.HTTPError as e:
        log.warning("couldn't delete render %s: %s", job_id, type(e).__name__)


async def forward(orch_url: str, body: _Body, *, session_id: str, filename: str,
                  content_length: Optional[str], client_sha256: Optional[str]) -> dict:
    """POST the stream to the orchestrator. Returns its acknowledgement, checked against the bytes sent."""
    headers = {**_auth(), "Content-Type": "application/octet-stream"}
    if content_length:
        headers["Content-Length"] = content_length
    if client_sha256:
        headers["X-Upload-SHA256"] = client_sha256
    base = orch_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.post(f"{base}/uploads", params={"session_id": session_id, "filename": filename},
                                     headers=headers, content=body)
    except ClientDisconnect:
        raise Refused(400, "The upload was interrupted.") from None
    except httpx.TransportError as e:
        log.error("upload to orchestrator failed: %r", e)
        raise Refused(502, "The compute node stopped the upload. Check the file's size and type, then try again.") from None
    if resp.status_code == 401:
        raise Refused(502, "The compute node rejected this server's service token. Tell whoever runs this system.")
    if resp.status_code != 202:
        try:
            detail = resp.json().get("detail") or "The compute node refused the upload."
        except ValueError:
            detail = "The compute node refused the upload."
        # An older orchestrator has no /uploads route until it's redeployed.
        if resp.status_code in (404, 405):
            detail = "The compute node doesn't support uploads yet. It needs its redeploy step."
        raise Refused(resp.status_code if resp.status_code < 500 else 502, str(detail))
    ack = resp.json()
    if ack.get("sha256") != body.digest.hexdigest() or ack.get("size") != body.size:
        log.error("upload %s checksum mismatch between BFF and orchestrator", ack.get("upload_id"))
        await _discard(base, session_id, ack.get("upload_id"))
        raise Refused(502, "The file changed in transit, so it was discarded. Please upload it again.")
    return ack


async def _discard(base: str, session_id: str, upload_id: Optional[str]) -> None:
    if not upload_id:
        return
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            await client.delete(f"{base}/uploads/{upload_id}", params={"session_id": session_id}, headers=_auth())
    except httpx.HTTPError as e:
        log.error("could not discard upload %s: %r", upload_id, e)


# --- chunked, resumable. The orchestrator keeps the bytes and the rules; main.py keeps who owns what. ---

def _unpack(resp: httpx.Response, ok: int) -> dict:
    """The orchestrator's answer, or a Refused. A 5xx becomes a 502, which the browser retries."""
    if resp.status_code == ok:
        return resp.json()
    if resp.status_code == 401:
        raise Refused(502, "The compute node rejected this server's service token. Tell whoever runs this system.")
    try:
        detail = resp.json().get("detail") or "The compute node refused the upload."
    except ValueError:
        detail = "The compute node refused the upload."
    raise Refused(resp.status_code if resp.status_code < 500 else 502, str(detail))


async def _resumable_call(method: str, url: str, ok: int, **kwargs) -> dict:
    headers = {**_auth(), **kwargs.pop("headers", {})}
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.request(method, url, headers=headers, **kwargs)
    except ClientDisconnect:
        raise Refused(400, "The upload was interrupted.") from None
    except httpx.TransportError as e:
        log.error("%s %s failed: %r", method, url, e)
        raise Refused(502, "Lost touch with the compute node during the upload.") from None
    return _unpack(resp, ok)


async def resumable_begin(orch_url: str, *, session_id: str, filename: str, total: int, sha256: Optional[str]) -> dict:
    try:
        return await _resumable_call("POST", f"{orch_url.rstrip('/')}/uploads/resumable", 201, json={
            "session_id": session_id, "filename": filename, "total": total, "sha256": sha256})
    except Refused as e:
        # An older orchestrator has no such route until it's redeployed.
        if e.status in (404, 405):
            raise Refused(e.status, "The compute node doesn't support chunked uploads yet. It needs its redeploy step.") from None
        raise


async def resumable_chunk(orch_url: str, upload_id: str, offset: int, stream: AsyncIterator[bytes], *,
                          content_length: Optional[str], chunk_sha256: Optional[str]) -> dict:
    """Pass one chunk through as it arrives. Nothing is held here, and a client that drops mid-chunk
    drops this connection too, so the orchestrator discards the part it got."""
    headers = {"Content-Type": "application/octet-stream"}
    if content_length:
        headers["Content-Length"] = content_length
    if chunk_sha256:
        headers["X-Chunk-SHA256"] = chunk_sha256
    return await _resumable_call("PUT", f"{orch_url.rstrip('/')}/uploads/resumable/{upload_id}", 200,
                                 params={"offset": offset}, headers=headers, content=stream)


async def resumable_status(orch_url: str, upload_id: str) -> dict:
    return await _resumable_call("GET", f"{orch_url.rstrip('/')}/uploads/resumable/{upload_id}", 200)


async def resumable_complete(orch_url: str, upload_id: str) -> dict:
    return await _resumable_call("POST", f"{orch_url.rstrip('/')}/uploads/resumable/{upload_id}/complete", 202)


async def resumable_discard(orch_url: str, upload_id: str) -> dict:
    return await _resumable_call("DELETE", f"{orch_url.rstrip('/')}/uploads/resumable/{upload_id}", 200)


def discard_resumable(orch_url: str, upload_id: str) -> None:
    """Best effort. The orchestrator's idle sweep removes a partial upload later if this call fails."""
    try:
        httpx.delete(f"{orch_url.rstrip('/')}/uploads/resumable/{upload_id}", headers=_auth(), timeout=10.0)
    except httpx.HTTPError as e:
        log.warning("could not discard partial upload %s: %r", upload_id, e)


def drop_session(orch_url: str, session_id: str) -> None:
    """Best effort. The orchestrator's idle sweep removes the session later if this call fails."""
    try:
        httpx.delete(f"{orch_url.rstrip('/')}/sessions/{session_id}", headers=_auth(), timeout=10.0)
    except httpx.HTTPError as e:
        log.warning("could not drop upload session %s: %r", session_id, e)
