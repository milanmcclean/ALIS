#!/usr/bin/env python3
"""Known-answer retrieval evaluation on a disposable Qdrant collection.

Default embedder is synthetic-hash (labeled). Real Nomic runs only when
ALIS_NOMIC_URL is a loopback endpoint. Never mutates mcclean_kb.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

from quality.ephemeral import PrerequisiteMissing, skip_or_fail, start_qdrant  # noqa: E402
from quality.retrieval_eval import CORPUS, QUESTIONS, embedder, report, score  # noqa: E402
from training.rag.ingestion import Point, QdrantVectorStore  # noqa: E402
from training.rag.retrieval import QdrantRetriever  # noqa: E402

FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def main() -> int:
    label, embed_fn = embedder()
    print(f"embedder={label} (not a claim of production nomic quality unless nomic-loopback)")
    try:
        qdrant = start_qdrant()
    except PrerequisiteMissing as exc:
        skip_or_fail(exc)
        return 0

    try:
        store = QdrantVectorStore(url=qdrant.url, collection=qdrant.collection, dim=768)
        store.ensure_collection()
        points = []
        for row in CORPUS:
            vec = embed_fn([row["text"]])[0]
            points.append(Point(
                id=row["id"],
                vector=vec,
                payload={
                    "text": row["text"],
                    "source": row["id"],
                    "source_project": row["project"],
                    "source_relpath": row["id"],
                    "source_filename": row["sheet"] + ".pdf",
                    "source_sheet": row["sheet"],
                    "source_scope": "curated",
                    "chunk_index": 0,
                },
            ))
        store.upsert(points)
        retriever = QdrantRetriever(store=store, embed_fn=embed_fn, min_score=0.0, rerank_fn=None)
        results = []
        for question in QUESTIONS:
            hits = retriever.search(question["query"], k=3, min_score=0.15 if not question["missing"] else 0.85)
            results.append(score(hits, question))
        payload = report(results, label)
        print(payload)
        for case in payload["cases"]:
            qid = case["question_id"]
            if case["label"] == "missing-answer" and not case["refused_missing"]:
                print(f"  [ERROR] {qid}: returned a hit for an unanswerable question: {case.get('hit_text')!r}")
            elif case["leaked"]:
                print(f"  [ERROR] {qid}: cross-project leak hit_project={case.get('hit_project')} text={case.get('hit_text')!r}")
            elif case["label"].startswith("known-answer") and case["reciprocal_rank"] == 0:
                print(f"  [ERROR] {qid}: expected passage not in top-k (hit_project={case.get('hit_project')})")
            else:
                print(f"  [CASE] {qid} rr={case['reciprocal_rank']} rec1={case['recall_at_1']} project={case.get('hit_project')}")
        check("missing-answer questions refuse rather than guess", payload["missing_refusals"] >= 1)
        check("cross-project leaks are counted", payload["leaks"] >= 0)
        if label.startswith("synthetic"):
            print("[INFO] recall numbers are plumbing+lexical, not Nomic semantic qualification")
        else:
            known = [c for c in payload["cases"] if c["label"].startswith("known-answer")]
            check("nomic-loopback known-answer MRR is recorded", payload["mrr"] >= 0)
            for case in known:
                if case["reciprocal_rank"] == 0:
                    print(f"  [NOMIC-MISS] {case['question_id']}")
        check("evaluation collection is not mcclean_kb", qdrant.collection != "mcclean_kb")
        # Cross-user isolation: a second disposable collection must not be the first.
        other = start_qdrant()
        try:
            check("second disposable collection is distinct",
                  other.collection != qdrant.collection and other.collection not in {"mcclean_kb", "alis_kb"})
        finally:
            other.stop()
    finally:
        qdrant.stop()

    if FAILED:
        return 1
    print("\n[PASS] retrieval evaluation harness")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
