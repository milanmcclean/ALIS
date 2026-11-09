"""Proof for the BFF's half of image refinement and of the extraction report: real routes and a real stand-in
orchestrator over HTTP. Run from the repository root with ./build.sh."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

import store  # noqa: E402

store.DB_PATH = Path(tempfile.mkdtemp(prefix="render-forward-")) / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import main  # noqa: E402
import reports  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app)
PASSED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


class Orch:
    sources: list = []
    auth: list = []
    deleted: list = []
    images = {"job-a": b"PNGDATA"}
    hold = False


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, data=b"{}"):
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        Orch.auth.append(self.headers.get("Authorization"))
        if Orch.hold:
            return self._send(404, json.dumps({"detail": "Not Found"}).encode())
        if body == b"not an image":
            return self._send(415, json.dumps({"detail": "That file isn't a readable image."}).encode())
        Orch.sources.append(body)
        self._send(201, json.dumps({"ref": "rsrc-" + "a" * 32}).encode())

    def do_GET(self):
        job = self.path.split("/")[2]
        if job in Orch.images:
            return self._send(200, Orch.images[job])
        self._send(404)

    def do_DELETE(self):
        Orch.deleted.append(self.path.split("/")[2])
        self._send(200)

    def log_message(self, *args):
        pass


server = HTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
main.ORCH_URL = f"http://127.0.0.1:{server.server_port}"
TOKEN = lambda u: {"Authorization": f"Bearer {S.create_session(u)}"}  # noqa: E731
alice = S.create_user("alice", "pw-Alice-12345!", email="alice@example.com")
bob = S.create_user("bob", "pw-Bobby-12345!", email="bob@example.com")
A, B = TOKEN(alice), TOKEN(bob)

# --- the source goes to the compute node ---
res = client.post("/api/upload", files={"file": ("house.png", b"PNGBYTES", "image/png")}, headers=A)
check("an image is forwarded", res.status_code == 200 and Orch.sources == [b"PNGBYTES"], res.text)
check("with the service token", Orch.auth[-1] == "Bearer test-only-token", str(Orch.auth))
check("and answers with the compute node's reference", res.json()["path"].startswith("rsrc-") and res.json()["filename"] == "house.png")
res = client.post("/api/upload", files={"file": ("x.png", b"not an image", "image/png")}, headers=A)
check("what it refuses is relayed", res.status_code == 415 and "readable image" in res.text, res.text)
check("no session, no upload", client.post("/api/upload", files={"file": ("x.png", b"x", "image/png")}).status_code == 401)
main.MAX_RENDER_SOURCE_BYTES = 4
res = client.post("/api/upload", files={"file": ("x.png", b"123456", "image/png")}, headers=A)
check("too large is refused here", res.status_code == 413, res.text)
main.MAX_RENDER_SOURCE_BYTES = 64 * 1024 * 1024

# --- on hold ---
Orch.hold = True
res = client.post("/api/upload", files={"file": ("x.png", b"PNGBYTES", "image/png")}, headers=A)
check("on hold, the upload answers as if it isn't there", res.status_code == 404 and res.json() == {"detail": "Not Found"}, res.text)
Orch.hold = False
import modes  # noqa: E402

check("with the orchestrator down, a flagged mode stays out of the list",
      "rendering_refinement" not in {m["id"] for m in modes.LiveModes(lambda: None).current()})
check("and the others are all there", {"knowledge_qa", "research", "checklist_draft", "document_read"}
      <= {m["id"] for m in modes.LiveModes(lambda: None).current()})

# --- the job carries the choice ---
sent = {}
real_submit = main.gateway.submit_job
main.gateway.submit_job = lambda app, **kw: sent.update(app=app, **kw) or "job-a"
res = client.post("/api/jobs", headers=A, json={"mode": "rendering_refinement", "instruction": "make it dusk",
                                                "files": ["rsrc-" + "a" * 32], "refinement_type": "relight"})
cid = res.json()["conversation_id"]
check("the job names the source and the refinement", sent["app"] == "rendering_refinement" and sent["files"] == ["rsrc-" + "a" * 32]
      and sent["parameters"]["refinement_type"] == "relight", str(sent))
main.gateway.submit_job = real_submit

# --- the result is saved, and only its owner can see it ---
OUTPUT = {"source_image_ref": "rsrc-x", "refinement_type": "relight", "output_image_ref": "render:job-a",
          "provenance": {"note": "x"}}
real_result = main.gateway.result
main.gateway.result = lambda job_id: {"status": "needs_review", "requires_human_review": True, "provenance_summary": "generated",
                                      "result": {"output": OUTPUT}}
res = client.get("/api/jobs/job-a/result", headers=A)
message = S.get_conversation(alice, cid)
saved = client.get(f"/api/conversations/{cid}", headers=A).json()["messages"][-1]
check("the saved message says what it is", "refined image (relight)" in saved["content"] and "review" in saved["content"], saved["content"])
check("and points at its image", saved["meta"]["image_job"] == "job-a")
res = client.get("/api/jobs/job-a/image", headers=A)
check("the owner gets the image", res.status_code == 200 and res.content == b"PNGDATA" and res.headers["content-type"] == "image/png")
check("it isn't cached", res.headers["cache-control"] == "no-store")
check("nobody else does", client.get("/api/jobs/job-a/image", headers=B).status_code == 404)
check("nor without a session", client.get("/api/jobs/job-a/image").status_code == 401)
main.gateway.result = lambda job_id: {"status": "needs_review", "requires_human_review": True, "provenance_summary": "no image",
                                      "result": {"output": {**OUTPUT, "output_image_ref": None,
                                                            "provenance": {"note": "the image service isn't running"}}}}
S.record_job("job-b", cid, alice, "rendering_refinement")
client.get("/api/jobs/job-b/result", headers=A)
saved = client.get(f"/api/conversations/{cid}", headers=A).json()["messages"][-1]
check("no image: it says so, and points at nothing", saved["content"].startswith("No image was made") and "image_job" not in saved["meta"], saved["content"])
main.gateway.result = real_result

# --- deleting the conversation deletes the files ---
check("deleted", client.delete(f"/api/conversations/{cid}", headers=A).status_code == 200)
check("its images and sources go too", set(Orch.deleted) == {"job-a", "job-b"}, str(Orch.deleted))

# --- the extraction report ---
def field(v, verification="unverified"):
    return {"value": v, "provenance": {"verification": verification}}


EXTRACTION = {
    "summary": "Read 2 of 3 sheets from set.pdf.",
    "sheets": [{"page": 1, "sheet_number": "A1.1", "sheet_title": "Site Data", "sheet_type": "building", "method": "vector", "state": "indexed"},
               {"page": 2, "sheet_number": "A9.1", "sheet_title": None, "sheet_type": "building", "method": "ocr", "state": "indexed"},
               {"page": 3, "state": "unread", "note": "nothing legible"}],
    "document_set": {"sheets": [
        {"sheet_number": "A1.1", "title_block": {"project_name": field("Sample"), "document_date": field("2026-01-15")},
         "spaces": [{"name": field("Living"), "area_sqft": field(1012.0)}],
         "callouts": [{"kind": "site_note", "value": field("Setback 5 ft", "flagged")}]},
        {"sheet_number": "A9.1", "title_block": {"project_name": field("Sample")}, "spaces": [], "callouts": []}]},
}
check("an extraction is recognized", reports.is_extraction(EXTRACTION) and not reports.is_extraction({"answer": "x"}))
text = reports.render_extraction(EXTRACTION)
for want, why in (("Read 2 of 3 sheets", "the summary"), ("- Name: Sample\n", "the project, once"), ("- Date: 2026-01-15", "the date"),
                  ("A1.1: Site Data (building, from the text layer)", "a text sheet"), ("A9.1: untitled (building, read by OCR)", "an OCR sheet"),
                  ("Page 3: not read. nothing legible", "a sheet it couldn't read"), ("A1.1: Living, 1012.0 sq ft", "a space and its area"),
                  ("site note: Setback 5 ft (unverified)", "a flagged value, marked as such")):
    check(f"the report shows {why}", want in text, text)
many = {**EXTRACTION, "sheets": [EXTRACTION["sheets"][0]] * 90}
check("a large set is capped, and says how many more", "- and 50 more" in reports.render_extraction(many))
check("the job result uses it", main._derive_content({"output": EXTRACTION}) == text)

print(f"=== test_render_forward: PASS ({len(PASSED)} checks) ===")
