"""test_hardware_gates.py: the G2–G5 runner refuses what it must, decides as documented, and leaves evidence.

Runs scripts/quality/hardware_gates.py in-process against scripted stand-ins: an orchestrator stub for G2
and G3 (health, jobs, uploads, status, result), a Qdrant stub (collections, scroll), a vLLM stub and a fake
docker binary for G5, and injected embedder/store fakes for G4. No model, no container, no production host.
What is under test is the runner's own behaviour: the isolation it insists on, its decisions, its
teardown, and that the evidence it writes never carries a token. Run with ./build.sh.
"""
from __future__ import annotations

import contextlib
import io
import json
from datetime import datetime
import os
import re
import stat
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

from quality import hardware_gates as gates  # noqa: E402
from schemas.common import ExtractionMethod, Provenance, ProvenancedValue  # noqa: E402
from schemas.document import DocumentSet, ExtractionSummary, Sheet, SheetType, TitleBlock  # noqa: E402

PASS = True


def check(label, ok, detail=""):
    global PASS
    PASS = PASS and bool(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f": {detail}" if detail else ""))


TOKEN = "qe-gates-test-token-0123456789abcdef0123456789"
WORK = Path(tempfile.mkdtemp(prefix="alis-gates-test-"))
MEMINFO = WORK / "meminfo"
MEMINFO.write_text("MemTotal:       133815308 kB\nMemFree:        120000000 kB\nMemAvailable:   127402000 kB\n")
LOW_MEMINFO = WORK / "meminfo-low"
LOW_MEMINFO.write_text("MemTotal:       133815308 kB\nMemFree:        50000000 kB\nMemAvailable:   52428800 kB\n")
EVIDENCE = WORK / "evidence"

LOG: list[tuple] = []
SCN: dict = {}


def _vision(value: str) -> ProvenancedValue[str]:
    return ProvenancedValue[str](value=value, provenance=Provenance(method=ExtractionMethod.vision, confidence=0.75,
                                                                 source_sheet="p1", source_page=1))


# Built from the application's own schema classes, so the fixture has the shape the installed application
# returns (a ProvenancedValue carries its method under "provenance"), not a shape the test imagines.
G2_DOC = DocumentSet(
    project_id="plan-sheet-sample", extraction_timestamp=datetime(2026, 11, 10),
    extraction_summary=ExtractionSummary(sheets_parsed=1, sheets_via_vision=1), sheet_index={"p1": "vision"},
    sheets=[Sheet(sheet_number="p1", sheet_type=SheetType.other,
                  title_block=TitleBlock(sheet_number=_vision("A101"), revision_id=_vision("4"), sheet_title=_vision("ROOF PLAN")))],
).model_dump(mode="json")
G3_OUT = {"summary": "Read 1 of 1 sheet from scanned-roof-exhibit.pdf.", "session_id": "s", "upload_id": "u",
          "filename": "scanned-roof-exhibit.pdf", "collection": None,
          "sheets": [{"page": 1, "sheet_number": "A201", "sheet_title": "ROOF PLAN", "sheet_type": "architectural",
                      "method": "ocr", "chars": 120, "chunks": 1, "spaces": 0, "callouts": 0, "state": "indexed", "note": None}]}


def reset(**scenario):
    LOG.clear()
    SCN.clear()
    SCN.update({"health_status": 200, "submit_status": 202, "status_sequence": ["queued", "running", "needs_review"],
                "result": {"status": "needs_review", "requires_human_review": True, "failure": None,
                           "provenance_summary": "parsed 1 sheet(s); 1 via vision", "result": {"output": G2_DOC}},
                "polls": 0, "ps": [], "collections": ["alis_qe_other"],
                "scroll_texts": ["SAMPLE PROJECT 2026\nROOF PLAN\nROOF AREA 6,100 SF\nSHEET NO. A201"],
                "vllm_models": {"data": [{"id": gates.G5_SERVED_NAME}]},
                "vllm_completion": {"id": "c", "model": gates.G5_SERVED_NAME,
                                    "choices": [{"message": {"role": "assistant", "content": "391", "reasoning_content": "17*23=391"},
                                                 "finish_reason": "stop"}],
                                    "usage": {"prompt_tokens": 20, "completion_tokens": 9, "total_tokens": 29}},
                "vllm_ready_after": 0, "vllm_hits": 0})
    SCN.update(scenario)


class Stub(BaseHTTPRequestHandler):
    """One stand-in for everything the runner talks to over HTTP: orchestrator, Ollama, Qdrant, vLLM."""

    def log_message(self, *_args):
        return

    def _send(self, code, body):
        blob = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)

    def _authed(self):
        return self.headers.get("Authorization") == f"Bearer {TOKEN}"

    def do_GET(self):  # noqa: N802
        path = urlparse(self.path).path
        LOG.append(("GET", path, self.headers.get("Authorization")))
        if path == "/api/ps":
            return self._send(200, {"models": SCN["ps"]})
        if path == "/collections":
            return self._send(200, {"result": {"collections": [{"name": n} for n in SCN["collections"]]}})
        m = re.match(r"^/collections/([^/]+)$", path)
        if m:
            return self._send(200, {"result": {"status": "green", "points_count": 2169}})
        if path == "/v1/models":
            SCN["vllm_hits"] += 1
            if SCN["vllm_hits"] <= SCN["vllm_ready_after"]:
                return self._send(503, {"detail": "starting"})
            return self._send(200, SCN["vllm_models"])
        if not self._authed():
            return self._send(401, {"detail": "unauthorized"})
        if path == "/health":
            return self._send(SCN["health_status"], {"status": "ok", "services": {}})
        m = re.match(r"^/jobs/([^/]+)/status$", path)
        if m:
            seq = SCN["status_sequence"]
            status = seq[min(SCN["polls"], len(seq) - 1)]
            SCN["polls"] += 1
            return self._send(200, {"job_id": m.group(1), "status": status, "requires_human_review": status == "needs_review",
                                    "cancel_requested": False, "progress": {"stage": "ocr" if status == "running" else "complete"}})
        m = re.match(r"^/jobs/([^/]+)/result$", path)
        if m:
            return self._send(200, dict(SCN["result"], job_id=m.group(1)))
        return self._send(404, {"detail": "not found"})

    def do_POST(self):  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if path == "/v1/chat/completions":
            LOG.append(("POST", path, None, json.loads(raw.decode() or "{}")))
            return self._send(200, SCN["vllm_completion"])
        m = re.match(r"^/collections/([^/]+)/points/scroll$", path)
        if m:
            LOG.append(("POST", path, None, json.loads(raw.decode() or "{}")))
            return self._send(200, {"result": {"points": [{"id": i, "payload": {"text": t}} for i, t in enumerate(SCN["scroll_texts"])],
                                               "next_page_offset": None}})
        if not self._authed():
            LOG.append(("POST", path, self.headers.get("Authorization"), None))
            return self._send(401, {"detail": "unauthorized"})
        if path == "/jobs":
            body = json.loads(raw.decode() or "{}")
            LOG.append(("POST", path, self.headers.get("Authorization"), body))
            if SCN["submit_status"] == 202:
                return self._send(202, {"job_id": body.get("job_id")})
            return self._send(SCN["submit_status"], {"detail": "scripted refusal"})
        if path == "/uploads":
            query = parse_qs(parsed.query)
            LOG.append(("POST", path, self.headers.get("Authorization"),
                        {"session_id": query.get("session_id", [None])[0], "filename": query.get("filename", [None])[0],
                         "sha256": self.headers.get("X-Upload-SHA256"), "bytes": len(raw), "head": raw[:5]}))
            if SCN["submit_status"] != 202:
                return self._send(SCN["submit_status"], {"detail": "scripted refusal"})
            sid = query.get("session_id", ["x"])[0]
            return self._send(202, {"job_id": "doc-abc123", "upload_id": "u1", "session_id": sid, "filename": "f.pdf",
                                    "kind": "pdf", "size": len(raw), "sha256": self.headers.get("X-Upload-SHA256"),
                                    "collection": f"alis_session_{sid}", "status": "queued"})
        if path.endswith("/cancel"):
            LOG.append(("POST", path, self.headers.get("Authorization"), None))
            return self._send(200, {"state": "requested"})
        return self._send(404, {"detail": "not found"})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


server = Server(("127.0.0.1", 0), Stub)
threading.Thread(target=server.serve_forever, daemon=True).start()
PORT = server.server_address[1]
URL = f"http://127.0.0.1:{PORT}"

BASE_ENV = {"ALIS_HW_ACCEPT": "owner-confirmed", "ALIS_QE_INSTANCE_TOKEN": TOKEN, "ALIS_QE_INSTANCE_QDRANT_URL": URL}
COMMON = ["--evidence-dir", str(EVIDENCE), "--meminfo", str(MEMINFO), "--poll-interval", "0.05", "--no-journal",
          "--ollama-url", URL]
INSTANCE = ["--url", URL, "--instance-is-isolated", "--tree", str(ROOT), "--scratch", str(WORK / "scratch"), "--keep-scratch"]


def run(args, env=None, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = gates.run(args, BASE_ENV if env is None else env, **kw)
    return rc, out.getvalue()


def posts(path):
    return [e for e in LOG if e[0] == "POST" and e[1] == path]


def latest(gate):
    files = sorted(EVIDENCE.glob(f"{gate}-*.json"), key=lambda p: p.stat().st_mtime_ns)
    record = json.loads(files[-1].read_text())
    return record, files[-1], files[-1].with_suffix(".md")


def evidence_clean(gate):
    record, json_path, md_path = latest(gate)
    for path in (json_path, md_path):
        text = path.read_text()
        if TOKEN in text or "Authorization" in text or "Bearer" in text:
            return False
    return True


print("=== test_hardware_gates ===")

print("-- procedure only, without the owner gate")
for gate in ("g2", "g3", "g4", "g5"):
    reset()
    rc, out = run([gate] + COMMON, env={})
    check(f"{gate}: prints the procedure and contacts nothing", rc == 0 and "procedure" in out and not LOG and not EVIDENCE.exists())

print("-- the isolated configuration")
deployment = {"vector_store_url": "http://localhost:6333", "vector_store_collection": "mcclean_kb",
              "queue_backend": "redis", "queue_url": "redis://localhost:6379", "secrets_path": "~/.alis-secrets/secrets.env",
              "source_root": "/mnt/corpus", "vision_backend": "nemotron_parse", "embedding_dim": 768,
              "paths": {"incoming": "data/incoming", "logs": "logs"}, "upload": {"ocr_workers": 1},
              "airlock": {"enabled": True}, "search_airlock": {"enabled": True}}
iso = gates.isolated_config(deployment, WORK / "s", vector_store_url="http://127.0.0.1:6999", collection="alis_qe_g2_1", vision_backend="qwen3vl")
check("the queue is in-memory and the vector store is the disposable one",
      iso["queue_backend"] == "memory" and iso["vector_store_url"] == "http://127.0.0.1:6999" and iso["vector_store_collection"] == "alis_qe_g2_1")
check("every path, the source root and the secrets file are under scratch",
      all(str(WORK / "s") in v for v in iso["paths"].values()) and "uploads" in iso["paths"]
      and iso["source_root"].startswith(str(WORK / "s")) and iso["secrets_path"].startswith(str(WORK / "s"))
      and iso["renders_dir"].startswith(str(WORK / "s")))
check("the vision backend is the one asked for; the airlocks are off; the upload settings are inherited",
      iso["vision_backend"] == "qwen3vl" and not iso["airlock"]["enabled"] and not iso["search_airlock"]["enabled"]
      and iso["upload"] == {"ocr_workers": 1})
check("the deployment dict was not modified", deployment["queue_backend"] == "redis" and deployment["airlock"]["enabled"])
check("a correct isolated config is not refused", gates.refuse_isolation(iso, deployment, "http://127.0.0.1:6999") == [])
bad = dict(iso, vector_store_url="http://127.0.0.1:6333")
reasons = gates.refuse_isolation(bad, deployment, "http://127.0.0.1:6333")
check("the deployment's Qdrant is refused even spelled as 127.0.0.1", any("deployment's vector_store_url" in r for r in reasons))
reasons = gates.refuse_isolation(dict(iso, vector_store_collection="mcclean_kb"), deployment, "http://127.0.0.1:6999")
check("a curated collection name is refused", any("curated collection" in r for r in reasons))
reasons = gates.refuse_isolation(dict(iso, queue_backend="redis"), deployment, "http://127.0.0.1:6999")
check("a Redis-backed isolated queue is refused", any("in-memory" in r for r in reasons))
reasons = gates.refuse_isolation(dict(iso, secrets_path="~/.alis-secrets/secrets.env"), deployment, "http://127.0.0.1:6999")
check("the deployment's secrets file is refused", any("secrets" in r for r in reasons))
reasons = gates.refuse_isolation(iso, deployment, "http://192.0.2.9:6999")
check("a non-loopback disposable Qdrant is refused", any("not loopback" in r for r in reasons))
reset(collections=["mcclean_kb", "alis_qe_x"])
check("a Qdrant holding a curated collection is not disposable", any("not disposable" in r for r in gates.refuse_disposable_qdrant(URL)))
reset()
check("a Qdrant without one is", gates.refuse_disposable_qdrant(URL) == [])
check("an unreachable Qdrant is refused", gates.refuse_disposable_qdrant("http://127.0.0.1:1") != [])

print("-- the synthetic sheets have no text layer")
import fitz  # noqa: E402

pdf = WORK / "sheet.pdf"
sha = gates.make_sheet_pdf(pdf, sheet="A101", title="ROOF PLAN", revision="4", body_lines=["ROOF AREA 6,100 SF"])
doc = fitz.open(pdf)
page = doc[0]
check("one page, an image, no extractable text", doc.page_count == 1 and len(page.get_images(full=True)) == 1
      and len((page.get_text("text") or "").strip()) < 15 and len(sha) == 64)
doc.close()

print("-- G2 refusals")
reset()
rc, out = run(["g2", "--url", URL] + COMMON)
check("an external instance without --instance-is-isolated is refused", rc == 2 and "did not start" in out and not posts("/jobs"))
reset()
rc, out = run(["g2", "--url", "http://127.0.0.1:8200", "--instance-is-isolated"] + COMMON)
check("the production port is refused", rc == 2 and "8200" in out and not posts("/jobs"))
reset()
rc, out = run(["g2", "--url", "http://192.0.2.5:9999", "--instance-is-isolated"] + COMMON)
check("a non-loopback instance is refused", rc == 2 and "not loopback" in out)
reset()
rc, out = run(["g2"] + INSTANCE + COMMON, env={"ALIS_HW_ACCEPT": "owner-confirmed"})
check("no instance token: refused", rc == 2 and "ALIS_QE_INSTANCE_TOKEN" in out)
reset()
rc, out = run(["g2", "--tree", str(WORK), "--qdrant-url", URL] + COMMON)
check("a tree that is not an orchestrator is refused before any start", rc == 2 and "not an orchestrator tree" in out)
reset()
rc, out = run(["g2", "--tree", str(ROOT), "--python", str(WORK / "nope")] + COMMON)
check("a missing interpreter and a missing Qdrant URL are both named", rc == 2 and "interpreter missing" in out and "--qdrant-url" in out)

print("-- G2 passes on a vision-read title block")
reset()
rc, out = run(["g2"] + INSTANCE + COMMON)
record, json_path, md_path = latest("G2")
check("exit 0 and [PASS]", rc == 0 and "[PASS] G2 PASS" in out, out[-300:] if rc else "")
sent = posts("/jobs")
check("exactly one document_read job on the vision tier, no cancel", len(sent) == 1 and sent[0][3]["application"] == "document_read"
      and sent[0][3]["model_tier"] == "vision" and sent[0][3]["job_id"].startswith("qe-g2-") and not [e for e in LOG if e[1].endswith("/cancel")])
check("the job names a PDF under the scratch source root", sent[0][3]["input"]["files"][0].endswith("plan-sheet-sample.pdf")
      and "/source/" in sent[0][3]["input"]["files"][0] and Path(sent[0][3]["input"]["files"][0]).is_file())
check("the submission carried the instance token", sent[0][2] == f"Bearer {TOKEN}")
check("the record holds the decision, the title block and the timeline",
      record["decision"] == "PASS" and record["reasons"] == [] and record["terminal_status"] == "needs_review"
      and record["observed"]["title_block"]["sheet_number"]["value"] == "A101"
      and [s["status"] for s in record["status_timeline"]] == ["queued", "running", "needs_review"]
      and record["observed"]["document"]["sheet"] == "A101" and record["memory"]["during"]["samples"] >= 1)
check("the instance was not stopped (not started here) and the record says so", record["instance"]["started_here"] is False)
check("evidence never carries the token", evidence_clean("G2"))
check("the Markdown names the gate and the decision", "G2 —" in md_path.read_text() and "— PASS" in md_path.read_text())

print("-- G2 decisions")
ok, reasons = gates.evaluate_g2({"status": "needs_review", "result": {"output": G2_DOC}}, "A101", "4")
check("the documented pass", ok and reasons == [])
hyphen = json.loads(json.dumps(G2_DOC))
hyphen["sheets"][0]["title_block"]["sheet_number"]["value"] = "A-101"
hyphen["sheets"][0]["title_block"]["revision_id"]["value"] = "Rev 4"
ok, reasons = gates.evaluate_g2({"status": "completed", "result": {"output": hyphen}}, "A101", "4")
check("a hyphenated sheet and a prefixed revision still match", ok, "; ".join(reasons))
wrong = json.loads(json.dumps(G2_DOC))
wrong["sheets"][0]["title_block"]["sheet_number"]["value"] = "A102"
ok, reasons = gates.evaluate_g2({"status": "needs_review", "result": {"output": wrong}}, "A101", "4")
check("a different sheet number fails", not ok and any("expected 'A101'" in r for r in reasons))
absent = json.loads(json.dumps(G2_DOC))
absent["sheets"][0]["title_block"] = {}
absent["extraction_summary"]["values_flagged_unverified"] = 1
ok, reasons = gates.evaluate_g2({"status": "needs_review", "result": {"output": absent}}, "A101", "4")
check("an unread page (nothing fabricated) fails with both fields named absent",
      not ok and sum("absent" in r for r in reasons) == 2)
vector = json.loads(json.dumps(G2_DOC))
vector["sheets"][0]["title_block"]["sheet_number"]["provenance"]["method"] = "vector"
ok, reasons = gates.evaluate_g2({"status": "needs_review", "result": {"output": vector}}, "A101", "4")
check("a value not read by vision fails", not ok and any("'vector', not vision" in r for r in reasons))
flat = json.loads(json.dumps(G2_DOC))
flat["sheets"][0]["title_block"]["sheet_number"] = {"value": "A101", "method": "vision"}
ok, reasons = gates.evaluate_g2({"status": "needs_review", "result": {"output": flat}}, "A101", "4")
check("a method outside the provenance object is not a vision method (the schema's nesting is what is read)",
      not ok and any("sheet_number method None" in r for r in reasons) and not any("revision_id" in r for r in reasons))
ok, reasons = gates.evaluate_g2({"status": "failed", "failure": {"code": "x", "message": "boom"}, "result": {"output": None}}, "A101", "4")
check("a failed job fails with the failure named", not ok and "boom" in reasons[0])

reset(status_sequence=["running"])
rc, out = run(["g2"] + INSTANCE + COMMON + ["--timeout", "0.4"])
record, _, _ = latest("G2")
check("no terminal status in time fails and never cancels", rc == 1 and record["reasons"][0].startswith("no terminal status")
      and not [e for e in LOG if e[1].endswith("/cancel")] and len(posts("/jobs")) == 1)
reset(submit_status=429)
rc, out = run(["g2"] + INSTANCE + COMMON)
record, _, _ = latest("G2")
check("a 429 on submit fails and is not retried", rc == 1 and len(posts("/jobs")) == 1 and record["submit_status"] == 429)

print("-- G3 passes on an OCR-read, indexed sheet")
reset(result={"status": "needs_review", "requires_human_review": True, "failure": None,
              "provenance_summary": "1 of 1 sheets indexed; 1 via OCR", "result": {"output": G3_OUT}})
rc, out = run(["g3"] + INSTANCE + COMMON + ["--heavy-endpoint", ""])
record, json_path, md_path = latest("G3")
check("exit 0 and [PASS]", rc == 0 and "[PASS] G3 PASS" in out, out[-400:] if rc else "")
up = posts("/uploads")
check("exactly one upload of the PDF bytes, with the file's sha and a qe session id",
      len(up) == 1 and up[0][3]["sha256"] == record["observed"]["document"]["sha256"]
      and up[0][3]["session_id"].startswith("qe-g3-") and up[0][3]["head"] == b"%PDF-" and up[0][3]["bytes"] > 1000)
check("the upload carried the instance token and no job was cancelled", up[0][2] == f"Bearer {TOKEN}" and not [e for e in LOG if e[1].endswith("/cancel")])
scrolls = posts(f"/collections/alis_session_{up[0][3]['session_id']}/points/scroll")
check("the session collection was read through scroll, not written", len(scrolls) == 1 and not [e for e in LOG if "upsert" in e[1]])
check("the record holds the sheet row, the collection name and the excerpt",
      record["observed"]["sheet_rows"][0]["method"] == "ocr" and record["observed"]["session_collection"].startswith("alis_session_qe-g3-")
      and record["observed"]["collection_points"] == 1 and record["decision"] == "PASS")
check("evidence never carries the token", evidence_clean("G3"))

print("-- G3 decisions and refusals")
g3_result = {"status": "needs_review", "result": {"output": G3_OUT}}
ok, reasons = gates.evaluate_g3(g3_result, ["roof plan\nROOF AREA 6, 100 SF"], "A201", "ROOF AREA 6,100 SF")
check("text with a different spacing after the comma fails (the OCR did not read it as planted)", not ok)
ok, reasons = gates.evaluate_g3(g3_result, ["ROOF AREA 6100 SF"], "A201", "ROOF AREA 6,100 SF")
check("the comma itself is not required", ok, "; ".join(reasons))
deferred = json.loads(json.dumps(G3_OUT))
deferred["sheets"][0].update(method="none", state="deferred", chars=0, sheet_number="p1", note="not read: the heavy model stayed resident")
ok, reasons = gates.evaluate_g3({"status": "needs_review", "result": {"output": deferred}}, [], "A201", "ROOF AREA 6,100 SF")
check("a deferred sheet fails with the method, state, chars, number and index all named", not ok and len(reasons) == 5, "; ".join(reasons))
ok, reasons = gates.evaluate_g3(g3_result, None, "A201", "ROOF AREA 6,100 SF")
check("an unreadable session collection fails", not ok and any("could not be read" in r for r in reasons))
reset()
rc, out = run(["g3"] + INSTANCE + COMMON + ["--heavy-endpoint", URL])
check("something answering on the heavy endpoint refuses G3 before any upload", rc == 2 and "heavy endpoint" in out and not posts("/uploads"))

print("-- G4 through injected embedder and store fakes")
def _vec(head):
    """A 768-d vector whose first three components carry the meaning; the rest are zero, so the cosine is the
    same as for the short form and the dimension check sees the deployment's 768."""
    return head + [0.0] * (768 - len(head))


VEC = {gates.G4_PAIRS[0][0]: _vec([1.0, 0.0, 0.0]), gates.G4_PAIRS[0][1]: _vec([0.9, 0.4359, 0.0]),
       gates.G4_PAIRS[1][1]: _vec([0.3, 0.0, 0.954])}


class FakeStore:
    instances: list = []

    def __init__(self, url, collection, dim):
        self.url, self.collection, self.dim, self.points, self.deleted = url, collection, dim, [], False
        self.ensured = None
        FakeStore.instances.append(self)

    def ensure_collection(self, dim=None):
        self.ensured = dim or self.dim

    def upsert(self, points):
        self.points += points
        return len(points)

    def count(self):
        return len(self.points)

    def search(self, query, k=5, ids=None):
        class Hit:
            def __init__(self, payload, score):
                self.payload, self.score = payload, score
        scored = [Hit(p.payload, gates.cosine(query, p.vector)) for p in self.points]
        scored.sort(key=lambda h: h.score, reverse=True)
        return scored[:k]

    def _ensure(self):
        store = self

        class Client:
            def delete_collection(self, collection_name):
                store.deleted = collection_name
        return Client()


def fake_embed(texts):
    return [VEC[t] for t in texts]


DEPS = (fake_embed, lambda url, collection, dim: FakeStore(url, collection, dim))
reset()
rc, out = run(["g4", "--tree", str(ROOT), "--qdrant-url", URL] + COMMON, g4_deps=DEPS)
record, _, _ = latest("G4")
store = FakeStore.instances[-1]
check("exit 0 and [PASS] with dims, cosines and the ranked search recorded", rc == 0 and record["decision"] == "PASS"
      and record["observed"]["dims"] == [768] and record["observed"]["on_topic_cosine"] > 0.55 > record["observed"]["off_topic_cosine"]
      and [h["text"] for h in record["observed"]["search"]] == [gates.G4_PAIRS[0][0], gates.G4_PAIRS[0][1], gates.G4_PAIRS[1][1]],
      out[-400:] if rc else "")
check("the store was a fresh alis_qe_g4 collection on the disposable URL, ingested through ingest_documents, then deleted",
      store.collection.startswith("alis_qe_g4_") and store.url == URL and len(store.points) == 3 and store.ensured == 768
      and store.points[0].payload["doc_type"] == "qe_fixture" and store.deleted == store.collection)
check("the record names the ingest summary and the deletion", record["observed"]["ingest"]["points_upserted"] == 3
      and record["observed"]["collection_deleted"] is True)
ok, reasons, measured = gates.evaluate_g4([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.5, 0.5, 0.0]], 768, 0.55,
                                          [{"text": "a", "score": 1}] * 3, None, None)
check("three-dimensional vectors against a 768 deployment fail on dimension, not on a crash",
      not ok and any("dimensions [3]" in r for r in reasons))
reset()
rc, out = run(["g4", "--tree", str(ROOT), "--qdrant-url", "http://127.0.0.1:6333"] + COMMON, g4_deps=DEPS)
check("the deployment's Qdrant port is refused for G4", rc == 2 and "vector_store_url" in out)
reset()
rc, out = run(["g4", "--tree", str(ROOT), "--qdrant-url", "http://192.0.2.4:6333"] + COMMON, g4_deps=DEPS)
check("a non-loopback Qdrant is refused for G4", rc == 2 and "not loopback" in out)
ok, reasons, measured = gates.evaluate_g4([[1.0, 0.0], [0.0, 1.0], [0.5, 0.5]], 768, 0.55, [], 2169, 2169)
check("wrong dimensions and a missing search fail", not ok and any("dimensions" in r for r in reasons) and any("3" in r for r in reasons))
ok, reasons, measured = gates.evaluate_g4(list(VEC.values()), 768, 0.55,
                                          [{"text": gates.G4_PAIRS[0][0], "score": 1.0}, {"text": gates.G4_PAIRS[1][1], "score": 0.9},
                                           {"text": gates.G4_PAIRS[0][1], "score": 0.3}], 2169, 2170)
check("a mis-ranked search and a changed curated count both fail", not ok and any("paraphrase" in r for r in reasons)
      and any("curated" in r for r in reasons))
ok, reasons, measured = gates.evaluate_g4([[1.0, 0.0, 0.0], [0.7, 0.714, 0.0], [0.3, 0.0, 0.954]], 3, 0.75,
                                          [{"text": gates.G4_PAIRS[0][0], "score": 1.0}, {"text": gates.G4_PAIRS[0][1], "score": 0.7},
                                           {"text": gates.G4_PAIRS[1][1], "score": 0.3}], None, None)
check("an on-topic pair under the floor fails", not ok and any("on-topic" in r for r in reasons))

print("-- G5 with a fake docker and a vLLM stand-in")
FAKE_DOCKER = WORK / "docker"
STATE = WORK / "docker-state"
FAKE_DOCKER.write_text(f"""#!/bin/sh
# A docker stand-in: records every invocation, answers inspect/run/logs/stop/rm from a state file.
echo "$@" >> "{STATE}.calls"
case "$1 $2" in
  "image inspect") [ -f "{STATE}.noimage" ] && exit 1; echo sha256:feedface; exit 0 ;;
  "run "*|run*) echo "{STATE}.running" > /dev/null; touch "{STATE}.running"; echo 0123456789ab; exit 0 ;;
esac
case "$1" in
  inspect) if [ -f "{STATE}.running" ]; then echo "running 0"; else echo "exited 0"; fi; exit 0 ;;
  logs) echo "INFO Loading weights took 61.2 seconds"; echo "INFO GPU KV cache size: 1,000 tokens"; echo "INFO Application startup complete."; exit 0 ;;
  stop) rm -f "{STATE}.running"; echo "$3"; exit 0 ;;
  rm) echo "$2"; exit 0 ;;
esac
exit 1
""")
FAKE_DOCKER.chmod(FAKE_DOCKER.stat().st_mode | stat.S_IEXEC)
HF = WORK / "hf"
(HF / "hub" / ("models--" + gates.G5_MODEL.replace("/", "--")) / "snapshots" / "abc").mkdir(parents=True)
PLUGIN = WORK / "super_v3_reasoning_parser.py"
PLUGIN.write_text("# plugin stand-in\n")
G5 = ["g5", "--docker", str(FAKE_DOCKER), "--hf-cache", str(HF), "--plugin", str(PLUGIN), "--port", str(PORT),
      "--ready-timeout", "5", "--completion-timeout", "5"]


def calls():
    return (STATE.with_suffix(".calls").read_text().splitlines() if STATE.with_suffix(".calls").exists() else [])


def nothing_started():
    """Only image inspections, which pull nothing, may have happened."""
    return all(c.startswith("image inspect") for c in calls())


def clear_docker():
    for suffix in (".calls", ".running", ".noimage"):
        p = STATE.with_suffix(suffix)
        if p.exists():
            p.unlink()


# The stand-in already listens on PORT, which is exactly what G5 refuses first; so for the refusal checks use
# a port nobody listens on, and for the pass check accept that the stand-in is "the server that came up".
reset()
clear_docker()
rc, out = run(G5 + COMMON)
check("a port already listening is refused and no container is started", rc == 2 and "already listening" in out and nothing_started())
free = gates._free_port()
reset(ps=[{"name": "qwen3-vl:32b-instruct-q8_0", "size": 35e9, "size_vram": 35e9}])
clear_docker()
rc, out = run(["g5", "--docker", str(FAKE_DOCKER), "--hf-cache", str(HF), "--plugin", str(PLUGIN), "--port", str(free),
               "--ready-timeout", "5"] + COMMON)
check("a resident Ollama model is refused", rc == 2 and "resident" in out and nothing_started())
reset()
clear_docker()
rc, out = run(["g5", "--docker", str(FAKE_DOCKER), "--hf-cache", str(HF), "--plugin", str(PLUGIN), "--port", str(free),
               "--ready-timeout", "5"] + COMMON[:2] + ["--meminfo", str(LOW_MEMINFO)] + COMMON[4:])
check("too little available memory is refused", rc == 2 and "GiB is under" in out and nothing_started())
reset()
clear_docker()
STATE.with_suffix(".noimage").touch()
rc, out = run(["g5", "--docker", str(FAKE_DOCKER), "--hf-cache", str(WORK / "nohf"), "--plugin", str(WORK / "noplugin"),
               "--port", str(free), "--ready-timeout", "5"] + COMMON)
check("a missing image, snapshot and plugin are each named, and nothing is pulled",
      rc == 2 and "not present locally" in out and "snapshot" in out and "plugin missing" in out and nothing_started())
reset()
clear_docker()
rc, out = run(["g5", "--docker", str(FAKE_DOCKER), "--hf-cache", str(HF), "--plugin", str(PLUGIN), "--port", str(free),
               "--ready-timeout", "5"] + COMMON + ["--ollama-url", "http://127.0.0.1:1"])
check("unknown Ollama residency is refused", rc == 2 and "residency is unknown" in out)

# The pass path: the fake docker "starts" a container and the stand-in on PORT is what the runner then finds serving.
# PORT is listening before the run, so the first refusal fires; exercise the serve path by bypassing that one check.
reset(vllm_ready_after=2)
clear_docker()
_real_listening = gates._listening
gates._listening = lambda host, port: False if port == PORT and not STATE.with_suffix(".running").exists() else _real_listening(host, port)
try:
    rc, out = run(G5 + COMMON)
finally:
    gates._listening = _real_listening
record, json_path, md_path = latest("G5")
run_calls = [c for c in calls() if c.startswith("run ")]
check("exit 0 and [PASS] after the server answered /v1/models and one completion", rc == 0 and record["decision"] == "PASS", out[-500:] if rc else "")
check("one docker run with the historical recipe bound to loopback", len(run_calls) == 1
      and f"-p 127.0.0.1:{PORT}:8000" in run_calls[0] and "--gpu-memory-utilization 0.75" in run_calls[0]
      and "--restart no" in run_calls[0] and "--reasoning-parser super_v3" in run_calls[0] and "--max-model-len 131072" in run_calls[0]
      and all(e in run_calls[0] for e in gates.G5_ENV) and f"{PLUGIN}:/app/super_v3_reasoning_parser.py" in run_calls[0]
      and run_calls[0].split()[-1] == "qwen3_coder")
check("one completion, temperature 0, the documented question", len(posts("/v1/chat/completions")) == 1
      and posts("/v1/chat/completions")[0][3]["messages"][0]["content"] == gates.G5_QUESTION
      and posts("/v1/chat/completions")[0][3]["temperature"] == 0)
check("the container was stopped and removed before the record was written, and the record says so",
      any(c.startswith("stop ") for c in calls()) and any(c.startswith("rm ") for c in calls())
      and record["observed"]["teardown"]["container_after"] != "running" and record["observed"]["teardown"]["stop"][0] == 0
      and "after_teardown" in record["memory"])
check("the record holds the models list, the completion, the marked log lines and the memory samples",
      record["observed"]["models"]["data"][0]["id"] == gates.G5_SERVED_NAME
      and record["observed"]["completion"]["body"]["usage"]["completion_tokens"] == 9
      and any("Loading weights" in line for line in record["observed"]["logs"]["marked"])
      and record["memory"]["during"]["samples"] >= 1 and record["observed"]["load_seconds"] >= 0)
check("the ready timeline shows the 503s gave way to 200", any(t.get("server") == "ready" for t in record["observed"]["timeline"]))
check("evidence never carries a token or an authorization header", evidence_clean("G5"))

print("-- G5 decisions")
good = {"status": 200, "body": SCN["vllm_completion"]}
ok, reasons = gates.evaluate_g5(SCN["vllm_models"], good, "391")
check("the documented pass", ok and reasons == [])
only_reasoning = json.loads(json.dumps(good))
only_reasoning["body"]["choices"][0]["message"]["content"] = ""
ok, reasons = gates.evaluate_g5(SCN["vllm_models"], only_reasoning, "391")
check("a number that appears only in the reasoning fails, and says so", not ok and any("only in the reasoning" in r for r in reasons))
wrong = json.loads(json.dumps(good))
wrong["body"]["choices"][0]["message"].update(content="400", reasoning_content="")
wrong["body"]["usage"]["completion_tokens"] = 0
ok, reasons = gates.evaluate_g5({"data": [{"id": "other"}]}, wrong, "391")
check("a wrong model list, no tokens and a wrong answer are all named", not ok and len(reasons) == 3, "; ".join(reasons))
ok, reasons = gates.evaluate_g5(SCN["vllm_models"], {"status": 500, "body": {"error": "x"}}, "391")
check("a failed completion fails", not ok and any("answered 500" in r for r in reasons))

reset(vllm_ready_after=99)
clear_docker()
gates._listening = lambda host, port: False if port == PORT and not STATE.with_suffix(".running").exists() else _real_listening(host, port)
try:
    rc, out = run(G5 + COMMON + ["--ready-timeout", "0.5"])
finally:
    gates._listening = _real_listening
record, _, _ = latest("G5")
check("a server that never comes up fails, and the container is still torn down",
      rc == 1 and "did not answer 200" in record["reasons"][0] and any(c.startswith("stop ") for c in calls())
      and not posts("/v1/chat/completions"))

print("-- the historical recipe is intact")
cmd = gates.g5_command("docker", "n", 8000, "/hf", "/p.py", gates.G5_IMAGE)
check("the serve arguments match the historical container, in order",
      cmd[cmd.index(gates.G5_IMAGE) + 1:] == gates.G5_SERVE_ARGS and gates.G5_SERVE_ARGS[gates.G5_SERVE_ARGS.index("--gpu-memory-utilization") + 1] == "0.75"
      and "--speculative_config" in gates.G5_SERVE_ARGS and json.loads(gates.G5_SERVE_ARGS[gates.G5_SERVE_ARGS.index("--speculative_config") + 1])["method"] == "mtp")

server.shutdown()
print(f"\n=== test_hardware_gates: {'PASS' if PASS else 'FAIL'} ===")
sys.exit(0 if PASS else 1)
