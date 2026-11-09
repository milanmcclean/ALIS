# ComfyUI Setup — Spark Deploy Steps

**On hold.** Image Refinement is off until FLUX.1 Kontext's commercial licence is in place: absent from the UI, its jobs refused, and the service not running. To bring it back:

1. Set `image_refinement_enabled: true` in `config/config.spark.yaml`, and restart the orchestrator.
2. Run `sudo systemctl enable --now alis-comfyui`.

Nothing else changes. The flag is the only thing the UI, the job route, and the health report read.

Deploy-time only. Do NOT install ComfyUI on the PC (AMD RX 6700 XT cannot run FLUX).

## Prerequisites
- Spark (DGX Spark, Blackwell B200) with CUDA 12.x driver installed.
- Python 3.11+ in the Spark venv; `uv` available.
- Weights from `compute/image_models.yaml` pulled and checksum-verified.
- **Commercial license purchased** — see `compute/image_models.yaml` header.

## 1. Install ComfyUI
```bash
cd ~/alis-orchestrator
git clone https://github.com/comfyanonymous/ComfyUI compute/comfyui/ComfyUI
cd compute/comfyui/ComfyUI
pip install -r requirements.txt
```

## 2. Place model weights
```
ComfyUI/models/checkpoints/    ← flux1-kontext-dev.safetensors (or TRT engine)
ComfyUI/models/vae/            ← ae.safetensors
ComfyUI/models/clip/           ← clip_l.safetensors
ComfyUI/models/clip/           ← t5xxl_fp8_e4m3fn.safetensors
ComfyUI/models/upscale_models/ ← 4x-UltraSharp.pth
```

## 3. Blackwell FP4 / TensorRT path (preferred)
Install the ComfyUI TensorRT node:
```bash
cd ComfyUI/custom_nodes
git clone https://github.com/comfyanonymous/ComfyUI_TensorRT
pip install -r ComfyUI_TensorRT/requirements.txt
```
Export the FLUX TRT engine (first-run, ~20 min):
```bash
python ComfyUI_TensorRT/export_flux.py --model flux1-kontext-dev.safetensors --precision fp4
```
The engine is cached; subsequent loads are instant.

## 4. Run ComfyUI as a service, on loopback
Install `compute/systemd/alis-comfyui.service`, adjusting its paths and user, and enable it:
```bash
sudo cp compute/systemd/alis-comfyui.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now alis-comfyui
curl -s http://127.0.0.1:8188/system_stats
```
It listens on 127.0.0.1 only: the orchestrator is its one client, and the browser never reaches it. Set
`comfyui_endpoint: "http://localhost:8188"` and `rendering_backend: "flux"` in `config/config.spark.yaml`.

## 5. Validate a sample render
In the UI, open Image Refinement, choose an image and a refinement, and send it. The image appears in the conversation,
flagged for review. The console's `rendering` card turns active once ComfyUI answers.

A source is removed when its job ends, and a result when its conversation is deleted. Both are under `data/renders` on this node. The service runs ComfyUI with its input and output folders under `data/renders/work`, so its own copies go too. Run it another way and they stay.

## Memory-contention rule
The Spark B200 has 192 GB HBM3e, shared between LLMs and image generation. Running the
heavy LLM tier (Qwen3-235B-A22B, ~140 GB) simultaneously with FLUX.1 Kontext (~24 GB BF16
or ~12 GB FP4) may exhaust HBM3e depending on KV-cache size. **Route image jobs through the
orchestrator queue** (which already has a separate `image` tier) so they serialize with heavy
LLM jobs automatically. See `app/orchestrator/queue.py` and `docs/PIPELINE.md`.
