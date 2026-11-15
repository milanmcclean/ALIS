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


# The earlier expectations here were: tables ON injects a "COMPUTED FROM THE SOURCE
# TABLE" instruction block into the prompt; contract OFF delivers the model's wrong ranking unflagged; contract ON
# delivers the wrong ranking flagged. That block leaked into user answers and a flagged wrong ranking was still a
# wrong ranking shown to the user, so both are superseded:
#   tables ON                -> the program computes the ranking; no instruction block exists;
#   tables ON / contract OFF -> the model's wording cannot be checked, so the program-rendered result is delivered;
#   tables ON / contract ON  -> the model's wording is delivered only if it passes the final check; a wrong
#                               ranking is replaced by the program-rendered result.
RIGHT_ORDER = ["Acoustic Treatment & Millwork", "Lighting Control", "Distributed Audio"]


def is_computed(text):
    at = [text.find(x) for x in RIGHT_ORDER]
    return all(a >= 0 for a in at) and at == sorted(at) and "Display and Projection" not in text


# tables ON, contract OFF: computes; the unchecked model wording is not used.
p, res = run({"evidence_tables_enabled": True, "evidence_contract_enabled": False}, WRONG)
check("tables ON / contract OFF: no instruction block in the prompt", "COMPUTED FROM THE SOURCE TABLE" not in p
      and "EXACTLY" not in p)
check("tables ON / contract OFF: the wrong model ranking is NOT delivered; the program-rendered result is",
      is_computed(res.output), res.output[:160])
check("tables ON / contract OFF: the delivered (computed) result is not flagged", res.requires_human_review is False)

# tables ON, contract ON: computes + checks the final text (the wrong ranking is replaced, not merely flagged).
p, res = run({"evidence_tables_enabled": True, "evidence_contract_enabled": True}, WRONG)
check("tables ON / contract ON: the wrong ranking is REPLACED by the program-rendered result (check on)",
      is_computed(res.output) and "deterministic-table check FAILED" in res.provenance.note, res.output[:160])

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
