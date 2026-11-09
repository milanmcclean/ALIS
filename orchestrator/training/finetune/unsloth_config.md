# Fine-tuning with Unsloth (Spark)

Unsloth on the Spark for LoRA/QLoRA. Verified facts driving this choice: Unsloth supports Qwen3
and Qwen3-VL fine-tuning, runs ~1.7× faster with ~60% less VRAM, and exports straight to
GGUF / vLLM / Ollama — so a finished LoRA drops back into the serving path (`compute/serving/`)
with no glue. Use NVFP4 / MXFP8 where supported on Blackwell.

> Fine-tuning is the NARROW path — format / style / voice, not facts. Facts live in RAG. Reach for
> a fine-tune only when prompting + RAG cannot get the output convention right. See `../README.md`.

## Install (on the Spark, at deploy)
```bash
pip install unsloth   # plus a torch matching the Blackwell CUDA stack
```

## Job 1 — output-format / voice LoRA (everyday model)
- **Base:** the `everyday` model from `compute/models.yaml` (`Qwen/Qwen3-30B-A3B-Instruct-2507`).
- **Goal:** match the organization's writing conventions for narratives / descriptions.
- **Data:** `data_prep.py` over approved reference packages — the "20 real + ~2,000 synthetic" pattern.
  Ground-truth outputs are the organization's approved text; augmentation varies prompts only.
- **Config sketch:**
  ```python
  from unsloth import FastLanguageModel
  model, tok = FastLanguageModel.from_pretrained(
      "Qwen/Qwen3-30B-A3B-Instruct-2507", load_in_4bit=True, max_seq_length=8192)
  model = FastLanguageModel.get_peft_model(
      model, r=16, lora_alpha=16, lora_dropout=0.0,
      target_modules=["q_proj","k_proj","v_proj","o_proj","gate_proj","up_proj","down_proj"])
  # train on training/finetune/data_prep.to_chat_records(...)
  # model.save_pretrained_gguf(...) / push to vLLM or Ollama
  ```

## Job 2 — document-reading LoRA (Qwen3-VL)
- **Base:** the `vision` model (`Qwen/Qwen3-VL-30B-A3B-Instruct`).
- **Goal:** sharpen extraction on the organization's OWN sheet styles (title blocks, conventions).
- **Data:** the organization's sheets paired with VERIFIED extractions (human-confirmed `DocumentSet` values —
  `verification=human_confirmed`). Only verified pairs become ground truth; never the model's own
  unverified guesses (that would teach fabrication).
- **Notes:** Unsloth supports Qwen3-VL vision fine-tuning; keep image resolution / `max_seq_length`
  modest (the ViT encoder is memory-heavy, same KV-cache caution as serving).

## Export → serving
`model.save_pretrained_gguf(...)` or merge + serve under vLLM. Update `compute/models.yaml` to point
the relevant role at the fine-tuned checkpoint, then regenerate the serve commands.

Dry-run of the data layer (no model, no GPU): `data_prep.py::dry_run` (run by `scripts/spark_dryrun.py`).
