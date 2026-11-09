"""Task 4 proof: the vision path captures room area_sqft instead of dropping it.

Three layers, all runnable now without a model:
  1. _parse_area_sqft — pure function over realistic vision `area_sqft` values ('137 SF', etc.).
  2. Qwen3VLVisionFallback._parse — real model-shaped JSON -> spaces carry (name, area, conf).
  3. _apply_vision — a resolved VisionResult maps area onto Space.area_sqft, and an unreadable
     area stays ABSENT (never fabricated).

The live vision-path test (a real Qwen3-VL read) is deferred to post-ingest. Exit 0 = pass.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.parser.extract import _apply_vision
from app.parser.vision import Qwen3VLVisionFallback, VisionResult, _parse_area_sqft, BlindPage
from schemas.document import Sheet, SheetType

results: dict[str, bool] = {}


def check(name: str, cond: bool, detail: str = "") -> None:
    results[name] = bool(cond)
    if not cond:
        print(f"  FAIL [{name}] {detail}")


def test_parse_area_sqft():
    # (input, expected) — realistic strings a document-vision model emits for area_sqft.
    cases = [
        ("137 SF", 137.0),
        ("137 sf", 137.0),
        ("1,370 sq ft", 1370.0),
        ("137.5 SF", 137.5),
        ("240 S.F.", 240.0),
        ("  86 SQFT ", 86.0),
        (137, 137.0),
        (137.5, 137.5),
        ("137", 137.0),
        # unreadable / absent -> None (never fabricated)
        ("", None),
        ("N/A", None),
        ("—", None),
        (None, None),
        (0, None),
        ("0 SF", None),
        (-5, None),
        (True, None),          # a bool is not an area
        ("approx.", None),
    ]
    for i, (val, exp) in enumerate(cases):
        got = _parse_area_sqft(val)
        check(f"parse[{i}]:{val!r}", got == exp, f"got {got!r}, expected {exp!r}")


def test_parse_carries_area_through_visionresult():
    # a real model-shaped JSON payload (the documented {name, area_sqft} space shape)
    raw = (
        '{"title_block": {"sheet_number": "A2.1"}, '
        '"spaces": [{"name": "Home Theater", "area_sqft": "240 SF"}, '
        '           {"name": "Mechanical", "area_sqft": 86}, '
        '           {"name": "Hall", "area_sqft": "unreadable"}], '
        '"callouts": []}'
    )
    res = Qwen3VLVisionFallback._parse(raw, BlindPage(page_number=1))
    check("parse.resolved", res.resolved is True)
    check("parse.three_spaces", len(res.spaces) == 3, str(res.spaces))
    # each entry is now a 3-tuple (name, area_or_None, conf)
    by_name = {t[0]: t for t in res.spaces}
    check("parse.theater_area", by_name["Home Theater"][1] == 240.0, str(by_name.get("Home Theater")))
    check("parse.mech_area", by_name["Mechanical"][1] == 86.0, str(by_name.get("Mechanical")))
    check("parse.hall_absent", by_name["Hall"][1] is None, str(by_name.get("Hall")))  # unreadable stays absent
    check("parse.tuple_arity", all(len(t) == 3 for t in res.spaces))


def test_apply_vision_sets_area_and_keeps_absent_absent():
    sheet = Sheet(sheet_number="p1", sheet_type=SheetType.other, raw_text=None)
    res = VisionResult(
        resolved=True,
        spaces=[("Home Theater", 240.0, 0.75), ("Hall", None, 0.75)],
    )
    _apply_vision(sheet, res, page_no=1)
    check("apply.two_spaces", len(sheet.spaces) == 2)
    theater = next(s for s in sheet.spaces if s.name.value == "Home Theater")
    hall = next(s for s in sheet.spaces if s.name.value == "Hall")
    # area captured with provenance
    check("apply.theater_area_present", theater.area_sqft is not None)
    check("apply.theater_area_value", theater.area_sqft and theater.area_sqft.value == 240.0,
          str(getattr(theater.area_sqft, "value", None)))
    check("apply.theater_area_method",
          theater.area_sqft and theater.area_sqft.provenance.method.value == "vision",
          str(getattr(theater.area_sqft, "provenance", None)))
    # GUARDRAIL: an unreadable area is ABSENT, never a fabricated 0
    check("apply.hall_area_absent", hall.area_sqft is None, str(getattr(hall, "area_sqft", "?")))


if __name__ == "__main__":
    test_parse_area_sqft()
    test_parse_carries_area_through_visionresult()
    test_apply_vision_sets_area_and_keeps_absent_absent()
    ok = sum(results.values())
    n = len(results)
    print(f"\n{'✅' if ok == n else '❌'} {ok}/{n} checks passed")
    for k, v in results.items():
        print(f"   {'•' if v else '✗'} {k}")
    sys.exit(0 if ok == n else 1)
