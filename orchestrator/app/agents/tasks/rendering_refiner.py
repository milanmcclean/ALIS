"""Rendering refiner — image-to-image refinement via FLUX.1 Kontext / ComfyUI on the Spark.

Pluggable RenderingBackend (config key `rendering_backend`, registry-driven):
  flux     — the only REAL impl: FLUX.1 Kontext via ComfyUI on the Spark (POSTs the
             workflow JSON to /prompt, polls /history). Requires ComfyUI at
             `comfyui_endpoint` (compute/comfyui/setup.md). Alias: `comfyui`.
  stub     — default on PC; no call, no model, output_image_ref stays None.
  external — HONEST SEAM for a FUTURE rendering/visualization add-on (D5 / Omniverse /
             Iray / external renderers). No-op placeholder — never fabricates output;
             returns a clear "external rendering add-on not configured" note. The
             realistic integration is HANDOFF/export (see rendering_handoff.py), NOT the
             sealed platform driving a renderer internally.

Back-compat: legacy `image_backend: comfyui|stub` is still honoured (mapped onto the
new registry). The agent assembles a RenderJob with provenance method=generated,
verification=unverified — a human (the user) reviews every generated image.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Protocol, runtime_checkable

from schemas.common import ExtractionMethod, ModelTier, Provenance, VerificationState
from schemas.jobs import Job
from schemas.rendering import RefinementType, RenderJob

from app.agents.core import solve as core_solve
from app.uploads import renders
from .base import TaskAgent, TaskResult
from .declare import UIMode, capability


_log = logging.getLogger("alis.rendering")
# On hold until FLUX.1 Kontext's licence is in place. This one config key brings the capability back.
FEATURE_FLAG = renders.FEATURE_FLAG


def _plain_failure(e: Exception) -> str:
    """What a user can act on. The technical detail goes to the log."""
    if isinstance(e, FileNotFoundError):
        return "the source image is gone, so send it again"
    if isinstance(e, TimeoutError):
        return "the image service took too long"
    if type(e).__name__ in ("ConnectionError", "ConnectTimeout", "ReadTimeout"):
        return "the image service isn't running"
    return "the image service couldn't complete this"


# --- Workflow selection ---------------------------------------------------------------

_WORKFLOW_DIR = Path(__file__).resolve().parent.parent.parent.parent / "compute/comfyui/workflows"

_REFINEMENT_WORKFLOWS = {
    RefinementType.photoreal:       "photoreal_exterior.json",
    RefinementType.relight:         "dusk_relight.json",
    RefinementType.material_change: "material_refresh.json",
    RefinementType.upscale:         "upscale_4k.json",
}


def _select_workflow(rtype: RefinementType) -> str:
    return _REFINEMENT_WORKFLOWS.get(rtype, "photoreal_exterior.json")


# --- Pluggable backend seam ----------------------------------------------------------

@runtime_checkable
class RenderingBackend(Protocol):
    """The rendering seam. Any backend (flux, stub, a future external add-on) implements
    `name` + `refine(render_job) -> render_job`. Mirrors the parser's VisionFallback and
    the RAG make_retriever abstractions — config-selected, registry-resolved."""
    name: str

    def refine(self, render_job: RenderJob) -> RenderJob: ...


# --- Backends ------------------------------------------------------------------------

class StubImageBackend:
    """Spark-deferred stand-in. Never fabricates an output — output_image_ref stays None."""
    name = "stub-image-pending-flux-comfyui"

    def refine(self, render_job: RenderJob) -> RenderJob:
        return render_job


class ExternalRenderingBackend:
    """HONEST placeholder for a FUTURE rendering/visualization add-on (D5 / Omniverse /
    Iray / external renderers). Wired to nothing: it NEVER fabricates an image — it leaves
    output_image_ref None and stamps a clear 'not configured' note. The real integration
    path is handoff/export (rendering_handoff.export_handoff), not internal rendering."""
    name = "external-rendering-addon-not-configured"

    def refine(self, render_job: RenderJob) -> RenderJob:
        render_job.provenance = Provenance(
            method=ExtractionMethod.generated, confidence=0.0,
            verification=VerificationState.flagged,
            note="external rendering add-on not configured — use handoff/export to an external tool",
        )
        return render_job


class ComfyUIImageBackend:
    """Real image backend — sends the source to ComfyUI, runs the workflow, and keeps what it makes.

    `comfyui_endpoint` defaults to http://localhost:8188 (ComfyUI default port). The instruction is put at the front
    of the workflow's positive prompt. The result is saved under data/renders, and output_image_ref names the job,
    because ComfyUI's own address means nothing to the user's browser.
    """
    name = "comfyui-flux1-kontext"
    # What the FLUX workflows take without running out of memory. Upscaling has no model of that size.
    GENERATE_LONG_EDGE = 1536

    def __init__(self, endpoint: str = "http://localhost:8188", workflow_dir: Optional[Path] = None,
                 timeout: float = 300.0, cfg: Optional[dict] = None):
        self.endpoint = endpoint.rstrip("/")
        self.workflow_dir = workflow_dir or _WORKFLOW_DIR
        self.timeout = timeout
        self.cfg = cfg or {}

    def _send_source(self, render_job: RenderJob, generating: bool) -> str:
        import requests
        from PIL import Image
        with Image.open(renders.source_path(self.cfg, render_job.source_image_ref)) as image:
            if generating:
                image.thumbnail((self.GENERATE_LONG_EDGE, self.GENERATE_LONG_EDGE))
            body = io.BytesIO()
            image.save(body, "PNG")
        resp = requests.post(f"{self.endpoint}/upload/image", timeout=60, data={"overwrite": "true"},
                             files={"image": (f"{render_job.job_id}.png", body.getvalue(), "image/png")})
        resp.raise_for_status()
        return resp.json()["name"]

    @staticmethod
    def _apply(workflow: dict, name: str, render_job: RenderJob) -> None:
        """Put this job's image and instruction into the workflow's nodes."""
        positive = None
        for node in workflow.values():
            kind = node.get("class_type")
            if kind == "LoadImage":
                node["inputs"]["image"] = name
            elif kind == "KSampler":
                positive = node["inputs"]["positive"][0]
                node["inputs"]["seed"] = int(hashlib.sha256(render_job.job_id.encode()).hexdigest()[:12], 16)
            elif kind == "SaveImage":
                node["inputs"]["filename_prefix"] = f"alis_{render_job.job_id}"
        # The sampler's positive input may be a guidance node, which takes its own conditioning from the prompt.
        node = workflow.get(str(positive))
        while node and node.get("class_type") != "CLIPTextEncode":
            source = node.get("inputs", {}).get("conditioning")
            node = workflow.get(str(source[0])) if source else None
        if node and render_job.instruction.strip():
            node["inputs"]["text"] = f"{render_job.instruction.strip()}. {node['inputs']['text']}"

    def refine(self, render_job: RenderJob) -> RenderJob:
        import requests
        wf_name = render_job.workflow_ref or _select_workflow(
            RefinementType(render_job.refinement_type)
            if isinstance(render_job.refinement_type, str)
            else render_job.refinement_type
        )
        wf_path = self.workflow_dir / wf_name
        if not wf_path.exists():
            raise FileNotFoundError(f"Workflow not found: {wf_path}")

        workflow = json.loads(wf_path.read_text())
        generating = any(n.get("class_type") == "KSampler" for n in workflow.values())
        self._apply(workflow, self._send_source(render_job, generating), render_job)

        resp = requests.post(f"{self.endpoint}/prompt", json={"prompt": workflow}, timeout=30)
        if not resp.ok:
            raise RuntimeError(f"ComfyUI refused the workflow: {resp.text[:300]}")
        prompt_id = resp.json()["prompt_id"]

        deadline = time.time() + self.timeout
        while time.time() < deadline:
            hist = requests.get(f"{self.endpoint}/history/{prompt_id}", timeout=10).json()
            if prompt_id in hist:
                entry = hist[prompt_id]
                state = entry.get("status", {})
                if state.get("status_str") == "error":
                    raise RuntimeError(f"ComfyUI failed: {str(state.get('messages'))[-300:]}")
                for node_out in entry.get("outputs", {}).values():
                    if node_out.get("images"):
                        img = node_out["images"][0]
                        got = requests.get(f"{self.endpoint}/view", timeout=60, params={
                            "filename": img["filename"], "subfolder": img.get("subfolder", ""),
                            "type": img.get("type", "output")})
                        got.raise_for_status()
                        renders.save_output(self.cfg, render_job.job_id, got.content)
                        render_job.output_image_ref = f"render:{render_job.job_id}"
                        render_job.workflow_ref = wf_name
                        return render_job
                raise RuntimeError("ComfyUI finished without an image")
            time.sleep(2)

        raise TimeoutError(f"ComfyUI job {prompt_id} timed out after {self.timeout}s")


# --- Rendering-backend seam (kind "rendering") ---------------------------------------
# Migrated onto the common register/make convention (app/plugins). `flux` is the only REAL impl;
# `external` is the future add-on seam. Same names, same semantics as the prior local dict.
from app.plugins import make as _make, register as _register


@_register("rendering", "flux")
@_register("rendering", "comfyui")          # legacy alias for `flux`
def _make_flux(cfg: dict) -> "ComfyUIImageBackend":
    return ComfyUIImageBackend(endpoint=cfg.get("comfyui_endpoint", "http://localhost:8188"), cfg=cfg)


@_register("rendering", "external")
def _make_external(cfg: dict):
    return ExternalRenderingBackend()


@_register("rendering", "stub")
def _make_stub(cfg: dict):
    return StubImageBackend()


def make_image_backend(cfg: dict) -> RenderingBackend:
    """Registry-driven factory, config-selectable via `rendering_backend: flux|external|stub`.
    Back-compat: falls back to the legacy `image_backend: comfyui|stub` key. Default = stub
    (PC). Unknown names degrade safely to stub."""
    name = cfg.get("rendering_backend") or cfg.get("image_backend") or "stub"
    return _make("rendering", name, cfg, default="stub")


# --- Agent ---------------------------------------------------------------------------

@capability("rendering_refinement", tier=ModelTier.image, feature=FEATURE_FLAG,
            mode=UIMode(label="Image Refinement", blurb="Refine images on a local model.", input="file", order=60))
class RenderingRefinerAgent(TaskAgent):
    name = "rendering_refiner"

    def __init__(self, cfg, solve=core_solve, retriever=None, image_backend=None):
        super().__init__(cfg, solve=solve, retriever=retriever)
        self.image_backend = image_backend or make_image_backend(cfg)

    def handle(self, job: Job) -> TaskResult:
        p = job.input.parameters
        src = (job.input.files[0] if job.input.files else p.get("source_image_ref"))
        if not src:
            return TaskResult(job.application, output=None, requires_human_review=True,
                              provenance_summary="no source image supplied", detail="missing source")
        try:
            rtype = RefinementType(p.get("refinement_type", "other"))
        except ValueError:
            rtype = RefinementType.other

        render_job = RenderJob(
            job_id=job.job_id,
            source_image_ref=src,
            instruction=job.input.instruction or p.get("instruction", ""),
            refinement_type=rtype,
            workflow_ref=p.get("workflow_ref") or _select_workflow(rtype),
            output_image_ref=None,
            provenance=Provenance(
                method=ExtractionMethod.generated, confidence=0.0,
                verification=VerificationState.unverified,
                note=f"image stack pending ({self.image_backend.name})",
            ),
            created_at=datetime.now(timezone.utc),
        )

        failure = None
        try:
            render_job = self.image_backend.refine(render_job)
        except Exception as e:
            _log.error("image refinement failed on %s: %r", self.image_backend.name, e)
            failure = _plain_failure(e)
            render_job.provenance = Provenance(
                method=ExtractionMethod.generated, confidence=0.0,
                verification=VerificationState.flagged,
                note=f"image backend error ({self.image_backend.name}): {failure}",
            )
        finally:
            renders.forget_source(self.cfg, src)
            renders.clean_work(self.cfg, job.job_id)

        done = render_job.output_image_ref is not None
        return TaskResult(
            application=job.application,
            output=render_job,
            requires_human_review=True,  # always: user reviews every render
            provenance_summary=(
                f"image made by {self.image_backend.name}, workflow {render_job.workflow_ref}; generated, not verified"
                if done else f"no image made: {failure or render_job.provenance.note}"
            ),
            detail="image refined" if done else "no image made",
            log=[f"image backend: {self.image_backend.name}",
                 f"workflow: {render_job.workflow_ref}",
                 f"output_ref: {render_job.output_image_ref}"],
        )
