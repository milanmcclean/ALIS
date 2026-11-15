"""A ceiling, plate, sill or rail height is not the building's height.

The building_height callout pattern used to match the bare word "height" wherever it appeared, so
"CEILING HEIGHT 9'-0"" was recorded as a building height. Deterministic; synthetic text only.
Run: .venv/bin/python scripts/test_height_callouts.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, os.environ.get("ALIS_TEST_APP_ROOT") or str(Path(__file__).resolve().parents[1]))

from app.parser.extract import _extract_callouts  # noqa: E402

FAILED = []


def heights(text: str) -> list:
    return [c.value.value for c in _extract_callouts(text, None, "A1", 1) if c.kind.value == "building_height"]


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'}  {label}" + ("" if ok else f": {detail}"))
    if not ok:
        FAILED.append(label)


NOT_BUILDING = ["CEILING HEIGHT 9'-0\"", "PLATE HEIGHT: 10'-1\"", "SILL HEIGHT 3'-0\"", "GUARDRAIL HEIGHT 42\"",
                "CLEAR HEIGHT 7'-6\"", "MAX CEILING HEIGHT 12'-0\"", "COUNTER HEIGHT - 36\"", "FENCE HEIGHT 6'-0\"",
                "MOUNTING HEIGHT 48\"", "A.F.F. HEIGHT 34\""]
BUILDING = [("Building height: 28", "28"), ("MAX BUILDING HEIGHT: 28'-0\"", "28'-0\""), ("MAXIMUM HEIGHT 30 FT", "30 FT"),
            ("OVERALL HEIGHT - 32'-6\"", "32'-6\""), ("Height: 35 feet", "35 feet"), ("MAX. HEIGHT: 33'-0\"", "33'-0\""),
            ("PROPOSED BUILDING HEIGHT 27'-4\"", "27'-4\""), ("Lot coverage: 38%\nHeight: 24", "24")]
for text in NOT_BUILDING:
    check(f"not a building height: {text}", heights(text) == [], str(heights(text)))
for text, value in BUILDING:
    check(f"a building height: {text!r}", heights(text) == [value], str(heights(text)))
check("both on one sheet: only the building's is kept", heights("CEILING HEIGHT 9'-0\"\nBUILDING HEIGHT: 28'-0\"\nPLATE HEIGHT 10'-0\"") == ["28'-0\""])
total = len(NOT_BUILDING) + len(BUILDING) + 1
print(f"=== test_height_callouts: {'PASS' if not FAILED else 'FAIL'} ({total - len(FAILED)}/{total} passed, {len(FAILED)} failed) ===")
sys.exit(1 if FAILED else 0)
