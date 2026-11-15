"""Regression: document_only_request must detect EXPLICIT source restrictions (so the source boundary is
enforced before retrieval and no curated-corpus passages are gathered), while NOT tripping on plain or
comparative requests (which must keep legitimate, separately-attributed organization reference).

Before the fix, document_only_request only matched a narrow set of phrasings; realistic explicit restrictions
such as "based on this document alone", "restrict your answer to this file", "ignore the knowledge base",
"don't consult the corpus", "without referencing other projects", and "using the uploaded document
exclusively" (adverb after the noun) all returned False -> curated KB leaked into an answer the user had
explicitly scoped to the upload. These are the red cases below. No client-specific facts are encoded.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.query_scope import document_only_request  # noqa: E402

# Explicit restrictions -> MUST be True (previously several of these leaked as False).
RESTRICTIVE = [
    "Using only the uploaded ROM, list the systems.",
    "Based on this document alone, what budget is highest?",
    "Answer strictly from the uploaded PDF.",
    "Only using the attached document, summarize the scope.",
    "Do not use other projects or organizational reference documents.",
    "Restrict your answer to this file only.",
    "Per the uploaded document only, how many cameras?",
    "Just from the PDF I uploaded, what's the total?",
    "Ignore the knowledge base; use the uploaded document.",
    "Don't consult the corpus; answer from the upload.",
    "Using the uploaded document exclusively, list devices.",
    "Confine your answer to the uploaded ROM.",
    "Source your answer solely from this PDF.",
    "Without referencing other projects, what does this doc say?",
    "Using only the document, list.",
    "Only the uploaded file should be used.",
    "Exclude the corpus and answer from the uploaded document.",
    "Disregard organizational reference documents.",
]

# Plain / comparative -> MUST stay False (keep legitimate separately-attributed reference; never over-suppress).
NON_RESTRICTIVE = [
    "Summarize the uploaded document.",
    "What systems are in this project?",
    "How many cameras are specified in the document?",
    "Tell me about the uploaded ROM and compare to similar projects.",
    "Using industry standards, review the uploaded document.",
    "What's the largest budget in the document?",
    "What is the only system documented here?",
    "The only file format we accept is PDF.",
    "Limit your answer to three sentences.",
    "Restrict the lighting scope to the great room.",
    "Compare this document to our reference library.",
    "Which is the best document management approach?",
    "Attach the document to the email.",
    "This is the document that describes the whole project.",
]

PASSED: list[str] = []
FAILED: list[str] = []


def check(cond: bool, label: str) -> None:
    (PASSED if cond else FAILED).append(label)


for q in RESTRICTIVE:
    check(document_only_request(q) is True, f"restriction detected: {q!r}")
for q in NON_RESTRICTIVE:
    check(document_only_request(q) is False, f"no over-match: {q!r}")

for label in FAILED:
    print(f"  [FAIL] {label}")
total = len(PASSED) + len(FAILED)
print(f"{'FAIL' if FAILED else 'PASS'}: test_query_scope_restriction ({len(PASSED)}/{total} passed, {len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
