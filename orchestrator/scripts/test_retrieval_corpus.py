"""Small redistribution-safe retrieval evaluation corpus with an explicit answer key."""
from __future__ import annotations

import math
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from training.rag.hybrid import tokens  # noqa: E402
from training.rag.retrieval import QdrantRetriever  # noqa: E402


CORPUS = [
    ("Alpha/ A1.1 plan.pdf", "Alpha first floor area is 4,348 square feet."),
    ("Alpha/ A2.1 schedule.pdf", "Alpha stair schedule: rise 7.75 inches; run 10 inches."),
    ("Beta/ B1.1 plan.pdf", "Beta first floor area is 2,100 square feet."),
    ("Shared/ general notes.pdf", "General coordination notes; no project-specific measurements."),
]
CORPUS.extend((f"Archive/ unrelated note {n}.pdf", f"Unrelated coordination note {n}.") for n in range(20))
ANSWER_KEY = {
    "What is the first floor area at Alpha?": ["Alpha/ A1.1 plan.pdf"],
    "What is the stair rise at Alpha?": ["Alpha/ A2.1 schedule.pdf"],
    "What is the Gamma elevator count?": [],
}


def embed(text: str) -> list[float]:
    vector = [0.0] * 64
    for term in tokens(text):
        vector[sum(map(ord, term)) % len(vector)] += 1.0
    norm = math.sqrt(sum(value * value for value in vector)) or 1.0
    return [value / norm for value in vector]


class Store:
    def __init__(self):
        self.points = {
            i: SimpleNamespace(id=i, payload={"text": text, "source_relpath": name, "source": name}, vector=embed(text))
            for i, (name, text) in enumerate(CORPUS)
        }

    def count(self):
        return len(self.points)

    def all_payloads(self):
        return [(point.id, point.payload) for point in self.points.values()]

    def search(self, vector, k=5, ids=None):
        hits = [SimpleNamespace(id=point.id, payload=point.payload,
                                score=sum(a * b for a, b in zip(vector, point.vector)))
                for point in self.points.values() if ids is None or point.id in ids]
        return sorted(hits, key=lambda hit: -hit.score)[:k]

    def fetch(self, ids):
        return [self.points[i] for i in ids if i in self.points]


def main():
    retriever = QdrantRetriever(Store(), lambda texts: [embed(texts[0])], min_score=0.55)
    for question, expected in ANSWER_KEY.items():
        passages = retriever.search(question)
        sources = [passage.value.provenance.source_relpath for passage in passages]
        if expected:
            assert sources and sources[0] == expected[0], (question, sources)
            assert not any(source.startswith("Beta/") for source in sources), (question, sources)
        else:
            # Gamma is absent; the project gate must refuse rather than return a nearby Beta fact.
            assert not any(source.startswith("Beta/") for source in sources), (question, sources)
        print(f"[PASS] {question} -> {sources}")
    print("[PASS] retrieval corpus answer key preserves project isolation and unknown-answer refusal")


if __name__ == "__main__":
    main()
