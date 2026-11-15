"""Plan Review on a controlled corpus: seeded discrepancies are raised where they are, clean controls raise nothing,
kinds the review has no check for are measured as missed and disclosed, every sheet has a coverage record, the
vision read's rejected suggestions are kept as diagnostics and never promoted, and the export says what it is.

Every fixture is synthetic (scripts/fixtures/plan_review/make_plan_sets.py). The vision model is a stand-in:
what the real model raises on real sheets is NOT measured here. Deterministic; no model, no network.
Run: .venv/bin/python scripts/test_plan_review_coverage.py
"""
from __future__ import annotations

import json
import os
import random
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.plan_review import harness  # noqa: E402  (puts the app root on sys.path)
from fixtures.plan_review.make_plan_sets import CASES, UNSUPPORTED_IN_EVERY_SET, build  # noqa: E402

import fitz  # noqa: E402

from schemas.markup import PlanReview  # noqa: E402


def _rects(pdf: Path, page: int, needle: str) -> list:
    with fitz.open(pdf) as d:
        return [fitz.Rect(r) for r in d[page - 1].search_for(needle)]


def _box(loc: dict) -> fitz.Rect:
    return fitz.Rect(loc["x"], loc["y"], loc["x"] + loc["width"], loc["y"] + loc["height"])


def main() -> None:
    check = harness.Checks("test_plan_review_coverage")
    tmp = Path(tempfile.mkdtemp(prefix="plan-coverage-"))
    manifest = build(tmp / "sets")
    cfg = harness.config(tmp / "uploads")
    results: dict = {}
    for n, name in enumerate(manifest):
        sid = f"conv-plan-coverage-{n:02d}"
        if name == "clean":
            harness.ingest(cfg, sid, tmp / "sets" / manifest[name]["file"])  # the real read, so "indexed" is known
        else:
            harness.place(cfg, sid, tmp / "sets" / manifest[name]["file"], state="complete")
        res, pdf = harness.review(cfg, sid, f"job-{name.replace('_', '-')}")
        results[name] = (res.output, pdf, sid)

    print("[seeded discrepancies: raised by the expected check, on the right sheet, at the seeded words]")
    tally: dict = {}
    for name, (opts, seeds) in CASES.items():
        out, pdf, _ = results[name]
        source = tmp / "sets" / manifest[name]["file"]
        truth = {t["page"]: t for t in manifest[name]["sheets"]}
        for seed in [s for s in seeds if s["supported"] and s.get("reported_as") == "limit"]:
            said = [x for x in out["limits"] if "No sheet number could be read" in x and f"position {seed['page']} " in x]
            record = out["sheet_coverage"][seed["page"] - 1]
            tally.setdefault(seed["category"] + " (reported as a limit, not a finding)", []).append(bool(said))
            check(f"{name}: {seed['category']} is reported as a limit naming the sheet's position", bool(said), str(out["limits"]))
            check(f"{name}: the sheet's record says its number is unknown and keeps its page, and it isn't called a finding",
                  record["sheet"] is None and record["page"] == seed["page"] and record["category"] == "unknown" and out["findings"] == [])
        for seed in [s for s in seeds if s["supported"] and s.get("reported_as") != "limit"]:
            hits = [f for f in out["findings"] if seed["check"] in (f.get("checks") or []) and f["page"] == seed["page"]]
            grounded = bool(hits) and (seed["needle"] is None or any(
                _box(f["location"]).intersects(r) for f in hits for r in _rects(source, seed["page"], seed["needle"])))
            sheet_ok = bool(hits) and hits[0]["sheet"] == truth[seed["page"]]["number"]
            tally.setdefault(seed["category"], []).append(bool(hits) and grounded and sheet_ok)
            check(f"{name}: {seed['category']} is raised on page {seed['page']} by {seed['check']}", bool(hits),
                  str([(f["page"], f.get("checks"), f["issue"][:70]) for f in out["findings"]]))
            check(f"{name}: and it points at the seeded words, with the sheet's own number", grounded and sheet_ok,
                  str([(f["sheet"], f["location"]) for f in hits]))
            check(f"{name}: and nothing else is raised", len(out["findings"]) == 1, str([f["issue"][:80] for f in out["findings"]]))
        for seed in [s for s in seeds if not s["supported"]]:
            tally.setdefault(seed["category"], []).append(False if not out["findings"] else None)
            check(f"{name}: {seed['category']} is not detected (no check exists for it), and nothing is invented",
                  out["findings"] == [], str([f["issue"][:80] for f in out["findings"]]))
    tally[UNSUPPORTED_IN_EVERY_SET["category"]] = [False]
    both = results["dimension_conflict"][0]["findings"][0]
    check("a cross-sheet finding names the note it is compared against, on its own sheet",
          bool(both.get("related")) and both["related"][0]["sheet"] == "A100" and both["related"][0]["page"] == 2
          and "25'-0\"" in both["related"][0]["quote"], str(both.get("related")))

    print("[clean controls raise nothing]")
    for name in ("clean", "clean_rotated", "raster_title_block", "raster_title_block_bare", "repeated_callouts", "narrative_estimate"):
        check(f"{name}: no findings", results[name][0]["findings"] == [], str([f["issue"][:80] for f in results[name][0]["findings"]]))
    check("the clean set contains two different side setbacks, differing spot elevations, differing ceiling heights and "
          "differing earthwork totals, and none of them is called a conflict", results["clean"][0]["findings"] == [])
    check("a written document isn't told its pages lack sheet numbers", results["narrative_estimate"][0]["findings"] == [])

    print("[what is not checked is said, not left to be assumed]")
    clean, clean_pdf, clean_sid = results["clean"]
    not_checked = " ".join(clean.get("not_checked") or [])
    for words in ("Schedules read as tables", "Revision", "detail or section", "Earthwork", "Building codes"):
        check(f"not checked, stated: {words}", words in not_checked)
    check("the conversation text says what was checked and what was not, before its limits",
          0 < clean["summary"].find("What was checked:") < clean["summary"].find("Not checked:") < clean["summary"].find("Limits:"),
          clean["summary"][:200])
    check("and still says nothing found isn't a clean bill", "isn't a clean bill" in clean["summary"])

    print("[coverage: one record per sheet; indexed, examined and checked kept apart]")
    cov = clean.get("sheet_coverage") or []
    check("a record for every sheet submitted", len(cov) == 7 and [c["page"] for c in cov] == list(range(1, 8)))
    check("each carries the sheet's number, title, category and how its text was read",
          [(c["sheet"], c["sheet_title"], c["category"], c["extraction_method"]) for c in cov][2:3] == [("A201", "LOWER LEVEL PLAN", "architectural", "text_layer")]
          and cov[6]["category"] == "civil", str([(c["sheet"], c["sheet_title"], c["category"]) for c in cov]))
    check("after a real ingest, indexed is known for every sheet", all(c["indexed"] is True for c in cov) and clean.get("sheets_indexed") == 7)
    check("without the upload's saved read, indexed is 'not known', never assumed",
          all(c["indexed"] is None for c in results["level_conflict"][0]["sheet_coverage"]) and results["level_conflict"][0]["sheets_indexed"] is None)
    a100 = {k["check"]: k for k in cov[1]["checks"]}
    check("a check that had something to examine says how much", a100["level_elevations"]["status"] == "completed"
          and a100["level_elevations"]["examined"] == 2 and a100["labelled_measures"]["examined"] == 1, str(a100.get("level_elevations")))
    check("a check with nothing of its kind on the sheet says that, and is not counted as completed",
          a100["stair_counts"]["status"] == "nothing_to_check" and a100["stair_counts"]["examined"] == 0
          and cov[1]["checks_completed"] + cov[1]["checks_nothing_to_check"] == cov[1]["checks_attempted"] == 11, str(cov[1])[:300])
    check("all examined, all checked, when every check ran", clean["sheets_examined"] == 7 and clean["sheets_checked"] == 7
          and all(c["result"] == "no_findings" for c in cov))

    def down(content, max_tokens):
        raise ConnectionError("model down")
    res, _ = harness.review(cfg, clean_sid, "job-vision-down", ask=down)
    out = res.output
    check("with the vision read failing, sheets are examined but not checked, and the result says so",
          out["sheets_examined"] == 7 and out["sheets_checked"] == 0 and all(c["result"] == "partly_checked" and c["checks_failed"] == 1
                                                                            for c in out["sheet_coverage"]))
    check("and the one-line provenance doesn't claim marks or full checks", "0 fully checked" in res.provenance_summary
          and "nothing was marked" in res.provenance_summary, res.provenance_summary)
    blank = tmp / "blank.pdf"
    d = fitz.open()
    d.new_page(width=2592, height=1728).draw_rect(fitz.Rect(100, 100, 900, 900))
    d.save(blank)
    harness.place(cfg, "conv-plan-coverage-blank", blank, state="complete")
    res, _ = harness.review(cfg, "conv-plan-coverage-blank", "job-blank")
    c = res.output["sheet_coverage"][0]
    check("a sheet with no readable text is 'not examined', its rule checks skipped with the reason",
          c["examined"] is False and c["checked"] is False and c["result"] == "not_examined" and c["checks_skipped"] == 10
          and res.output["sheets_examined"] == 0, str(c)[:300])

    print("[the vision read's rejected suggestions: kept as diagnostics, never promoted]")
    claims = {"ghost": "The gallery door swings into the stair.", "code": "Per IBC 1015.2 the guardrail is too low.",
              "unsure": "The guardrail height conflicts with the ceiling height."}

    def vision(content, max_tokens):
        text = content[0]["text"]
        if text.startswith("You are checking"):
            if "GLASS GUARDRAIL AT 42" not in text or "CEILING HEIGHT 9" not in text:
                return '{"problems": []}'
            return json.dumps({"problems": [
                {"quote": "THESE WORDS ARE NOT ON THE SHEET", "problem": claims["ghost"]},
                {"quote": "32. GLASS GUARDRAIL AT 42\" ABOVE ADJACENT FINISH SURFACE.", "problem": claims["code"]},
                {"quote": "32. GLASS GUARDRAIL AT 42\" ABOVE ADJACENT FINISH SURFACE.", "problem": claims["unsure"]}]})
        return json.dumps({"correct": False, "why": "The two notes describe different things."})
    res, _ = harness.review(cfg, clean_sid, "job-rejected", ask=vision)
    out = res.output
    rejected = out.get("rejected_candidates") or []
    check("three raised, three dropped, none became a finding", out["findings"] == [] and len(rejected) == 3
          and out.get("vision", {}).get("raised") == 3, str(out.get("vision")))
    by = {r["reason"]: r for r in rejected}
    check("each records its page and sheet, the claim, and why it was dropped", set(by) == {"not_on_sheet", "named_a_code", "not_confirmed"}
          and all(r["page"] == 3 and r["sheet"] == "A201" and r["claim"] in claims.values() and len(r["reason_text"]) > 20 for r in rejected),
          str(rejected)[:400])
    check("the second look's own reason is kept", (by.get("not_confirmed") or {}).get("verifier_note") == "The two notes describe different things.")
    check("where the quoted words were found, their place is kept; where they weren't, none is invented",
          (by.get("not_confirmed") or {}).get("location") is not None and (by.get("not_on_sheet") or {}).get("location") is None)
    check("none of it is in the conversation text or the job log", not any(c in out["summary"] for c in claims.values())
          and not any(c in " ".join(res.log) for c in claims.values()))
    check("the conversation text says only that they exist and aren't findings", "they are not findings" in out["summary"])
    check("the sheet's coverage shows the vision read ran and kept nothing",
          {k["check"]: k for k in out["sheet_coverage"][2]["checks"]}["vision_read"]["status"] == "completed" and out["sheet_coverage"][2]["result"] == "no_findings")

    print("[the export says what it is]")
    check("no findings: the export is the report alone", clean.get("export_kind") == "report_only" and clean.get("annotations_added") == 0)
    with fitz.open(clean_pdf) as doc:
        text = "".join(p.get_text() for p in doc)
        check("it holds no drawing sheets and no marks", all(p.rect.width < 1000 for p in doc) and not any(list(p.annots()) for p in doc), str(doc.page_count))
        check("it says nothing was marked and the drawings are unchanged", "No possible issues were raised" in text and "nothing was marked" in text)
        check("it carries the sheet-by-sheet record", "Sheet by sheet" in text and "A201 LOWER LEVEL PLAN" in text and "What was checked" in text)
    res, copy_pdf = harness.review(cfg, clean_sid, "job-clean-copy", include_clean_copy=True)
    with fitz.open(copy_pdf) as doc:
        sheets = [p for p in doc if p.rect.width > 1000]
        check("a clean copy, when asked for, is labelled as unmarked and has no marks",
              res.output["export_kind"] == "report_with_clean_copy" and len(sheets) == 7 and not any(list(p.annots()) for p in doc)
              and "unmarked copies" in doc[0].get_text())
    out, pdf, _ = results["level_conflict"]
    finding = out["findings"][0]
    with fitz.open(pdf) as doc:
        front = doc.page_count - 7
        page = doc[front + finding["sheet_index"]]
        boxes = [a for a in page.annots() if a.type[1] == "Square"]
        notes = " ".join(a.info.get("content", "") for a in page.annots())
        check("with a finding: the export is the annotated plan", out["export_kind"] == "annotated_plan" and out["annotations_added"] == 2)
        check("the finding is boxed where its words are", len(boxes) == 1 and boxes[0].rect.intersects(_box(finding["location"]))
              and any(boxes[0].rect.intersects(r) for r in _rects(pdf, front + 6, "LOWER LEVEL: 457.50' F.F.")))
        check("the sheet says what the mark is, with its sheet and page", "F1 (sheet A401, p.6): This gives the lower level finished floor as 457.50'" in notes, notes[:300])
        other = doc[front + finding["related"][0]["sheet_index"]]
        check("the note it is compared against is labelled on its own sheet", "F1 (compare)" in " ".join(a.info.get("content", "") for a in other.annots()))
        check("no other sheet is marked", sum(1 for i in range(7) if list(doc[front + i].annots())) == 2)
        check("the report in front names the sheet and quotes both sides", "sheet A401" in doc[0].get_text() and "Compared against, on sheet A100" in doc[0].get_text())

    print("[the export keeps the drawings as they are, and doesn't multiply them]")
    heavy = tmp / "heavy.pdf"
    d = fitz.open(tmp / "sets" / "level_conflict.pdf")
    noise = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 700, 700), False)
    noise.set_rect(noise.irect, (255, 255, 255))
    rng = random.Random(7)
    for _ in range(60000):  # an incompressible key-plan image, shared by every sheet as one object
        noise.set_pixel(rng.randrange(700), rng.randrange(700), (rng.randrange(256), rng.randrange(256), rng.randrange(256)))
    xref = d[0].insert_image(fitz.Rect(2400, 300, 2540, 440), pixmap=noise)
    for i in range(1, len(d)):
        d[i].insert_image(fitz.Rect(2400, 300, 2540, 440), xref=xref)
    mark = d[1].add_rect_annot(fitz.Rect(300, 300, 420, 380))
    mark.set_info(content="existing reviewer mark")
    mark.update()
    d.save(heavy, garbage=3, deflate=True)
    d.close()
    harness.place(cfg, "conv-plan-coverage-heavy", heavy, state="complete")
    res, pdf = harness.review(cfg, "conv-plan-coverage-heavy", "job-heavy")
    before, after = heavy.stat().st_size, pdf.stat().st_size
    check(f"an annotated export of a set with shared objects is not a multiple of its input ({before} -> {after} bytes, "
          f"{after / before:.2f}x)", len(res.output["findings"]) == 1 and after <= 1.25 * before)
    with fitz.open(pdf) as doc, fitz.open(heavy) as src:
        front = doc.page_count - 7
        check("the sheet's own annotation is still there", any(a.info.get("content") == "existing reviewer mark" for a in doc[front + 1].annots()))
        clean_sheets = [i for i in range(7) if len(list(doc[front + i].annots())) == len(list(src[i].annots()))]
        check("every sheet the review didn't mark has exactly its original text", len(clean_sheets) == 5
              and all(doc[front + i].get_text() == src[i].get_text() for i in clean_sheets), str(clean_sheets))
        a, b = src[3].get_pixmap(matrix=fitz.Matrix(0.3, 0.3)), doc[front + 3].get_pixmap(matrix=fitz.Matrix(0.3, 0.3))
        check("an unmarked sheet renders exactly as its original", a.samples == b.samples)

    print("[a result saved before these fields existed still loads]")
    old = {"files": ["set.pdf"], "sheets_submitted": 13, "sheets_reviewed": 13, "sheets_skipped": 0, "findings": [],
           "limits": ["x"], "coverage_limitations": ["x"], "precise_location_findings": 0, "sheet_level_findings": 0,
           "completion_state": "complete", "annotated_file": "job-old.pdf", "summary": "Nothing was flagged on 13 sheet(s).",
           "created_at": "2026-11-13T00:36:08.902031Z"}
    loaded = PlanReview.model_validate(old)
    check("an older result validates, and claims nothing it didn't record",
          loaded.sheets_reviewed == 13 and loaded.model_dump().get("export_kind") is None and loaded.model_dump().get("sheet_coverage") == [])

    print("[measured detection on this corpus, by category]")
    for category, hits in sorted(tally.items()):
        got = sum(1 for h in hits if h)
        print(f"  {'detected' if got == len(hits) else 'NOT DETECTED (no check exists)'}  {got}/{len(hits)}  {category}")
    check.finish()


if __name__ == "__main__":
    main()
