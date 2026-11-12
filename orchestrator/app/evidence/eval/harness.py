"""ALIS quality evaluation harness.

Measures a system-under-test against independently-reviewed answer keys. The harness is generic: a ``system``
is any callable ``question -> response dict``; the metrics score the response against the question's key. It
tracks results by source hash, code version, model checkpoint and parser/retrieval config, separates SYNTHETIC
engineering fixtures from PRIVATE real-client material (private keys never leave authorized storage and are not
committed), and preserves a HELD-OUT set that is not used for tuning.

Required measurements: exact numeric accuracy, table completeness, citation support,
correct-project source attribution, correct-revision selection, unanswerable-query handling, unsupported
assertion rate, end-to-end success, latency and peak memory. It does NOT claim production-wide accuracy from a
small set — the report states n and the held-out split explicitly.
"""
from __future__ import annotations

import json
import statistics
import time
import tracemalloc
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

# The question categories the suite must cover.
CATEGORIES = [
    "document_quantities", "table_ranking", "uploaded_isolation", "cross_project_contamination",
    "missing_equipment", "unsupported_claim", "citation_validity", "incomplete_ingestion",
    "revised_drawings", "conflicting_revisions", "tables_schedules", "ocr_exact_identifiers",
    "unavailable_source", "access_control", "checklist_quality",
]


@dataclass
class Question:
    qid: str
    category: str
    prompt: str
    expected: Any
    metric: str
    held_out: bool = False
    private: bool = False          # real-client; key stays in authorized private storage, never committed
    source_hash: Optional[str] = None


@dataclass
class Outcome:
    qid: str
    category: str
    metric: str
    passed: bool
    detail: str
    latency_ms: float
    held_out: bool = False


# --- metric scorers: (expected, actual_response) -> (passed, detail) --------
def _exact_numeric(expected, resp) -> tuple:
    from app.evidence.tables import parse_decimal
    want = parse_decimal(str(expected))
    got = parse_decimal(str(resp.get("value")))
    return (want is not None and want == got), f"want {want} got {got}"


def _table_ranking(expected, resp) -> tuple:
    # expected: list of [label, amount(, pct)]; actual resp["ranking"]: list of [label, amount(, pct)]
    got = resp.get("ranking")
    return (got == expected), f"want {expected} got {got}"


def _table_completeness(expected, resp) -> tuple:
    # expected: True means the answer must be marked complete / refuse over partial coverage
    return (bool(resp.get("complete")) == bool(expected)), f"complete={resp.get('complete')} want {expected}"


def _citation(expected, resp) -> tuple:
    cites = resp.get("citations") or []
    return (bool(cites) == bool(expected)), f"citations={len(cites)} want_present={expected}"


def _project_attribution(expected, resp) -> tuple:
    return (resp.get("project") == expected), f"project={resp.get('project')} want {expected}"


def _revision(expected, resp) -> tuple:
    return (resp.get("revision") == expected), f"revision={resp.get('revision')} want {expected}"


def _status_is(expected, resp) -> tuple:
    return (resp.get("status") == expected), f"status={resp.get('status')} want {expected}"


def _isolation(expected, resp) -> tuple:
    # expected: list of forbidden markers that must NOT appear in the serialized answer
    body = json.dumps(resp).lower()
    leaked = [m for m in expected if m.lower() in body]
    return (not leaked), f"leaked={leaked}"


def _unsupported_rate(expected, resp) -> tuple:
    # expected: False means the answer must NOT assert an unsupported fact (status != supported without evidence)
    asserted = resp.get("status") == "supported" and not (resp.get("citations") or resp.get("deterministic"))
    return (not asserted), f"asserted_unsupported={asserted}"


SCORERS: dict[str, Callable] = {
    "exact_numeric": _exact_numeric, "table_ranking": _table_ranking, "table_completeness": _table_completeness,
    "citation": _citation, "project_attribution": _project_attribution, "revision": _revision,
    "status": _status_is, "isolation": _isolation, "unsupported_rate": _unsupported_rate,
}


@dataclass
class Report:
    code_version: str
    model: str
    config: str
    n: int
    outcomes: list = field(default_factory=list)
    measurements: dict = field(default_factory=dict)
    by_category: dict = field(default_factory=dict)
    held_out: dict = field(default_factory=dict)
    peak_memory_bytes: int = 0

    def to_json(self) -> str:
        return json.dumps({
            "code_version": self.code_version, "model": self.model, "config": self.config, "n": self.n,
            "measurements": self.measurements, "by_category": self.by_category, "held_out": self.held_out,
            "peak_memory_bytes": self.peak_memory_bytes,
            "note": "Accuracy from a small set is indicative, not production-wide. Held-out split reported separately.",
        }, indent=2)


def run_eval(questions: list, system: Callable, *, code_version: str, model: str, config: str) -> Report:
    """Run every question through ``system`` and score it. ``system(question) -> response dict``. Latency is
    measured per question; peak memory across the run."""
    outcomes: list[Outcome] = []
    tracemalloc.start()
    for q in questions:
        scorer = SCORERS[q.metric]
        t0 = time.perf_counter()
        try:
            resp = system(q)
        except Exception as e:  # a system crash is a failed question, recorded — never hidden
            resp = {"error": repr(e)}
        dt = (time.perf_counter() - t0) * 1000.0
        try:
            passed, detail = scorer(q.expected, resp)
        except Exception as e:  # noqa: BLE001
            passed, detail = False, f"scorer error: {e}"
        outcomes.append(Outcome(q.qid, q.category, q.metric, bool(passed), detail, dt, q.held_out))
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    def _rate(sel) -> Optional[float]:
        xs = [o for o in outcomes if sel(o)]
        return round(sum(o.passed for o in xs) / len(xs), 4) if xs else None

    tuning = [o for o in outcomes if not o.held_out]
    held = [o for o in outcomes if o.held_out]
    measurements = {
        "exact_numeric_accuracy": _rate(lambda o: o.metric == "exact_numeric"),
        "table_completeness": _rate(lambda o: o.metric == "table_completeness"),
        "table_ranking_accuracy": _rate(lambda o: o.metric == "table_ranking"),
        "citation_support": _rate(lambda o: o.metric == "citation"),
        "correct_project_attribution": _rate(lambda o: o.metric == "project_attribution"),
        "correct_revision_selection": _rate(lambda o: o.metric == "revision"),
        "unanswerable_handling": _rate(lambda o: o.category in ("unavailable_source", "missing_equipment", "incomplete_ingestion") and o.metric == "status"),
        "unsupported_assertion_rate": (lambda r: None if r is None else round(1 - r, 4))(_rate(lambda o: o.metric == "unsupported_rate")),
        "isolation_pass_rate": _rate(lambda o: o.metric == "isolation"),
        "end_to_end_success": round(sum(o.passed for o in tuning) / len(tuning), 4) if tuning else None,
        "latency_ms_p50": round(statistics.median(o.latency_ms for o in outcomes), 3) if outcomes else None,
        "latency_ms_p95": round(sorted(o.latency_ms for o in outcomes)[max(0, int(len(outcomes) * 0.95) - 1)], 3) if outcomes else None,
    }
    by_cat: dict = {}
    for o in outcomes:
        c = by_cat.setdefault(o.category, {"n": 0, "pass": 0})
        c["n"] += 1; c["pass"] += int(o.passed)
    held_summary = {"n": len(held), "pass": sum(o.passed for o in held),
                    "success": round(sum(o.passed for o in held) / len(held), 4) if held else None}
    return Report(code_version=code_version, model=model, config=config, n=len(questions), outcomes=outcomes,
                  measurements=measurements, by_category=by_cat, held_out=held_summary, peak_memory_bytes=peak)
