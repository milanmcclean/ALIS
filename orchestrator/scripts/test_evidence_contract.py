"""Proof for the evidence contract and claim-level deterministic verification. Verdicts are mechanical: a claim
is supported or contradicted only when the program can check it, and a semantic claim stays unverifiable with
its evidence kept. A table calculation is re-run, not trusted. The answer status is derived from the verdicts.

The budget figures are synthetic. Hand-worked: top 3 by cost are 231,450 / 206,800 / 198,750, and
231,450 / 1,025,350 = 22.57% -> 22.6%."""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.evidence.contract import (  # noqa: E402
    AnswerStatus, Claim, ClaimVerdict, DeterministicCalc, EvidenceContract, EvidenceRef, verify_authorization,
    verify_date, verify_doc_identity, verify_exact_token, verify_number, verify_page_ref, verify_table_calc)
from app.evidence.tables import from_rows  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {detail}"))


# --- single-value verifiers ----------------------------------------------------------------------------------
ev_nums = {Decimal("231450"), Decimal("206800"), Decimal("198750")}
check("exact number present -> supported", verify_number("231,450", ev_nums)[0] == ClaimVerdict.supported)
check("wrong number -> contradicted", verify_number("999,999", ev_nums)[0] == ClaimVerdict.contradicted)
check("no numeric evidence -> unverifiable (never 'supported' by default)",
      verify_number("5", set())[0] == ClaimVerdict.unverifiable)

check("date present verbatim -> supported",
      verify_date("2026-03-14", "issued 2026-03-14 rev C")[0] == ClaimVerdict.supported)
check("date absent -> contradicted", verify_date("2026-03-14", "issued 2026-05-01")[0] == ClaimVerdict.contradicted)

check("equipment id verbatim -> supported",
      verify_exact_token("AMP-8X125", "amplifier AMP-8X125 in rack 2")[0] == ClaimVerdict.supported)
check("equipment id absent -> contradicted",
      verify_exact_token("AMP-8X125", "no amplifier listed")[0] == ClaimVerdict.contradicted)

refs = [EvidenceRef(doc_id="d1", doc_hash="h1", page=3)]
check("page ref present -> supported", verify_page_ref(3, refs)[0] == ClaimVerdict.supported)
check("page ref absent -> contradicted", verify_page_ref(9, refs)[0] == ClaimVerdict.contradicted)

check("doc identity hash match -> supported", verify_doc_identity("h1", {"d1": "h1"})[0] == ClaimVerdict.supported)
check("doc identity mismatch -> contradicted", verify_doc_identity("hX", {"d1": "h1"})[0] == ClaimVerdict.contradicted)

check("authorized doc -> supported", verify_authorization("d1", ["d1", "d2"])[0] == ClaimVerdict.supported)
check("unauthorized doc -> contradicted", verify_authorization("d9", ["d1", "d2"])[0] == ClaimVerdict.contradicted)

# --- a table calculation is re-run, not trusted -------------------------------------------------------------
# Rows are in document order, not rank order; a correct recorded top 3 verifies, a tampered one is caught.
t = from_rows([("Distributed Audio", "$198,750"), ("Acoustic Treatment & Millwork", "$231,450"),
               ("Display and Projection", "$142,600"), ("Lighting Control", "$206,800")],
              source_doc="Kestrelmoor budget.pdf", stated_total=Decimal("1025350"))
good = DeterministicCalc(operation="top_n", column="amount",
                         result=[["Acoustic Treatment & Millwork", Decimal("231450")],
                                 ["Lighting Control", Decimal("206800")],
                                 ["Distributed Audio", Decimal("198750")]],
                         table_id=t.table_id, source_doc=t.source_doc, source_hash=t.source_hash, inputs={"n": 3})
check("table calc: a correct recorded top 3 re-verifies -> supported",
      verify_table_calc(good, t)[0] == ClaimVerdict.supported)
bad = DeterministicCalc(operation="top_n", column="amount",
                        result=[["Display and Projection", Decimal("142600")],
                                ["Acoustic Treatment & Millwork", Decimal("231450")],
                                ["Distributed Audio", Decimal("198750")]],
                        table_id=t.table_id, source_doc=t.source_doc, source_hash=t.source_hash, inputs={"n": 3})
check("table calc: a TAMPERED top 3 is recomputed -> contradicted (not trusted)",
      verify_table_calc(bad, t)[0] == ClaimVerdict.contradicted)
pct = DeterministicCalc(operation="percentage", column="amount", result=Decimal("22.6"),
                        table_id=t.table_id, source_doc=t.source_doc, source_hash=t.source_hash,
                        inputs={"label": "Acoustic Treatment & Millwork", "of_total": "1025350"})
check("table calc: the percentage re-verifies to 22.6%", verify_table_calc(pct, t)[0] == ClaimVerdict.supported)

# --- status derivation --------------------------------------------------------------------------------------
c = EvidenceContract(requested_scope=["Kestrelmoor"], authorized_doc_ids=["d1"], strategy="direct_document",
                     ingestion_status="complete", doc_hashes={"d1": "h1"},
                     claims=[Claim("Acoustic Treatment & Millwork is the top category", "table_calc",
                                   ClaimVerdict.supported),
                             Claim("The design is elegant", "semantic", ClaimVerdict.unverifiable)])
# supported + unverifiable (semantic) with no ambiguity -> partially supported (the semantic claim is not proven)
check("status derivation: a semantic claim alongside a supported one -> partially_supported",
      c.derive_status() == AnswerStatus.partially_supported, c.answer_status)
c2 = EvidenceContract(requested_scope=["x"], authorized_doc_ids=["d1"], strategy="rag", ingestion_status="complete",
                      claims=[Claim("total is $1,025,350", "currency", ClaimVerdict.supported)])
check("status derivation: all-supported, no ambiguity -> supported", c2.derive_status() == AnswerStatus.supported)
c3 = EvidenceContract(requested_scope=["x"], authorized_doc_ids=["d1"], strategy="rag", ingestion_status="complete",
                      claims=[Claim("value is 5", "number", ClaimVerdict.contradicted)])
check("status derivation: a contradicted claim -> requires_human_review",
      c3.derive_status() == AnswerStatus.requires_human_review)
c4 = EvidenceContract(requested_scope=["x"], authorized_doc_ids=["d1"], strategy="rag", ingestion_status="pending",
                      answer_status=AnswerStatus.source_processing)
check("status derivation: a pinned source state (processing) is preserved",
      c4.derive_status() == AnswerStatus.source_processing)

print(f"{'FAIL' if FAILED else 'PASS'}: test_evidence_contract ({len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
