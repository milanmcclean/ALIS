"""Structured evidence / answer-status contract with claim-level DETERMINISTIC verification.

An answer is not "supported" just because the model returned text and a citation. This contract records what
scope was requested, which documents were authorized, their hashes, the retrieval/direct strategy, ingestion
status, coverage, evidence references, typed values, deterministic calculations, citation support and
unresolved ambiguity — and a precise answer status.

Verification is mechanical and honest:
- Claims that CAN be checked by computation (exact numbers, currency, dates, equipment ids, page references,
  table-derived calculations, document identity, authorization) get a supported/contradicted verdict by
  comparing against the evidence.
- Semantic / interpretive claims are kept with their supporting evidence and reported as ``unverifiable`` — the
  contract never pretends entailment or cosine similarity is proof, and never treats a second LLM's opinion as
  a verification result.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Any, Optional


class AnswerStatus(str, Enum):
    supported = "supported"
    partially_supported = "partially_supported"
    missing = "missing"                         # not in the successfully-examined evidence
    source_unavailable = "source_unavailable"
    source_processing = "source_processing"
    source_unreadable = "source_unreadable"
    unauthorized = "unauthorized"
    revision_ambiguous = "revision_ambiguous"
    requires_human_review = "requires_human_review"


class ClaimVerdict(str, Enum):
    supported = "supported"
    contradicted = "contradicted"
    unverifiable = "unverifiable"               # semantic/interpretive, or the evidence to check it is absent


@dataclass
class EvidenceRef:
    doc_id: str
    doc_hash: str
    page: Optional[int] = None
    table_id: Optional[str] = None
    quote: Optional[str] = None


@dataclass
class DeterministicCalc:
    operation: str
    column: str
    result: Any
    table_id: str
    source_doc: str
    source_hash: str
    inputs: dict = field(default_factory=dict)


@dataclass
class Claim:
    text: str
    kind: str                                   # number|currency|date|equipment_id|page_ref|table_calc|doc_identity|authorization|semantic
    verdict: ClaimVerdict = ClaimVerdict.unverifiable
    note: str = ""


@dataclass
class EvidenceContract:
    requested_scope: list[str]
    authorized_doc_ids: list[str]
    strategy: str                               # "direct_document" | "rag"
    ingestion_status: str
    doc_hashes: dict[str, str] = field(default_factory=dict)
    page_coverage: Optional[str] = None
    table_coverage: Optional[str] = None
    evidence_refs: list[EvidenceRef] = field(default_factory=list)
    typed_values: dict = field(default_factory=dict)
    deterministic_calcs: list[DeterministicCalc] = field(default_factory=list)
    claims: list[Claim] = field(default_factory=list)
    unresolved_ambiguity: list[str] = field(default_factory=list)
    answer_status: AnswerStatus = AnswerStatus.requires_human_review

    def derive_status(self) -> AnswerStatus:
        """Derive the answer status from the claim verdicts (when not already pinned to an unavailable/
        unauthorized/ambiguous state). Any contradicted claim, or any unverifiable claim alongside unresolved
        ambiguity, forces human review; all-supported with no ambiguity is supported; a mix is partial."""
        if self.answer_status in {AnswerStatus.source_unavailable, AnswerStatus.source_processing,
                                  AnswerStatus.source_unreadable, AnswerStatus.unauthorized,
                                  AnswerStatus.revision_ambiguous}:
            return self.answer_status
        verdicts = [c.verdict for c in self.claims]
        if any(v == ClaimVerdict.contradicted for v in verdicts):
            self.answer_status = AnswerStatus.requires_human_review
        elif self.unresolved_ambiguity:
            self.answer_status = AnswerStatus.requires_human_review
        elif verdicts and all(v == ClaimVerdict.supported for v in verdicts):
            self.answer_status = AnswerStatus.supported
        elif any(v == ClaimVerdict.supported for v in verdicts):
            self.answer_status = AnswerStatus.partially_supported
        else:
            self.answer_status = AnswerStatus.requires_human_review
        return self.answer_status


# ---------------------------------------------------------------------------
# Mechanical claim verifiers. Each returns (ClaimVerdict, note). They verify against evidence the PROGRAM holds;
# they never consult a model. Absence of the evidence to check a claim is 'unverifiable', never 'supported'.
# ---------------------------------------------------------------------------

def _decimals(texts) -> set:
    from app.evidence.tables import parse_decimal
    out = set()
    for t in texts:
        d = parse_decimal(str(t))
        if d is not None:
            out.add(d)
    return out


def verify_number(claim_value, evidence_values) -> tuple:
    """A numeric claim is supported iff the exact value appears among the evidence's parsed numbers."""
    from app.evidence.tables import parse_decimal
    cv = claim_value if isinstance(claim_value, Decimal) else parse_decimal(str(claim_value))
    if cv is None:
        return ClaimVerdict.unverifiable, "claim value is not a parseable number"
    ev = evidence_values if isinstance(evidence_values, set) else _decimals(evidence_values)
    if not ev:
        return ClaimVerdict.unverifiable, "no numeric evidence to check against"
    return (ClaimVerdict.supported, "exact match in evidence") if cv in ev else (ClaimVerdict.contradicted, f"{cv} not in evidence")


def verify_currency(amount, evidence_values) -> tuple:
    return verify_number(amount, evidence_values)


_DATE = re.compile(r"\b(\d{4})[-/](\d{1,2})[-/](\d{1,2})\b|\b(\d{1,2})[-/](\d{1,2})[-/](\d{2,4})\b")


def verify_date(claim_date: str, evidence_text: str) -> tuple:
    """A date claim is supported iff the same date string appears in the evidence text (exact token)."""
    if not _DATE.search(claim_date or ""):
        return ClaimVerdict.unverifiable, "claim does not contain a recognizable date"
    return (ClaimVerdict.supported, "date present in evidence") if claim_date.strip() in (evidence_text or "") \
        else (ClaimVerdict.contradicted, "date not found in evidence")


def verify_exact_token(token: str, evidence_text: str, *, kind: str = "equipment_id") -> tuple:
    """An equipment id / exact identifier is supported iff it appears verbatim in the evidence text."""
    if not (token or "").strip():
        return ClaimVerdict.unverifiable, f"empty {kind}"
    return (ClaimVerdict.supported, f"{kind} present verbatim") if token in (evidence_text or "") \
        else (ClaimVerdict.contradicted, f"{kind} not found verbatim")


def verify_page_ref(page: int, evidence_refs) -> tuple:
    pages = {r.page for r in evidence_refs if r.page is not None}
    if not pages:
        return ClaimVerdict.unverifiable, "no page-bearing evidence"
    return (ClaimVerdict.supported, f"page {page} is in evidence") if page in pages else (ClaimVerdict.contradicted, f"page {page} not in evidence")


def verify_doc_identity(claim_hash: str, authorized_hashes) -> tuple:
    hs = set(authorized_hashes.values()) if isinstance(authorized_hashes, dict) else set(authorized_hashes)
    if not hs:
        return ClaimVerdict.unverifiable, "no document hashes recorded"
    return (ClaimVerdict.supported, "document hash matches an authorized source") if claim_hash in hs \
        else (ClaimVerdict.contradicted, "document hash does not match any authorized source")


def verify_authorization(doc_id: str, authorized_doc_ids) -> tuple:
    if not authorized_doc_ids:
        return ClaimVerdict.unverifiable, "no authorization set recorded"
    return (ClaimVerdict.supported, "document is authorized") if doc_id in set(authorized_doc_ids) \
        else (ClaimVerdict.contradicted, "document is not in the authorized set")


def verify_table_calc(calc: DeterministicCalc, table, *, rounding: int = 1) -> tuple:
    """Re-run the recorded calculation on the canonical table and confirm the stored result matches. This is a
    genuine check: the arithmetic is recomputed, not trusted."""
    from app.evidence.tables import rounded
    try:
        if calc.operation == "total":
            recomputed = table.total(calc.column)
            return (ClaimVerdict.supported, "total recomputed equal") if recomputed == calc.result else (ClaimVerdict.contradicted, f"recomputed {recomputed} != {calc.result}")
        if calc.operation in ("max", "min"):
            row, val = table.extremum(calc.column, largest=calc.operation == "max")
            ok = [row.label, val] == list(calc.result) or val == calc.result
            return (ClaimVerdict.supported, f"{calc.operation} recomputed equal") if ok else (ClaimVerdict.contradicted, f"recomputed ({row.label},{val}) != {calc.result}")
        if calc.operation == "top_n":
            n = int(calc.inputs.get("n", len(calc.result)))
            ranked = [[r.label, v] for r, v in table.rank(calc.column, n=n)]
            want = [list(x) for x in calc.result]
            return (ClaimVerdict.supported, "top-N recomputed equal") if ranked == want else (ClaimVerdict.contradicted, f"recomputed {ranked} != {want}")
        if calc.operation == "percentage":
            label = calc.inputs.get("label")
            total = calc.inputs.get("of_total")
            for r, v, pct in table.percentages(calc.column, of_total=Decimal(str(total)) if total is not None else None):
                if r.label == label:
                    return (ClaimVerdict.supported, "percentage recomputed equal") if rounded(pct, rounding) == Decimal(str(calc.result)) else (ClaimVerdict.contradicted, f"recomputed {rounded(pct, rounding)} != {calc.result}")
            return ClaimVerdict.unverifiable, f"row {label!r} not in table"
    except Exception as e:  # noqa: BLE001 — a failed recompute is unverifiable, never silently 'supported'
        return ClaimVerdict.unverifiable, f"recompute failed: {e}"
    return ClaimVerdict.unverifiable, f"no deterministic recompute for operation {calc.operation!r}"
