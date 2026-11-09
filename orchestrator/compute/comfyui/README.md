# ComfyUI Integration — ALIS Platform

## How the rendering_refiner agent calls ComfyUI

The `RenderingRefinerAgent` (app/agents/tasks/rendering_refiner.py) uses an injected
`image_backend`. When `image_backend=comfyui` (Spark only), it creates a `ComfyUIImageBackend`
that:

1. Selects a workflow JSON from `compute/comfyui/workflows/` based on the job's `RefinementType`.
2. POSTs the workflow (with the source image patched in) to the ComfyUI `/prompt` API endpoint.
3. Polls `/history/{prompt_id}` until the job is complete or times out.
4. Retrieves the output image path and stores it in `RenderJob.output_image_ref`.

The provenance on every output is `method=generated, verification=unverified` — a human
(the user) reviews the result before it is used in client deliverables.

## Memory-contention operating rule
Image generation and large LLM inference share the B200's 192 GB HBM3e. The orchestrator
routes `rendering_refinement` jobs through the `image` tier, which is a separate lane in
the queue — this serializes image and heavy-LLM work automatically. Do NOT manually bypass
the queue to run both simultaneously unless the Spark is confirmed to have headroom.

## Workflow files
Located in `compute/comfyui/workflows/`. Each is a ComfyUI graph JSON:

| File | Purpose |
|---|---|
| `photoreal_exterior.json` | Exterior render → photorealistic FLUX edit |
| `dusk_relight.json` | Relight to golden-hour / dusk mood |
| `material_refresh.json` | Swap material finishes (cladding, glass, etc.) |
| `upscale_4k.json` | 4× upscale via 4x-UltraSharp for client delivery |
