"""Integration glue: make the deterministic table engine + evidence contract fire on the REAL answer path.

This is the wiring that turns the standalone engine into an actual ALIS behaviour. It is called from the
Executor (the step that reasons over retrieved passages) behind the default-off ``deterministic_tables`` and
``evidence_contract`` flags. When the flags are off, these functions are never called and nothing changes.

Flow when ``deterministic_tables`` is on and the step is a ranking/aggregation question over a parseable
uploaded budget table:
  1. parse the UPLOADED (session) passages into a canonical table (never curated — no cross-project mixing);
  2. compute the answer deterministically (the PROGRAM does the arithmetic);
  3. hand the model an authoritative COMPUTED block to state verbatim (the model interprets/explains, it does
     not invent the numbers);
  4. after the model answers, if ``evidence_contract`` is on, MECHANICALLY verify the model's text reflects the
     computed ranking; a deviation flags the result for human review instead of shipping a wrong number.
If the table does not parse or the intent is not a ranking/aggregation, this returns None and the normal
model-only path runs unchanged.
"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Optional

from app.evidence.config import flag
from app.evidence.tables import parse_columnar_budget, extract_currency_rows, rounded, CanonicalTable, TableError

_RANK = re.compile(r"\b(top|rank|largest|highest|biggest|greatest|most expensive|costliest|lowest|smallest|cheapest)\b", re.I)
_BOTTOM = re.compile(r"\b(lowest|smallest|cheapest|bottom)\b", re.I)
_N = re.compile(r"\b(?:top|bottom)\s+(\d+)\b|\b(\d+)\s+(?:largest|highest|biggest|most expensive|costliest|lowest|smallest|cheapest)\b", re.I)
_TOTAL_Q = re.compile(r"\b(total|sum|subtotal|altogether|combined)\b", re.I)


def ranking_intent(task: str) -> Optional[dict]:
    """Detect a ranking/aggregation intent and N. None => not a question this engine should answer."""
    t = task or ""
    if _TOTAL_Q.search(t) and not _RANK.search(t):
        return {"op": "total"}
    if _RANK.search(t):
        m = _N.search(t)
        n = int(next((g for g in (m.groups() if m else ()) if g), 3)) if m else 3
        return {"op": "bottom_n" if _BOTTOM.search(t) else "top_n", "n": n}
    return None


def _value_column(table: CanonicalTable) -> str:
    return "high" if "high" in table.columns else ("amount" if "amount" in table.columns else table.columns[-1])


def _parse_candidates(text: str, page, source_doc: str) -> list:
    """Every parseable (>=2 row) table from one text, columnar Low/High first then currency-labeled list."""
    out = []
    for parser in (parse_columnar_budget, extract_currency_rows):
        try:
            t = parser(text, source_doc=source_doc, page=page)
        except Exception:
            continue
        if len(t.rows) >= 2:
            out.append(t)
    return out


def table_from_passages(passages: list, *, source_doc: str = "uploaded document") -> Optional[CanonicalTable]:
    """Parse the budget/cost table from the UPLOADED (session-scoped) passages.

    A ranking/total must come from THE budget table, not a join of every retrieved page: when top-k retrieval
    returns a questionnaire/narrative page ALONGSIDE the budget page, joining them makes the single-value
    questionnaire rows outnumber the budget's Low/High rows and the parser (correctly) marks the combined table
    incomplete — so the engine would refuse a ranking it could compute from the budget page alone. So parse EACH
    session passage on its own (plus the joined text as a fallback) and pick the best candidate: a COMPLETE table
    is preferred, then one that carries a source-stated total, then more rows. This never loosens the
    completeness guard — if no passage yields a complete budget table, the best-effort candidate is still marked
    incomplete and the engine stays fail-closed (refuses rather than guessing)."""
    session = [(getattr(p.value.provenance, "source_page", None), p.value.value or "") for p in passages
               if getattr(p.value.provenance, "source_scope", None) == "session"]
    if not session:
        session = [(getattr(p.value.provenance, "source_page", None), p.value.value or "") for p in passages]
    candidates: list = []
    for page, text in session:
        candidates += _parse_candidates(text, page, source_doc)
    # joined-text fallback (for a budget table that genuinely spans more than one chunk)
    joined = "\n".join(t for _, t in session)
    joined_page = next((pg for pg, _ in session if pg is not None), None)
    candidates += _parse_candidates(joined, joined_page, source_doc)
    if not candidates:
        return None
    # best = complete first, then source-stated total, then most rows (stable: first-seen wins ties -> per-passage
    # before the joined fallback). The engine's own completeness guard still refuses an incomplete winner.
    return max(candidates, key=lambda t: (1 if t.complete else 0,
                                          1 if t.stated_total is not None else 0, len(t.rows)))


class Augment:
    def __init__(self, block: str, calc, table, refused: bool = False, reason: str = ""):
        self.block = block; self.calc = calc; self.table = table; self.refused = refused; self.reason = reason


def _refusal(table, reason: str) -> Augment:
    """A refusal: the model is told NOT to assert a deterministic ranking/total, and the Executor flags the
    result unsupported. Used when the source table's structure is not reliable enough to compute over."""
    block = ("\n\nNOTE — the uploaded source table could not be read reliably enough to rank or total it "
             f"deterministically ({reason}). Do NOT state a ranking or a total as authoritative; report that the "
             "table's structure is unclear here and that a person needs to check it.")
    return Augment(block, None, table, refused=True, reason=reason)


def deterministic_augment(cfg: dict, task: str, passages: list) -> Optional[Augment]:
    """Return an authoritative COMPUTED block for a ranking/aggregation step over a parseable uploaded budget
    table, a REFUSAL when the table's structure is not reliable enough to compute over, or None when there is no
    ranking intent / no table at all. Gated by the ``deterministic_tables`` flag.

    Refusal conditions (the program never computes a global result over an unreliable table):
      - incomplete table coverage, or row-to-value association uncertain (CanonicalTable.complete is False);
      - the value column cannot be reliably distinguished (ambiguous headers);
      - the computed value cannot be attributed to a source (no source hash)."""
    if not flag(cfg, "deterministic_tables"):
        return None
    intent = ranking_intent(task)
    if not intent:
        return None
    table = table_from_passages(passages)
    if table is None:
        return None
    col = _value_column(table)
    if not table.source_hash:
        return _refusal(table, "the computed value cannot be attributed to a source")
    from app.evidence.contract import DeterministicCalc
    try:
        if intent["op"] == "total":
            total = table.total(col)
            block = (f"\n\nCOMPUTED FROM THE SOURCE TABLE (program-computed; state this EXACTLY, do not recompute):\n"
                     f"- Total of the {col} column: ${total:,}")
            calc = DeterministicCalc(operation="total", column=col, result=total, table_id=table.table_id,
                                     source_doc=table.source_doc, source_hash=table.source_hash)
            return Augment(block, calc, table)
        n = int(intent.get("n", 3))
        ranked = table.rank(col, n=n, largest=(intent["op"] == "top_n"))
        pcts = {r.row_id: pct for r, v, pct in table.percentages(col)}
        lines = []
        for i, (r, v) in enumerate(ranked, 1):
            pct = rounded(pcts[r.row_id]) if r.row_id in pcts else None
            if pct is not None and table.stated_total:
                # Show the division explicitly so the answer carries the equation, not just the result.
                lines.append(f"  {i}. {r.label} — ${v:,}  ({v:,} ÷ {table.stated_total:,} = {pct}% of the "
                             f"${table.stated_total:,} high-end total)")
            else:
                lines.append(f"  {i}. {r.label} — ${v:,}")
        block = ("\n\nCOMPUTED FROM THE SOURCE TABLE (program-computed; state these EXACTLY, in this order, "
                 "showing each division equation as written, and do not recompute, reorder, or add others):\n"
                 + "\n".join(lines))
        calc = DeterministicCalc(operation="top_n", column=col, result=[[r.label, v] for r, v in ranked],
                                 table_id=table.table_id, source_doc=table.source_doc, source_hash=table.source_hash,
                                 inputs={"n": n})
        return Augment(block, calc, table)
    except TableError as e:
        # incomplete coverage / ambiguous columns / uncertain rows -> REFUSE, never guess a global result.
        return _refusal(table, str(e))


def verify_answer(cfg: dict, aug: Augment, model_text: str) -> tuple:
    """Mechanically verify the model's answer reflects the computed ranking/total. Returns (ok, note). Gated by
    ``evidence_contract``; when off, returns (True, '') so nothing is blocked."""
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
    # figures between them (every value still appears somewhere). The computed block prints "<label> — $<value>",
    # so for each row, the FIRST computed value that appears after that row's label must be the row's OWN value;
    # if a different row's value appears first, the figures were swapped. Numbers are compared as whole tokens by
    # normalized integer value, so a smaller value is never found inside a larger one (50,000 vs 250,000) and a
    # trailing sentence period/comma does not defeat the match.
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
