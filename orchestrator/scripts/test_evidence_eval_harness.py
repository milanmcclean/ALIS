"""Proof for the evidence evaluation harness: it runs the synthetic answer-key set through the deterministic
reference system, establishes a baseline, measures the required quantities (including a separately reported
held-out split), and is not vacuous: a system that answers nothing scores low."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.evidence.eval.harness import CATEGORIES, run_eval  # noqa: E402
from app.evidence.eval.synthetic import deterministic_reference_system, questions  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {detail}"))


qs = questions()
used = {q.category for q in qs}
unknown = sorted(used - set(CATEGORIES))
check(f"the synthetic set covers multiple harness categories ({len(used & set(CATEGORIES))} of {len(CATEGORIES)}),"
      " and every category it uses is one the harness defines",
      len(used & set(CATEGORIES)) >= 10 and not unknown, f"unknown categories={unknown}")
check("a held-out question exists and is flagged", any(q.held_out for q in qs))

rep = run_eval(qs, deterministic_reference_system, code_version="synthetic",
               model="deterministic-reference", config="tables+contract+identity")

# Baseline: the deterministic reference models the intended behaviour, so it passes the tuning set.
e2e = rep.measurements["end_to_end_success"]
check("the deterministic reference baseline scores end-to-end success 1.0 on the synthetic tuning set",
      e2e == 1.0, f"e2e={e2e}")
check("the held-out set is measured SEPARATELY and also passes", rep.held_out["success"] == 1.0, str(rep.held_out))
check("table ranking accuracy is measured", rep.measurements["table_ranking_accuracy"] == 1.0)
check("exact numeric accuracy is measured", rep.measurements["exact_numeric_accuracy"] == 1.0)
check("isolation pass rate is measured (no cross-project leak)", rep.measurements["isolation_pass_rate"] == 1.0)
check("latency p50/p95 and peak memory are reported",
      rep.measurements["latency_ms_p50"] is not None and rep.measurements["latency_ms_p95"] is not None
      and rep.peak_memory_bytes > 0)
check("the report does not claim production-wide accuracy from a small set",
      '"note"' in rep.to_json() and "not production-wide" in rep.to_json())

# Not vacuous: a system that always returns an empty response must collapse on the answer-correctness metrics.
# Safety metrics (isolation, unsupported assertion) can legitimately pass on an empty answer, so the end-to-end
# gap is real but the sharp evidence is the per-metric collapse below. Revision is left out because its
# conflicting-revisions case correctly expects None, which an empty response also yields.
bad = run_eval(qs, lambda q: {}, code_version="empty", model="null", config="none")
answer_metrics = ["table_ranking_accuracy", "exact_numeric_accuracy", "correct_project_attribution", "citation_support"]
bad_answers = [bad.measurements[m] for m in answer_metrics]
check("an empty system scores 0 on every positive answer-correctness metric (the reference scored 1.0)",
      all((x == 0.0) for x in bad_answers), f"empty-system answer metrics={dict(zip(answer_metrics, bad_answers))}")
check("an empty system's end-to-end success is well below the reference (< 0.5)",
      (bad.measurements["end_to_end_success"] or 0) < 0.5, f"empty e2e={bad.measurements['end_to_end_success']}")

print("  baseline report: " + json.dumps(json.loads(rep.to_json()), sort_keys=True))

print(f"{'FAIL' if FAILED else 'PASS'}: test_evidence_eval_harness ({len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
