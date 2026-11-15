"""The line between what the program tells the model and what a user reads.

Four different things travel through an answer step, and they are kept apart in code:

  1. INTERNAL INSTRUCTIONS   text the program writes to steer the model. Declared with ``internal()``, which
                             records it here. It goes into a prompt and nowhere else.
  2. COMPUTED EVIDENCE       typed values the program worked out from a source table
                             (``app.evidence.calc.ComputedEvidence``). Data, never an instruction.
  3. A REQUESTED CALCULATION what the user asked for (``app.query_scope.CalcRequest``), read from the user's
                             own words. Computed evidence is produced only for one of these.
  4. USER-VISIBLE TEXT       the answer. Either the model's own wording or text the program renders from (2);
                             never a copy of (1).

Because every instruction is declared through ``internal()``, the program knows exactly which strings must not
come back out. ``leaked_internal`` is the final check on an answer: if a run of words from any declared
instruction appears in it, the answer is not delivered (the caller substitutes a verified rendering if it has
one, otherwise ``WITHHELD``). This is a fail-closed gate, not a scrub: nothing is cut out of an answer and
passed along.
"""
from __future__ import annotations

import re
from typing import Iterable, Optional

# How many consecutive words of an instruction must reappear before the answer is treated as carrying it.
# Long enough that ordinary prose never trips it, short enough that a single echoed clause does.
LEAK_WORDS = 6

_REGISTRY: list[str] = []
_SHINGLES: dict[str, str] = {}          # normalized word run -> the instruction it came from
_WORD = re.compile(r"[a-z0-9]+(?:['’][a-z]+)?")

WITHHELD = ("This response was withheld: it repeated internal processing text instead of answering, so it was not "
            "shown. Nothing was answered from it. Flagged for human review - please ask again or rephrase.")


def _words(text: str) -> list[str]:
    return _WORD.findall((text or "").lower().replace("’", "'"))


def internal(text: str) -> str:
    """Declare a piece of prompt text as an internal instruction and return it unchanged."""
    if text and text not in _REGISTRY:
        _REGISTRY.append(text)
        ws = _words(text)
        for i in range(0, max(0, len(ws) - LEAK_WORDS + 1)):
            _SHINGLES.setdefault(" ".join(ws[i:i + LEAK_WORDS]), text)
    return text


# Instruction text that earlier releases put into prompts and that reached users. The code that wrote it is gone,
# so a model can no longer be shown it; it stays declared so that a copy arriving by any other route (a replayed
# or cached draft) still cannot be displayed. This is a backstop behind the removal, not the fix itself.
RETIRED = (
    internal("COMPUTED FROM THE SOURCE TABLE (program-computed; state this EXACTLY, do not recompute):"),
    internal("COMPUTED FROM THE SOURCE TABLE (program-computed; state these EXACTLY, in this order, showing each "
             "division equation as written, and do not recompute, reorder, or add others):"),
    internal("NOTE — the uploaded source table could not be read reliably enough to rank or total it "
             "deterministically"),
    internal("Do NOT state a ranking or a total as authoritative; report that the table's structure is unclear "
             "here and that a person needs to check it."),
)


def declared() -> tuple:
    """Every instruction declared so far (read-only view, for tests and audits)."""
    return tuple(_REGISTRY)


def leaked_internal(answer, *, quoted_by_user: Iterable[str] = ()) -> Optional[str]:
    """The run of instruction words found in ``answer``, or None.

    ``quoted_by_user`` is text the user typed themselves (the question): a run of words the user supplied is
    theirs to see again, so it is not counted as a leak."""
    if not isinstance(answer, str) or not answer.strip() or not _SHINGLES:
        return None
    ws = _words(answer)
    if len(ws) < LEAK_WORDS:
        return None
    user = " ".join(w for q in quoted_by_user for w in _words(q))
    for i in range(0, len(ws) - LEAK_WORDS + 1):
        run = " ".join(ws[i:i + LEAK_WORDS])
        if run in _SHINGLES and run not in user:
            return run
    return None
