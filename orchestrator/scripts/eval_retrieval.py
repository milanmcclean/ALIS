#!/usr/bin/env python
"""Measure retrieval against a set of known-answer questions, through the real retriever.

    ALIS_CONFIG=spark python scripts/eval_retrieval.py <questions.json> [--dense]

Each entry is {"id", "q", "doc", "ans"}: `doc` is a regex for the source path and `ans` one for the text that
answers it, so a passage counts only if it's the right document AND it holds the answer. Entries with no `doc`
must find nothing relevant, and the report shows what got through. --dense measures the vector search alone,
as a baseline. It reads the collection and writes nothing. The questions are the deployment's own, so they stay
out of the repository.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.loader import load_config  # noqa: E402
from training.rag.retrieval import QdrantRetriever, make_retriever  # noqa: E402

DEEPEST = 20


def rank_of(passages: list, entry: dict) -> int | None:
    for n, p in enumerate(passages, start=1):
        path = p.value.provenance.source_relpath or ""
        if re.search(entry["doc"], path) and re.search(entry["ans"], p.value.value or ""):
            return n
    return None


def report(label: str, ranks: list) -> None:
    n = len(ranks) or 1
    cells = " ".join(f"@{k}: {sum(1 for r in ranks if r and r <= k)}/{len(ranks)} = "
                     f"{sum(1 for r in ranks if r and r <= k) / n:.0%}" for k in (1, 3, 5, 10, 20))
    mrr = sum(1 / r for r in ranks if r) / n
    print(f"{label:14} {cells}  MRR {mrr:.3f}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("questions")
    ap.add_argument("--dense", action="store_true", help="the vector search alone, as a baseline")
    args = ap.parse_args()
    cfg = load_config()
    entries = json.loads(Path(args.questions).read_text(encoding="utf-8"))
    retriever = make_retriever(cfg)
    if not isinstance(retriever, QdrantRetriever):
        print("This needs vector_store_backend: qdrant.", file=sys.stderr)
        return 2
    if args.dense:
        retriever.rerank_fn = None
        retriever._lexical_index = lambda: None

    rows, seconds = [], []
    for entry in entries:
        started = time.monotonic()
        passages = retriever.search(entry["q"], k=DEEPEST, min_score=0.0 if args.dense else None)
        seconds.append(time.monotonic() - started)
        if entry.get("doc"):
            rows.append((entry["id"], rank_of(passages, entry)))
        else:
            top = [(round(p.score, 3), p.value.provenance.source_filename) for p in passages[:2]]
            print(f"{entry['id']} must find nothing relevant: {len(passages)} passage(s) through {top}")
    ranks = [r for _, r in rows]
    report("all", ranks)
    report("  odd ids", [r for i, r in rows if int(re.sub(r"\D", "", i)) % 2 == 1])
    report("  even ids", [r for i, r in rows if int(re.sub(r"\D", "", i)) % 2 == 0])
    print(" ".join(f"{i}:{r or '-'}" for i, r in rows))
    print(f"seconds per search: median {sorted(seconds)[len(seconds) // 2]:.2f}, max {max(seconds):.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
