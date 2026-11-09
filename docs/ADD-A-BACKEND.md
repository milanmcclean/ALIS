# Add or Swap a Backend

The "as easy as installing an app" guide. ALIS has **one** pluggability convention
(`app/plugins/registry.py`): a typed interface the callers already consume **+** a
decorator-registered builder keyed by a config name. Adding/swapping one of the known kinds
is a **config entry (+ a thin adapter only where the wire shape differs)** — no code surgery.

This is scoped to the finite kinds below — NOT an open plugin system.

## The convention in 20 seconds

```python
from app.plugins import register, make, available

@register("<kind>", "<name>")          # runs at import time
def _build(cfg, **kwargs):             # builder: (cfg) -> instance
    return MyBackend(cfg)

inst = make("<kind>", name, cfg, default="<safe-default>")   # unknown name -> default
available("<kind>")                    # -> ["name", ...]  (surfaced in GET /health.backends)
```

Rules that never change (adapters plug *into* these, never around them):
- **Never fabricate.** A backend returns only what it actually read/produced; unreadable ⇒ omit /
  unresolved. The parser/agents flag; they never guess.
- **Source confinement & service auth** stay in force (`app/security`, `app/auth`).
- Registration happens on import of the module that defines the builders; the `make_*` shim lives
  in that same module, so importing the shim populates the registry.

## After ANY change — verify (the regression gate)

```bash
ALIS_CONFIG=spark .venv/bin/python scripts/baseline.py      # must keep passing
ALIS_CONFIG=spark .venv/bin/python scripts/test_titleblock_crop.py # vision: 16/16
sudo -n systemctl restart alis-orchestrator                        # load code change
systemctl is-active alis-orchestrator                              # -> active
curl -s -m5 -o /dev/null -w '%{http_code}\n' http://localhost:8200/health   # -> 401 (expected-good)
# GET /health (authed) now lists .backends[<kind>] and .embedding_dim
```
If the baseline regresses or health breaks, revert the change (`.bak` files / git) and restart.

> NOTE (model swaps): installing a new model needs a **download**, and a sealed compute node has
> no egress, so the weights are carried in. This guide makes the swap a config+adapter operation.

---

## 1. Heavy / everyday / vision LLM  (e.g. Nemotron-120B, gpt-oss)

**No adapter** — it is the `model_tiers` config table behind the OpenAI-compatible `LLMClient`.

Edit `config/config.spark.yaml → model_tiers:`:
```yaml
model_tiers:
  heavy:
    endpoint: "http://localhost:8000/v1"      # vLLM
    model:    "nvidia/nemotron-3-super"        # --served-model-name from the live server
```
- **Re-enable the dynamic fallback** (route everyday→heavy when vLLM is resident, else Ollama) by
  adding `fallback_endpoint`/`fallback_model` to a tier — `resolve_tier` then probes residency and
  **fails safe to the fallback** when vLLM is down/indeterminate (never selects heavy on an unknown
  signal). Today all tiers are flattened to Ollama :11434 on purpose (vLLM standup deferred).
- **Reasoning budget**: if a new model needs a bigger floor, set `model_min_max_tokens` (the
  Executor/Reasoner budgets live in their agents).
- Verify: `scripts/test_resolve_tier.py` + baseline section B (live completion per tier).

## 2. Embedding model  (e.g. qwen3-embedding)

**Config only IF it stays OpenAI-compatible** (`/embeddings`). ⚠️ **Dimension trap.**

1. Edit `config/config.spark.yaml`:
   ```yaml
   embedding_endpoint: "http://localhost:11434/v1"
   embedding_model:    "<new-model>"
   embedding_backend:  "openai_compat"     # or a registered name (step below) if non-OpenAI
   embedding_dim:      <N>                  # the new model's output dimension
   vector_store_collection: "alis_kb"
   ```
2. **The Qdrant collection must be recreated at the new dim and re-ingested** — vectors of a
   different dimension are incompatible; cosine over mismatched spaces is silently wrong. (Re-ingest
   is an offline job this guide doesn't cover.)
3. The **embedding-dim safety net** enforces this: `Orchestrator.__init__` calls
   `assert_embedding_dim(cfg)` which **fails loud at startup on a proven mismatch**
   (`configured embedding_dim` ≠ live collection dim). It is fail-safe — it does NOT block when the
   dim is unset, Qdrant is unreachable, or the store isn't qdrant. So if you bump `embedding_model`
   but forget to recreate the collection, the orchestrator refuses to start with a clear message
   instead of corrupting retrieval.
4. **Non-OpenAI embedder?** Register one:
   ```python
   # app/rag/embedding.py
   @register("embedding", "myembed")
   def _b(cfg, client=None): return MyEmbedder(cfg)   # .embed(text)->list[float], .probe_dim()
   ```
   then set `embedding_backend: myembed`.
- Verify: orchestrator restarts healthy; `GET /health.embedding_dim.ok == true`; and a simulated
  mismatch (`embedding_dim` set wrong) makes startup fail — see `scripts/test_pluggability.py`.

## 3. OCR / document engine  (e.g. MinerU)

The crop-first **tiling** (whole + title-block corner + edge strips) is engine-agnostic and stays.
Only the **HTTP wire shape** differs, so there are two seams — pick one:

**(a) Reuse the tiling — register an `ocr_transport`** (recommended when the engine is OCR+layout):
```python
# app/parser/vision.py
@register("ocr_transport", "mineru")
def _b(params):
    endpoint, timeout = params["endpoint"], params["timeout"]
    def _post(png_bytes) -> list:
        # POST png to MinerU; NORMALIZE its response to the common element contract:
        #   a list of {"bbox": [x, y, ...], "text": "..."} dicts
        ...
        return elements
    return _post
```
Config: `ocr_transport: mineru` and `parse_endpoint: <mineru-url>`. The existing
`NemotronParseVisionFallback` tiling now feeds MinerU.

**(b) Full custom backend — register a `vision` backend** (when the engine isn't crop-tileable):
```python
@register("vision", "mineru")
def _b(cfg, client=None): return MinerUVisionFallback(cfg, client=client)
```
Implement `read_blind_page(BlindPage) -> VisionResult` filling `ocr_text` (the parser's
never-fabricate extractors read it) or structured fields. Config: `vision_backend: mineru`.
- Verify: `scripts/test_titleblock_crop.py` (16/16) + baseline; `GET /health.backends.vision` /
  `.ocr_transport` lists the new name.

## 4. Serving layer  (Ollama ↔ vLLM, or a non-OpenAI server)

- **Ollama ↔ vLLM: config only.** Both speak the OpenAI-compatible API, so swapping is just the
  `model_tiers` endpoint/model (step 1). Nothing else changes.
- **A non-OpenAI server: register an `llm_transport`** (one adapter; the default is `openai`):
  ```python
  # app/agents/core/base.py
  @register("llm_transport", "mytransport")
  def _b(params):
      # params: {endpoint, api_key, timeout, max_retries}; return a client exposing
      # .chat.completions.create(model, messages, max_tokens, temperature) -> OpenAI-shaped resp
      return MyTransport(params)
  ```
  then set `llm_transport: mytransport`. `LLMClient` resolves the transport by name with
  `default="openai"`, so existing behavior is untouched until you flip the config.
- Verify: baseline section B (live completion); `GET /health.backends.llm_transport`.

---

## Kinds & their interfaces (quick reference)

| kind | config selector | interface the builder returns | default | defining module |
|---|---|---|---|---|
| `llm_transport` | `llm_transport` | OpenAI-shaped chat client | `openai` | `app/agents/core/base.py` |
| `embedding` | `embedding_backend` | `.embed(text)->list[float]` | `openai_compat` | `app/rag/embedding.py` |
| `ocr_transport` | `ocr_transport` | `callable(png)->[{bbox,text}]` | `nemotron_parse` | `app/parser/vision.py` |
| `vision` | `vision_backend` | `VisionFallback.read_blind_page` | `stub` | `app/parser/vision.py` |
| `rendering` | `rendering_backend` | `RenderingBackend.refine` | `stub` | `app/agents/tasks/rendering_refiner.py` |
| `queue` | `queue_backend` | job-queue interface | `memory` | `app/orchestrator/queue.py` |

Model-tier *routing* (`resolve_tier` / `model_tiers`) is already a config table and is deliberately
left in place — forcing it into `make()` would be churn without benefit. Task agents declare themselves
instead (`app/agents/tasks/declare.py`), and tools are the extra kind `tool`, registered with
`register_tool`. Both are in [EXTENDING.md](EXTENDING.md).
