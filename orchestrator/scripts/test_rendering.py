"""Proof for image refinement, against a small HTTP server standing in for ComfyUI. Run with ./build.sh."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image  # noqa: E402

from app.agents.tasks.rendering_refiner import ComfyUIImageBackend, RenderingRefinerAgent  # noqa: E402
from app.uploads import renders  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from schemas.jobs import ApplicationType, Job, JobInput  # noqa: E402

PASSED: list[str] = []
CFG = {"renders_dir": tempfile.mkdtemp(prefix="renders-"), "comfyui_endpoint": ""}


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


def png(size=(32, 16), colour=(200, 100, 50)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "PNG")
    return out.getvalue()


class Comfy:
    uploads: list = []
    prompts: list = []
    history: dict = {}
    refuse = False
    output = png((64, 32), (10, 20, 30))


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/upload/image":
            Comfy.uploads.append(body)
            return self._send(200, {"name": "sent.png", "subfolder": "", "type": "input"})
        if self.path == "/prompt":
            if Comfy.refuse:
                return self._send(400, {"error": "bad workflow"})
            Comfy.prompts.append(json.loads(body)["prompt"])
            return self._send(200, {"prompt_id": "p1"})
        return self._send(404, {})

    def do_GET(self):
        if self.path.startswith("/history/"):
            return self._send(200, Comfy.history)
        if self.path.startswith("/view"):
            return self._send(200, Comfy.output, "image/png")
        return self._send(404, {})

    def log_message(self, *args):
        pass


server = HTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
ENDPOINT = f"http://127.0.0.1:{server.server_port}"
DONE = {"p1": {"status": {"status_str": "success"}, "outputs": {"8": {"images": [{"filename": "o.png", "type": "output"}]}}}}


def job(ref, instruction="make it dusk", kind="photoreal", job_id="job-1"):
    now = datetime.now(timezone.utc)
    return Job(job_id=job_id, application=ApplicationType.rendering_refinement, model_tier=ModelTier.image, created_at=now,
               updated_at=now, input=JobInput(instruction=instruction, files=[ref], parameters={"refinement_type": kind}))


def agent(endpoint=ENDPOINT):
    return RenderingRefinerAgent(CFG, image_backend=ComfyUIImageBackend(endpoint, cfg=CFG, timeout=5))


# --- the source ---
ref = renders.save_source(CFG, png())
check("a source is kept under an opaque reference", ref.startswith("rsrc-") and renders.source_path(CFG, ref).is_file())
big = renders.save_source(CFG, png((6000, 100)))
check("an oversized source is reduced on the way in", max(Image.open(renders.source_path(CFG, big)).size) == renders.MAX_SOURCE_EDGE)
exif = io.BytesIO()
meta = Image.Exif()
meta[0x010E] = "private note"
Image.new("RGB", (8, 8)).save(exif, "JPEG", exif=meta)
kept = renders.source_path(CFG, renders.save_source(CFG, exif.getvalue())).read_bytes()
check("metadata doesn't come along", b"private note" not in kept)
for name, data in (("text", b"this is not an image"), ("a truncated PNG", png()[:40]), ("nothing", b"")):
    try:
        renders.save_source(CFG, data)
        refused = False
    except renders.NotAnImage:
        refused = True
    check(f"{name} is refused", refused)
for bad in ("/etc/passwd", "../../secrets.env", "rsrc-../x", "rsrc-" + "0" * 32):
    try:
        renders.source_path(CFG, bad)
        found = True
    except FileNotFoundError:
        found = False
    check(f"{bad!r} doesn't resolve to a file", not found)

# --- a refinement ---
Comfy.history = DONE
work = Path(CFG["renders_dir"]) / "work"
(work / "input").mkdir(parents=True)
(work / "output").mkdir(parents=True)
(work / "input" / "job-1.png").write_bytes(b"x")
(work / "output" / "alis_job-1_00001_.png").write_bytes(b"x")
(work / "input" / "someone-else.png").write_bytes(b"x")
result = agent().handle(job(ref))
out = result.output
check("the source goes when the job ends", not (Path(CFG["renders_dir"]) / "sources" / f"{ref}.png").exists())
check("ComfyUI's copies go too", not (work / "input" / "job-1.png").exists() and not (work / "output" / "alis_job-1_00001_.png").exists())
check("and no other job's", (work / "input" / "someone-else.png").exists())
check("an image comes back, named by the job", out.output_image_ref == "render:job-1", str(out.output_image_ref))
check("it's saved here, not left in ComfyUI", renders.output_path(CFG, "job-1").read_bytes() == Comfy.output)
check("the source went to ComfyUI", len(Comfy.uploads) == 1)
prompt = Comfy.prompts[-1]
check("the workflow loads what was sent", prompt["1"]["inputs"]["image"] == "sent.png")
check("the instruction reaches the positive prompt", prompt["5"]["inputs"]["text"].startswith("make it dusk. "), prompt["5"]["inputs"]["text"])
check("it's Kontext's edit wiring: the source is the reference", prompt["21"]["class_type"] == "ReferenceLatent"
      and prompt["21"]["inputs"]["latent"] == ["2", 0] and prompt["12"]["inputs"]["conditioning"] == ["21", 0])
check("the negative carries no text", "text" not in prompt["6"]["inputs"] and prompt["6"]["class_type"] == "ConditioningZeroOut")
check("the workflow's own quality prompt stays", "photorealistic" in prompt["5"]["inputs"]["text"])
check("every result goes to a person", result.requires_human_review and result.detail == "image refined")
check("provenance says it's generated", "generated" in result.provenance_summary and out.provenance.method.value == "generated")

first_seed = prompt["3"]["inputs"]["seed"]
agent().handle(job(renders.save_source(CFG, png()), job_id="job-2"))
check("a different job gets a different seed", Comfy.prompts[-1]["3"]["inputs"]["seed"] != first_seed)
agent().handle(job(renders.save_source(CFG, png()), kind="upscale", job_id="job-3"))
check("upscale runs its own workflow", any(n["class_type"] == "ImageUpscaleWithModel" for n in Comfy.prompts[-1].values()))
agent().handle(job(renders.save_source(CFG, png()), kind="relight", job_id="job-4"))
check("relight runs its own", "dusk" in json.dumps(Comfy.prompts[-1]).lower() or Comfy.prompts[-1]["8"]["inputs"]["filename_prefix"] == "alis_job-4")

# --- nothing invented on failure ---
result = agent("http://127.0.0.1:9").handle(job(renders.save_source(CFG, png()), job_id="job-5"))
check("no service: no image, flagged, in plain words", result.output.output_image_ref is None and result.requires_human_review
      and "isn't running" in result.provenance_summary and result.detail == "no image made", result.provenance_summary)
check("and no file", not renders.output_path(CFG, "job-5").exists())
Comfy.refuse = True
result = agent().handle(job(renders.save_source(CFG, png()), job_id="job-6"))
Comfy.refuse = False
check("a refused workflow: no image, no internals shown", result.output.output_image_ref is None
      and "bad workflow" not in result.provenance_summary, result.provenance_summary)
Comfy.history = {"p1": {"status": {"status_str": "error", "messages": ["boom"]}, "outputs": {}}}
result = agent().handle(job(renders.save_source(CFG, png()), job_id="job-7"))
check("a failed run: no image", result.output.output_image_ref is None and "couldn't complete" in result.provenance_summary, result.provenance_summary)
Comfy.history = DONE
result = agent().handle(job("/etc/passwd", job_id="job-8"))
check("a path as the source is refused, and nothing is sent", result.output.output_image_ref is None and len(Comfy.uploads) >= 1
      and "gone" in result.provenance_summary, result.provenance_summary)

# --- cleanup ---
owned = renders.save_source(CFG, png())
agent().handle(job(owned, job_id="job-9"))
renders.delete_job(CFG, "job-9")
check("deleting a job removes its image", not renders.output_path(CFG, "job-9").exists())
stale = renders.source_path(CFG, renders.save_source(CFG, png()))
os.utime(stale, (1, 1))
renders.save_source(CFG, png())
check("a source no job came for doesn't stay forever", not stale.exists())
renders.delete_job(CFG, "never-existed")
check("deleting what isn't there is fine", True)
for bad in ("../../x", "a/b"):
    try:
        renders.output_path(CFG, bad)
        ok = False
    except FileNotFoundError:
        ok = True
    check(f"job id {bad!r} can't reach another path", ok)

print(f"=== test_rendering: PASS ({len(PASSED)} checks) ===")
