# vLLM production serving

One `vllm serve` process per model, rendered from `compute/models.yaml` by
`generate_serve_commands.py`. Run on the Spark for production throughput (Ollama is bring-up only).

## Generate the serve commands
```bash
cd ~/alis-orchestrator
.venv/bin/python compute/serving/vllm_production/generate_serve_commands.py
# writes generated/serve_<model>.sh for everyday / heavy / vision / embedding
```

## Verified requirements baked into the generated commands
- **vLLM >= 0.11.0** — required for Qwen3-VL (each generated file states this in its header).
- **Vision (Qwen3-VL):** `--trust-remote-code` and a **conservative `--max-model-len` (32768)**.
  The ViT encoder dominates KV-cache; an oversized context surfaces as **OOM-as-timeout**, so do
  NOT bump this without watching memory. `--limit-mm-per-prompt image=8` caps images per request.
- **Reasoning (heavy):** `--reasoning-parser qwen3`; may YaRN-extend `--max-model-len` to 262144.
- **Quantization:** NVFP4 preferred on Blackwell (`--quantization modelopt` for ModelOpt NVFP4
  checkpoints); FP8 fallback (`--quantization fp8`) when only an FP8 checkpoint is present.
- **Unified-memory budget:** the Nemotron primary is rendered with `--gpu-memory-utilization 0.75`,
  the setting G5 passed at: on the measured 121.7 GiB GB10 pool the weights take 75.0 GiB and
  12.9 GiB of KV cache remained. The 0.55 once proposed here, to leave room for one Ollama model,
  Parse and embeddings, was measured on 2026-11-11 and does not hold the weights: vLLM refused to
  start (G6 in VALIDATION.md). Coexistence with the everyday model at 0.75 is not measured; record
  it, with OCR coexistence and failure behavior, before enabling the heavy tier. Other manifest
  entries use their own `gpu_memory_utilization` value or the generator default.

## Run a served model
```bash
bash compute/serving/vllm_production/generated/serve_vision.sh   # binds :8002
```

The Nemotron primary manifest intentionally leaves its vLLM served-model name as
`FILL_FROM_RUNNING_VLLM`. The generated primary command refuses to guess it and
requires the operator to set `ALIS_VLLM_SERVED_MODEL_NAME` to the exact ID returned
by the running `/v1/models` endpoint. This is a read-only qualification step; it
does not start vLLM or change the orchestrator routing.
Then point `config.spark.yaml` `vision_model_endpoint` at `http://localhost:8002/v1` and
`vision_model_name` at `vision` (the served-model-name), and set `vision_backend: qwen3vl`.

> The manifest is the swap point. Re-verify tags at deploy and regenerate.
