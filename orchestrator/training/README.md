# Training — learning from the organization's 25 years of data

Two paths, scaffolded equally, with a clear division of labor:

- **RAG (`rag/`) — the PRIMARY, always-on learning loop. RAG handles FACTS.** The organization's past
  projects, reference packages, standard details, and correspondence are chunked, embedded, and
  retrieved at query time. New data is simply ingested — no retraining. Every chunk carries
  provenance, so a retrieved fact traces back to its source document (the RAG counterpart of the
  parser's never-fabricate rule). This is how the system *knows things*.

- **Fine-tuning (`finetune/`) — the narrower path. Fine-tuning handles FORMAT / STYLE / VOICE.**
  Scoped LoRA/QLoRA jobs (Unsloth) teach the models the organization's output conventions and how to read
  the organization's own sheets. It does NOT teach facts (that's RAG's job) — it shapes *how* answers are
  produced. Two scoped jobs are documented in `finetune/unsloth_config.md`:
  1. an output-format/voice LoRA on the everyday model, from approved reference packages;
  2. a document-reading LoRA on Qwen3-VL, from the organization's own sheets with verified extractions.

Rule of thumb: **RAG for what is true, fine-tuning for how it should sound and look.** Reach for a
fine-tune only when prompting + RAG cannot get the format/voice right.

Both paths are dry-runnable now (no model pulls, no GPU): `rag/ingestion.py::dry_run` and
`finetune/data_prep.py::dry_run`, both exercised by `scripts/spark_dryrun.py`.
