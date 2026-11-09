"""image_dryrun.py — staged image stack validation (no GPU, no ComfyUI, no model pull).

Validates:
  1. image_models.yaml parses and has required fields + license flag.
  2. Each workflow JSON parses and has the expected ComfyUI node structure.
  3. ComfyUIImageBackend constructs against config without connecting.
  4. make_image_backend() returns StubImageBackend on local config.
  5. Orchestrator routes a rendering_refinement Job to RenderingRefinerAgent (via queue).
  6. RenderingRefinerAgent.handle() runs with stub backend — no output, requires_review=True.

Run: ALIS_CONFIG=local python scripts/image_dryrun.py
No GPU, no ComfyUI, no model weights required.
"""
import sys, os, json, uuid
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import yaml
from pathlib import Path
from datetime import datetime, timezone

PASS = True
RESULTS = []

def check(label, ok, detail=""):
    global PASS
    status = "PASS" if ok else "FAIL"
    if not ok:
        PASS = False
    msg = f"  [{status}] {label}" + (f": {detail}" if detail else "")
    RESULTS.append(msg)
    print(msg)

ROOT = Path(__file__).resolve().parent.parent
COMPUTE = ROOT / "compute"
WORKFLOWS_DIR = COMPUTE / "comfyui/workflows"

print("=== image_dryrun — IMAGE STACK READY check ===")

# ── 1. image_models.yaml ────────────────────────────────────────────────────────────
print("\n-- 1. image_models.yaml --")
try:
    manifest_path = COMPUTE / "image_models.yaml"
    with open(manifest_path) as f:
        manifest = yaml.safe_load(f)
    check("image_models.yaml parses", True)
except Exception as e:
    check("image_models.yaml parses", False, repr(e))
    manifest = {}

models = manifest.get("image_models", {})
editing = models.get("editing", {})
upscaler = models.get("upscaler", {})

check("editing model present",      bool(editing),  str(list(models.keys())))
check("editing model name set",     bool(editing.get("name")))
check("editing hf_repo set",        bool(editing.get("hf_repo")))
check("editing VERIFY_AT_DEPLOY",   editing.get("VERIFY_AT_DEPLOY") is True)
check("commercial_license_required flagged",
      editing.get("license", {}).get("commercial_license_required") is True,
      str(editing.get("license")))
check("upscaler model present",     bool(upscaler))
check("upscaler hf_repo set",       bool(upscaler.get("hf_repo")))

# ── 2. ComfyUI workflow JSONs ────────────────────────────────────────────────────────
print("\n-- 2. ComfyUI workflow JSONs --")
EXPECTED_WORKFLOWS = [
    "photoreal_exterior.json",
    "dusk_relight.json",
    "material_refresh.json",
    "upscale_4k.json",
]

for wf_file in EXPECTED_WORKFLOWS:
    wf_path = WORKFLOWS_DIR / wf_file
    try:
        wf = json.loads(wf_path.read_text())
        check(f"{wf_file} parses", True)
        # Every workflow must have at least one LoadImage and one SaveImage node
        types = [n.get("class_type") for n in wf.values()]
        check(f"{wf_file} has LoadImage",  "LoadImage"  in types)
        check(f"{wf_file} has SaveImage",  "SaveImage"  in types)
    except Exception as e:
        check(f"{wf_file} parses", False, repr(e))

# photoreal / dusk / material should also have KSampler; upscale should have UpscaleModelLoader
for wf_file, expected_node in [
    ("photoreal_exterior.json", "KSampler"),
    ("dusk_relight.json",       "KSampler"),
    ("material_refresh.json",   "KSampler"),
    ("upscale_4k.json",         "UpscaleModelLoader"),
]:
    try:
        wf = json.loads((WORKFLOWS_DIR / wf_file).read_text())
        types = [n.get("class_type") for n in wf.values()]
        check(f"{wf_file} has {expected_node}", expected_node in types)
    except Exception:
        pass

# ── 3. ComfyUIImageBackend constructs without connecting ────────────────────────────
print("\n-- 3. ComfyUIImageBackend construct-not-call --")
try:
    from app.agents.tasks.rendering_refiner import ComfyUIImageBackend
    backend = ComfyUIImageBackend(endpoint="http://localhost:8188")
    check("ComfyUIImageBackend constructs", True)
    check("ComfyUIImageBackend.name", backend.name == "comfyui-flux1-kontext", backend.name)
    check("ComfyUIImageBackend.endpoint set", backend.endpoint == "http://localhost:8188")
    check("ComfyUIImageBackend.workflow_dir exists", backend.workflow_dir.is_dir(),
          str(backend.workflow_dir))
except Exception as e:
    check("ComfyUIImageBackend constructs", False, repr(e))

# ── 4. make_image_backend returns stub on local ──────────────────────────────────────
print("\n-- 4. make_image_backend factory --")
try:
    from config.loader import load_config
    from app.agents.tasks.rendering_refiner import make_image_backend, StubImageBackend
    cfg = load_config()
    backend_local = make_image_backend(cfg)
    check("make_image_backend(local) -> StubImageBackend",
          isinstance(backend_local, StubImageBackend), type(backend_local).__name__)

    # Construct with comfyui override
    cfg_comfyui = {**cfg, "image_backend": "comfyui", "comfyui_endpoint": "http://localhost:8188"}
    backend_comfyui = make_image_backend(cfg_comfyui)
    check("make_image_backend(comfyui) -> ComfyUIImageBackend",
          isinstance(backend_comfyui, ComfyUIImageBackend), type(backend_comfyui).__name__)
except Exception as e:
    check("make_image_backend factory", False, repr(e))

# ── 5. Orchestrator routes rendering_refinement → RenderingRefinerAgent ─────────────
print("\n-- 5. Orchestrator routing --")
try:
    from schemas.jobs import Job, JobInput, JobStatus
    from schemas.common import ModelTier
    from schemas.jobs import ApplicationType
    from app.orchestrator.orchestrator import Orchestrator

    cfg = load_config()
    orch = Orchestrator(cfg)  # uses in-memory queue (queue_backend=memory on local)
    job = Job(
        job_id=f"dryrun-render-{uuid.uuid4().hex[:6]}",
        application=ApplicationType.rendering_refinement,
        model_tier=ModelTier.image,
        input=JobInput(
            files=["test_render.png"],
            instruction="make it photorealistic",
            parameters={"refinement_type": "photoreal"},
        ),
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    orch.submit(job)
    result_job = orch.process_next()
    check("Orchestrator routes rendering_refinement", result_job is not None)
    check("Job reached terminal status",
          result_job and result_job.status.value in ("completed", "needs_review", "failed"),
          result_job.status.value if result_job else "None")
    check("RenderingRefinerAgent ran",
          result_job and "rendering_refiner" in " ".join(result_job.log),
          " ".join(result_job.log) if result_job else "None")
except Exception as e:
    check("Orchestrator routes rendering_refinement", False, repr(e))

# ── 6. Agent stub — no output, requires_review ──────────────────────────────────────
print("\n-- 6. RenderingRefinerAgent stub behaviour --")
try:
    from app.agents.tasks.rendering_refiner import RenderingRefinerAgent, StubImageBackend
    cfg = load_config()
    agent = RenderingRefinerAgent(cfg, image_backend=StubImageBackend())
    job2 = Job(
        job_id=f"dryrun-stub-{uuid.uuid4().hex[:6]}",
        application=ApplicationType.rendering_refinement,
        model_tier=ModelTier.image,
        input=JobInput(
            files=["exterior.png"],
            instruction="relight to dusk",
            parameters={"refinement_type": "relight"},
        ),
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    result = agent.handle(job2)
    check("Agent returns TaskResult",   result is not None)
    check("requires_human_review=True", result.requires_human_review is True)
    check("output_image_ref=None (stub)",
          result.output and result.output.output_image_ref is None,
          str(result.output.output_image_ref) if result.output else "no output")
    check("provenance method=generated",
          result.output and result.output.provenance.method.value == "generated")
    check("workflow_ref set",
          result.output and result.output.workflow_ref is not None,
          result.output.workflow_ref if result.output else "None")
except Exception as e:
    check("RenderingRefinerAgent stub", False, repr(e))

print()
overall = "PASS" if PASS else "FAIL"
print(f"=== image_dryrun: IMAGE STACK READY — {overall} ===")
sys.exit(0 if PASS else 1)
