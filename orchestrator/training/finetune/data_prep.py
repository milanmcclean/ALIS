"""Fine-tune data preparation — turn a small set of real, approved examples into a training set.

Implements the documented "20 real + 2,000 synthetic" pattern: a handful of verified, organization-approved
examples seed a larger set via deterministic augmentation (paraphrase/format variation), producing
instruction-tuning records (instruction / input / output). No model is pulled and no training runs
here — this is the data layer, dry-runnable, that the Unsloth jobs consume on the Spark.

Two scoped jobs use this (see unsloth_config.md):
  1. output-format/voice LoRA on the everyday model (from approved reference packages)
  2. document-reading LoRA on Qwen3-VL (from the organization's own sheets + verified extractions)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional


@dataclass
class Example:
    instruction: str
    input: str
    output: str
    source: str  # provenance: which approved artifact this derives from


def _default_augment(ex: Example, n: int) -> list:
    """Deterministic synthetic augmentation — light, label-preserving variation of a REAL example.

    Real augmentation on the Spark can call the everyday model; here we vary deterministically so
    the pipeline is dry-runnable and reproducible. Crucially, the OUTPUT (the approved answer) is
    preserved — we vary phrasing of the prompt/context, never invent new ground-truth.
    """
    variants = []
    prefixes = [
        "", "Please ", "As the organization's standard, ", "Following ALIS conventions, ",
        "For this package, ", "Per office practice, ",
    ]
    for i in range(n):
        p = prefixes[i % len(prefixes)]
        variants.append(Example(
            instruction=(p + ex.instruction).strip(),
            input=ex.input,
            output=ex.output,  # ground truth preserved — never fabricated
            source=f"{ex.source}#aug{i}",
        ))
    return variants


def build_dataset(real_examples: list, n_synthetic: int = 2000,
                  augment_fn: Optional[Callable[[Example, int], list]] = None) -> list:
    """Combine real examples with per-example synthetic augmentation into instruction records."""
    augment_fn = augment_fn or _default_augment
    if not real_examples:
        return []
    per = max(0, n_synthetic // len(real_examples))
    dataset: list = list(real_examples)
    for ex in real_examples:
        dataset.extend(augment_fn(ex, per))
    return dataset


def to_chat_records(dataset: list) -> list:
    """Render to the chat/messages format Unsloth + vLLM consume."""
    records = []
    for ex in dataset:
        user = ex.instruction + (f"\n\n{ex.input}" if ex.input else "")
        records.append({"messages": [
            {"role": "user", "content": user},
            {"role": "assistant", "content": ex.output},
        ], "source": ex.source})
    return records


# --- dry-run ---------------------------------------------------------------------------------

def _sample_real() -> list:
    return [
        Example(
            instruction="Draft the description block for a sample record.",
            input="One-page sample record, reference 420, 100 Example Lane.",
            output="DESCRIPTION: One-page sample record, reference 420, "
                   "for the sample project at 100 Example Lane ...",
            source="approved/sample_record.pdf",
        ),
        Example(
            instruction="Write the checklist summary line for a sample requirement.",
            input="Requirement 5.7 met by the attached sample document.",
            output="REQUIREMENT 5.7: Met by the attached sample document, "
                   "as listed in the example checklist ...",
            source="approved/sample_summary.pdf",
        ),
    ]


def dry_run(real_examples: Optional[list] = None, n_synthetic: int = 40) -> dict:
    """Validate the data-prep logic on a couple of real examples (small synthetic count, no model)."""
    real = real_examples if real_examples is not None else _sample_real()
    dataset = build_dataset(real, n_synthetic=n_synthetic)
    records = to_chat_records(dataset)
    outputs_preserved = all(
        any(r["messages"][1]["content"] == ex.output for ex in real)
        for r in records
    )
    return {
        "real_examples": len(real),
        "total_examples": len(dataset),
        "chat_records": len(records),
        "outputs_preserved": outputs_preserved,  # ground truth never altered by augmentation
        "well_formed": all(len(r["messages"]) == 2 for r in records),
    }


if __name__ == "__main__":
    import json
    print(json.dumps(dry_run(), indent=2))
