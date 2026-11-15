"""Integration glue: the deterministic table engine and the final-answer checks on the REAL answer path.

Called from the Executor (the step that produces an answer over retrieved passages), behind the
``deterministic_tables`` and ``evidence_contract`` flags. With both flags off nothing here runs.

What happens for one answer step, when ``deterministic_tables`` is on:

  1. The USER'S request is read for a calculation the engine answers (``app.query_scope.calculation_request``:
     a ranking / top-N / percentage-of-total, or the table's total, over money figures). No such request -> the
     engine does not engage, and no computed figure is offered to anyone. Which passages were retrieved never
     triggers a calculation.
  2. The calculation is carried out over the UPLOADED passages only (never curated records), one page at a time,
     and only over a table established to be complete (``app.evidence.calc``).
       - computed: the result is typed evidence plus a program-rendered answer;
       - a ranking that cannot be computed reliably: REFUSED - the model is not asked, the user is told a person
         needs to check the table;
       - a total that cannot be computed: the engine steps aside (a stated total can still be read off the page)
         and the figure check in step 4 applies.
  3. With computed evidence, the model still writes the reply (so a question that asks for more than the numbers
     is answered in full), and is given the evidence as one more statement of fact - not as an instruction.
  4. The text about to be shown is CHECKED (``evidence_contract`` on). It is delivered only if it states the
     computed items in the computed order, each with its own amount and percentage, and contains no money figure
     or percentage that is not in the evidence. Otherwise the program-rendered answer is delivered instead. With
     ``evidence_contract`` off the model's wording cannot be checked, so the program-rendered answer is always
     the one delivered.
     For an answer with no computed evidence, a money figure or percentage that appears nowhere in the uploaded
     passages or the question is called out in the answer and the result goes to review - the model's own
     arithmetic is never passed along silently.
"""
from __future__ import annotations

import re
from typing import Optional

from app.evidence.calc import (ComputedEvidence, Outcome, compute, fact_line, failure, numbers_in, unsupported_figures,
                               verify_final)
from app.evidence.config import flag
from app.obs import get_logger
from app.evidence.coverage import session_passages
from app.query_scope import CalcRequest, calculation_request

_log = get_logger(__name__)

REPLACED_NOTE = ("\n\n(The language model's own draft for this request did not match the table computation and was "
                 "not used.)")


def ranking_intent(task: str) -> Optional[dict]:
    """The calculation the user's request asks for, as a small dict; None when it asks for none."""
    r = calculation_request(task)
    if r is None:
        return None
    if r.op == "total":
        return {"op": "total"}
    return {"op": "top_n" if r.largest else "bottom_n", "n": r.n}


class Augment:
    """What the engine established for one answer step.

    ``answer``   user-visible text rendered by the program (the computed result, or the refusal).
    ``fact``     the computed evidence as one statement of fact for the model's evidence list (None if refused).
    ``evidence`` the typed computed values; ``calc`` / ``table`` are kept for the evidence contract.
    There is no instruction text on this object: nothing here tells the model what to do."""

    def __init__(self, request: Optional[CalcRequest], outcome: Outcome):
        self.request = request
        self.outcome = outcome
        self.refused: bool = outcome.refused
        self.reason: str = outcome.reason
        self.answer: str = outcome.answer
        self.review: bool = outcome.review
        self.evidence: Optional[ComputedEvidence] = outcome.evidence
        self.calc = outcome.evidence.calc if outcome.evidence else None
        self.table = outcome.evidence.table if outcome.evidence else None
        self.fact: Optional[str] = fact_line(outcome.evidence) if outcome.evidence else None

    @property
    def fact_source(self) -> str:
        notes = self.evidence.notes if self.evidence else []
        return "computed by ALIS from " + (notes[0] if notes else "the uploaded document")


def deterministic_augment(cfg: dict, task: str, passages: list) -> Optional[Augment]:
    """The engine's result for this step: computed evidence, a refusal, or None when it does not engage
    (flag off, no calculation requested, no uploaded passages, or an uncomputable total).

    It never raises. An error nobody planned for, anywhere past the flag, comes back as a refusal (calc.failure):
    in a component whose job is that figures are right, falling through to an unchecked answer is the one outcome
    that must not happen. The log line carries the error's class only, never its message (which can quote the
    document)."""
    if not flag(cfg, "deterministic_tables"):
        return None
    request = None
    try:
        request = calculation_request(task)
        if request is None or not session_passages(passages):
            return None
        outcome = compute(request, passages)
    except Exception as e:  # noqa: BLE001 - fail closed; see the docstring
        _log.error("deterministic table engine stopped on %s; no figure given, flagged for human review", type(e).__name__)
        return Augment(request, failure(e, passages))
    if outcome.refused and request.op == "total":
        return None
    return Augment(request, outcome)


def evidence_numbers(task: str, passages: list) -> set:
    """Every number written in the uploaded passages and in the request itself."""
    return numbers_in(task, *[(p.value.value or "") for p in session_passages(passages)])


def check_final(aug: Augment, text: str, task: str, passages: list) -> tuple:
    """(ok, why) for the text about to be shown against the computed evidence."""
    return verify_final(aug.evidence, text, evidence_numbers(task, passages))


def unverified_figures(cfg: dict, text: str, task: str, passages: list) -> list:
    """Money figures and percentages in an answer that appear nowhere in the uploaded passages or the request.
    Empty when ``evidence_contract`` is off or no uploaded passage grounds the step."""
    if not flag(cfg, "evidence_contract") or not session_passages(passages):
        return []
    return unsupported_figures(text, evidence_numbers(task, passages), grouped=False)


def unverified_notice(figures: list) -> str:
    shown = ", ".join(figures[:6]) + (" and others" if len(figures) > 6 else "")
    return (f"\n\nNote from ALIS: this answer contains figure(s) that appear nowhere in the uploaded document text "
            f"({shown}). They were calculated or inferred by the language model and have not been verified. "
            "Flagged for human review.")


def verify_answer(cfg: dict, aug, model_text: str) -> tuple:
    """Label/amount pairing check of a ranking or total against ``aug.calc``. Returns (ok, note). Gated by
    ``evidence_contract``; when off, returns (True, '')."""
    if not flag(cfg, "evidence_contract") or aug is None:
        return True, ""
    text = model_text or ""
    if aug.calc.operation == "total":
        want = f"{aug.calc.result:,}"
        return (want in text), ("" if want in text else f"computed total ${want} not present in the answer")
    # top_n: every computed item must appear (by its label OR its exact value), in the computed order.
    def anchor(label, value) -> int:
        cands = [p for p in (text.find(label), text.find(f"{value:,}"), text.find(str(value))) if p >= 0]
        return min(cands) if cands else -1
    anchors = [anchor(row[0], row[1]) for row in aug.calc.result]
    missing = [aug.calc.result[i][0] for i, p in enumerate(anchors) if p < 0]
    if missing:
        return False, f"answer is missing computed item(s): {missing}"
    ordered = all(anchors[i] < anchors[i + 1] for i in range(len(anchors) - 1))
    if not ordered:
        return False, "answer lists the computed items out of the computed order"

    # Pairing: presence + order are not enough — the model could keep the labels in order yet swap the dollar
    # figures between them (every value still appears somewhere). For each row, the FIRST computed value that
    # appears after that row's label must be the row's OWN value; if a different row's value appears first, the
    # figures were swapped. Numbers are compared as whole tokens by normalized integer value, so a smaller value
    # is never found inside a larger one (50,000 vs 250,000) and a trailing sentence period/comma does not defeat
    # the match.
    toks = [(m.start(), m.group().replace(",", ""))
            for m in re.finditer(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?", text)]
    norm_values = [str(row[1]) for row in aug.calc.result]
    value_set = set(norm_values)
    for i, row in enumerate(aug.calc.result):
        lp = text.find(row[0])
        if lp < 0:
            continue  # label absent (matched by value only) — label-adjacency cannot be checked
        nearest = next((val for pos, val in toks if pos > lp and val in value_set), None)
        if nearest is not None and nearest != norm_values[i]:
            return False, (f"answer states {row[0]!r} with a different computed figure "
                           f"(${int(nearest):,} instead of its computed ${row[1]:,}) — figures swapped between labels")
    return True, ""
