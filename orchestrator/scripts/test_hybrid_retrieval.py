"""Proof for hybrid retrieval, through QdrantRetriever and a small store with real vectors. Run with ./build.sh."""
from __future__ import annotations

import math
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from training.rag.hybrid import Doc, LexicalIndex, query_terms, reciprocal_rank_fusion, stem, tokens  # noqa: E402
from training.rag.retrieval import QdrantRetriever  # noqa: E402

PASSED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


def embed(text: str) -> list:
    """A crude bag of hashed words: similar words give similar vectors, and nothing here calls a model."""
    v = [0.0] * 64
    for t in tokens(text):
        v[sum(map(ord, t)) % 64] += 1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


class Store:
    def __init__(self, rows):
        self.points = {i: SimpleNamespace(id=i, payload={"text": t, "source_relpath": n, "source": n}, vector=embed(t))
                       for i, (n, t) in enumerate(rows)}
        self.scrolls = 0

    def count(self):
        return len(self.points)

    def all_payloads(self):
        self.scrolls += 1
        return [(p.id, p.payload) for p in self.points.values()]

    def search(self, vector, k=5, ids=None):
        hits = [SimpleNamespace(id=p.id, payload=p.payload, score=sum(a * b for a, b in zip(vector, p.vector)))
                for p in self.points.values() if ids is None or p.id in ids]
        return sorted(hits, key=lambda h: -h.score)[:k]

    def fetch(self, ids):
        return [self.points[i] for i in ids if i in self.points]


FILLER = [(f"Org/Other {i}.pdf", f"unrelated general notes about drawings revision {i} and coordination with consultants")
          for i in range(40)]
ROWS = FILLER + [
    ("Org/Kestrelmoor plans.pdf", "Allowable first floor limit 4,348 square feet"),
    ("Org/Selvarin plans.pdf", "5'-0\" perimeter pool fence with self closing gate"),
    ("Org/Hillside plans.pdf", "Perimeter guard rail detail at the deck"),
    ("Org/Code notes.pdf", "An automatic fire sprinkler system shall be installed in new buildings per NFPA 13"),
    ("Org/Removed letter.pdf", "A private letter nobody should get back from a search"),
]


def retriever(min_score=0.55, rerank=None, rows=ROWS):
    return QdrantRetriever(Store(rows), lambda texts: [embed(texts[0])], min_score=min_score, rerank_fn=rerank)


def files(passages):
    return [p.value.provenance.source_relpath for p in passages]


# --- the pieces ---
check("plurals match their singular", stem("guardrails") == "guardrail" and stem("sprinklers") == "sprinkler")
check("a sheet code and a word like glass stay as they are", stem("a2.1") == "a2.1" and stem("glass") == "glass")
check("4,348 and 4348 are one term", tokens("4,348") == tokens("4348") == ["4348"])
check("a question loses the words every question has", query_terms("What is the height of a fence?") == ["height", "fence"])
merged = reciprocal_rank_fusion(["a", "b"], ["b", "c"])
check("fusion rewards being on both lists", merged["b"] > merged["a"] > merged["c"])
index = LexicalIndex(Doc(i, t, n) for i, (n, t) in enumerate(ROWS))
check("a term few files hold makes those files 'named'", index.named_docs("how big at kestrelmoor") == {40})
check("a term in many paths doesn't", index.named_docs("what do the others say") == set())

# --- what the vector search alone misses ---
r = retriever()
got = files(r.search("how big is the first floor at kestrelmoor"))
check("a question naming a project finds that project's file first", got[0] == "Org/Kestrelmoor plans.pdf", str(got))
got = files(r.search("4348"))
check("a bare number finds the passage holding it", got and got[0] == "Org/Kestrelmoor plans.pdf", str(got))
got = files(r.search("Do new buildings need sprinklers?"))
check("a plain question still finds the rule", "Org/Code notes.pdf" in got, str(got))

# --- the relevance gate ---
got = r.search("What colour is the mayor's car?")
check("an off-topic question finds nothing, so the answer declines", got == [], str(files(got)))
check("a passage below the cosine floor can pass on its terms, with its real cosine as the score",
      all(p.score < 1.0 for p in r.search("perimeter pool fence")))

# --- a named project keeps other projects out ---
got = files(retriever(min_score=0.0).search("how big is the first floor at kestrelmoor"))
check("a question naming a project gets only passages that name it", got == ["Org/Kestrelmoor plans.pdf"], str(got))
check("a word in one file name isn't a project's name", index.project_terms("perimeter guard rail") == set(),
      str(index.project_terms("perimeter guard rail")))
got = files(retriever(min_score=0.0).search("what is a first floor limit"))
common = [(f"Org/Window Shops {i}.pdf", f"shop drawing {i} for the window") for i in range(4)] + [(f"Org/Note {i}.pdf", f"window schedule note {i}") for i in range(10)] + FILLER[:20]
mixed = [(f"Org/Vantrell {i}.pdf", f"notes {i}") for i in range(3)] + [(f"Org/Other {i}.pdf", f"vantrell mentioned here {i}") for i in range(7)] + FILLER * 2
check("a capitalized name other documents mention still counts", LexicalIndex(Doc(i, t, n) for i, (n, t) in enumerate(mixed))
      .project_terms("What about the Vantrell lift?") == {"vantrell"})
check("the same word in lowercase, at that share, doesn't", LexicalIndex(Doc(i, t, n) for i, (n, t) in enumerate(mixed))
      .project_terms("what about the vantrell lift?") == set())
check("a common word in a few file names isn't a project's name", LexicalIndex(Doc(i, t, n) for i, (n, t) in enumerate(common))
      .project_terms("how big can the window be") == set())
two = ROWS + [("Org/Selvarin extra.pdf", "more notes")]
check("two names joined by a small word stay two", LexicalIndex(Doc(i, t, n) for i, (n, t) in enumerate(two))
      .project_terms("compare kestrelmoor and selvarin") == {"kestrelmoor", "selvarin"})
check("with no project named, nothing is narrowed", len(got) > 1, str(got))
named = ROWS + [("Org/Unnamed.pdf", "Kestrelmoor gate detail, first floor")]
got = files(retriever(min_score=0.0, rows=named).search("how big is the first floor at kestrelmoor"))
check("a passage that names it in its text counts too", "Org/Unnamed.pdf" in got and len(got) == 2, str(got))

# --- what the model is shown ---
long_note = "unrelated general notes about coordination " * 40 + "french drain tile protects the retaining wall from water " + "more unrelated general notes " * 40
window = index.best_window("what protects the retaining wall from water", long_note, 120)
check("the model is shown the part of a long passage that holds the question's terms", "retaining wall" in window, window)
check("a short passage is shown whole", index.best_window("fence", "pool fence detail", 120) == "pool fence detail")
big = [(f"Org/Bigproject {i}.pdf", f"sheet notes {i} about the deck and the stairs") for i in range(4)] + FILLER
big += [("Org/Bigproject deep.pdf", "drain tile with gravel behind the wall")]
large = LexicalIndex(Doc(i, t, n) for i, (n, t) in enumerate(big))
check("a project with many files still counts as named", large.project_terms("what is at bigproject") == {"bigproject"},
      str(large.project_terms("what is at bigproject")))

# --- a named project's own passages aren't crowded out ---
crowd = [(f"Org/Rival {i}.pdf", f"guardrail guardrail notes {i} for the deck guardrail") for i in range(60)]
crowd += [(f"Org/Selvarin {i}.pdf", f"general sheet notes {i}") for i in range(8)]
crowd += [("Org/Selvarin deep.pdf", "glass guardrail with metal cap at 42 inches")] + FILLER * 3
got = files(retriever(min_score=0.0, rows=crowd).search("What guardrail does Selvarin need?"))
check("a project's own note is found though other projects fill the pool", "Org/Selvarin deep.pdf" in got and all("Selvarin" in f for f in got), str(got))

# --- the gate inside a named project ---
sheet = ("general coordination notes about the drawings and consultants " * 12) + "glass guardrail with metal cap at 42 inches " + ("more general notes for the contractor " * 12)
gated = [("Org/Selvarin sheet.pdf", sheet), ("Org/Selvarin other.pdf", "planting schedule and irrigation")] + FILLER * 2
got = files(retriever(min_score=0.9, rows=gated).search("What does the Selvarin plan require for guardrails?"))
check("a one-line note on a long sheet passes inside the project it names", "Org/Selvarin sheet.pdf" in got, str(got))
check("while the same project's unrelated sheet doesn't", "Org/Selvarin other.pdf" not in got, str(got))
got = files(retriever(min_score=0.9, rows=gated).search("What about guardrails or planting or the weather or the mayor?"))
check("with no project named, the stricter gate stands", "Org/Selvarin sheet.pdf" not in got, str(got))

# --- words that only ask ---
check("how a question asks isn't what it's about", query_terms("What does the plan specify about guardrail requirements?") == ["plan", "guardrail"],
      str(query_terms("What does the plan specify about guardrail requirements?")))
noted = [("Org/A.pdf", "pool fence per code requirements"), ("Org/B.pdf", "glass guardrail at 42 inches")] + FILLER * 2
got = files(retriever(min_score=0.0, rows=noted).search("What are the guardrail requirements?"))
check("so a note saying 'code requirements' doesn't outrank the subject", got[0] == "Org/B.pdf", str(got))

# --- the model's pick ---
shown = {}


def pick_selvarin(query, candidates):
    shown["n"] = len(candidates)
    return [n for n, (name, text) in enumerate(candidates) if "pool fence" in text]


got = files(retriever(rerank=pick_selvarin).search("what about the perimeter"))
check("the model's pick moves to the top", got[0] == "Org/Selvarin plans.pdf", str(got))
check("the model sees a wide pool, not just five", shown["n"] > 5, str(shown))
calls = []
retriever(rerank=lambda q, c: calls.append(q) or []).search("perimeter pool fence", k=3)
check("a short curated reference doesn't spend the model's time", calls == [])


def broken(query, candidates):
    raise ConnectionError("the model is down")


got = files(retriever(rerank=broken).search("how big is the first floor at kestrelmoor"))
check("a model that's down leaves the hybrid order", got and got[0] == "Org/Kestrelmoor plans.pdf", str(got))
got = files(retriever(rerank=lambda q, c: [999, -1]).search("how big is the first floor at kestrelmoor"))
check("a nonsense reply from the model changes nothing", got and got[0] == "Org/Kestrelmoor plans.pdf", str(got))

# --- removed documents stay removed ---
r = retriever()
check("the letter is findable while it's in the store", "Org/Removed letter.pdf" in files(r.search("private letter")))
gone = next(i for i, p in r.store.points.items() if "letter" in p.payload["text"])
del r.store.points[gone]
r.store.points[gone + 1000] = r.store.points.pop(0)  # same count, so the index can't notice yet
r.store.points[gone + 1000].id = gone + 1000
check("once removed it's never returned, even from a stale index",
      "Org/Removed letter.pdf" not in files(r.search("private letter")))
r = retriever()
r.search("fence")
before = r.store.scrolls
r.search("fence")
check("the index isn't rebuilt on every search", r.store.scrolls == before == 1)
r._index_checked = -1e9
del r.store.points[0]
r.search("fence")
check("it is rebuilt when the collection's size changes", r.store.scrolls == 2)

# --- the in-memory stub keeps working ---
from training.rag.ingestion import Point, StubVectorStore  # noqa: E402

stub = StubVectorStore()
stub.upsert([Point(id="a", vector=embed("pool fence"), payload={"text": "pool fence", "source": "a.pdf"})])
got = QdrantRetriever(stub, lambda t: [embed(t[0])], min_score=0.5).search("pool fence")
check("a store without a lexical side gets the vector search", files(got) == ["a.pdf"], str(files(got)))

print(f"=== test_hybrid_retrieval: PASS ({len(PASSED)} checks) ===")
