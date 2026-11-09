# Ollama bring-up (Spark)

The fast path to a working OpenAI-compatible endpoint. Run ON THE SPARK after the box arrives.
Nothing here runs on a development PC.

## Steps

1. **Install Ollama** (Linux):
   ```bash
   curl -fsSL https://ollama.com/install.sh | sh
   ```

2. **Pull every model from the manifest:**
   ```bash
   cd ~/alis-orchestrator
   PY=.venv/bin/python bash compute/serving/pull_models.sh
   ```
   `pull_models.sh` reads `compute/models.yaml` and runs `ollama pull <ollama_tag>` for each entry
   (everyday, heavy, vision, embedding). `ollama pull` is idempotent — safe to re-run.

3. **Confirm the OpenAI-compatible endpoint** (Ollama serves it at `:11434/v1`):
   ```bash
   curl http://localhost:11434/v1/models
   curl http://localhost:11434/v1/chat/completions -d '{
     "model": "qwen3:30b-a3b-instruct",
     "messages": [{"role":"user","content":"/no_think reply: spark up"}],
     "max_tokens": 64
   }'
   ```

4. **Point config at it.** In `config.spark.yaml` set the `*_endpoint` keys to
   `http://localhost:11434/v1` and the `*_name` keys to the Ollama tags from the manifest, then:
   ```bash
   ALIS_CONFIG=spark .venv/bin/python scripts/check_env.py
   ```

## When to graduate to vLLM
Ollama is for bring-up and validation. For production throughput move to `vllm_production/`
(one `vllm serve` per model). The system doesn't care which is behind the endpoint — it only
reads `load_config()`.

> Re-verify tags in `models.yaml` first — newer Qwen3.x may be current at deploy.
