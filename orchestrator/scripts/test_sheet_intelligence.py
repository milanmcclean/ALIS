"""Sheet intelligence at ingest: sheet numbers and titles read from the title block, a written document not taken
for drawings, a reason on every flagged sheet, labelled measures paired by position and not repeated, saved
sessions from before these fields still loading, and the layout reading bounded on a pathological page.

Every fixture is synthetic (scripts/fixtures/plan_review/make_plan_sets.py). Deterministic; no model, no network.
Run: .venv/bin/python scripts/test_sheet_intelligence.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.plan_review import harness  # noqa: E402  (puts the app root on sys.path)
from fixtures.plan_review.make_plan_sets import build  # noqa: E402

import fitz  # noqa: E402

from app.uploads import sessions  # noqa: E402


def main() -> None:
    check = harness.Checks("test_sheet_intelligence")
    tmp = Path(tempfile.mkdtemp(prefix="sheet-intel-"))
    manifest = build(tmp / "sets")
    cfg = harness.config(tmp / "uploads")
    out: dict = {}
    for n, name in enumerate(("clean", "clean_rotated", "raster_title_block", "raster_title_block_bare", "missing_sheet_number",
                              "repeated_callouts", "narrative_estimate")):
        out[name] = harness.ingest(cfg, f"conv-sheet-intel-{n:02d}", tmp / "sets" / manifest[name]["file"])

    print("[sheet numbers and titles, against the generator's truth]")
    for name in ("clean", "clean_rotated", "raster_title_block", "missing_sheet_number"):
        rows, truth = out[name]["sheets"], manifest[name]["sheets"]
        numbers = sum(1 for r, t in zip(rows, truth) if (r["sheet_number"] if t["number"] else None) == t["number"]
                      and (t["number"] is not None or r["sheet_number"] == f"p{t['page']}"))
        # The title is found from the number's place in the title block, so a sheet with no readable number has no
        # title read either, even when one is lettered on it. That is a known limit, and it must come out as None.
        titles = sum(1 for r, t in zip(rows, truth) if r["sheet_title"] == (t["title"] if t["number"] else None))
        check(f"{name}: every sheet's number is right, or honestly unknown with its page kept ({numbers}/{len(truth)})",
              numbers == len(truth), str([(r["sheet_number"], t["number"]) for r, t in zip(rows, truth)]))
        check(f"{name}: every sheet's title is right, or honestly unknown ({titles}/{len(truth)})", titles == len(truth),
              str([(r["sheet_title"], t["title"]) for r, t in zip(rows, truth)]))
    rows = out["clean"]["sheets"]
    check("a note pointing at another sheet ('SEE SHEET A401') is not read as this sheet's number",
          rows[2]["sheet_number"] == "A201" and rows[3]["sheet_number"] == "A202", str([r["sheet_number"] for r in rows]))
    check("discipline follows the number that was read", [r["sheet_type"] for r in rows] == ["building"] * 6 + ["civil"],
          str([r["sheet_type"] for r in rows]))
    check("a consultant's block that labels its number SHEET is read too", rows[6]["sheet_number"] == "C1"
          and rows[6]["sheet_title"] == "GRADING EXHIBIT", str(rows[6]))
    check("the project's name and address are nobody's sheet title",
          not any("HARBOR" in (r["sheet_title"] or "").replace(" ", "") or "EXAMPLE LANE" in (r["sheet_title"] or "") for r in rows))
    check("the sheet index of the saved set carries the titles", out["clean"]["document_set"]["sheet_index"].get("A201") == "LOWER LEVEL PLAN",
          str(out["clean"]["document_set"]["sheet_index"]))
    unknown = out["missing_sheet_number"]["sheets"][3]
    check("a sheet with no number says so, and keeps its page", unknown["sheet_number"] == "p4" and unknown.get("identified") is False
          and unknown["page"] == 4, str(unknown))
    raster = out["raster_title_block"]["sheets"][4]
    check("a title block that is pixels, not text, is unknown, not guessed", raster["sheet_number"] == "p5"
          and raster["sheet_title"] is None and raster.get("identified") is False, str(raster))

    print("[a written document is not a drawing set]")
    rows = out["narrative_estimate"]["sheets"]
    check("no page of a written estimate is given a sheet number or title", all(r["sheet_number"] == f"p{r['page']}"
          and r["sheet_title"] is None and r["sheet_type"] == "other" for r in rows), str(rows))
    check("its pages are described as text pages", all(r.get("page_kind") == "text" for r in rows), str([r.get("page_kind") for r in rows]))
    check("the drawing set's sheets are described as drawings", all(r.get("page_kind") == "drawing" for r in out["clean"]["sheets"]))

    print("[flags: a count with a reason per sheet]")
    flagged = out["narrative_estimate"].get("flagged") or {}
    check("the count keeps its meaning: a sheet that gave no structured field",
          out["narrative_estimate"]["document_set"]["extraction_summary"]["values_flagged_unverified"] == 3)
    check("each flagged sheet carries a reason", flagged.get("count") == 3 and len(flagged.get("sheets") or []) == 3
          and all(r.get("flags") and r["flags"][0]["code"] == "no_fields_text_page" and len(r["flags"][0]["message"]) > 40 for r in rows),
          str(flagged)[:300])
    check("the result says what flagged means", "not a problem found" in (flagged.get("meaning") or ""))
    check("the reason is saved with the sheet", all(s.get("flags") for s in out["narrative_estimate"]["document_set"]["sheets"]))
    bare = out["raster_title_block_bare"]
    check("a drawing whose title block can't be read is flagged for that, and only that sheet",
          (bare.get("flagged") or {}).get("by_reason") == {"title_block_not_read": 1}
          and [r["page"] for r in bare["sheets"] if r.get("flags")] == [5], str(bare.get("flagged"))[:300])
    check("a fully read drawing set has nothing flagged", (out["clean"].get("flagged") or {}).get("count") == 0
          and out["clean"]["document_set"]["extraction_summary"]["values_flagged_unverified"] == 0, str(out["clean"].get("flagged"))[:200])
    try:
        from app.agents.tasks.document_ingest import _flag_reasons
        line = _flag_reasons(flagged)
    except ImportError:
        line = ""
    check("the one-line provenance explains the flags", "expected for a written document" in line and "not that a problem was found" in line, line)

    print("[labelled measures: paired by position, one per label and value]")
    def callouts(name, page):
        return out[name]["document_set"]["sheets"][page - 1]["callouts"]
    site = callouts("clean", 2)
    got = {(c.get("label"), c["value"]["value"]) for c in site}
    check("the rear setback gets the dimension placed against it, not the next one in the file",
          ("REAR YARD SETBACK", "25'-0\"") in got and ("REAR YARD SETBACK", "10'-0\"") not in got, str(got))
    check("two side setbacks with different values stay two callouts", {("SIDE YARD SETBACK", "10'-0\""), ("SIDE YARD SETBACK", "5'-0\"")} <= got, str(got))
    check("each has a place on the sheet", all(c["location_on_sheet"] for c in site if c["kind"] == "setback"))
    rep = [c for c in callouts("repeated_callouts", 2) if c["kind"] == "setback"]
    side = [c for c in rep if c.get("label") == "SIDE YARD SETBACK"]
    rear = [c for c in rep if c.get("label") == "REAR YARD SETBACK"]
    check("one label and value at three places is one callout that keeps all three",
          len(side) == 1 and side[0].get("occurrences") == 3 and len(side[0].get("locations") or []) == 3, str(side)[:300])
    check("an overlaid copy at the same place counts once", len(rear) == 1 and rear[0].get("occurrences") == 1
          and rear[0]["value"]["value"] == "25'-0\"", str(rear)[:300])
    check("the same callout on another sheet is still there", ("REAR YARD SETBACK", "25'-0\"") in
          {(c.get("label"), c["value"]["value"]) for c in callouts("repeated_callouts", 3)})

    print("[a session saved before these fields existed still loads]")
    legacy_sid = "conv-sheet-intel-legacy"
    harness.place(cfg, legacy_sid, tmp / "sets" / "clean.pdf", state="complete")
    pv = {"value": "10'-0\"", "provenance": {"source_sheet": "p2", "source_page": 2, "method": "vector", "confidence": 0.8,
                                              "verification": "unverified"}}
    old_sheet = lambda n, calls: {"sheet_number": f"p{n}", "sheet_type": "other", "title_block": {}, "spaces": [],  # noqa: E731
                                  "callouts": [{"kind": "setback", "value": pv, "location_on_sheet": None}] * calls}
    legacy = {"uploads": {harness.UPLOAD_ID: {"unread": [], "document_set": {
        "project_id": harness.UPLOAD_ID, "sheets": [old_sheet(1, 0), old_sheet(2, 3), old_sheet(3, 0)],
        "sheet_index": {"p1": "other", "p2": "other", "p3": "other"}, "extraction_timestamp": "2026-11-12T16:25:00",
        "extraction_summary": {"sheets_parsed": 3, "sheets_via_vision": 0, "values_flagged_unverified": 2}}}}}
    (Path(cfg["paths"]["uploads"]) / legacy_sid / "document_set.json").write_text(json.dumps(legacy))
    docs = sessions.documents(cfg, legacy_sid)
    old = docs["document_set"]
    check("the old set loads, with its saved values untouched", old is not None and len(old.sheets) == 3
          and len(old.sheets[1].callouts) == 3 and old.extraction_summary.values_flagged_unverified == 2)
    reasons = docs.get("flags") or []
    check("its flagged count is explained by the rule it was counted with", [f["page"] for f in reasons] == [1, 3]
          and all(f["code"] == "no_structured_fields" for f in reasons), str(reasons)[:300])

    print("[bounded work on a pathological page]")
    try:
        from app.parser import sheet_layout
    except ImportError:
        sheet_layout = None
    if check("the layout reader exists", sheet_layout is not None):
        doc = fitz.open()
        page = doc.new_page(width=2592, height=1728)
        writer = fitz.TextWriter(page.rect)
        for row in range(300):  # 12,000 pieces of text: lone labels and dimensions crowded together
            for col in range(40):
                writer.append((20 + col * 64, 10 + row * 5.7), "SIDE YARD SETBACK" if (row + col) % 2 else "10'-0\"", fontsize=4)
        writer.write_text(page)
        page.insert_text((2402, 1642), "A901", fontsize=48)
        t = time.perf_counter()
        read = sheet_layout.read_sheet(page)
        over = time.perf_counter() - t
        check(f"a page over the line bound is not read by layout, quickly ({read['lines']} lines, {over:.2f}s)",
              read["lines"] > sheet_layout.MAX_LAYOUT_LINES and read["measures"] == [] and read["number"] is None and over < 10.0)
        check("and the skip is recorded with its reason", any("were not read by position" in x for x in read["limits"]), str(read["limits"]))
        # Just under the line bound: thousands of lone labels, each crowded by dimensions. Count the comparisons.
        lines = sheet_layout.page_lines(page)[:sheet_layout.MAX_LAYOUT_LINES]
        frames = 0
        real_frame = sheet_layout._frame

        def counting(line):
            nonlocal frames
            frames += 1
            return real_frame(line)
        sheet_layout._frame = counting
        try:
            limits: list = []
            t = time.perf_counter()
            measures = sheet_layout.labelled_measures(lines, limits)
            under = time.perf_counter() - t
        finally:
            sheet_layout._frame = real_frame
        check(f"more lone labels than the bound: none is paired, and it says so ({under:.2f}s)",
              measures == [] and any("none of them was paired" in x for x in limits), str(limits))
        few = [l for l in lines if l["text"] != "SIDE YARD SETBACK"][:4000] + [l for l in lines if l["text"] == "SIDE YARD SETBACK"][:300]
        frames = 0
        sheet_layout._frame = counting
        try:
            t = time.perf_counter()
            sheet_layout.labelled_measures(few, [])
            under = time.perf_counter() - t
        finally:
            sheet_layout._frame = real_frame
        bound = len(few) + 300 * (sheet_layout.MAX_NEAR_VALUES + 80) * 2
        check(f"300 labels among 4,000 dimensions: work stays near-linear ({frames} position reads, bound {bound}, "
              f"all-pairs would be {300 * 4000}; {under:.2f}s)", frames <= bound and under < 5.0)
        doc.close()
        from app.parser import extract
        hostile = "SHEET A1 " + "see sheet A12 and sheet B34 or " * 60000  # one 1.8 MB line, 120,000 label-shaped matches
        said: list = []
        t = time.perf_counter()
        tb, _ = extract._extract_title_block(hostile, 1, limits=said)
        took = time.perf_counter() - t
        check(f"one huge line of sheet-label lookalikes is read in bounded time ({took:.2f}s), and its real label still wins",
              took < 5.0 and tb.sheet_number is not None and tb.sheet_number.value == "A1", str(tb.sheet_number))
        check("the cut-off is recorded", any("first 400000" in x.replace(",", "").replace("_", "") for x in said), str(said))
        said = []
        t = time.perf_counter()
        tb, _ = extract._extract_title_block("see sheet A12 and sheet B34 or " * 5000, 1, limits=said)
        took = time.perf_counter() - t
        check(f"thousands of references and no real label: no number is taken, the cap is recorded ({took:.2f}s)",
              took < 5.0 and tb.sheet_number is None and any("were not weighed" in x for x in said), str(said))
        row_limits = out["clean"]["sheets"][0].get("limitations")
        check("an ordinary sheet records no layout limitation", row_limits == [], str(row_limits))
    check.finish()


if __name__ == "__main__":
    main()
