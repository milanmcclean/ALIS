"""Proof for mutation-aware invalidation of the in-process lexical index. With only the point COUNT as the
cache key, a mutation that keeps the count the same leaves stale lexical scoring in place. Negative controls:
  1. Replace content while keeping the same point count.
  2. Delete a point and insert a different point (same count, different ids).
  3. Change scope/revision metadata without changing the point count.
  4. Independent workers over the same store must both invalidate.

For each, with the flag OFF (count-only key) the index does NOT rebuild on the same-count mutation, which is the
regression the flag exists for; with the mutation-aware flag ON it DOES. A count change rebuilds under both, so
the control is not vacuous."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from training.rag.retrieval import QdrantRetriever  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {detail}"))


def point(pid, text, **meta):
    payload = {"text": text, "source_relpath": meta.get("relpath", f"doc/{pid}.pdf")}
    payload.update(meta)
    return (pid, payload)


class FakeStore:
    def __init__(self, points):
        self._points = list(points)

    def count(self):
        return len(self._points)

    def all_payloads(self):
        return list(self._points)


def retriever(store, mutation_aware):
    r = QdrantRetriever(store, embed_fn=lambda xs: [0.0], min_score=0.0)
    r.cfg = {"lexical_mutation_aware_enabled": mutation_aware}
    return r


def rebuilt(retr):
    retr._index_checked = 0.0   # force the TTL recheck
    return retr._lexical_index()


def case(name, mutate):
    """Run one same-count mutation with the flag OFF (expect NO rebuild) and ON (expect a rebuild)."""
    base = [point("a", "fire alarm riser detail"), point("b", "low voltage plan"), point("c", "mechanical schedule")]
    # OFF: the count-only key must MISS the same-count mutation.
    s_off = FakeStore(list(base))
    r_off = retriever(s_off, False)
    i0 = rebuilt(r_off)
    mutate(s_off)
    i1 = rebuilt(r_off)
    check(f"{name}: flag OFF (count-only) does NOT rebuild on the same-count mutation [negative control]",
          i1 is i0 and s_off.count() == len(base))
    # ON: the mutation-aware key must CATCH it.
    s_on = FakeStore(list(base))
    r_on = retriever(s_on, True)
    j0 = rebuilt(r_on)
    mutate(s_on)
    j1 = rebuilt(r_on)
    check(f"{name}: mutation-aware ON rebuilds on the same-count mutation",
          j1 is not j0 and s_on.count() == len(base))


# Case 1: replace content in place (same id, same count)
case("replace-content", lambda s: s._points.__setitem__(0, point("a", "COMPLETELY DIFFERENT electrical riser text")))


# Case 2: delete a point and insert a different one (same count, different ids)
def swap(s):
    s._points.pop()
    s._points.append(point("z", "new sprinkler coverage plan"))


case("delete+insert", swap)
# Case 3: change scope/revision metadata only (same id, same text, same count)
case("metadata-change",
     lambda s: s._points.__setitem__(1, point("b", "low voltage plan", revision_id="C", document_status="superseded")))

# Not vacuous: a COUNT change rebuilds even under the count-only key.
s = FakeStore([point("a", "x"), point("b", "y")])
r = retriever(s, False)
k0 = rebuilt(r)
s._points.append(point("c", "z"))
k1 = rebuilt(r)
check("a COUNT change rebuilds under the count-only key too (the control is not vacuous)", k1 is not k0)

# Case 4: two independent workers over the SAME store both invalidate on a same-count mutation (flag ON).
shared = FakeStore([point("a", "alpha text"), point("b", "bravo text")])
w1 = retriever(shared, True)
w2 = retriever(shared, True)
a0 = rebuilt(w1)
b0 = rebuilt(w2)
shared._points.__setitem__(0, point("a", "alpha REPLACED text"))  # same count
a1 = rebuilt(w1)
b1 = rebuilt(w2)
check("cross-worker: both workers rebuild after a shared same-count mutation (mutation-aware)",
      a1 is not a0 and b1 is not b0)

print(f"{'FAIL' if FAILED else 'PASS'}: test_lexical_invalidation ({len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
