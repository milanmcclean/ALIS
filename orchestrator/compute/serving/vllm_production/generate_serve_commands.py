"""Render production vLLM `vllm serve` commands from compute/models.yaml.

The manifest is the single source of truth; this generator turns each model entry into a
concrete serve command with the verified, hard-won requirements baked in:

  * vLLM >= 0.11.0 is REQUIRED for Qwen3-VL (asserted in the generated header).
  * Vision models get --trust-remote-code and a CONSERVATIVE --max-model-len: the ViT
    encoder inflates the KV cache, so an oversized context presents as OOM-as-timeout.
  * Reasoning models get --reasoning-parser qwen3 and may YaRN-extend --max-model-len.
  * Quantization follows the manifest's NVFP4-preferred / FP8-fallback policy on Blackwell.

Run as a script to WRITE one .sh per model under generated/. Imported by scripts/spark_dryrun.py
which validates the rendered commands WITHOUT a GPU or any pull.
"""
from __future__ import annotations

from pathlib import Path

import yaml

VLLM_MIN_VERSION = "0.11.0"  # required for Qwen3-VL

_HERE = Path(__file__).resolve().parent
_MANIFEST = _HERE.parent.parent / "models.yaml"  # compute/models.yaml

# Vision KV-cache is dominated by the ViT encoder — keep the text context conservative.
_VISION_MAX_LEN = 32768


def load_manifest(path: Path | None = None) -> dict:
    return yaml.safe_load(open(path or _MANIFEST))


def _quant_flag(spec: dict) -> list[str]:
    """Map the manifest quantization preference to a vLLM flag (NVFP4 preferred, FP8 fallback)."""
    q = (spec.get("quantization") or "").lower()
    if "nvfp4" in q:
        # NVFP4 is delivered via a pre-quantized checkpoint; vLLM auto-detects it. We pass the
        # explicit flag as documentation of intent; swap to fp8 if only an FP8 ckpt is present.
        return ["--quantization", "modelopt"]  # ModelOpt NVFP4 ckpts; see notes
    if "fp8" in q:
        return ["--quantization", "fp8"]
    return []


def build_command(key: str, spec: dict, manifest: dict) -> str:
    """Render the `vllm serve` command for one model. Pure string assembly — no side effects."""
    port = (manifest.get("ports") or {}).get(key, 8000)
    is_vision = bool(spec.get("vision"))
    is_reasoning = bool(spec.get("reasoning"))
    ctx = _VISION_MAX_LEN if is_vision else int(spec.get("context_length", 32768))

    served_name = str(spec.get("served_model_name") or "")
    if not served_name or served_name.startswith("FILL_"):
        # The running vLLM service is authoritative. Do not guess a name from
        # the manifest role; the operator must export the observed identifier.
        served_name = '${ALIS_VLLM_SERVED_MODEL_NAME:?set to the exact /v1/models id}'
    args: list[str] = [
        "vllm serve", spec["hf_repo"],
        "--served-model-name", served_name,
        "--port", str(port),
        "--max-model-len", str(ctx),
        "--gpu-memory-utilization", str(spec.get("gpu_memory_utilization", 0.90)),
    ]
    if is_vision:
        # Required for Qwen3-VL custom modeling code; --max-model-len kept conservative above.
        args += ["--trust-remote-code"]
        args += ["--limit-mm-per-prompt", "image=8"]
    if is_reasoning:
        # Parser is model-family-specific. Emit only when the manifest names one
        # (Qwen models → "qwen3"); the Nemotron primary's parser is VERIFY_AT_DEPLOY
        # (vLLM may need a different parser or none), so it's left unset here.
        parser = spec.get("reasoning_parser")
        if parser:
            args += ["--reasoning-parser", parser]
    args += _quant_flag(spec)

    # Render as a readable multi-line command.
    head = f"# {key} — {spec.get('description','')}\n# requires vLLM>={VLLM_MIN_VERSION}\n"
    body = args[0] + " " + args[1] + " \\\n"
    rest = args[2:]
    lines = []
    i = 0
    while i < len(rest):
        if rest[i].startswith("--"):
            if i + 1 < len(rest) and not rest[i + 1].startswith("--"):
                lines.append(f"  {rest[i]} {rest[i+1]}")
                i += 2
            else:
                lines.append(f"  {rest[i]}")
                i += 1
        else:
            lines.append(f"  {rest[i]}")
            i += 1
    return head + body + " \\\n".join(lines) + "\n"


def render_all(manifest: dict | None = None) -> dict[str, str]:
    manifest = manifest or load_manifest()
    # Only vLLM-served models get a `vllm serve` command. NIM-served models
    # (e.g. NeMo Retriever OCR) run as their own NVIDIA NIM container — staged and
    # launched separately (see stage-spark-assets.sh).
    return {
        k: build_command(k, spec, manifest)
        for k, spec in manifest["models"].items()
        if (spec.get("serving") or {}).get("engine", "vllm") != "nim"
    }


def main() -> None:
    manifest = load_manifest()
    out = _HERE / "generated"
    out.mkdir(exist_ok=True)
    for key, cmd in render_all(manifest).items():
        f = out / f"serve_{key}.sh"
        f.write_text("#!/usr/bin/env bash\n# GENERATED from compute/models.yaml — do not hand-edit.\n"
                     f"set -euo pipefail\n\n{cmd}")
        print(f"wrote {f}")


if __name__ == "__main__":
    main()
