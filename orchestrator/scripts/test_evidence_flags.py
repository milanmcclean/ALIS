"""Proof that each evidence flag has its own isolated effect on the Executor path, with no all-or-nothing
coupling: tables alone compute without verifying, the contract alone has nothing to verify, both together
compute and verify, and neither leaves the step unchanged. The page is the synthetic fixture in
evidence_budget_fixture.py."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.agents.core.executor import Executor  # noqa: E402
from app.agents.tasks.base import NOT_FOUND_MARKER  # noqa: E402
from app.evidence.config import flag  # noqa: E402
from evidence_budget_fixture import payload  # noqa: E402
from training.rag.retrieval import QdrantRetriever  # noqa: E402

PASSAGE = QdrantRetriever(store=None, embed_fn=lambda xs: [0.0])._passage(payload(), 0.9)
TASK = "Rank the top 3 high-end budget categories by cost."
# Largest category right, then two smaller ones; the computed top 3 is Acoustic Treatment & Millwork,
# Lighting Control, Distributed Audio.
WRONG = "Top 3: 1. Acoustic Treatment & Millwork; 2. Display and Projection; 3. Automated Shades."

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {detail}"))


class LLM:
    def __init__(self, answer):
        self.answer = answer
        self.prompt = None

    def complete_meta(self, prompt, **kw):
        self.prompt = prompt
        return SimpleNamespace(text=self.answer, truncated=False, empty=False)


def run(flags, answer):
    llm = LLM(answer)
    res = Executor(flags, llm=llm).run(TASK, {"passages": [PASSAGE], "not_found_marker": NOT_FOUND_MARKER})
    return llm.prompt or "", res


# tables ON, contract OFF: computes + injects, but does NOT verify (a wrong answer is not flagged by this engine).
p, res = run({"evidence_tables_enabled": True, "evidence_contract_enabled": False}, WRONG)
check("tables ON / contract OFF: the computed block is injected", "COMPUTED FROM THE SOURCE TABLE" in p)
check("tables ON / contract OFF: the wrong answer is NOT flagged (verification is off)",
      res.requires_human_review is False)

# tables ON, contract ON: computes + injects + verifies (the wrong answer is flagged).
p, res = run({"evidence_tables_enabled": True, "evidence_contract_enabled": True}, WRONG)
check("tables ON / contract ON: the wrong answer IS flagged (verification on)", res.requires_human_review is True)

# tables OFF, contract ON: nothing injected, nothing verified (the contract alone is a no-op here).
p, res = run({"evidence_tables_enabled": False, "evidence_contract_enabled": True}, WRONG)
check("tables OFF / contract ON: NO computed block (no table computation to verify)",
      "COMPUTED FROM THE SOURCE TABLE" not in p)
check("tables OFF / contract ON: the wrong answer is NOT flagged (no computation)", res.requires_human_review is False)

# both OFF: the step runs exactly as without these components.
p, res = run({}, WRONG)
check("both OFF: no computed block and no flag (baseline behaviour)",
      "COMPUTED" not in p and res.requires_human_review is False)

# The lexical flag (retrieval) is independent of the table flags (reasoning); it is exercised in
# test_lexical_invalidation.py.
check("flags resolve independently from cfg",
      flag({"evidence_tables_enabled": True}, "deterministic_tables")
      and not flag({"evidence_tables_enabled": True}, "lexical_mutation_aware"))

print(f"{'FAIL' if FAILED else 'PASS'}: test_evidence_flags ({len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
