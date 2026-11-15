"""Proof for the deterministic-table safeguards: the engine REFUSES a document-wide calculation when the table is
not reliable enough to compute over, the contract reports it as unsupported, and the Executor flags the result,
while a valid complete two-column table still computes (no over-refusal). The complete table is the synthetic
fixture in evidence_budget_fixture.py; its hand-worked High-column top 3 is 231,450 / 206,800 / 198,750."""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.agents.core.executor import Executor  # noqa: E402
from app.agents.tasks.base import NOT_FOUND_MARKER  # noqa: E402
from app.evidence.contract import (  # noqa: E402
    AnswerStatus, Claim, ClaimVerdict, DeterministicCalc, EvidenceContract, verify_table_calc)
from app.evidence.integrate import deterministic_augment  # noqa: E402
from app.evidence.tables import TableIncomplete, from_rows, parse_columnar_budget  # noqa: E402
from evidence_budget_fixture import PAGE, PAGE_TEXT  # noqa: E402
from training.rag.retrieval import QdrantRetriever  # noqa: E402

FLAGS = {"evidence_tables_enabled": True, "evidence_contract_enabled": True}
TASK = "Rank the top 3 categories by cost."

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {detail}"))


def passages(text, page=PAGE):
    # source_chunk=0: a real session passage always carries its chunk position; without it the engine cannot
    # tell whether the whole page is in hand and (correctly) refuses.
    prov = SimpleNamespace(source_scope="session", source_page=page, source_chunk=0, source_filename="x.pdf",
                           source_relpath="x.pdf", note=f"uploaded-document: x.pdf p.{page}")
    return [SimpleNamespace(value=SimpleNamespace(value=text, provenance=prov))]


def refused(text):
    aug = deterministic_augment(FLAGS, TASK, passages(text))
    return aug is not None and aug.refused, (aug.reason if aug else "no augment")


# 1. Incomplete coverage (a currency list the caller marked incomplete) -> the engine's rank refuses.
part = from_rows([("A", "$100"), ("B", "$200")], source_doc="x", complete=False)
try:
    part.rank("amount", n=1)
    check("incomplete coverage -> the engine REFUSES (TableIncomplete)", False, "ranked anyway")
except TableIncomplete:
    check("incomplete coverage -> the engine REFUSES (TableIncomplete)", True)

# 2. Ambiguous columns: two numbers per row and NO Low/High headers, so the value column can't be told apart.
amb = "Budget\nAlpha 100 900\nBravo 200 800\nCharlie 300 700\n"
ok, why = refused(amb)
check("ambiguous columns (no Low/High headers) -> the integration REFUSES, does not guess", ok, why)

# 3. Uncertain row association: every label group carries one number (no Low column) -> marked incomplete.
uncertain = "High\nAlpha 100\nBravo 200\nCharlie 300\nDelta 400\n"
t = parse_columnar_budget(uncertain, source_doc="x")
check("uncertain row association -> the table is marked incomplete", not t.complete,
      f"complete={t.complete} rows={len(t.rows)}")

# 4. A calculation over an incomplete table is unverifiable, never silently 'supported'.
inc = from_rows([("A", "$100"), ("B", "$200")], source_doc="x", complete=False)
v, note = verify_table_calc(DeterministicCalc("top_n", "amount", [["B", Decimal("200")]], inc.table_id, "x",
                                              inc.source_hash, {"n": 1}), inc)
check("contract: a calc over an incomplete table is UNVERIFIABLE (not silently supported)",
      v == ClaimVerdict.unverifiable, note)

# The contract reports the ranking as unsupported rather than silently approving it.
c = EvidenceContract(requested_scope=["x"], authorized_doc_ids=["d"], strategy="rag", ingestion_status="incomplete",
                     claims=[Claim("ranking", "table_calc", ClaimVerdict.unverifiable)])
check("contract: an unverifiable ranking derives to requires_human_review (not supported)",
      c.derive_status() == AnswerStatus.requires_human_review)


# 5. Executor end to end: an ambiguous table -> refusal -> requires_human_review, and the model is told not to
# assert a ranking.
class LLM:
    def __init__(self):
        self.prompt = None

    def complete_meta(self, prompt, **kw):
        self.prompt = prompt
        return SimpleNamespace(text="Top 3: Alpha, Bravo, Charlie.", truncated=False, empty=False)


amb_pass = QdrantRetriever(store=None, embed_fn=lambda xs: [0.0])._passage(
    {"text": amb, "source_scope": "session", "source_page": PAGE, "source": "x.pdf", "source_filename": "x.pdf",
     "chunk_index": 0}, 0.9)
llm = LLM()
res = Executor(FLAGS, llm=llm).run(TASK, {"passages": [amb_pass], "not_found_marker": NOT_FOUND_MARKER})
check("Executor: an ambiguous table -> the result is flagged requires_human_review (unsupported, not approved)",
      res.requires_human_review is True and "REFUSED" in res.provenance.note, res.provenance.note[:80])
# The refusal used to be a note in the prompt asking the model not to assert a
# ranking - which the model could ignore, and its answer was delivered anyway. Now the model is not asked at all
# and the user reads the program's own refusal.
check("Executor: the model is NOT asked for a ranking over an ambiguous table", llm.prompt is None)
check("Executor: the user-visible answer is the program's refusal, not the model's ranking",
      "has not produced this ranking" in res.output and "human review" in res.output
      and "Alpha, Bravo, Charlie" not in res.output, res.output[:120])

# 6. No over-refusal: a complete two-column page with Low/High headers still COMPUTES the top 3.
aug_ok = deterministic_augment(FLAGS, TASK, passages(PAGE_TEXT))
check("no over-refusal: a complete two-column page (headers present) still COMPUTES the top 3",
      aug_ok is not None and not aug_ok.refused and "231,450" in aug_ok.answer and "206,800" in aug_ok.answer
      and "198,750" in aug_ok.answer, aug_ok.reason if aug_ok else "no augment")

print(f"{'FAIL' if FAILED else 'PASS'}: test_evidence_safeguards ({len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
