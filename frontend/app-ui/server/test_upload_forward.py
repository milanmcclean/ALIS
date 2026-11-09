"""BFF forwarding for document uploads: real BFF and a stand-in orchestrator, both on real sockets.

Proves the BFF adds the service token, streams without buffering, refuses cleanly before connecting,
checks the checksum, and turns a conversation with uploads into an orchestrator session. The same for
chunked uploads, and that only the user who opened one can touch it. Also that the checklist mode lists,
runs, and renders within conversation ownership.

Run from the repository root with ./build.sh.
"""
from __future__ import annotations

import hashlib
import json
import os
import resource
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

SERVICE_TOKEN = "service-token-for-this-test"
os.environ["ALIS_ORCH_TOKEN"] = SERVICE_TOKEN


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


ORCH_PORT, BFF_PORT = free_port(), free_port()
os.environ["ALIS_ORCH_URL"] = f"http://127.0.0.1:{ORCH_PORT}"
os.environ["ALIS_UPLOAD_MAX_BYTES"] = str(2 * 1024 ** 3)
os.environ["ALIS_UPLOAD_IDLE_S"] = "3"

import store  # noqa: E402

_TMP_DB = Path(tempfile.mkdtemp(prefix="upload-forward-test-")) / "uiapi.db"
store.DB_PATH = _TMP_DB
store.Store.__init__.__defaults__ = (_TMP_DB,)

import requests  # noqa: E402
import uvicorn  # noqa: E402
from starlette.requests import ClientDisconnect
from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

import main  # noqa: E402

# ---- the stand-in orchestrator -----------------------------------------------------------------
orch = FastAPI()
seen: dict = {"uploads": [], "deleted": [], "jobs": [], "resumable": []}
first_chunk = threading.Event()
behaviour = {"corrupt_ack": False, "status": 202}
checklist_stand_in: dict = {"auth": None, "status": 200}
results: dict = {}  # job id -> a canned result, for the routes that need more than the default answer


@orch.post("/uploads")
async def orch_upload(request: Request, session_id: str, filename: str):
    h = hashlib.sha256()
    n = 0
    max_chunk = 0
    async for chunk in request.stream():
        if chunk:
            first_chunk.set()
        h.update(chunk)
        n += len(chunk)
        max_chunk = max(max_chunk, len(chunk))
    seen["uploads"].append({"session_id": session_id, "filename": filename, "auth": request.headers.get("authorization"),
                            "size": n, "max_chunk": max_chunk, "content_length": request.headers.get("content-length"),
                            "sha_header": request.headers.get("x-upload-sha256")})
    if behaviour["status"] != 202:
        return JSONResponse({"detail": "refused by the orchestrator"}, status_code=behaviour["status"])
    uid = f"up-{len(seen['uploads'])}"
    return JSONResponse({"job_id": f"doc-{uid}", "upload_id": uid, "session_id": session_id, "filename": filename,
                         "kind": "pdf", "size": n, "status": "queued",
                         "sha256": "0" * 64 if behaviour["corrupt_ack"] else h.hexdigest()}, status_code=202)


@orch.delete("/uploads/{upload_id}")
async def orch_discard(upload_id: str, session_id: str, request: Request):
    seen["deleted"].append(("upload", upload_id, session_id, request.headers.get("authorization")))
    return {"discarded": True}


@orch.delete("/sessions/{session_id}")
async def orch_drop(session_id: str, request: Request):
    seen["deleted"].append(("session", session_id, request.headers.get("authorization")))
    return {"dropped": True}


@orch.post("/jobs")
async def orch_jobs(request: Request):
    job = await request.json()
    seen["jobs"].append(job)
    if job["input"]["parameters"].get("checklist_id") == "no_such_checklist":
        return JSONResponse({"detail": "there's no checklist called 'no_such_checklist'"}, status_code=422)
    return JSONResponse({"job_id": job["job_id"]}, status_code=202)


@orch.get("/checklists")
async def orch_checklists(request: Request):
    checklist_stand_in["auth"] = request.headers.get("authorization")
    if checklist_stand_in["status"] != 200:
        return JSONResponse({"detail": "no"}, status_code=checklist_stand_in["status"])
    return {"checklists": [{"checklist_id": "example_review", "title": "An example review", "description": None, "example": True,
                            "version": "1", "requirements": 2, "source": "shipped"}], "errors": checklist_stand_in.get("errors", [])}


@orch.get("/jobs/{job_id}/status")
async def orch_status(job_id: str):
    return {"job_id": job_id, "status": "running", "requires_human_review": False,
            "progress": {"stage": "extracting", "sheets_total": 40, "sheets_done": 3, "sheets_indexed": 3,
                         "sheets": [{"page": 1, "sheet_number": "A0.1", "state": "indexed"}]}}


@orch.get("/jobs/{job_id}/result")
async def orch_result(job_id: str):
    if job_id in results:
        return results[job_id]
    return {"job_id": job_id, "status": "needs_review", "requires_human_review": True, "provenance_summary": "2 sources",
            "result": {"output": {"answer": "25 feet", "sources": ["a", "b"], "citations": [
                {"scope": "session", "filename": "a.pdf", "page": 2, "sheet": "A1.1", "note": "uploaded-document: a.pdf p.2"},
                {"scope": "curated", "filename": "old.pdf", "note": "retrieved-from-kb: old.pdf#chunk0"}]},
                "detail": "ok", "log": []}}


# The stand-in's chunked upload: it records what arrives, and answers what the BFF should pass on.
partials: dict = {}
resumable_refusal: dict = {"op": None, "status": 0}


def _resumable_refused(op: str):
    if resumable_refusal["op"] == op:
        return JSONResponse({"detail": f"refused by the orchestrator: {op}"}, status_code=resumable_refusal["status"])
    return None


@orch.post("/uploads/resumable")
async def orch_resumable_begin(request: Request):
    body = await request.json()
    seen["resumable"].append(("begin", request.headers.get("authorization"), body))
    refused = _resumable_refused("begin")
    if refused:
        return refused
    uid = f"up-r{len(partials)}"
    partials[uid] = {"session_id": body["session_id"], "filename": body["filename"], "total": body["total"], "received": 0}
    return JSONResponse({"upload_id": uid, "session_id": body["session_id"], "filename": body["filename"], "kind": "pdf",
                         "total": body["total"], "received": 0, "chunk_size": 1024 * 1024, "state": "uploading"}, status_code=201)


def _partial_info(uid: str) -> dict:
    p = partials[uid]
    return {"upload_id": uid, "session_id": p["session_id"], "filename": p["filename"], "kind": "pdf", "total": p["total"],
            "received": p["received"], "chunk_size": 1024 * 1024, "state": "uploading"}


@orch.put("/uploads/resumable/{upload_id}")
async def orch_resumable_put(upload_id: str, offset: int, request: Request):
    h, n = hashlib.sha256(), 0
    try:
        async for chunk in request.stream():
            if chunk:
                first_chunk.set()
            h.update(chunk)
            n += len(chunk)
    except ClientDisconnect:
        seen["resumable"].append(("put-dropped", request.headers.get("authorization"), upload_id))
        raise
    seen["resumable"].append(("put", request.headers.get("authorization"), {
        "upload_id": upload_id, "offset": offset, "size": n, "sha256": h.hexdigest(),
        "chunk_sha": request.headers.get("x-chunk-sha256"), "content_length": request.headers.get("content-length")}))
    refused = _resumable_refused("put")
    if refused:
        return refused
    partials[upload_id]["received"] = offset + n
    return {**_partial_info(upload_id), "duplicate": False}


@orch.get("/uploads/resumable/{upload_id}")
async def orch_resumable_status(upload_id: str, request: Request):
    seen["resumable"].append(("status", request.headers.get("authorization"), upload_id))
    return _partial_info(upload_id)


@orch.post("/uploads/resumable/{upload_id}/complete")
async def orch_resumable_complete(upload_id: str, request: Request):
    seen["resumable"].append(("complete", request.headers.get("authorization"), upload_id))
    refused = _resumable_refused("complete")
    if refused:
        return refused
    p = partials[upload_id]
    return JSONResponse({"job_id": f"doc-{upload_id}", "upload_id": upload_id, "session_id": p["session_id"], "filename": p["filename"],
                         "kind": "pdf", "size": p["total"], "sha256": "c" * 64, "collection": "alis_session_x", "status": "queued"},
                        status_code=202)


@orch.delete("/uploads/resumable/{upload_id}")
async def orch_resumable_discard(upload_id: str, request: Request):
    seen["resumable"].append(("discard", request.headers.get("authorization"), upload_id))
    return {"discarded": True}


def serve(app, port):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return server
        except OSError:
            time.sleep(0.05)
    raise SystemExit(f"server on {port} did not start")


serve(orch, ORCH_PORT)
serve(main.app, BFF_PORT)
BASE = f"http://127.0.0.1:{BFF_PORT}"
S = main.store
uid = S.create_user("member@organization", "pw-Member-123!", email="member@organization", display_name="Member", role="member")
other = S.create_user("other@organization", "pw-Other-123!", email="other@organization", display_name="Other", role="member")
TOKEN, OTHER = S.create_session(uid), S.create_session(other)
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PDF = b"%PDF-1.7\n" + os.urandom(200_000)
PASSED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if not cond:
        raise AssertionError(f"FAIL [{name}] {detail}")
    PASSED.append(name)
    print(f"  [PASS] {name}")


def post(data, filename="document.pdf", headers=None, conversation_id=None, auth=AUTH):
    params = {"filename": filename}
    if conversation_id:
        params["conversation_id"] = conversation_id
    return requests.post(f"{BASE}/api/uploads", params=params, data=data, headers={**auth, **(headers or {})}, timeout=60)


print("=== test_upload_forward ===")
check("no session -> 401", post(PDF, auth={}).status_code == 401)
n = len(seen["uploads"])
check("wrong type -> 415", post(b"MZ", filename="tool.exe").status_code == 415)
check("renamed file -> 415", post(b"not a pdf" * 2000, filename="fake.pdf").status_code == 415)
check("empty file -> 400", post(b"").status_code == 400)
check("refusals never reach the orchestrator", len(seen["uploads"]) == n)

r = post(PDF)
ack = r.json()
check("a good upload -> 202 with job and conversation", r.status_code == 202 and ack["job_id"] and ack["conversation_id"], r.text[:200])
up = seen["uploads"][-1]
check("the orchestrator gets the SERVICE token, never the user's", up["auth"] == f"Bearer {SERVICE_TOKEN}", str(up["auth"]))
check("every byte arrives", up["size"] == len(PDF))
check("the conversation is the session", up["session_id"] == ack["conversation_id"])
check("Content-Length is passed through for the mid-stream cap", up["content_length"] == str(len(PDF)))
check("the BFF's checksum matched", ack["sha256"] == hashlib.sha256(PDF).hexdigest())
cid = ack["conversation_id"]
check("a user message records the upload", any("Uploaded document.pdf" in m["content"] for m in S.list_messages(cid)))

# Streaming: the orchestrator must see bytes while the browser is still sending.
first_chunk.clear()
release = threading.Event()
arrived = {}


def slow():
    yield b"%PDF-1.7\n" + b"0" * 20000
    arrived["before_second"] = first_chunk.wait(10)
    release.set()
    yield b"1" * 1000


r = post(slow(), filename="slow.pdf")
check("bytes reach the orchestrator before the client finishes sending", arrived.get("before_second") is True and r.status_code == 202, str(arrived))
check("the client's checksum header passes through", (post(PDF, headers={"X-Upload-SHA256": "a" * 64}), seen["uploads"][-1]["sha_header"])[1] == "a" * 64)

# Memory: a large upload stays on the order of a chunk, because nothing accumulates.
MB = 1024 * 1024
before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def big():
    yield b"%PDF-1.7\n"
    block = b"\0" * MB
    for _ in range(400):
        yield block


r = post(big(), filename="big.pdf")
grew = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before
grew_mb = grew / (MB if sys.platform == "darwin" else 1024)
check("400 MB streams through without buffering", r.status_code == 202 and seen["uploads"][-1]["size"] == 400 * MB + 9
      and grew_mb < 100, f"status {r.status_code}, peak grew {grew_mb:.0f} MB")
print(f"         peak memory grew {grew_mb:.0f} MB, largest chunk {seen['uploads'][-1]['max_chunk']} bytes")

behaviour["corrupt_ack"] = True
r = post(PDF, conversation_id=cid)
check("a checksum mismatch -> 502", r.status_code == 502, r.text)
check("and the bad upload is discarded with the service token",
      seen["deleted"] and seen["deleted"][-1][0] == "upload" and seen["deleted"][-1][3] == f"Bearer {SERVICE_TOKEN}", str(seen["deleted"]))
behaviour["corrupt_ack"] = False

for status, needle in ((413, "refused by"), (404, "redeploy"), (401, "service token")):
    behaviour["status"] = status
    r = post(PDF, filename="again.pdf", conversation_id=cid)
    want = 502 if status == 401 else status
    check(f"an orchestrator {status} surfaces as {want} with a clear message", r.status_code == want and needle in r.text, r.text)
behaviour["status"] = 202

check("another user can't upload into this conversation",
      post(PDF, conversation_id=cid, auth={"Authorization": f"Bearer {OTHER}"}).status_code == 404)

# Progress and the session flow.
check("another user can't read this job's status",
      requests.get(f"{BASE}/api/jobs/{ack['job_id']}/status", headers={"Authorization": f"Bearer {OTHER}"}, timeout=30).status_code == 404)
check("or its result",
      requests.get(f"{BASE}/api/jobs/{ack['job_id']}/result", headers={"Authorization": f"Bearer {OTHER}"}, timeout=30).status_code == 404)
r = requests.get(f"{BASE}/api/jobs/{ack['job_id']}/status", headers=AUTH, timeout=30)
check("per-sheet progress comes through job status", r.json()["progress"]["sheets_indexed"] == 3, r.text[:200])
check("a reopened conversation resumes its active uploads",
      any(u["job_id"] == ack["job_id"] for u in requests.get(f"{BASE}/api/conversations/{cid}", headers=AUTH, timeout=30).json()["active_uploads"]))

r = requests.post(f"{BASE}/api/jobs", headers=AUTH, json={"mode": "document_read", "instruction": "What is the setback?", "conversation_id": cid}, timeout=30)
job = seen["jobs"][-1]
check("a question in an upload conversation carries the session", job["input"]["parameters"].get("session_id") == cid, json.dumps(job)[:300])
check("document_read questions route to grounded Q&A", job["application"] == "general_assist" and job["input"]["parameters"]["mode"] == "knowledge_qa")
r = requests.post(f"{BASE}/api/jobs", headers=AUTH, json={"mode": "research", "instruction": "Compare with past work", "conversation_id": cid}, timeout=30)
check("other modes keep their own routing, with the session", seen["jobs"][-1]["input"]["parameters"] == {"mode": "research", "session_id": cid})
r = requests.post(f"{BASE}/api/jobs", headers=AUTH, json={"mode": "knowledge_qa", "instruction": "Plain question"}, timeout=30)
check("a conversation with no uploads has no session", "session_id" not in seen["jobs"][-1]["input"]["parameters"])

res = requests.get(f"{BASE}/api/jobs/{ack['job_id']}/result", headers=AUTH, timeout=30)
msg = [m for m in S.list_messages(cid) if m["role"] == "assistant"][-1]
check("citations reach the saved message, scopes intact",
      [c["scope"] for c in msg["meta"]["citations"]] == ["session", "curated"], str(msg["meta"].get("citations"))[:200])
check("a saved result clears the active-upload list",
      not any(u["job_id"] == ack["job_id"] for u in requests.get(f"{BASE}/api/conversations/{cid}", headers=AUTH, timeout=30).json()["active_uploads"]))

n = len(seen["deleted"])
check("deleting the conversation -> 200", requests.delete(f"{BASE}/api/conversations/{cid}", headers=AUTH, timeout=30).status_code == 200)
check("and drops its session", seen["deleted"][n:] and seen["deleted"][n] == ("session", cid, f"Bearer {SERVICE_TOKEN}"), str(seen["deleted"][n:]))

ack2 = post(PDF, filename="second.pdf").json()
n = len(seen["deleted"])
requests.post(f"{BASE}/api/conversations/clear", headers=AUTH, timeout=30)
check("clearing recents drops every session", ("session", ack2["conversation_id"], f"Bearer {SERVICE_TOKEN}") in seen["deleted"][n:], str(seen["deleted"][n:]))

# ---- chunked, resumable ------------------------------------------------------------------------
print("--- chunked ---")
OTHER_AUTH = {"Authorization": f"Bearer {OTHER}"}
R = f"{BASE}/api/uploads/resumable"


def begin(filename="large.pdf", total=5000, conversation_id=None, auth=AUTH):
    return requests.post(R, headers=auth, timeout=30, json={"filename": filename, "total": total, "conversation_id": conversation_id})


def put_chunk(upload_id, offset, data, auth=AUTH, chunk_sha="abc"):
    return requests.put(f"{R}/{upload_id}", params={"offset": offset}, data=data, timeout=120,
                        headers={**auth, "X-Chunk-SHA256": chunk_sha})


def orch_calls(op):
    return [c for c in seen["resumable"] if c[0] == op]


n = len(seen["resumable"])
check("no session -> 401 on opening", begin(auth={}).status_code == 401)
check("wrong type -> 415", begin(filename="tool.exe").status_code == 415)
check("over the cap -> 413", begin(total=3 * 1024 ** 3).status_code == 413)
check("another user's conversation -> 404", begin(conversation_id=S.create_conversation(uid, "mine", "document_read"), auth=OTHER_AUTH).status_code == 404)
check("those refusals never reach the orchestrator", len(seen["resumable"]) == n)

r = begin()
opened = r.json()
up_id, conv = opened["upload_id"], opened["conversation_id"]
check("opening -> 201 with an upload id, chunk size, and conversation", r.status_code == 201 and opened["chunk_size"] and conv, r.text[:200])
call = orch_calls("begin")[-1]
check("the orchestrator gets the SERVICE token, never the user's", call[1] == f"Bearer {SERVICE_TOKEN}", str(call[1]))
check("and the conversation id as its session", call[2]["session_id"] == conv and call[2]["total"] == 5000, str(call[2]))
check("an unfinished upload leaves nothing in Recents", S.get_conversation(uid, conv) is None)

for label, fn in (
    ("PUT", lambda a: put_chunk(up_id, 0, b"x", auth=a)),
    ("GET", lambda a: requests.get(f"{R}/{up_id}", headers=a, timeout=30)),
    ("complete", lambda a: requests.post(f"{R}/{up_id}/complete", headers=a, timeout=30)),
    ("DELETE", lambda a: requests.delete(f"{R}/{up_id}", headers=a, timeout=30)),
):
    n = len(seen["resumable"])
    check(f"{label} with no session -> 401", fn({}).status_code == 401)
    check(f"{label} by another user -> 404", fn(OTHER_AUTH).status_code == 404)
    check(f"{label} never reaches the orchestrator for them", len(seen["resumable"]) == n)
n = len(seen["resumable"])
check("an upload id nobody opened -> 404, without asking the orchestrator",
      requests.get(f"{R}/up-unknown", headers=AUTH, timeout=30).status_code == 404 and len(seen["resumable"]) == n)

r = put_chunk(up_id, 0, b"%PDF-1.7\n" + b"0" * 2000)
call = orch_calls("put")[-1]
check("a chunk goes through, with its offset, checksum, and length", r.status_code == 200 and r.json()["received"] == 2009
      and call[2]["offset"] == 0 and call[2]["chunk_sha"] == "abc" and call[2]["content_length"] == "2009" and call[2]["size"] == 2009, str(call[2]))
check("with the SERVICE token", call[1] == f"Bearer {SERVICE_TOKEN}", str(call[1]))
r = requests.get(f"{R}/{up_id}", headers=AUTH, timeout=30)
check("GET passes on bytes received, for resume", r.status_code == 200 and r.json()["received"] == 2009 and r.json()["conversation_id"] == conv, r.text[:200])

first_chunk.clear()
arrived = {}


def slow_chunk():
    yield b"0" * 20000
    arrived["before_second"] = first_chunk.wait(10)
    yield b"1" * 1000


r = put_chunk(up_id, 2009, slow_chunk())
check("a chunk's bytes reach the orchestrator before the client finishes sending", arrived.get("before_second") is True and r.status_code == 200, str(arrived))

before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def big_chunk():
    block = b"\0" * MB
    for _ in range(300):
        yield block


r = put_chunk(up_id, 0, big_chunk())
grew = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before
grew_mb = grew / (MB if sys.platform == "darwin" else 1024)
check("a 300 MB chunk passes through without buffering", r.status_code == 200 and orch_calls("put")[-1][2]["size"] == 300 * MB and grew_mb < 100,
      f"status {r.status_code}, peak grew {grew_mb:.0f} MB")
partials[up_id]["received"] = 5000

for op, status, want, needle in (("put", 409, 409, "refused by"), ("put", 422, 422, "refused by"), ("put", 500, 502, "refused by"),
                                 ("put", 401, 502, "service token"), ("complete", 409, 409, "refused by")):
    resumable_refusal.update(op=op, status=status)
    r = put_chunk(up_id, 0, b"x") if op == "put" else requests.post(f"{R}/{up_id}/complete", headers=AUTH, timeout=30)
    check(f"an orchestrator {status} on {op} surfaces as {want}", r.status_code == want and needle in r.text, f"{r.status_code} {r.text}")
resumable_refusal.update(op="begin", status=404)
r = begin()
check("an orchestrator with no such route says it needs its redeploy", r.status_code == 404 and "redeploy" in r.text, r.text)
resumable_refusal.update(op=None, status=0)
check("a refused complete records nothing", S.get_conversation(uid, conv) is None and not S.upload_recorded(up_id))

live_orch = main.ORCH_URL
main.ORCH_URL = f"http://127.0.0.1:{free_port()}"
r = put_chunk(up_id, 0, b"x")
main.ORCH_URL = live_orch
check("an orchestrator that can't be reached -> 502, which the client retries", r.status_code == 502, f"{r.status_code} {r.text}")

r = requests.post(f"{R}/{up_id}/complete", headers=AUTH, timeout=30)
done = r.json()
check("complete -> 202 with the same fields as POST /api/uploads, and the conversation",
      r.status_code == 202 and done["job_id"] == f"doc-{up_id}" and done["conversation_id"] == conv and done["sha256"] == "c" * 64, r.text[:200])
conversation = S.get_conversation(uid, conv)
check("the conversation now exists, is the user's, and is named for the file", conversation and conversation["title"] == "large.pdf")
check("the upload is recorded", S.upload_recorded(up_id) and S.conversation_has_uploads(conv))
check("a user message records it", [m["content"] for m in S.list_messages(conv)] == ["Uploaded large.pdf"], str(S.list_messages(conv))[:200])
check("the job is recorded, and another user can't read it",
      requests.get(f"{BASE}/api/jobs/{done['job_id']}/status", headers=OTHER_AUTH, timeout=30).status_code == 404
      and requests.get(f"{BASE}/api/jobs/{done['job_id']}/status", headers=AUTH, timeout=30).status_code == 200)
r = requests.post(f"{R}/{up_id}/complete", headers=AUTH, timeout=30)
check("a retried complete gets the same answer and records nothing twice",
      r.status_code == 202 and r.json() == done and len(S.list_messages(conv)) == 1, r.text[:200])
requests.post(f"{BASE}/api/jobs", headers=AUTH, json={"mode": "document_read", "instruction": "Summarize it", "conversation_id": conv}, timeout=30)
check("a question in that conversation carries the session", seen["jobs"][-1]["input"]["parameters"].get("session_id") == conv)

existing = S.create_conversation(uid, "existing", "document_read")
into = begin(conversation_id=existing).json()
check("an upload into an existing conversation uses it as the session", into["conversation_id"] == existing and orch_calls("begin")[-1][2]["session_id"] == existing)
n = len(seen["deleted"])
requests.delete(f"{BASE}/api/conversations/{existing}", headers=AUTH, timeout=30)
check("deleting that conversation drops the partial's session", ("session", existing, f"Bearer {SERVICE_TOKEN}") in seen["deleted"][n:], str(seen["deleted"][n:]))
check("and the upload is gone for the user", requests.get(f"{R}/{into['upload_id']}", headers=AUTH, timeout=30).status_code == 404)

abandoned = begin().json()
r = requests.delete(f"{R}/{abandoned['upload_id']}", headers=AUTH, timeout=30)
call = orch_calls("discard")[-1]
check("DELETE abandons it, with the service token", r.status_code == 200 and call[2] == abandoned["upload_id"] and call[1] == f"Bearer {SERVICE_TOKEN}", str(call))
check("and it's gone", requests.get(f"{R}/{abandoned['upload_id']}", headers=AUTH, timeout=30).status_code == 404)
check("leaving no conversation behind", S.get_conversation(uid, abandoned["conversation_id"]) is None)

in_flight = begin().json()
n = len(seen["deleted"])
requests.post(f"{BASE}/api/conversations/clear", headers=AUTH, timeout=30)
check("clearing Recents drops conversations with uploads", ("session", conv, f"Bearer {SERVICE_TOKEN}") in seen["deleted"][n:], str(seen["deleted"][n:]))
check("but not an upload still arriving, which isn't in Recents yet", not any(d[1] == in_flight["conversation_id"] for d in seen["deleted"][n:]))
check("a partial heading for a new conversation is discarded, so it can't bring one back", ("discard", f"Bearer {SERVICE_TOKEN}", in_flight["upload_id"]) in orch_calls("discard"), str(orch_calls("discard"))[:200])
check("and can't be resumed", requests.get(f"{R}/{in_flight['upload_id']}", headers=AUTH, timeout=30).status_code == 404)

# ---- a client that goes silent, without closing ---------------------------------------------------
print("--- silent client ---")
port = int(BASE.rsplit(":", 1)[1])


def silent_request(request_line, declared, sent):
    s = socket.create_connection(("127.0.0.1", port))
    s.sendall((f"{request_line} HTTP/1.1\r\nHost: t\r\nAuthorization: Bearer {TOKEN}\r\n"
               f"Content-Length: {declared}\r\n\r\n").encode() + sent)
    s.settimeout(15)
    try:
        return s.recv(4096)
    except socket.timeout:
        return b""
    finally:
        s.close()


quiet = begin().json()
answer = silent_request(f"PUT /api/uploads/resumable/{quiet['upload_id']}?offset=0", 1000000, PDF[:1000])
check("a chunk from a silent client is given up on", answer.startswith(b"HTTP/1.1 408"), answer[:60].decode(errors="replace"))
wait_for_drop = time.time() + 5
while not orch_calls("put-dropped") and time.time() < wait_for_drop:
    time.sleep(0.1)
check("and the connection to the orchestrator goes with it", any(c[2] == quiet["upload_id"] for c in orch_calls("put-dropped")), str(orch_calls("put-dropped"))[:160])
requests.delete(f"{R}/{quiet['upload_id']}", headers=AUTH, timeout=30)
answer = silent_request("POST /api/uploads?filename=quiet.pdf", 1000000, PDF[:100])
check("so is a whole-file upload, before it reaches the orchestrator", answer.startswith(b"HTTP/1.1 408"), answer[:60].decode(errors="replace"))

# ---- the checklist mode ------------------------------------------------------------------------
print("--- checklists ---")
check("GET /api/checklists with no session -> 401", requests.get(f"{BASE}/api/checklists", timeout=30).status_code == 401)
r = requests.get(f"{BASE}/api/checklists", headers=AUTH, timeout=30)
check("it proxies the orchestrator's list", r.status_code == 200 and r.json()["checklists"][0]["checklist_id"] == "example_review", r.text[:200])
check("with the SERVICE token, never the user's", checklist_stand_in["auth"] == f"Bearer {SERVICE_TOKEN}", str(checklist_stand_in["auth"]))
checklist_stand_in["errors"] = [{"file": "broken.yaml", "error": "couldn't be read"}]
r = requests.get(f"{BASE}/api/checklists", headers=AUTH, timeout=30).json()
check("a member still gets a list of errors the UI can count", len(r["errors"]) == 1, str(r))
check("without the file or the reason", "broken" not in json.dumps(r) and "read" not in r["errors"][0]["error"], str(r))
ADMIN_TOKEN = S.create_session(S.create_user("admin@organization", "pw-Admin-123!", email="admin@organization", display_name="Admin", role="admin"))
r = requests.get(f"{BASE}/api/checklists", headers={"Authorization": f"Bearer {ADMIN_TOKEN}"}, timeout=30).json()
check("an administrator sees which file failed", r["errors"][0]["file"] == "broken.yaml", str(r))
del checklist_stand_in["errors"]
checklist_stand_in["status"] = 500
r = requests.get(f"{BASE}/api/checklists", headers=AUTH, timeout=30)
check("an orchestrator that can't list them -> a plain 502", r.status_code == 502 and "can't list checklists" in r.text, r.text)
checklist_stand_in["status"] = 200


def post_job(auth=AUTH, **body):
    return requests.post(f"{BASE}/api/jobs", headers=auth, json={"mode": "checklist_draft", "instruction": "Check it", **body}, timeout=30)


docs = post(PDF, filename="set.pdf").json()["conversation_id"]
r = post_job(conversation_id=docs, checklist_id="example_review")
job = seen["jobs"][-1]
check("the checklist mode passes checklist_id and the session", r.status_code == 200 and job["application"] == "checklist_draft"
      and job["input"]["parameters"] == {"checklist_id": "example_review", "session_id": docs}, json.dumps(job)[:300])
post_job(conversation_id=docs, checklist_id="example_review", draft_narrative=True)
check("a requested note passes through", seen["jobs"][-1]["input"]["parameters"].get("draft_narrative") is True)
post_job(conversation_id=docs, checklist_id="example_review", session_id="conv-someone-elses", document_set={"sheets": []})
check("a client can't name a session or send a set of its own", seen["jobs"][-1]["input"]["parameters"] == {"checklist_id": "example_review", "session_id": docs},
      str(seen["jobs"][-1]["input"]["parameters"]))
n = len(seen["jobs"])
r = post_job(auth=OTHER_AUTH, conversation_id=docs, checklist_id="example_review")
check("another user's conversation -> 404, never reaching the orchestrator", r.status_code == 404 and len(seen["jobs"]) == n, r.text)
post_job(mode="research", conversation_id=docs, checklist_id="example_review")
check("another mode doesn't pass it on", "checklist_id" not in seen["jobs"][-1]["input"]["parameters"], str(seen["jobs"][-1]["input"]["parameters"]))
post_job(conversation_id=docs)
check("a typed follow-up there is a question about the documents", seen["jobs"][-1]["application"] == "general_assist"
      and seen["jobs"][-1]["input"]["parameters"] == {"mode": "knowledge_qa", "session_id": docs}, str(seen["jobs"][-1]))
post_job()
check("with no uploads, no session goes with it", seen["jobs"][-1]["application"] == "checklist_draft"
      and seen["jobs"][-1]["input"]["parameters"] == {}, str(seen["jobs"][-1]))
r = post_job(conversation_id=docs, checklist_id="no_such_checklist")
check("an unknown checklist's refusal is relayed as a refusal", r.status_code == 422 and "no_such_checklist" in r.text, f"{r.status_code} {r.text}")

report_job = post_job(conversation_id=docs, checklist_id="example_review").json()["job_id"]
evidence = {"value": 'sheet A0.1 "Cover"', "provenance": {"method": "vector", "confidence": 0.9, "verification": "unverified"}}
scanned = {"value": 'sheet A9.1 "Scan"', "provenance": {"method": "vision", "confidence": 0.7, "verification": "unverified"}}
results[report_job] = {"job_id": report_job, "status": "needs_review", "requires_human_review": True, "provenance_summary": "compliance: checked",
                       "result": {"detail": "compliance report generated", "log": [], "output": {
    "project_id": docs, "authority_id": "example", "generated_at": "2026-01-01T00:00:00Z", "requires_human_review": True,
    "checklist_id": "example_review", "checklist_title": "An example review", "example": True, "sheets_checked": 4,
    "summary": {"satisfied": 2, "missing": 1, "needs_review": 1}, "notes": ["Not read, so not checked: p5 in set.pdf."],
    "narrative": {"value": "A drafted note.", "provenance": {"method": "generated", "confidence": 0.0, "verification": "unverified"}},
    "items": [
        {"requirement_id": "R1", "description": "Cover present", "status": "satisfied", "satisfied_by": [evidence], "confidence": 0.9},
        {"requirement_id": "R2", "description": "Scan present", "status": "satisfied", "satisfied_by": [scanned], "confidence": 0.7},
        {"requirement_id": "R3", "description": "Revision present", "status": "missing", "satisfied_by": [], "confidence": 0.0,
         "reviewer_note": "not found on any sheet: revision id"},
        {"requirement_id": "R4", "description": "Stamp noted", "status": "needs_review", "satisfied_by": [], "confidence": 0.0,
         "reviewer_note": "not found on any sheet: stamp present"}]}}}
requests.get(f"{BASE}/api/jobs/{report_job}/result", headers=AUTH, timeout=30)
msg = [m for m in S.list_messages(docs) if m["role"] == "assistant" and m["meta"].get("job_id") == report_job][-1]
content = msg["content"]
check("a report is saved as readable text, not raw JSON", "{" not in content and '"status"' not in content, content[:300])
check("labelled as an example", content.startswith("An example review (an example checklist)"), content[:100])
check("satisfied, missing, and needs-review items are all there", "Satisfied (2)" in content and "Missing (1)" in content and "Needs review (1)" in content, content)
check("the worst news first", content.index("Missing") < content.index("Needs review") < content.index("Satisfied"), content)
check("with their evidence and reasons", 'Evidence: sheet A0.1 "Cover"' in content and "not found on any sheet: revision id" in content, content)
check("an OCR read is marked as one", 'sheet A9.1 "Scan" (read by OCR)' in content, content)
check("what limits it, and the unverified note, are stated", "p5 in set.pdf" in content and "(unverified" in content and "A drafted note." in content, content)
check("and the saved message carries the review flag", msg["meta"]["requires_human_review"] is True and msg["meta"]["status"] == "needs_review")
results[report_job] = None

plain_job = post_job(conversation_id=docs, checklist_id="example_review").json()["job_id"]
results[plain_job] = {"job_id": plain_job, "status": "needs_review", "requires_human_review": True, "provenance_summary": "checklist not run, so no report",
                      "result": {"detail": "document_set_still_reading", "log": [], "output": {"summary": "The document set is still being read."}}}
requests.get(f"{BASE}/api/jobs/{plain_job}/result", headers=AUTH, timeout=30)
msg = [m for m in S.list_messages(docs) if m["role"] == "assistant" and m["meta"].get("job_id") == plain_job][-1]
check("a run with no report says why, flagged", msg["content"] == "The document set is still being read." and msg["meta"]["requires_human_review"] is True, str(msg)[:200])

print(f"=== test_upload_forward: PASS ({len(PASSED)} checks) ===", flush=True)
os._exit(0)  # the servers are daemon threads; don't wait on them
