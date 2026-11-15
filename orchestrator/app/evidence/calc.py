"""Deterministic answers to user-requested table calculations.

The program - not the language model - ranks and totals a budget table. This module turns a calculation the
user asked for (``app.query_scope.CalcRequest``) plus the uploaded passages into one of two outcomes:

  computed   a ``ComputedEvidence``: typed rows, amounts, percentages and the total they were measured against,
             all read from ONE table that was established to be complete; plus the user-visible rendering of it.
  refused    the table could not be established to be complete and unambiguous, so nothing is ranked or totalled
             and the user is told a person needs to check it.

What makes a table usable (all must hold, otherwise the outcome is a refusal):
  - its whole page is in hand (every chunk; see app.evidence.coverage), so no row is missing from retrieval;
  - its structure parsed cleanly (Low/High headers found, rows carry both values, Low never exceeds High);
  - when the table states a total, the rows read add up to exactly that total - an arithmetic proof that no row
    was dropped, duplicated, mis-columned or borrowed from another page;
  - it is the only table that qualifies (or the request names its page / quotes its total).
Tables are parsed one page at a time. Text from different pages is never merged into one table.

``verify_final`` is the check on the text that is about to be shown: it passes only if that text states the
computed items in the computed order, each with its own amount and percentage, and contains no money figure or
percentage that is not in the evidence. A model draft that fails it is not delivered.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional

from app.evidence.contract import DeterministicCalc
from app.evidence.coverage import PageText, page_texts
from app.evidence.tables import CanonicalTable, extract_currency_rows, parse_columnar_budget, rounded
from app.query_scope import CalcRequest

_COLUMN_NAME = {"high": "High", "low": "Low", "amount": "amount"}


def _money(v: Decimal) -> str:
    return f"${v:,}"


def _plain(v: Decimal) -> str:
    return f"{v:,}"


@dataclass
class RankedRow:
    rank: int
    label: str
    amount: Decimal
    percent: Optional[Decimal] = None      # already rounded to the requested places


@dataclass
class ComputedEvidence:
    """Machine-computed evidence for one requested calculation. Values only - no instruction text."""
    op: str                                # "rank" | "total"
    column: str                            # value column the calculation used
    rows: list                             # rank: the selected RankedRow items, in display order
    base: Optional[Decimal]                # rank: the total the percentages are measured against
    totals: dict                           # total: {column: Decimal}
    stated: bool                           # the table itself states the total(s) and the rows add up to them
    table: CanonicalTable
    doc: str
    page: Optional[int]
    notes: list                            # citation notes of the page the table is on
    request: CalcRequest
    line_items: int                        # how many line items the table has
    ascending: bool = False                # rank: the rows are listed lowest first
    column_assumed: bool = False           # the request named no column on a Low/High table
    tie: bool = False                      # a tie straddles the cut-off
    all_percents: set = field(default_factory=set)   # every row's rounded percentage (for final verification)
    calc: Optional[DeterministicCalc] = None


@dataclass
class Outcome:
    status: str                            # "computed" | "refused"
    answer: str                            # user-visible text, rendered by the program
    evidence: Optional[ComputedEvidence] = None
    reason: str = ""                       # refused: why, for the job record
    review: bool = False                   # computed, but a person should still look (tie, no stated total)

    @property
    def refused(self) -> bool:
        return self.status == "refused"


# --------------------------------------------------------------------------------------------- candidates
@dataclass
class _Candidate:
    table: CanonicalTable
    page: PageText
    kind: str                              # "columnar" | "list"
    state: str = "bad"                     # "verified" | "unreconciled" | "bad"
    why: str = ""


def _has_low_high_headers(text: str) -> bool:
    lines = {ln.strip().lower() for ln in (text or "").splitlines()}
    return "low" in lines and "high" in lines


def _parse(parser, pt: PageText) -> Optional[CanonicalTable]:
    try:
        t = parser(pt.text, source_doc=pt.doc, page=pt.page)
    except Exception:  # noqa: BLE001 - an unparseable page simply offers no table
        return None
    return t if len(t.rows) >= 2 else None


def _candidate(pt: PageText) -> Optional[_Candidate]:
    """The one table a page offers, if any. A page with Low/High headers is a two-column table; otherwise a
    currency-labelled list; a page of two-number rows with no headers is kept only so it can be refused."""
    col, lst = _parse(parse_columnar_budget, pt), _parse(extract_currency_rows, pt)
    if col is not None and _has_low_high_headers(pt.text):
        cand = _Candidate(col, pt, "columnar")
    elif lst is not None:
        cand = _Candidate(lst, pt, "list")
    elif col is not None:
        cand = _Candidate(col, pt, "columnar")
    else:
        return None
    cand.state, cand.why = _assess(cand)
    return cand


def _sum(table: CanonicalTable, column: str) -> Decimal:
    return sum((v for _, v in table._values(column)), Decimal(0))


def _assess(c: _Candidate) -> tuple:
    t = c.table
    where = f"page {c.page.page}" if c.page.page is not None else "the page"
    if not c.page.complete:
        return "bad", f"{c.page.why} ({where}), so the table may be missing rows"
    if not t.complete:
        if not _has_low_high_headers(c.page.text) and c.kind == "columnar":
            return "bad", (f"the rows on {where} carry two figures each but the Low and High column headers were "
                           "not found, so the columns cannot be told apart")
        return "bad", f"the table on {where} has rows whose structure is uncertain"
    if any(cell.numeric is None for r in t.rows for cell in r.cells.values()):
        return "bad", f"an amount in the table on {where} could not be read as a number"
    if c.kind == "columnar":
        for r in t.rows:
            if r.cells["low"].numeric > r.cells["high"].numeric:
                return "bad", (f"in the table on {where} the Low figure for {r.label!r} is larger than its High "
                               "figure, so the column order is uncertain")
    columns = ["low", "high"] if c.kind == "columnar" else ["amount"]
    reconciled = 0
    for col in columns:
        stated = t.stated_totals.get(col)
        if stated is None:
            continue
        got = _sum(t, col)
        if got != stated:
            return "bad", (f"the {len(t.rows)} line items read from the table on {where} add up to {_money(got)} in "
                           f"the {_COLUMN_NAME[col]} column, which is different from the table's stated total of "
                           f"{_money(stated)}, so a row may be missing or misread")
        reconciled += 1
    return ("verified", "") if reconciled == len(columns) else ("unreconciled", "")


def _page_list(cands: list) -> str:
    pages = sorted({c.page.page for c in cands if c.page.page is not None})
    return ", ".join(str(p) for p in pages) or "more than one page"


def _select(request: CalcRequest, passages: list) -> tuple:
    """(candidate, None) or (None, reason). Never merges pages; never guesses between tables."""
    pages = page_texts(passages)
    if request.page is not None:
        pages = [p for p in pages if p.page == request.page]
        if not pages:
            return None, f"page {request.page} of the uploaded document was not among the text examined"
    cands = [c for c in (_candidate(p) for p in pages) if c is not None]
    scope = f"on page {request.page}" if request.page is not None else "in the uploaded document text that was examined"
    if not cands:
        return None, f"no budget or cost table with at least two readable line items was found {scope}"
    verified = [c for c in cands if c.state == "verified"]
    if request.quoted_total is not None:
        value_cols = lambda c: (["high", "low"] if c.kind == "columnar" else ["amount"])  # noqa: E731
        matching = [c for c in verified
                    if any(c.table.stated_totals.get(col) == request.quoted_total for col in value_cols(c))]
        if len(matching) == 1:
            return matching[0], None
        if verified and not matching:
            stated = "; ".join(f"page {c.page.page}: " + " / ".join(_money(v) for v in c.table.stated_totals.values())
                               for c in verified)
            return None, (f"the total quoted in the question ({_money(request.quoted_total)}) is different from the "
                          f"stated total of the table found ({stated})")
        if len(matching) > 1:
            return None, f"more than one table states that total (pages {_page_list(matching)}); name the page to use"
    if len(verified) == 1:
        return verified[0], None
    if len(verified) > 1:
        return None, (f"more than one complete table could answer this (pages {_page_list(verified)}); "
                      "name the page to use")
    unreconciled = [c for c in cands if c.state == "unreconciled"]
    if len(unreconciled) == 1 and len(cands) == 1:
        return unreconciled[0], None
    if unreconciled and len(cands) > 1:
        return None, (f"more than one table-like block was found (pages {_page_list(cands)}) and none states a total "
                      "that its rows can be checked against, so it is unclear which rows belong together")
    return None, max(cands, key=lambda c: len(c.table.rows)).why


# --------------------------------------------------------------------------------------------- compute
def _column_for(request: CalcRequest, cand: _Candidate) -> tuple:
    if cand.kind != "columnar":
        return "amount", False
    return (request.column, False) if request.column in ("high", "low") else ("high", True)


def compute(request: CalcRequest, passages: list) -> Outcome:
    """Carry out the requested calculation over the uploaded passages, or refuse."""
    cand, reason = _select(request, passages)
    if cand is None:
        return _refusal(request, reason, passages)
    t = cand.table
    column, assumed = _column_for(request, cand)
    values = t._values(column)
    stated_total = t.stated_totals.get(column)
    base = stated_total if stated_total is not None else _sum(t, column)
    if request.quoted_total is not None and stated_total is not None and request.quoted_total != stated_total:
        other = [c for c, v in t.stated_totals.items() if v == request.quoted_total]
        if other and not (request.column in ("high", "low")):
            column, assumed = other[0], False          # the quoted total names the column
            values, stated_total = t._values(column), t.stated_totals.get(column)
            base = stated_total
        else:
            return _refusal(request, (f"the total quoted in the question ({_money(request.quoted_total)}) is not the "
                                      f"table's stated {_COLUMN_NAME[column]} total ({_money(stated_total)})"), passages)
    if base == 0:
        return _refusal(request, "the table's total is zero, so no percentage can be taken", passages)
    doc, page, notes = cand.page.doc, cand.page.page, list(cand.page.notes)
    stated = cand.state == "verified"
    review = not stated

    if request.op == "total":
        cols = ([column] if (cand.kind != "columnar" or request.column in ("high", "low")) else ["low", "high"])
        totals = {c: (t.stated_totals.get(c) if t.stated_totals.get(c) is not None else _sum(t, c)) for c in cols}
        ev = ComputedEvidence(op="total", column=column, rows=[], base=None, totals=totals, stated=stated, table=t,
                              doc=doc, page=page, notes=notes, request=request, line_items=len(t.rows),
                              calc=DeterministicCalc(operation="total", column=column, result=totals[column],
                                                     table_id=t.table_id, source_doc=t.source_doc,
                                                     source_hash=t.source_hash))
        return Outcome("computed", render(ev), ev, review=review)

    ordered = sorted(values, key=lambda rv: rv[1], reverse=request.largest)     # stable: ties keep source order
    n = len(ordered) if request.n is None else min(request.n, len(ordered))
    tie = 0 < n < len(ordered) and ordered[n - 1][1] == ordered[n][1]
    picked = ordered[:n]                      # highest first for a top-N, lowest first for a bottom-N
    ascending = (request.display == "asc") if request.display else (not request.largest)
    if ascending == request.largest:
        picked = list(reversed(picked))
    pct = {r.row_id: rounded(v / base * Decimal(100), request.decimals) for r, v in values}
    rows = [RankedRow(i, r.label, v, pct[r.row_id] if request.want_percent else None)
            for i, (r, v) in enumerate(picked, 1)]
    ev = ComputedEvidence(op="rank", column=column, rows=rows, base=base, totals={column: base}, stated=stated,
                          table=t, doc=doc, page=page, notes=notes, request=request, line_items=len(t.rows),
                          ascending=ascending, column_assumed=assumed, tie=tie, all_percents=set(pct.values()),
                          calc=DeterministicCalc(operation="top_n" if request.largest else "bottom_n", column=column,
                                                 result=[[r.label, r.amount] for r in rows], table_id=t.table_id,
                                                 source_doc=t.source_doc, source_hash=t.source_hash,
                                                 inputs={"n": n}))
    return Outcome("computed", render(ev), ev, review=review or tie)


# --------------------------------------------------------------------------------------------- user-visible text
def _table_ref(ev: ComputedEvidence) -> str:
    return f"the table on page {ev.page} of {ev.doc}" if ev.page is not None else f"the table in {ev.doc}"


def _cite(notes: list) -> str:
    return "".join(f" [src: {n}]" for n in notes[:2])


def _places(n: int) -> str:
    return {0: "the nearest whole percent", 1: "one decimal place", 2: "two decimal places",
            3: "three decimal places", 4: "four decimal places"}[n]


def _row_line(ev: ComputedEvidence, r: RankedRow) -> str:
    line = f"{r.rank}. {r.label} — {_money(r.amount)}"
    if r.percent is not None:
        line += (f" — {r.percent}% of the {_money(ev.base)} {_COLUMN_NAME[ev.column]} total "
                 f"({_plain(r.amount)} ÷ {_plain(ev.base)} × 100 = {r.percent}%)")
    return line


def render(ev: ComputedEvidence) -> str:
    """The answer a user reads for a computed calculation. Every figure in it comes from ``ev``."""
    req, col = ev.request, _COLUMN_NAME[ev.column]
    by = f"{col} estimate" if ev.column in ("high", "low") else "amount"
    if ev.op == "total":
        if len(ev.totals) > 1:
            figures = "; ".join(f"{_COLUMN_NAME[c]} {_money(v)}" for c, v in ev.totals.items())
            head = f"Budget total range in {_table_ref(ev)}: {figures}."
        else:
            (c, v), = ev.totals.items()
            head = f"{col + ' total' if c in ('high', 'low') else 'Total'} in {_table_ref(ev)}: {_money(v)}."
        basis = (f"Stated in the table, and equal to the sum of its {ev.line_items} line items as added up by ALIS."
                 if ev.stated else
                 f"This is the sum of the {ev.line_items} line items as added up by ALIS; the table itself states no "
                 "total to check it against, so it is flagged for review.")
        return f"{head}\n\n{basis}{_cite(ev.notes)}"

    count = len(ev.rows)
    end = "highest" if req.largest else "lowest"
    order = "lowest first" if ev.ascending else "highest first"
    if req.n is None:
        head = f"All {count} line items in {_table_ref(ev)}, ranked by {by} ({order}):"
    elif count == 1:
        head = f"The line item with the {end} {by} in {_table_ref(ev)}:"
    else:
        head = f"The {count} line items with the {end} {by}s in {_table_ref(ev)} ({order}):"
    lines = [head, ""] + [_row_line(ev, r) for r in ev.rows] + [""]
    tail = []
    if req.n is not None and req.n > count:
        tail.append(f"The table has only {count} line items, so {count} are listed rather than {req.n}.")
    if ev.column_assumed:
        tail.append("The question names neither the Low nor the High column, so the High column was used.")
    if any(r.percent is not None for r in ev.rows):
        tail.append(f"Percentages are rounded to {_places(req.decimals)}.")
    if ev.tie:
        tail.append("Two or more line items tie at the cut-off; they are listed in the order the table gives them, "
                    "and the result is flagged for review.")
    if ev.stated:
        tail.append(f"Computed by ALIS directly from the table: all {ev.line_items} line items were read, and they add "
                    "up to the table's stated total.")
    else:
        tail.append(f"Computed by ALIS directly from the table's {ev.line_items} line items. The table states no total "
                    "to check them against, so the percentages use their sum and the result is flagged for review.")
    return "\n".join(lines) + "\n" + " ".join(tail) + _cite(ev.notes)


def _refusal(request: CalcRequest, reason: str, passages: list) -> Outcome:
    what = "ranking" if request.op == "rank" else "total"
    docs = sorted({t.doc for t in page_texts(passages)})
    where = docs[0] if len(docs) == 1 else "the uploaded documents"
    text = (f"ALIS has not produced this {what}. It is only computed from a table that can be read completely and "
            f"unambiguously, and here that could not be established: {reason}. A {what} worked out from an "
            f"incomplete or ambiguous table could be wrong, so none is given. This needs human review against "
            f"{where}.")
    return Outcome("refused", text, None, reason=reason, review=True)


def failure(error: BaseException, passages: list) -> Outcome:
    """The refusal for a calculation that stopped on an error nobody planned for. It is the same kind of result as
    any other refusal (no figure given, a person has to look), so a failure in this component can never turn into
    an answer worked out some other way. Only the error's class is recorded: its message can quote document text."""
    try:
        docs = sorted({t.doc for t in page_texts(passages)})
    except Exception:  # noqa: BLE001 - the refusal must not fail on the thing that already failed
        docs = []
    where = docs[0] if len(docs) == 1 else "the uploaded documents"
    reason = f"the table calculation stopped on an internal error ({type(error).__name__})"
    text = ("ALIS has not produced this figure. The check of the uploaded document's table stopped on an internal "
            "error before it finished, and a figure given without that check could be wrong, so none is given. This "
            f"needs human review against {where}.")
    return Outcome("refused", text, None, reason=reason, review=True)


def fact_line(ev: ComputedEvidence) -> str:
    """The computed evidence as one plain statement of fact, for the model's evidence list. Data only."""
    col = _COLUMN_NAME[ev.column]
    if ev.op == "total":
        figures = "; ".join(f"{_COLUMN_NAME[c]} {_money(v)}" for c, v in ev.totals.items())
        return f"{_table_ref(ev)[0].upper()}{_table_ref(ev)[1:]} totals: {figures}."
    items = "; ".join(
        f"{r.rank}. {r.label} {_money(r.amount)}"
        + (f" ({r.percent}% of the {_money(ev.base)} {col} total: {_plain(r.amount)} ÷ {_plain(ev.base)} × 100)"
           if r.percent is not None else "")
        for r in ev.rows)
    end = "highest" if ev.request.largest else "lowest"
    return f"By {col} value, the {end} line items in {_table_ref(ev)} are: {items}."


# --------------------------------------------------------------------------------------------- final verification
_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")
_FIGURE = re.compile(r"(?P<cur>[$£€])\s?(?P<m>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
                     # A plain run of digits is tried as a percentage from its first digit only, or from where a
                     # comma-grouped figure just ended (",ddd"): from any other digit of the run it could only match
                     # what it matches from an earlier one, and trying each in turn was quadratic in the run.
                     r"|(?P<p>\d{1,3}(?:,\d{3})+(?:\.\d+)?|(?:(?<!\d)|(?<=,\d\d\d))\d+(?:\.\d+)?)\s?%"
                     r"|(?P<t>\d{1,3}(?:,\d{3})+(?:\.\d+)?)")


def numbers_in(*texts) -> set:
    """Every number written in the texts, as Decimals."""
    out = set()
    for t in texts:
        for m in _NUMBER.finditer(t or ""):
            out.add(Decimal(m.group().replace(",", "")))
    return out


def figures_in(text: str, *, grouped: bool = True) -> list:
    """(kind, Decimal, as_written) for each money figure, percentage and (optionally) comma-grouped number."""
    out = []
    for m in _FIGURE.finditer(text or ""):
        if m.group("m"):
            out.append(("money", Decimal(m.group("m").replace(",", "")), m.group().strip()))
        elif m.group("p"):
            out.append(("percent", Decimal(m.group("p").replace(",", "")), m.group().strip()))
        elif grouped:
            out.append(("number", Decimal(m.group("t").replace(",", "")), m.group().strip()))
    return out


def unsupported_figures(text: str, evidence_numbers: set, *, extra: set = frozenset(), grouped: bool = True) -> list:
    """Figures written in ``text`` that appear nowhere in the evidence (as written, de-duplicated)."""
    allowed = set(evidence_numbers) | set(extra) | {Decimal(100)}
    out = []
    for _kind, value, written in figures_in(text, grouped=grouped):
        if value not in allowed and written not in out:
            out.append(written)
    return out


def _tokens(text: str) -> list:
    return [(m.start(), m.end(), Decimal(m.group().replace(",", ""))) for m in _NUMBER.finditer(text)]


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").lower().replace("’", "'")).strip()


def _norm_index(raw: str, needle: str) -> int:
    """Offset in ``raw`` just past the LAST occurrence of ``needle`` (given in normalized form), or 0."""
    low = raw.lower().replace("’", "'")
    pattern = r"\s+".join(re.escape(w) for w in needle.split(" "))
    last = None
    for last in re.finditer(pattern, low):
        pass
    return last.end() if last else 0


def verify_final(ev: ComputedEvidence, text: str, evidence_numbers: set) -> tuple:
    """(ok, why): whether ``text`` states the computed result and nothing that contradicts it."""
    body = text or ""
    if not body.strip():
        return False, "the answer is empty"
    stray = unsupported_figures(body, evidence_numbers, extra=ev.all_percents | set(ev.totals.values()))
    if stray:
        return False, f"the answer contains figure(s) that are not in the evidence: {', '.join(stray[:6])}"
    toks = _tokens(body)
    if ev.op == "total":
        want = set(ev.totals.values())
        if not any(v in want for _, _, v in toks):
            return False, "the answer does not state the computed total"
        return True, ""
    # rank: each computed amount, in order; its label just before it; its percentage just after it.
    positions = []
    cursor = 0
    for r in ev.rows:
        pos = next(((s, e) for s, e, v in toks if s >= cursor and v == r.amount), None)
        if pos is None:
            return False, f"the answer does not list {r.label} ({_money(r.amount)}) in rank {r.rank}"
        positions.append(pos)
        cursor = pos[1]
    selected = {r.amount for r in ev.rows}
    others = {v for _, v in ev.table._values(ev.column)} - selected
    span = (positions[0][0], positions[-1][1])
    intruder = next((v for s, _e, v in toks if span[0] <= s <= span[1] and v in others), None)
    if intruder is not None:
        return False, f"the answer lists {_money(intruder)} among the ranked items, which is not one of them"
    labels = [(_norm(r.label), r) for r in ev.table.rows]
    column_values = {v for _, v in ev.table._values(ev.column)}
    for i, r in enumerate(ev.rows):
        seg_start = positions[i - 1][1] if i else 0
        segment = _norm(body[seg_start:positions[i][0]])
        if _norm(r.label) not in segment:
            return False, f"the answer does not name {r.label} with {_money(r.amount)}"
        wrong = next((row.label for lab, row in labels
                      if lab in segment and lab != _norm(r.label) and lab not in _norm(r.label)
                      and _norm(r.label) not in lab
                      and segment.rfind(lab) > segment.rfind(_norm(r.label))), None)
        if wrong:
            return False, f"the answer attaches {_money(r.amount)} to {wrong}, not {r.label}"
        # The first table figure written after a label is that label's amount: it must be this row's own.
        label_end = seg_start + _norm_index(body[seg_start:positions[i][0]], _norm(r.label))
        first = next((v for s, _e, v in toks if s >= label_end and v in column_values), None)
        if first is not None and first != r.amount:
            return False, f"the answer gives {r.label} as {_money(first)}, not {_money(r.amount)}"
        if r.percent is not None:
            seg_end = positions[i + 1][0] if i + 1 < len(positions) else len(body)
            after = body[positions[i][1]:seg_end]
            if not any(k == "percent" and v == r.percent for k, v, _w in figures_in(after)):
                return False, f"the answer does not give {r.label} as {r.percent}%"
    return True, ""
