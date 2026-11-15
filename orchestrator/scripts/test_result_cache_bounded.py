"""Regression: the orchestrator's in-process result cache is bounded (durable store is the source of truth, so
an evicted entry is a reload, not data loss). Before the fix _results was an unbounded dict that retained every
job's full result for the process lifetime."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.orchestrator.orchestrator import _BoundedResults
P, F = [], []
def ck(c, l): (P if c else F).append(l); (print("  [FAIL]", l) if not c else None)
c = _BoundedResults(3)
for i in range(6): c[f"job{i}"] = f"r{i}"
ck(len(c) == 3, f"cache bounded to 3 (got {len(c)})")
ck("job5" in c and "job4" in c and "job3" in c, "newest 3 retained")
ck("job0" not in c and "job1" not in c and "job2" not in c, "oldest evicted")
# re-inserting an existing key refreshes recency (not evicted next)
c["job3"] = "r3b"               # job3 now newest; order: job4, job5, job3
c["job6"] = "r6"                # evicts job4 (oldest)
ck("job4" not in c and "job3" in c, "re-inserted key kept; true-oldest evicted")
ck(c.get("job3") == "r3b", "value updated on re-insert")
total = len(P) + len(F)
print(f"{'FAIL' if F else 'PASS'}: test_result_cache_bounded ({len(P)}/{total} passed, {len(F)} failed)")
sys.exit(1 if F else 0)
