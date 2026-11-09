#!/usr/bin/env python
"""test_upload_live.py — the upload path against the real services: Qdrant, embeddings, OCR, the model.

Starts its own orchestrator from this tree on a spare port, with a throwaway token and spool. Uses
Redis database 15. Reads the curated collection, never writes it, and proves that with a digest of
every point taken before and after. Removes its session collection at the end.

Run: scripts/run_live_suites.sh
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import struct
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from config.loader import load_config  # noqa: E402
from make_sample_document import make as make_document  # noqa: E402

PORT = int(os.getenv("UPLOAD_LIVE_PORT", "8297"))
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = secrets.token_urlsafe(32)
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SID = f"conv-livetest{secrets.token_hex(4)}"
PASS = True
cfg = load_config()
QD = cfg["vector_store_url"]
CURATED = cfg.get("vector_store_collection", "alis_kb")


def check(label, ok, detail=""):
    global PASS
    PASS = PASS and bool(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f": {detail}" if detail else ""), flush=True)


def curated_digest() -> tuple[int, str]:
    pts, nxt = [], None
    while True:
        body = {"limit": 500, "with_payload": True, "with_vector": True}
        if nxt is not None:
            body["offset"] = nxt
        r = requests.post(f"{QD}/collections/{CURATED}/points/scroll", json=body, timeout=120).json()["result"]
        pts += r["points"]
        nxt = r.get("next_page_offset")
        if nxt is None:
            break
    d = hashlib.sha256()
    for p in sorted(pts, key=lambda p: str(p["id"])):
        d.update(str(p["id"]).encode())
        d.update(json.dumps(p["payload"], sort_keys=True).encode())
        d.update(struct.pack(f"{len(p['vector'])}f", *p["vector"]))
    return len(pts), d.hexdigest()


def collections() -> set:
    return {c["name"] for c in requests.get(f"{QD}/collections", timeout=20).json()["result"]["collections"]}


def wait_job(job_id, timeout, on_poll=None):
    end = time.time() + timeout
    s = {}
    while time.time() < end:
        s = requests.get(f"{BASE}/jobs/{job_id}/status", headers=AUTH, timeout=20).json()
        if on_poll:
            on_poll(s)
        if s["status"] in ("completed", "needs_review", "failed"):
            return s
        time.sleep(0.5)
    return s


def ask(question: str, session: bool = True) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    params = {"mode": "knowledge_qa"}
    if session:
        params["session_id"] = SID
    job = {"job_id": f"live-{secrets.token_hex(4)}", "application": "general_assist", "model_tier": "everyday",
           "input": {"instruction": question, "parameters": params}, "created_at": now, "updated_at": now}
    r = requests.post(f"{BASE}/jobs", json=job, headers=AUTH, timeout=30)
    r.raise_for_status()
    wait_job(job["job_id"], 420)
    return requests.get(f"{BASE}/jobs/{job['job_id']}/result", headers=AUTH, timeout=30).json()


print("=== test_upload_live ===", flush=True)
tmp = Path(tempfile.mkdtemp(prefix="alis-upload-live-"))
before = curated_digest()
print(f"  curated {CURATED}: {before[0]} points, digest {before[1][:16]}", flush=True)

env_name = f"uploadlive{os.getpid()}"
cfg_path = ROOT / "config" / f"config.{env_name}.yaml"
source_cfg = ROOT / "config" / f"config.{os.environ['ALIS_CONFIG']}.yaml"
text = "\n".join(ln for ln in source_cfg.read_text().splitlines() if not ln.startswith(("queue_url:", "secrets_path:")))
cfg_path.write_text(text + f'\nqueue_url: "redis://localhost:6379/15"\nsecrets_path: "{tmp}/none.env"\n')
# The `paths:` block is resolved by the loader; the spool comes in through an override file.
data = cfg_path.read_text().replace('paths:\n', f'paths:\n  uploads: "{tmp}/spool"\n', 1)
cfg_path.write_text(data)
env = {**os.environ, "ALIS_CONFIG": env_name, "PYTHONPATH": str(ROOT), "ALIS_ORCH_TOKEN": TOKEN}
server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.server.main:app", "--host", "127.0.0.1",
                           "--port", str(PORT), "--log-level", "warning"], cwd=ROOT, env=env,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
try:
    for _ in range(240):
        try:
            requests.get(f"{BASE}/health", headers=AUTH, timeout=2)
            break
        except Exception:
            if server.poll() is not None:
                raise SystemExit("server exited: " + server.stderr.read().decode()[-1200:])
            time.sleep(0.5)

    sample = tmp / "sample.pdf"
    make_document(sample)
    body = sample.read_bytes()
    t0 = time.time()
    r = requests.post(f"{BASE}/uploads", params={"session_id": SID, "filename": "sample.pdf"}, data=body,
                      headers={**AUTH, "X-Upload-SHA256": hashlib.sha256(body).hexdigest()}, timeout=60)
    ack = r.json()
    check("upload accepted with a job id", r.status_code == 202 and "job_id" in ack, f"{time.time() - t0:.2f}s")
    check("it targets the session collection", ack["collection"] == f"alis_session_{SID}", ack["collection"])

    stages, first_seen = [], {}

    def poll(s):
        p = s.get("progress") or {}
        if p.get("stage") and (not stages or stages[-1] != p["stage"]):
            stages.append(p["stage"])
        if p.get("sheets_indexed") and "t" not in first_seen:
            first_seen["t"] = time.time() - t0
    final = wait_job(ack["job_id"], 600, poll)
    p = final["progress"]
    print(f"  stages: {stages}", flush=True)
    print(f"  first sheet searchable {first_seen.get('t', -1):.1f}s after upload; whole set {p.get('finished_seconds')}s", flush=True)
    check("all 5 sheets indexed through the real services", p["sheets_indexed"] == 5, str(p["sheets_indexed"]))
    ocr = [s for s in p["sheets"] if s["method"] == "ocr"]
    check("the raster sheet was really read by OCR", len(ocr) == 1 and ocr[0]["chars"] > 0, str(ocr)[:200])
    check("OCR recovered its sheet number from the pixels", ocr and ocr[0]["sheet_number"] == "A9.1",
          ocr[0]["sheet_number"] if ocr else "")
    check("an OCR'd set goes to review", final["status"] == "needs_review", final["status"])
    check("the session collection exists", f"alis_session_{SID}" in collections())

    res = requests.get(f"{BASE}/jobs/{ack['job_id']}/result", headers=AUTH, timeout=30).json()["result"]["output"]
    a1 = next(s for s in res["document_set"]["sheets"] if s["sheet_number"] == "A1.1")
    check("extraction read the setback from the sheet",
          any(c["kind"] == "setback" and "25" in c["value"]["value"] for c in a1["callouts"]))

    q = ask("What is the front setback in the sample project site data?")
    out = q["result"]["output"]
    print(f"  Q1 answer: {str(out.get('answer'))[:200] if isinstance(out, dict) else out}", flush=True)
    cits = out.get("citations", []) if isinstance(out, dict) else []
    scopes = [c["scope"] for c in cits]
    print(f"  Q1 citations: {[c['note'][:70] for c in cits]}", flush=True)
    check("the answer states the document's value", isinstance(out, dict) and "25" in str(out.get("answer")))
    check("it cites the uploaded sheet", any(c["scope"] == "session" and c.get("sheet") == "A1.1" for c in cits))
    check("session citations come first", scopes and scopes[0] == "session", str(scopes))
    check("curated citations, if any, are labelled curated", all(s in ("session", "curated") for s in scopes))

    q = ask("What does the skylight curb detail say about the flashing?")
    out = q["result"]["output"]
    print(f"  Q2 answer: {str(out.get('answer'))[:200] if isinstance(out, dict) else out}", flush=True)
    cits = out.get("citations", []) if isinstance(out, dict) else []
    check("a question about the OCR'd sheet cites it as OCR", any("(OCR)" in (c.get("note") or "") for c in cits),
          str([c["note"][:60] for c in cits]))

    q = ask("What is the front setback in the sample project site data?", session=False)
    out = q["result"]["output"]
    cits = out.get("citations", []) if isinstance(out, dict) else []
    check("without a session, nothing from the upload is reachable", not any(c.get("scope") == "session" for c in cits))

    r = requests.delete(f"{BASE}/sessions/{SID}", headers=AUTH, timeout=60)
    check("the session drops", r.status_code == 200 and f"alis_session_{SID}" not in collections())
finally:
    server.terminate()
    try:
        server.wait(timeout=10)
    except subprocess.TimeoutExpired:
        server.kill()
    cfg_path.unlink(missing_ok=True)
    try:
        if SID:
            requests.delete(f"{QD}/collections/alis_session_{SID}", timeout=20)
    except Exception:
        pass

after = curated_digest()
check("the curated index is byte-for-byte unchanged", after == before, f"{after[0]} points, {after[1][:16]}")
print(f"\n=== test_upload_live: {'PASS' if PASS else 'FAIL'} ===", flush=True)
sys.exit(0 if PASS else 1)
