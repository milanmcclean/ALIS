"""Bounded direct-document processing — eligibility + bounded-evidence assembly (off by default).

For a small, complete, text-extractable document, ALIS should be able to answer from the WHOLE document given
directly to the reasoning model, instead of a vector-retrieval workflow — using the existing parsing,
authorization and provenance infrastructure. This module decides eligibility from MEASURED properties (never a
page-count threshold alone) and assembles the complete bounded evidence with page numbers, whole tables,
document identity and hashes preserved. If the chosen strategy can't run, the caller reports the failure
explicitly — it must not silently change evidence scope or substitute unrelated material.

Default-off behind the ``direct_document`` flag; it never bypasses secure upload validation, file-type
handling, isolation, malicious-file safeguards or output review (those stay in the existing pipeline).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class DocumentProps:
    """Measured properties of an exact requested source set (from the parser/metadata, not guessed)."""
    extracted_tokens: int            # estimated token count of the extracted text
    size_bytes: int
    page_count: int
    parsed_page_coverage: float      # fraction of pages whose text/structure was extracted (0..1)
    table_count: int = 0
    image_or_diagram_density: float = 0.0   # fraction of pages that are image/diagram-dominant (0..1)
    # Authorization is a security gate, so it defaults CLOSED: the caller must prove the source is authorized by
    # setting this True. A fail-open default would let a caller that forgets to populate it slip an unauthorized
    # source through evaluate_eligibility.
    authorized: bool = False


@dataclass
class ModelBudget:
    """The reasoning model's token budget and the reservations that must be left for a useful answer."""
    context_tokens: int
    reserved_response: int
    reserved_system: int = 512
    # safety headroom so a token estimate that is a little low doesn't overflow the real context
    headroom_fraction: float = 0.10

    @property
    def available_for_evidence(self) -> int:
        usable = int(self.context_tokens * (1 - self.headroom_fraction))
        return max(0, usable - self.reserved_response - self.reserved_system)


@dataclass
class Eligibility:
    eligible: bool
    reasons: list = field(default_factory=list)      # why not (when ineligible), or confirmations (when eligible)
    evidence_budget_tokens: int = 0


def evaluate_eligibility(props: DocumentProps, budget: ModelBudget, *,
                         min_parsed_coverage: float = 0.98,
                         max_image_density: float = 0.35) -> Eligibility:
    """Decide whether the exact requested source set can be processed directly, from measured properties.

    NOT a page-count threshold: a 2-page scan that didn't OCR, or a 3-page diagram-dense set, is ineligible,
    while a 40-page clean text contract that fits the budget is eligible. All of these must hold:
      - authorized;
      - the extracted text (plus reserved system/response budget and headroom) fits the model context;
      - parsing covered essentially all pages (so "the whole document" really is whole);
      - the set is not image/diagram-dominant (a direct text pass would miss most of it).
    """
    reasons: list[str] = []
    budget_tokens = budget.available_for_evidence
    if not props.authorized:
        reasons.append("source not authorized")
    if props.extracted_tokens > budget_tokens:
        reasons.append(f"extracted text ~{props.extracted_tokens} tok exceeds the evidence budget {budget_tokens} tok")
    if props.parsed_page_coverage < min_parsed_coverage:
        reasons.append(f"parsed page coverage {props.parsed_page_coverage:.0%} < {min_parsed_coverage:.0%} "
                       "(document not fully extractable — direct processing would be incomplete)")
    if props.image_or_diagram_density > max_image_density:
        reasons.append(f"image/diagram density {props.image_or_diagram_density:.0%} > {max_image_density:.0%} "
                       "(a text-only direct pass would miss most of the content)")
    if reasons:
        return Eligibility(eligible=False, reasons=reasons, evidence_budget_tokens=budget_tokens)
    return Eligibility(eligible=True, evidence_budget_tokens=budget_tokens,
                       reasons=[f"fits: ~{props.extracted_tokens}/{budget_tokens} tok, coverage "
                                f"{props.parsed_page_coverage:.0%}, {props.page_count} page(s), {props.table_count} table(s)"])


@dataclass
class DirectEvidence:
    """The complete bounded evidence for direct processing, with identity, pages and whole tables preserved."""
    document_id: str
    content_hash: str
    page_texts: dict          # page_number -> extracted text (complete)
    tables: list = field(default_factory=list)   # CanonicalTable objects (whole logical tables)
    completeness: str = "complete"
    parser_warnings: list = field(default_factory=list)
    provenance_method: str = "direct_document"   # DISTINCT from retrieval provenance

    def citations(self) -> list:
        """Page-specific citations for the whole document."""
        return [{"document_id": self.document_id, "page": p, "method": self.provenance_method,
                 "content_hash": self.content_hash} for p in sorted(self.page_texts)]

    def as_prompt_evidence(self) -> str:
        """The complete document as bounded evidence, page by page, for the reasoning model — original page
        numbers preserved so the model's citations stay page-specific, and the structured tables rendered
        explicitly so a table question is answered from the verified cells rather than the flattened page text."""
        parts = [f"[document {self.document_id} — {self.completeness}, {len(self.page_texts)} page(s), "
                 f"{len(self.tables)} table(s), method={self.provenance_method}]"]
        for p in sorted(self.page_texts):
            parts.append(f"\n--- page {p} ---\n{self.page_texts[p]}")
        for i, t in enumerate(self.tables, 1):
            lines = [f"\n--- table {i} (structured — state these exact values) ---"]
            for r in getattr(t, "rows", []):
                cells = ", ".join(f"{c}={r.cells[c].raw}" for c in getattr(t, "columns", []) if c in r.cells)
                lines.append(f"{r.label}: {cells}" if cells else str(r.label))
            if getattr(t, "stated_total", None) is not None:
                lines.append(f"stated total: {t.stated_total}")
            parts.append("\n".join(lines))
        return "\n".join(parts)


def assemble_direct_evidence(document_id: str, content_hash: str, page_texts: dict, *,
                             tables: Optional[list] = None, parser_warnings: Optional[list] = None) -> DirectEvidence:
    """Preserve the complete extracted content, original page numbers, whole tables, identity and hash. A page
    that failed to extract (empty) marks the set incomplete so the caller does not present a partial document as
    whole."""
    warnings = list(parser_warnings or [])
    empty_pages = [p for p, t in page_texts.items() if not (t or "").strip()]
    completeness = "complete"
    if not page_texts:
        # No pages were extracted at all — an empty evidence set is not a "complete" document.
        completeness = "incomplete"
        warnings.append("no pages were extracted")
    elif empty_pages:
        completeness = "incomplete"
        warnings.append(f"pages with no extracted text: {sorted(empty_pages)}")
    return DirectEvidence(document_id=document_id, content_hash=content_hash, page_texts=dict(page_texts),
                          tables=list(tables or []), completeness=completeness, parser_warnings=warnings)
