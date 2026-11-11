#!/usr/bin/env python
"""test_uploads.py — the live document upload core, through a real server over a real socket.

Runs the REAL app under uvicorn with a throwaway config: stub vector store, hash embeddings, in-memory
queue, stub vision. No live services, and nothing reaches any real index.

PASS criteria:
  1. Every upload route refuses a missing token, and /jobs refuses document_ingest outright.
  2. Bad type, renamed file, oversize, checksum mismatch, and bad session are refused, with nothing left behind.
  3. The body is streamed: it reaches disk while the client is still sending.
  4. The job id returns immediately, and per-sheet progress is visible through the job-status route.
  5. PDF, DXF, DWG, and image each take their honest path. Unread is reported, never invented.
  6. An upload writes only to its session collection. The curated store is never written.
  7. A query grounds on the session first, with citations that separate session from curated.
  8. An answer during ingest says it was partial. Retain, sweep, and drop follow the policy.
  9. The vLLM guard holds OCR, then defers it honestly.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from make_sample_document import make as make_document  # noqa: E402

PORT = 8298
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = secrets.token_urlsafe(32)
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SID = "conv-testsession01"
PASS = True


def check(label, ok, detail=""):
    global PASS
    PASS = PASS and bool(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f": {detail}" if detail else ""))


def upload(data, name, sid=SID, headers=None):
    return requests.post(f"{BASE}/uploads", params={"session_id": sid, "filename": name}, data=data,
                         headers={**AUTH, **(headers or {})}, timeout=60)


def refused_status(data, name):
    """A server that refuses early closes the connection, so a client still sending may see a reset
    instead of the status. Returns the status, or "closed". The spool check below is the real proof."""
    try:
        return upload(data, name).status_code
    except requests.exceptions.RequestException:
        return "closed"


def wait_done(job_id, timeout=120):
    seen, end = [], time.time() + timeout
    while time.time() < end:
        s = requests.get(f"{BASE}/jobs/{job_id}/status", headers=AUTH, timeout=10).json()
        seen.append(s)
        if s["status"] in ("completed", "needs_review", "failed"):
            return s, seen
        time.sleep(0.05)
    return s, seen


print("=== test_uploads ===")
tmp = Path(tempfile.mkdtemp(prefix="alis-upload-test-"))
spool = tmp / "spool"
env_name = f"uploadtest{os.getpid()}"
cfg_path = ROOT / "config" / f"config.{env_name}.yaml"
cfg_path.write_text(f"""environment: {env_name}
source_root: "{tmp}"
model_endpoint: "http://127.0.0.1:9/v1"
startup_ready_timeout_s: 0   # a throwaway environment never waits on this dead model endpoint
model_name: "none"
embedding_backend: "hash"
embedding_dim: 768
vector_store_backend: "stub"
vision_backend: "stub"
queue_backend: "memory"
rag_min_score: 0.05
secrets_path: "{tmp}/none.env"
paths:
  uploads: "{spool}"
  logs: "{tmp}/logs"
service_auth:
  auth_fail_max: 50
  auth_fail_window_s: 60
  job_submit_max: 500
  job_submit_window_s: 60
  read_max: 100000
  read_window_s: 60
  health_max: 60
  health_window_s: 60
upload:
  max_bytes: 3000000
  disk_reserve_bytes: 0
  extract_workers: 2
  vllm_guard_endpoint: ""
""")
env = {**os.environ, "ALIS_CONFIG": env_name, "PYTHONPATH": str(ROOT), "ALIS_ORCH_TOKEN": TOKEN}
env.pop("ALIS_DEBUG", None)
server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.server.main:app", "--host", "127.0.0.1",
                           "--port", str(PORT), "--log-level", "warning"], cwd=ROOT, env=env,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
try:
    for _ in range(80):
        try:
            requests.get(f"{BASE}/health", headers=AUTH, timeout=2)
            break
        except Exception:
            time.sleep(0.25)
    else:
        raise SystemExit("server did not start: " + server.stderr.read().decode()[-800:])

    sample = tmp / "sample.pdf"
    make_document(sample)
    pdf = sample.read_bytes()

    print("[1] the boundary")
    check("POST /uploads without a token -> 401",
          requests.post(f"{BASE}/uploads", params={"session_id": SID, "filename": "a.pdf"}, data=b"%PDF-1.7").status_code == 401)
    for path in ("/uploads/limits", f"/sessions/{SID}"):
        check(f"GET {path} without a token -> 401", requests.get(BASE + path).status_code == 401)
    now = "2026-01-01T00:00:00Z"
    r = requests.post(f"{BASE}/jobs", headers=AUTH, json={"job_id": "x", "application": "document_ingest", "model_tier": "vision",
                      "input": {"files": ["/etc/passwd"]}, "created_at": now, "updated_at": now})
    check("POST /jobs cannot create a document_ingest job", r.status_code == 400, str(r.status_code))

    print("[2] refusals leave nothing behind")
    def spool_files():
        return [p for p in spool.rglob("*") if p.is_file() and p.name != "session.json"] if spool.exists() else []
    check("unsupported type -> 415", upload(b"MZ" + b"0" * 100, "tool.exe").status_code == 415)
    check("renamed file -> 415", upload(b"not a pdf at all" * 100, "fake.pdf").status_code == 415)
    code = refused_status(b"%PDF-1.7" + b"0" * 3000001, "big.pdf")
    check("oversize by Content-Length -> refused", code in (413, "closed"), str(code))

    def endless():
        yield b"%PDF-1.7\n"
        for _ in range(40):
            yield b"0" * 100000
    code = refused_status(endless(), "big2.pdf")
    check("oversize mid-stream, with no Content-Length -> refused", code in (413, "closed"), str(code))
    check("checksum mismatch -> 422", upload(pdf, "bad.pdf", headers={"X-Upload-SHA256": "0" * 64}).status_code == 422)
    check("invalid session -> 400", upload(pdf, "a.pdf", sid="../../etc").status_code == 400)
    check("no spool files remain after refusals", spool_files() == [], str(spool_files()))

    print("[3] the body is streamed to disk while the client sends")
    observed = {}
    release = threading.Event()

    def slow():
        yield pdf[:9000]
        release.wait(10)
        yield pdf[9000:]
    def sender():
        observed["resp"] = requests.post(f"{BASE}/uploads", params={"session_id": "conv-streamtest1", "filename": "slow.pdf"},
                                         data=slow(), headers=AUTH, timeout=60)
    t = threading.Thread(target=sender)
    t.start()
    end = time.time() + 8
    while time.time() < end and not list((spool / "conv-streamtest1").rglob("*.part")) if (spool).exists() else False:
        time.sleep(0.05)
    parts = list((spool / "conv-streamtest1").rglob("*.part"))
    check("a .part file exists before the client finishes sending", bool(parts))
    release.set()
    t.join()
    check("the finished upload is accepted", observed["resp"].status_code == 202, str(observed["resp"].status_code))
    check("no .part file remains", not list(spool.rglob("*.part")))

    print("[4] job id immediately, then per-sheet progress")
    t0 = time.time()
    r = upload(pdf, "sample.pdf", headers={"X-Upload-SHA256": hashlib.sha256(pdf).hexdigest()})
    ack = r.json()
    check("202 with a job id", r.status_code == 202 and ack["job_id"].startswith("doc-"), str(ack)[:120])
    check("the response came back without waiting for processing", time.time() - t0 < 5, f"{time.time() - t0:.2f}s")
    check("orchestrator checksum matches the file", ack["sha256"] == hashlib.sha256(pdf).hexdigest())
    final, seen = wait_done(ack["job_id"])
    done_counts = sorted({s.get("progress", {}).get("sheets_done", 0) for s in seen})
    check("progress advanced sheet by sheet", len(done_counts) >= 2, str(done_counts))
    check("the status route carries the sheet list", len(final["progress"]["sheets"]) == 5)
    p = final["progress"]
    check("first-sheet time is recorded", p["first_sheet_seconds"] is not None, str(p["first_sheet_seconds"]))
    check("4 text sheets indexed", p["sheets_indexed"] == 4, str(p["sheets_indexed"]))
    blind = [s for s in p["sheets"] if s["method"] == "none"]
    check("the raster sheet is reported unread by the stub, not invented", len(blind) == 1 and blind[0]["state"] == "unread",
          str(blind)[:160])
    check("an unread sheet sends the job to review", final["status"] == "needs_review", final["status"])
    res = requests.get(f"{BASE}/jobs/{ack['job_id']}/result", headers=AUTH).json()
    out = res["result"]["output"]
    check("summary states what was and wasn't read", "Read 4 of 5" in out["summary"], out["summary"])
    site = next(s for s in out["document_set"]["sheets"] if s["sheet_number"] == "A1.1")
    check("extracted values carry provenance", site["callouts"] and site["callouts"][0]["value"]["provenance"]["method"] == "vector")
    check("the file sits in the session's spool", (spool / SID / ack["upload_id"] / "sample.pdf").is_file())

    print("[5] the other file types")
    import ezdxf
    dxf_doc = ezdxf.new()
    dxf_doc.modelspace().add_text("EGRESS WINDOW SCHEDULE TYPE W1", dxfattribs={"height": 1})
    dxf_path = tmp / "detail.dxf"
    dxf_doc.saveas(dxf_path)
    final, _ = wait_done(upload(dxf_path.read_bytes(), "detail.dxf").json()["job_id"])
    check("DXF text entities are indexed", final["progress"]["sheets_indexed"] >= 1 and final["progress"]["sheets"][0]["method"] == "dxf_text",
          str(final["progress"]["sheets"])[:160])
    final, _ = wait_done(upload(b"AC1032" + os.urandom(4000), "model.dwg").json()["job_id"])
    row = final["progress"]["sheets"][0]
    check("DWG is stored and reported unread, never guessed", final["status"] == "needs_review" and row["state"] == "unread"
          and "DWG" in (row["note"] or ""), row["note"])
    import fitz
    img_doc = fitz.open()
    pg = img_doc.new_page(width=300, height=200)
    pg.insert_text((20, 50), "scan", fontsize=20)
    png = pg.get_pixmap().tobytes("png")
    img_doc.close()
    final, _ = wait_done(upload(png, "scan.png").json()["job_id"])
    check("an image routes to OCR: the stub declines, and that is reported", final["progress"]["sheets"][0]["state"] == "unread")

    print("[6, 7] isolation and grounding, in process")
    # A separate process from the server, so its stub stores are its own: this drives the same code.
    code = r"""
import json, sys, tempfile, os
from datetime import datetime, timezone
from pathlib import Path
from config.loader import load_config
from training.rag.ingestion import StubVectorStore, chunk_document, embed_chunks
from app.uploads import policy, sessions
from app.uploads.pipeline import UploadPipeline
from app.uploads.retrieval import make_session_retriever, session_embed_fn, session_store
from app.uploads.spool import resolve_upload_path
from app.agents.core.researcher import Passage
from training.rag.retrieval import QdrantRetriever
from schemas.common import ModelTier
from schemas.jobs import ApplicationType, Job, JobInput
from app.agents.tasks.base import citations

cfg = load_config()
embed = session_embed_fn(cfg)
curated_store = StubVectorStore()
curated_store.upsert(embed_chunks(chunk_document(
    "A past project retaining wall detail with reinforced masonry from the organization archive.",
    source="Organization/past.pdf", doc_type="pdf", ingest_run="t",
    extra_provenance={"source_relpath": "Organization/past.pdf", "source_filename": "past.pdf", "source_page": 2}), embed))
before = curated_store.count()
curated = QdrantRetriever(store=curated_store, embed_fn=embed, min_score=0.05)

sid = "conv-inprocess0001"
d = policy.uploads_root(cfg) / sid / "up-inprocess"
d.mkdir(parents=True, exist_ok=True)
src = Path(sys.argv[1]); f = d / "sample.pdf"; f.write_bytes(src.read_bytes())
now = datetime.now(timezone.utc)
job = Job(job_id="doc-x", application=ApplicationType.document_ingest, model_tier=ModelTier.vision, created_at=now, updated_at=now,
          input=JobInput(files=[str(f)], parameters={"session_id": sid, "upload_id": "up-inprocess", "filename": "sample.pdf", "kind": "pdf", "sha256": "abc"}))
class Sp: pass
sp = Sp(); sp.session_id = sid; sp.upload_id = "up-inprocess"; sp.filename = "sample.pdf"; sp.kind = "pdf"; sp.size = 1; sp.sha256 = "abc"
sessions.add_upload(cfg, sp, job.job_id)
out = {}
# during ingest: coverage reports pending
out["coverage_pending"] = sessions.coverage(cfg, sid)["pending"]
UploadPipeline(cfg, job, on_progress=lambda: None).run()
store = session_store(cfg, sid)
out["session_points"] = store.count()
out["curated_points_unchanged"] = curated_store.count() == before
out["payload_scope"] = {p.payload["source_scope"] for p in store.points} == {"session"}
out["collection"] = store.__class__.__name__
out["name"] = policy.session_collection(cfg, sid)
r = make_session_retriever(cfg, sid, curated)
hits = r.search("retaining wall at the north property line masonry")
c = citations(hits)
out["scopes"] = [x["scope"] for x in c]
out["first_note"] = c[0]["note"]
out["curated_note"] = next((x["note"] for x in c if x["scope"] == "curated"), None)
out["page"] = c[0]["page"]; out["sheet"] = c[0]["sheet"]

# the executor prompt separates the two
from app.agents.core.executor import Executor
class FakeLLM:
    def complete_meta(self, prompt, **k):
        from app.agents.core.base import CompletionResult
        self.prompt = prompt
        return CompletionResult(text="ok", finish_reason="stop", empty=False, truncated=False)
fl = FakeLLM()
Executor(cfg, llm=fl).run("q", {"passages": hits})
out["prompt_separates"] = "never state them as facts about the uploaded project" in fl.prompt

# confinement
try:
    resolve_upload_path("/etc/passwd", cfg); out["confined"] = False
except policy.UploadRejected:
    out["confined"] = True

# retain, sweep, drop
import time
far = time.time() + 86400 * 400
sessions.update_upload(cfg, sid, "up-inprocess", state="complete")
sessions.set_retain(cfg, sid, True)
out["retained_survives_sweep"] = sid not in sessions.sweep(cfg, now=far)
sessions.set_retain(cfg, sid, False)
out["idle_is_swept"] = sid in sessions.sweep(cfg, now=far)
out["spool_gone"] = not (policy.uploads_root(cfg) / sid).exists()
out["curated_after_drop"] = curated_store.count() == before
for name, fn in (("collide", lambda: policy.session_collection({"vector_store_collection": "alis_session_conv-abc1"}, "conv-abc1")),):
    try:
        fn(); out[name] = False
    except policy.UploadRejected:
        out[name] = True

# the guard: held while resident, then honest deferral
sid2 = "conv-guardtest0001"
d2 = policy.uploads_root(cfg) / sid2 / "up-guard"; d2.mkdir(parents=True, exist_ok=True)
f2 = d2 / "sample.pdf"; f2.write_bytes(src.read_bytes())
sp2 = Sp(); sp2.session_id = sid2; sp2.upload_id = "up-guard"; sp2.filename = "sample.pdf"; sp2.kind = "pdf"; sp2.size = 1; sp2.sha256 = "abc"
sessions.add_upload(cfg, sp2, "doc-y")
job2 = Job(job_id="doc-y", application=ApplicationType.document_ingest, model_tier=ModelTier.vision, created_at=now, updated_at=now,
           input=JobInput(files=[str(f2)], parameters={"session_id": sid2, "upload_id": "up-guard", "filename": "sample.pdf", "kind": "pdf", "sha256": "abc"}))
cfg2 = {**cfg, "upload": {**cfg.get("upload", {}), "vllm_guard_wait_s": 0}}
class CountingVision:
    calls = 0
    name = "count"
    def read_blind_page(self, bp):
        CountingVision.calls += 1
        raise AssertionError("OCR ran while the heavy model was resident")
stages = []
pipe = UploadPipeline(cfg2, job2, on_progress=lambda: stages.append(job2.progress["stage"]), vision=CountingVision(),
                      resident_fn=lambda c: True, sleep=lambda s: None)
res2 = pipe.run()
rows = res2["sheets"]
out["guard_text_still_indexed"] = sum(1 for r in rows if r["state"] == "indexed")
out["guard_deferred"] = [r["state"] for r in rows if r["method"] == "none"]
out["guard_ocr_calls"] = CountingVision.calls

# a guard that trips mid-set: the first scanned sheet is read, the next is deferred
sid4 = "conv-guardmid00001"
d4 = policy.uploads_root(cfg) / sid4 / "up-mid"; d4.mkdir(parents=True, exist_ok=True)
import fitz
two = fitz.open()
for label in ("one", "two"):
    srcdoc = fitz.open(); pg = srcdoc.new_page(); pg.insert_text((50, 50), label); pix = pg.get_pixmap(); srcdoc.close()
    np_ = two.new_page(); np_.insert_image(np_.rect, pixmap=pix)
f4 = d4 / "scans.pdf"; two.save(f4); two.close()
sp4 = Sp(); sp4.session_id = sid4; sp4.upload_id = "up-mid"; sp4.filename = "scans.pdf"; sp4.kind = "pdf"; sp4.size = 1; sp4.sha256 = "abc"
sessions.add_upload(cfg, sp4, "doc-m")
job4 = Job(job_id="doc-m", application=ApplicationType.document_ingest, model_tier=ModelTier.vision, created_at=now, updated_at=now,
           input=JobInput(files=[str(f4)], parameters={"session_id": sid4, "upload_id": "up-mid", "filename": "scans.pdf", "kind": "pdf", "sha256": "abc"}))
from app.parser.vision import VisionResult
class OneVision:
    name = "one"
    def read_blind_page(self, bp):
        return VisionResult(resolved=True, ocr_text="SHEET NO. A5.1 scanned detail text")
checks = iter([False, True])
cfg4 = {**cfg, "upload": {**cfg.get("upload", {}), "vllm_guard_wait_s": 0}}
res4 = UploadPipeline(cfg4, job4, on_progress=lambda: None, vision=OneVision(), resident_fn=lambda c: next(checks, True), sleep=lambda s: None).run()
out["guard_mid"] = sorted(r["state"] for r in res4["sheets"])

# a damaged file, reported in plain words through the agent
from app.agents.tasks.document_ingest import DocumentIngestAgent
sid5 = "conv-damaged000001"
d5 = policy.uploads_root(cfg) / sid5 / "up-bad"; d5.mkdir(parents=True, exist_ok=True)
f5 = d5 / "bad.pdf"; f5.write_bytes(b"%PDF-1.7\nthis is not really a pdf")
sp5 = Sp(); sp5.session_id = sid5; sp5.upload_id = "up-bad"; sp5.filename = "bad.pdf"; sp5.kind = "pdf"; sp5.size = 1; sp5.sha256 = "abc"
sessions.add_upload(cfg, sp5, "doc-b")
job5 = Job(job_id="doc-b", application=ApplicationType.document_ingest, model_tier=ModelTier.vision, created_at=now, updated_at=now,
           input=JobInput(files=[str(f5)], parameters={"session_id": sid5, "upload_id": "up-bad", "filename": "bad.pdf", "kind": "pdf", "sha256": "abc"}))
r5 = DocumentIngestAgent(cfg).handle(job5)
out["damaged_summary"] = r5.output["summary"]
out["damaged_review"] = r5.requires_human_review
out["damaged_state"] = sessions.read(cfg, sid5)["uploads"]["up-bad"]["state"]

# a late progress write can't bring a dropped session back; an orphan spool ages out
sessions.drop(cfg, sid5)
sessions.update_upload(cfg, sid5, "up-bad", state="running")
out["no_resurrection"] = not (policy.uploads_root(cfg) / sid5).exists()
orphan = policy.uploads_root(cfg) / "conv-orphan0000001"; (orphan / "up-x").mkdir(parents=True); (orphan / "up-x" / "a.pdf.part").write_bytes(b"x")
sessions.sweep(cfg, now=time.time() + 86400 * 400)
out["orphan_swept"] = not orphan.exists()

# the guard clears: OCR text flows through the same extractors
sid3 = "conv-guardclear001"
d3 = policy.uploads_root(cfg) / sid3 / "up-clear"; d3.mkdir(parents=True, exist_ok=True)
f3 = d3 / "sample.pdf"; f3.write_bytes(src.read_bytes())
sp3 = Sp(); sp3.session_id = sid3; sp3.upload_id = "up-clear"; sp3.filename = "sample.pdf"; sp3.kind = "pdf"; sp3.size = 1; sp3.sha256 = "abc"
sessions.add_upload(cfg, sp3, "doc-z")
job3 = Job(job_id="doc-z", application=ApplicationType.document_ingest, model_tier=ModelTier.vision, created_at=now, updated_at=now,
           input=JobInput(files=[str(f3)], parameters={"session_id": sid3, "upload_id": "up-clear", "filename": "sample.pdf", "kind": "pdf", "sha256": "abc"}))
class TextVision:
    name = "text"
    def read_blind_page(self, bp):
        return VisionResult(resolved=True, ocr_text="SHEET NO. A9.1\nSKYLIGHT CURB DETAIL FLASHING")
states = iter([True, False])
res3 = UploadPipeline(cfg, job3, on_progress=lambda: None, vision=TextVision(), resident_fn=lambda c: next(states, False), sleep=lambda s: None).run()
ocr = [r for r in res3["sheets"] if r["method"] == "ocr"]
out["ocr_indexed"] = len(ocr) == 1 and ocr[0]["sheet_number"] == "A9.1" and ocr[0]["state"] == "indexed"
hits3 = make_session_retriever(cfg, sid3, None).search("skylight curb flashing detail")
out["ocr_citation"] = hits3[0].value.provenance.note if hits3 else None
print(json.dumps(out))
"""
    r = subprocess.run([sys.executable, "-c", code, str(sample)], cwd=ROOT, env=env, capture_output=True, text=True, timeout=180)
    if r.returncode:
        check("in-process isolation run", False, r.stderr[-1500:])
    else:
        o = json.loads(r.stdout.strip().splitlines()[-1])
        check("session collection has the document's points", o["session_points"] > 0, str(o["session_points"]))
        check("the curated store was not written", o["curated_points_unchanged"])
        check("every session point is scoped session", o["payload_scope"])
        check("the collection name is session-prefixed", o["name"].startswith("alis_session_"), o["name"])
        check("a collision with the curated name is refused", o["collide"])
        check("session hits come first", o["scopes"][0] == "session", str(o["scopes"]))
        check("curated reference follows, labelled curated", "curated" in o["scopes"], str(o["scopes"]))
        check("the session citation names file, page, and sheet", "uploaded-document: sample.pdf" in o["first_note"] and o["sheet"],
              o["first_note"])
        check("the curated citation keeps its own form", (o["curated_note"] or "").startswith("retrieved-from-kb:"), str(o["curated_note"]))
        check("the prompt forbids treating organization records as facts about the upload", o["prompt_separates"])
        check("spool reads are confined to the uploads area", o["confined"])
        print("[8] policy")
        check("coverage reports a pending upload", o["coverage_pending"] == 1)
        check("a retained session survives the sweep", o["retained_survives_sweep"])
        check("an idle session is swept, spool included", o["idle_is_swept"] and o["spool_gone"])
        check("dropping a session leaves curated untouched", o["curated_after_drop"])
        print("[9] the vLLM guard")
        check("text sheets still index while the heavy model is resident", o["guard_text_still_indexed"] == 4)
        check("blind sheets are deferred, not read and not invented", o["guard_deferred"] == ["deferred"], str(o["guard_deferred"]))
        check("OCR never ran while resident", o["guard_ocr_calls"] == 0)
        check("once clear, OCR text flows through the shared extractors", o["ocr_indexed"])
        check("an OCR citation is marked as OCR", "(OCR)" in (o["ocr_citation"] or ""), str(o["ocr_citation"]))
        check("a heavy model starting mid-set defers the remaining scans", o["guard_mid"] == ["deferred", "indexed"], str(o["guard_mid"]))
        print("[damaged files and cleanup]")
        check("a damaged file is reported in plain words", "couldn't be opened" in o["damaged_summary"], o["damaged_summary"])
        check("and goes to review, marked failed", o["damaged_review"] and o["damaged_state"] == "failed")
        check("a late write can't bring a dropped session back", o["no_resurrection"])
        check("an orphan spool from a crash ages out", o["orphan_swept"])

    print("[partial answers, restart safety]")
    code2 = r"""
import json
from datetime import datetime, timezone
from config.loader import load_config
from app.orchestrator.orchestrator import Orchestrator
from app.agents.tasks.base import TaskResult
from app.uploads import sessions
from schemas.common import ModelTier
from schemas.jobs import ApplicationType, Job, JobInput
cfg = load_config()
class Sp: pass
sp = Sp(); sp.session_id = "conv-partial000001"; sp.upload_id = "up-p"; sp.filename = "a.pdf"; sp.kind = "pdf"; sp.size = 1; sp.sha256 = "x"
sessions.add_upload(cfg, sp, "doc-p")
sessions.update_upload(cfg, sp.session_id, "up-p", state="running", sheets_total=40, sheets_indexed=12)
class Agent:
    name = "fake"
    def handle(self, job):
        return TaskResult(job.application, output={"answer": "a", "sources": []}, requires_human_review=False, provenance_summary="grounded")
orch = Orchestrator(cfg, resolve=lambda app, c, retriever=None: Agent())
now = datetime.now(timezone.utc)
job = Job(job_id="q1", application=ApplicationType.general_assist, model_tier=ModelTier.everyday, created_at=now, updated_at=now,
          input=JobInput(parameters={"session_id": sp.session_id}, instruction="q"))
orch.submit(job); orch.run_job(job)
partial = {"summary": job.provenance_summary, "review": job.requires_human_review}
sessions.update_upload(cfg, sp.session_id, "up-p", state="failed", sheets_total=40, sheets_indexed=12)
job2 = Job(job_id="q2", application=ApplicationType.general_assist, model_tier=ModelTier.everyday, created_at=now, updated_at=now,
           input=JobInput(parameters={"session_id": sp.session_id}, instruction="q"))
orch.submit(job2); orch.run_job(job2)
partial.update(stopped=job2.provenance_summary, stopped_review=job2.requires_human_review)
print(json.dumps(partial))
"""
    r = subprocess.run([sys.executable, "-c", code2], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    if r.returncode:
        check("partial-answer run", False, r.stderr[-800:])
    else:
        o = json.loads(r.stdout.strip().splitlines()[-1])
        check("an answer during ingest states its coverage", "12 of 40" in o["summary"], o["summary"])
        check("and goes to review", o["review"])
        check("an answer after a set stopped partway states it too", "12 of 40" in o["stopped"] and o["stopped_review"], o["stopped"])

    print("[discard]")
    ack2 = upload(pdf, "todrop.pdf", sid="conv-droptest00001").json()
    wait_done(ack2["job_id"])
    r = requests.delete(f"{BASE}/uploads/{ack2['upload_id']}", params={"session_id": "conv-droptest00001"}, headers=AUTH)
    check("DELETE /uploads removes the spool", r.status_code == 200 and not (spool / "conv-droptest00001" / ack2["upload_id"]).exists())
    r = requests.delete(f"{BASE}/sessions/conv-droptest00001", headers=AUTH)
    check("DELETE /sessions drops the session", r.status_code == 200 and not (spool / "conv-droptest00001").exists())
    check("GET /sessions after a drop -> 404", requests.get(f"{BASE}/sessions/conv-droptest00001", headers=AUTH).status_code == 404)
finally:
    server.terminate()
    try:
        server.wait(timeout=8)
    except subprocess.TimeoutExpired:
        server.kill()
    cfg_path.unlink(missing_ok=True)

print(f"\n=== test_uploads: {'PASS' if PASS else 'FAIL'} ===")
sys.exit(0 if PASS else 1)
