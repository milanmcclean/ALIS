"""Authoritative table extraction + deterministic numerical operations (experimental, off by default).

Why this exists: even correctly-extracted figures become wrong answers
when an LLM is asked to find extrema / top-N / percentages over a table rendered as prose. The model should
INTERPRET the request and EXPLAIN results; the PROGRAM should do the arithmetic, deterministically, over a
canonical table whose structure is verified.

Design rules enforced here:
- One column's value is never mistaken for another's (cells are keyed by column id).
- Rows with the same label are NOT silently merged (they stay distinct; a merge requires an explicit, verified key).
- Rows are never discarded for falling outside a retrieval window (the whole table is the unit).
- Document-wide extrema are REFUSED over an incomplete table (``complete=False`` → ``TableIncomplete``).
- Raw text and uncertainty are preserved; an unparseable amount stays ``numeric=None`` and does not vote.
- Arithmetic uses :class:`decimal.Decimal` (no float error) and rounds only for display.

This module is self-contained and has NO import of the live retrieval/answer path. It is wired in only behind
an explicit, default-off feature flag (see ``app.evidence.config``), so it can be enabled, disabled and rolled
back independently.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Optional


class TableError(Exception):
    """Base class for table-operation refusals (never silently papered over)."""


class TableIncomplete(TableError):
    """A document-wide operation (extremum, top-N, total %) was requested over an incomplete table."""


class AmbiguousStructure(TableError):
    """Headers / merged cells / continuations could not be established reliably — requires human review."""


@dataclass
class Cell:
    raw: str
    numeric: Optional[Decimal] = None
    currency: Optional[str] = None
    unit: Optional[str] = None

    @property
    def parsed(self) -> bool:
        return self.numeric is not None


@dataclass
class Row:
    row_id: str
    label: str
    cells: dict[str, Cell] = field(default_factory=dict)


@dataclass
class CanonicalTable:
    """A table whose structure is explicit enough to compute over, with its provenance and completeness."""
    table_id: str
    source_doc: str
    source_hash: str
    columns: list[str]
    rows: list[Row] = field(default_factory=list)
    page: Optional[int] = None
    region: Optional[str] = None
    warnings: list[str] = field(default_factory=list)
    complete: bool = True
    stated_total: Optional[Decimal] = None   # a total asserted by the source (preferred over a summed total)
    # The source's stated total for EACH value column it gives one for (e.g. {"low": ..., "high": ...}), so a
    # ranking by the Low column is reconciled against the Low total, never the High one.
    stated_totals: dict = field(default_factory=dict)

    # ---- structure guards -------------------------------------------------
    def column(self, name: str) -> str:
        if name not in self.columns:
            raise AmbiguousStructure(f"no such column {name!r}; have {self.columns}")
        return name

    def _values(self, column: str) -> list[tuple[Row, Decimal]]:
        column = self.column(column)
        out = []
        for r in self.rows:
            c = r.cells.get(column)
            if c is not None and c.numeric is not None:
                out.append((r, c.numeric))
        return out

    def _require_complete(self, op: str) -> None:
        if not self.complete:
            raise TableIncomplete(
                f"{op} needs the complete table; this one is marked incomplete "
                f"({'; '.join(self.warnings) or 'coverage not established'}). Flag for review instead of guessing.")

    # ---- deterministic operations ----------------------------------------
    def count(self, column: str) -> int:
        return len(self._values(column))

    def total(self, column: str) -> Decimal:
        self._require_complete("total/subtotal")
        return sum((v for _, v in self._values(column)), Decimal(0))

    def extremum(self, column: str, largest: bool = True) -> tuple[Row, Decimal]:
        self._require_complete("max/min")
        vals = self._values(column)
        if not vals:
            raise TableError(f"no parsed values in column {column!r}")
        return max(vals, key=lambda rv: rv[1]) if largest else min(vals, key=lambda rv: rv[1])

    def rank(self, column: str, *, n: Optional[int] = None, largest: bool = True) -> list[tuple[Row, Decimal]]:
        """Deterministic, stable ordering by numeric value. Stable on ties (original order preserved),
        and a tie that would straddle the N boundary is recorded as a warning rather than broken arbitrarily."""
        self._require_complete("top-N/bottom-N ranking")
        vals = self._values(column)
        # stable sort: Python's sort is stable, so equal values keep source order.
        ordered = sorted(vals, key=lambda rv: rv[1], reverse=largest)
        if n is not None and 0 < n < len(ordered):
            boundary = ordered[n - 1][1]
            if ordered[n][1] == boundary:
                self.warnings.append(f"tie at the N={n} boundary (value {boundary}); ranking order within the tie "
                                     "is source order, flag for review if the cut matters")
            ordered = ordered[:n]
        return ordered

    def percentages(self, column: str, *, of_total: Optional[Decimal] = None) -> list[tuple[Row, Decimal, Decimal]]:
        """(row, value, percent) for each parsed row. Percent is value/total*100 as an exact Decimal; the
        caller rounds for display. Uses ``of_total``, else the source's stated_total, else the summed total."""
        base = of_total if of_total is not None else (self.stated_total if self.stated_total is not None else self.total(column))
        if base == 0:
            raise TableError("percentage base is zero")
        return [(r, v, (v / base) * Decimal(100)) for r, v in self._values(column)]

    def difference(self, column: str, row_a: str, row_b: str) -> Decimal:
        a = self._row(row_a).cells.get(self.column(column))
        b = self._row(row_b).cells.get(self.column(column))
        if a is None or a.numeric is None or b is None or b.numeric is None:
            raise TableError(f"both rows need a parsed {column!r} value to difference")
        return a.numeric - b.numeric

    def ratio(self, column: str, row_a: str, row_b: str) -> Decimal:
        a = self._row(row_a).cells.get(self.column(column))
        b = self._row(row_b).cells.get(self.column(column))
        if a is None or a.numeric is None or b is None or b.numeric is None or b.numeric == 0:
            raise TableError(f"ratio needs parsed {column!r} values and a non-zero denominator")
        return a.numeric / b.numeric

    def _row(self, row_id_or_label: str) -> Row:
        for r in self.rows:
            if r.row_id == row_id_or_label or r.label == row_id_or_label:
                return r
        raise TableError(f"no row {row_id_or_label!r}")


# ---------------------------------------------------------------------------
# Parsing — the conservative part. We only build a CanonicalTable when the
# structure is clear; otherwise we keep the raw text and mark it incomplete /
# ambiguous so callers fall back to RAG + review rather than fabricate rows.
# ---------------------------------------------------------------------------

_NUM = re.compile(r"(?P<cur>[$£€])?\s?(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)")
# A currency-labeled budget row: "<label> ... $<amount>" (amount may carry thousands separators). It is read by
# currency_row() below, one pass over the line. It was once a single pattern (a lazy label, then two optional
# whitespace runs around an optional separator) searched from every position, which took time cubic in the line's
# length on a line that never matched; uploaded text is untrusted input.
_ROW_LABEL_START = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")
_ROW_LABEL_CHARS = _ROW_LABEL_START | frozenset("0123456789 &/-'’.")
_ROW_SEPARATORS = frozenset(":-–")
_ROW_NUM = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")
_CURRENCY = {"$": "USD", "£": "GBP", "€": "EUR"}


def currency_row(line: str) -> Optional[tuple]:
    """(label, currency sign, number) for the first "<label> [:-] $<amount>" on a line, or None.

    The label starts at a letter, is at least two characters of letters, digits, spaces and & / - ' . and is the
    shortest one that reaches the amount; of several possible starts the leftmost wins. Between label and currency
    sign: whitespace, at most one of : - –, whitespace. After the sign: at most one whitespace character, then
    the number. Each currency sign is looked at once, and the text before it is walked back at most as far as the
    previous currency sign, so the whole line costs time proportional to its length."""
    n = len(line)
    for c, ch in enumerate(line):
        if ch not in _CURRENCY:
            continue
        at = c + 2 if c + 1 < n and line[c + 1].isspace() else c + 1
        num = _ROW_NUM.match(line, at)
        if not num:
            continue
        # The label may end anywhere from `lo` to the sign: back over whitespace, one separator, whitespace.
        lo = c
        while lo > 0 and line[lo - 1].isspace():
            lo -= 1
        if lo > 0 and line[lo - 1] in _ROW_SEPARATORS:
            lo -= 1
            while lo > 0 and line[lo - 1].isspace():
                lo -= 1
        # The leftmost letter from which label characters run unbroken up to `lo`, two characters or more.
        b = lo
        while b > 0 and line[b - 1] in _ROW_LABEL_CHARS:
            b -= 1
        for i in range(b, lo - 1):
            if line[i] in _ROW_LABEL_START:
                return line[i:lo], ch, num.group(0)
        if 0 < lo < c and line[lo - 1] in _ROW_LABEL_START and line[lo] in _ROW_LABEL_CHARS:
            return line[lo - 1:lo + 1], ch, num.group(0)   # a one-letter label takes the next character with it
    return None


def parse_decimal(text: str) -> Optional[Decimal]:
    """Parse a human number ('241,000', '$887,850.00', '1234', '-$5,000', '($5,000)') to Decimal, or None if
    not clearly numeric. A leading minus or accounting parentheses make it negative."""
    s = text or ""
    m = _NUM.search(s)
    if not m:
        return None
    try:
        val = Decimal(m.group("num").replace(",", ""))
    except InvalidOperation:
        return None
    pre = s[:m.start()].rstrip()
    stripped = s.strip()
    if pre.endswith("-") or (stripped.startswith("(") and stripped.endswith(")")):
        val = -val
    return val


def _sha(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


_TOTAL_LABEL = re.compile(r"\b(total|subtotal|sum|grand\s+total)\b", re.I)


def from_rows(labelled: list[tuple[str, str]], *, source_doc: str, page: Optional[int] = None,
              column: str = "amount", stated_total: Optional[Decimal] = None, complete: bool = True,
              source_hash: Optional[str] = None, source_text: str = "") -> CanonicalTable:
    """Build a one-value-column CanonicalTable from already-STRUCTURED (label, amount_text) rows — the clean
    path a table parser provides. Each tuple is a DISTINCT row (repeated labels are not merged). An amount that
    does not parse stays ``numeric=None`` (it won't vote in extrema/sums) and is recorded as a warning."""
    rows: list[Row] = []
    warnings: list[str] = []
    seen: dict[str, int] = {}
    for i, (label, amount_text) in enumerate(labelled):
        label = re.sub(r"\s+", " ", (label or "")).strip(" :-–")
        num = parse_decimal(amount_text)
        cur_m = re.search(r"[$£€]", amount_text or "")
        cur = _CURRENCY.get(cur_m.group(0)) if cur_m else None
        if num is None:
            warnings.append(f"row {i+1} ({label!r}) amount {amount_text!r} did not parse — kept raw, excluded from arithmetic")
        seen[label] = seen.get(label, 0) + 1
        if seen[label] > 1:
            warnings.append(f"label {label!r} appears more than once — kept as DISTINCT rows (not merged)")
        rows.append(Row(row_id=f"r{i+1}", label=label, cells={column: Cell(raw=amount_text, numeric=num, currency=cur)}))
    return CanonicalTable(
        table_id=f"ct-{_sha(source_text or repr(labelled))[:12]}", source_doc=source_doc,
        source_hash=source_hash or _sha(source_text or repr(labelled)), columns=[column], rows=rows,
        page=page, warnings=warnings, complete=complete, stated_total=stated_total,
        stated_totals=({column: stated_total} if stated_total is not None else {}))


def extract_currency_rows(text: str, *, source_doc: str, page: Optional[int] = None,
                          column: str = "amount", stated_total: Optional[Decimal] = None,
                          complete: bool = True, source_hash: Optional[str] = None) -> CanonicalTable:
    """Build a CanonicalTable from a LINE-PER-ROW currency-labeled list (one "<label> ... $<amount>" per line),
    the shape a budget/cost table's text layer extracts to. A line whose label names a total/subtotal/sum is
    taken as the table's stated total (and excluded from the category rows), not mistaken for a category —
    directly guarding "do not silently merge budget categories". Repeated labels stay DISTINCT rows.
    """
    labelled: list[tuple[str, str]] = []
    found_total = stated_total
    for line in (text or "").splitlines():
        # A line that could be a row is bounded in length and carries a currency sign. A longer line is prose, as
        # it is for the trailing-figure split, and is not read as a row.
        if len(line) > MAX_ROW_LINE_CHARS or not any(c in line for c in _CURRENCY):
            continue
        m = currency_row(line)
        if not m:
            continue
        label = re.sub(r"\s+", " ", m[0]).strip(" :-–")
        amount = f"{m[1]}{m[2]}"
        if _TOTAL_LABEL.search(label):
            if found_total is None:
                found_total = parse_decimal(amount)
            continue  # a total line is not a category row
        labelled.append((label, amount))
    t = from_rows(labelled, source_doc=source_doc, page=page, column=column, stated_total=found_total,
                  complete=complete, source_hash=source_hash, source_text=text)
    return t


_NUM_ONLY = re.compile(r"^[$£€]?\s*-?\d{1,3}(?:,\d{3})+(?:\.\d+)?$|^[$£€]?\s*-?\d+(?:\.\d+)?$")
# One whitespace-delimited token that is a number and nothing else. Anchored at both ends and applied to a single
# token, so matching is linear in the token's length (uploaded text is untrusted input: no nested repetition over
# a whole line).
_NUM_TOKEN = re.compile(r"[$£€]?-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\Z")
_CURRENCY_TOKENS = frozenset("$£€")
# A line longer than this is prose, not a table row; its trailing figures are not read as cell values.
MAX_ROW_LINE_CHARS = 400


def split_trailing_numbers(line: str) -> tuple:
    """(label_text, [number tokens]) for one line: the run of standalone number tokens at the END of the line is
    split off; everything before it is the label. A lone currency sign directly before a number belongs to it.
    Linear time: the line is split on whitespace once and walked backward."""
    if len(line) > MAX_ROW_LINE_CHARS:
        return line, []
    tokens = line.split()
    k = len(tokens)
    nums: list = []
    while k > 0:
        tok = tokens[k - 1]
        if _NUM_TOKEN.match(tok):
            nums.append(tok)
            k -= 1
        elif tok in _CURRENCY_TOKENS and nums and nums[-1][0] not in _CURRENCY_TOKENS:
            nums[-1] = tok + nums[-1]
            k -= 1
        else:
            break
    nums.reverse()
    return " ".join(tokens[:k]), nums


def parse_columnar_budget(text: str, *, source_doc: str, page: Optional[int] = None,
                          value_column: str = "high", source_hash: Optional[str] = None) -> CanonicalTable:
    """Parse a real multi-column budget/cost table extracted to text, where numeric columns (e.g. Low / High)
    sit on their own lines under column headers and each category label is followed by its column values.

    This handles the budget-page shape seen in practice: no currency symbols, two columns (Low estimate, High estimate),
    labels and numbers interleaved across lines, section headers, a label that carries its first number inline,
    and a 'Total' line. Rules that enforce the safeguards:
      - A label group with TWO numbers is a data row (low, high). The ranking value is the HIGH column — never
        the Low column mistaken for it.
      - A section header or column header (a label with NO numbers before the next label) is skipped, not a row.
      - A 'Total'/'Subtotal' line sets the stated total (its HIGH value) and is excluded from category rows.
      - A group with ONE or MORE-THAN-TWO numbers is kept RAW and flagged ambiguous — never force-fit into the
        two columns, never ranked, so a mis-structured row cannot corrupt an extremum.
      - Repeated labels stay DISTINCT rows.
    """
    lines = [ln.strip() for ln in (text or "").splitlines()]
    # column order: find 'Low' then 'High' headers to confirm which column is the high estimate.
    low_at = next((i for i, ln in enumerate(lines) if ln.lower() == "low"), None)
    high_at = next((i for i, ln in enumerate(lines) if ln.lower() == "high"), None)
    high_is_second = not (low_at is not None and high_at is not None and high_at < low_at)
    warnings: list[str] = []
    if low_at is None or high_at is None:
        warnings.append("Low/High column headers not both found — using the larger of each row's two values as 'high'")

    groups: list[tuple[str, list[Decimal]]] = []
    cur_label: Optional[str] = None
    cur_nums: list[Decimal] = []

    def flush():
        if cur_label is not None:
            groups.append((cur_label, list(cur_nums)))

    for ln in lines:
        if not ln or ln.lower() in ("low", "high"):
            continue
        if _NUM_ONLY.match(ln):                     # a pure number line -> belongs to the current label
            d = parse_decimal(ln)
            if d is not None and cur_label is not None:
                cur_nums.append(d)
            continue
        # a label line (may carry trailing numbers inline, e.g. "...Millwork 48,500"). Only a run of standalone
        # numbers at the END of the line is a value: a digit inside the label ("Cat6 Wiring", "Phase 2 Audio
        # Budget") is part of the name, and reading it as a third figure would discard a good row.
        label_part, tail = split_trailing_numbers(ln)
        nums_inline = [d for d in (parse_decimal(t) for t in tail) if d is not None]
        label_text = label_part.strip(" :\t-–")
        if not label_text and nums_inline:
            # a line of several numbers with no label (e.g. the total's "$120,000 $310,000") -> to current
            if cur_label is not None:
                cur_nums.extend(nums_inline)
            continue
        flush()
        cur_label, cur_nums = label_text, list(nums_inline)
    flush()

    rows: list[Row] = []
    seen: dict[str, int] = {}
    stated_total: Optional[Decimal] = None
    stated_totals: dict = {}
    excluded = 0
    for label, nums in groups:
        if not nums:
            continue                                 # section/column header
        if _TOTAL_LABEL.search(label):
            # The stated total's HIGH value is taken POSITIONALLY from the high column — the same rule the data
            # rows use (below) — never by min()/max() over the values. A High-first table (High header before
            # Low) puts the high total in the FIRST position; picking min() there grabbed the LOW total and made
            # every percentage read against the wrong (smaller) denominator (>100%).
            if len(nums) >= 2:
                stated_total = nums[1] if high_is_second else nums[0]
                stated_totals = {"low": nums[0] if high_is_second else nums[1], value_column: stated_total}
            elif nums:
                stated_total = nums[0]
                stated_totals = {value_column: stated_total}
            continue
        if len(nums) != 2:
            excluded += 1
            warnings.append(f"row {label!r} has {len(nums)} numeric value(s), expected 2 (Low/High) — kept raw, "
                            "excluded from ranking (ambiguous structure)")
            continue
        low, high = (nums[0], nums[1]) if high_is_second else (nums[1], nums[0])
        # a natural category name, not "... Budget". The whitespace is taken from the start of its run only, so a
        # label that is one long over-length line of spaces is crossed once.
        label = re.sub(r"(?<!\s)\s+budget$", "", label, flags=re.I).strip()
        seen[label] = seen.get(label, 0) + 1
        if seen[label] > 1:
            warnings.append(f"label {label!r} appears more than once — kept as DISTINCT rows (not merged)")
        rid = f"r{len(rows)+1}"
        rows.append(Row(row_id=rid, label=label,
                        cells={"low": Cell(raw=str(low), numeric=low), value_column: Cell(raw=str(high), numeric=high)}))
    # Completeness is a REFUSAL signal, not cosmetic: if the two columns can't be reliably distinguished (no
    # Low/High headers) the value column is ambiguous; if more category rows were excluded as mis-structured
    # than were kept, row-to-value association is uncertain. Either way a document-wide extremum is refused
    # downstream (rank/extremum raise TableIncomplete) rather than computed over a guessed structure.
    headers_ok = low_at is not None and high_at is not None
    reliable = headers_ok and excluded <= len(rows) and len(rows) >= 1
    if not headers_ok:
        warnings.append("value column could not be reliably distinguished (no Low/High headers) — ranking refused")
    if excluded > len(rows):
        warnings.append(f"{excluded} rows had an uncertain structure vs {len(rows)} usable — ranking refused")
    return CanonicalTable(
        table_id=f"ct-{_sha(text)[:12]}", source_doc=source_doc, source_hash=source_hash or _sha(text),
        columns=["low", value_column], rows=rows, page=page, warnings=warnings, complete=reliable,
        stated_total=stated_total, stated_totals=stated_totals)


def rounded(value: Decimal, places: int = 1) -> Decimal:
    """Round a Decimal to ``places`` for display, half-up, without float error."""
    q = Decimal(10) ** -places
    return value.quantize(q, rounding="ROUND_HALF_UP")
