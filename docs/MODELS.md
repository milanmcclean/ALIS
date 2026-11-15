# Models

Every installed model runs on the compute node. Nothing is sent to an outside service unless a deployment turns on external AI providers (`ALIS_AI_PROVIDERS_ENABLED=1`) and a user chooses one for a request; see [SECURITY.md](../SECURITY.md#trust-boundaries). Routing is read from `config/config.spark.yaml` at runtime; `orchestrator/compute/models.yaml` records the plan and feeds the bring-up scripts, but the orchestrator doesn't read it.

## Installed models

Parameters, quantization, and context length are as `ollama show` reported them at commissioning. State is install inventory, not current GPU residency.

| Model | Role | Parameters | Quantization | Context | Tier | Serving | Size | State |
|---|---|---|---|---|---|---|---|---|
| `qwen3:30b-a3b-instruct-2507-q8_0` (qwen3moe) | Planning, Q&A, drafting | 30.5B | Q8_0 | 262,144 | `everyday`, and `heavy` until vLLM is up | Ollama :11434 | 32 GB | Installed; load on demand |
| `qwen3-vl:32b-instruct-q8_0` (qwen3vl) | Plan review's vision read, and the OCR alternative when `vision_backend: qwen3vl`; any user may also choose it to answer | 33.4B | Q8_0 | 262,144 | `vision` | Ollama :11434 | 35 GB | Installed; load on demand. Not the default for scans |
| `nomic-embed-text` (nomic-bert) | 768-dimension embeddings for retrieval | 137M | F16 | 2,048 | none | Ollama :11434 | 274 MB | Installed; load on demand |
| NVIDIA Nemotron-Parse v1.1 | OCR and layout for scanned sheets. The default `vision_backend` | n/a | bfloat16 | n/a | none | `compute/serving/nemotron_parse/serve.py`, :8100 | 3.6 GB | Installed; load on demand |

## Planned, not running

| Model | Role | Tier | Serving | State |
|---|---|---|---|---|
| NVIDIA Nemotron 3 Super 120B-A12B NVFP4, 80 GB on disk, 88 layers | Heavy reasoning | `heavy` | vLLM :8000 | Historical run on this hardware, then stopped. Not a current serving proof. Coexistence utilization unmeasured. Repoint `model_tiers.heavy` to use it |
| FLUX.1 Kontext [dev] | Rendering refinement | `image` | ComfyUI :8188, on demand | Not stood up. **Needs a commercial licence before any client-facing use** |

Queries, OCR, and embedding all work without either.

## Tier routing

`schemas.common.ModelTier` is `everyday | heavy | vision | image`. Each application has a fixed tier in `app/orchestrator/orchestrator.py`, and a Reasoner step can escalate to `heavy` on reasoning-heavy wording or length.

| Application | Tier |
|---|---|
| `general_assist` (plain chat, knowledge Q&A, research) | `everyday` |
| `checklist_check`, `checklist_draft`, `document_markup` | `heavy` |
| `document_read`, `document_ingest`, `plan_review` | `vision` |
| `rendering_refinement` | `image` |

All LLM traffic uses the OpenAI-compatible API, so moving between Ollama and vLLM is a config change. `resolve_tier` (`app/agents/core/base.py`) reads `model_tiers` first. A tier with a `fallback_endpoint` uses its primary only when `vllm_resident()` returns `True`:

```python
overrides = cfg.get("model_tiers") or {}
if t in overrides:
    o = overrides[t]
    if o.get("fallback_endpoint") or o.get("fallback_model"):
        if resident is True:                      # vllm_resident() probed the primary
            return o["endpoint"], o["model"]
        return o.get("fallback_endpoint", o["endpoint"]), o.get("fallback_model", o["model"])
    return o["endpoint"], o["model"]
```

An unknown or negative residency falls back, so an indeterminate probe can never select the heavy model.

## Choosing a model

Each user picks which installed model answers them, from a label under the message box, within what the admin allows and what fits in memory. A switch shows how long the load took, and the model that answered is named in each answer's provenance.

## The vLLM-versus-ingest constraint

**Heavy model work or OCR ingest, never both.** The CPU and GPU share one 121 GiB memory pool. Memory figures below are from hardware commissioning, not a current serving measurement:

| Load | Memory |
|---|---|
| Nemotron 120B weights alone | 75 GiB |
| vLLM serving it | about 92.5 GiB |
| vLLM with an idle Nemotron-Parse | about 100 GiB |
| Qwen3 30B, Qwen3-VL 32B on Ollama | 32 GB, 35 GB on disk. Resident with the default 262,144-token context, the 30B took about 59 GB at G1 and the 32B about 104 GB at G2 ([VALIDATION.md](../VALIDATION.md#hardware-and-model-gates-g1g6)) |

Running vLLM, a full corpus ingest, and a measurement sweep together ended in `NV_ERR_NO_MEMORY`. Nemotron 120B also can't share the box with a 32 GB Ollama model, so the plan was sequential from the start.

**How each path honors it:**

- **Upload OCR holds automatically.** Before reading each scanned sheet, `app/uploads/pipeline.py` probes `upload.vllm_guard_endpoint`. While anything answers there, OCR waits, reporting the stage `waiting_for_gpu`. After `vllm_guard_wait_s` (15 minutes by default, per sheet) a sheet is reported as `deferred`, not read, and the job goes to review. Text-layer sheets index either way, because they only need the small embedder.
- **Batch ingest doesn't check.** `ingest_corpus.py` and `ingest_blind.py` have no guard. Stopping vLLM before running them is on the operator, as [INSTALLATION.md](../INSTALLATION.md) says.
- **The guard's blind spot:** a probe that times out reads as "not resident", the same as nothing listening. A vLLM process too busy to answer within 2 seconds wouldn't hold OCR.

## Loading and unloading

The admin console loads a model onto the compute node or unloads it (`POST /api/admin/models/load` and `/unload`). The
BFF admits a load only for a model in the allowed set that fits in the memory free now. It refuses a second operation on
a model while one is running, records each in the audit log, and calls a model loaded or unloaded only once the node's
own `/models` inventory says so; otherwise it reports the request as pending. The orchestrator's `POST /models/load`
warms a model, and `POST /models/unload` sets Ollama's `keep_alive` to 0, leaving the weights installed. Unload reads
residency back from `/api/ps` and reports it as unknown if it can't. A node without the unload endpoint answers 404, and
the console reports that the node doesn't support it. Both paths have run only against a stub node and a simulated model
server.

## Swapping a model

Change `model_tiers` for an LLM. An embedder with a different dimension also means re-creating the collection, and the orchestrator refuses to start on a proven mismatch. [ADD-A-BACKEND.md](ADD-A-BACKEND.md) covers each case.
