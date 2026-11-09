# Spark model serving — bring-up → production

Two stages, both keyed off `compute/models.yaml` (the single model manifest):

1. **Bring-up — Ollama** (`ollama_bringup.md`, `pull_models.sh`). Simplest path to a working
   OpenAI-compatible endpoint on the Spark. Pull every model from the manifest, confirm
   `http://localhost:11434/v1` answers. Use this to validate the box and the models end-to-end
   before fighting with production flags.

2. **Production — vLLM** (`vllm_production/`). One `vllm serve` process per model, rendered from
   the manifest by `generate_serve_commands.py`. Higher throughput, the real serving path. Bakes
   in the verified requirements (vLLM>=0.11.0, `--trust-remote-code` for vision, conservative
   `--max-model-len`, `--reasoning-parser qwen3`, NVFP4/FP8 quantization).

## Which endpoint does the rest of the system point at?

`config.spark.yaml` holds the endpoints the platform reads via `config/loader.py`:
- `model_endpoint` / `model_name` — everyday (and, on demand, heavy)
- `vision_model_endpoint` / `vision_model_name` — Qwen3-VL (the parser's vision backend)
- `embedding_endpoint` / `embedding_model` — the embedder for RAG

During bring-up point these at the Ollama port (`:11434/v1`); in production point them at the
per-model vLLM ports from `models.yaml` (`ports:` block — everyday 8000, heavy 8001, vision 8002,
embedding 8003). Nothing else in the system changes — it only ever reads `load_config()`.

> Re-verify model tags in `models.yaml` at deploy. Generations move fast; the manifest is the swap point.
