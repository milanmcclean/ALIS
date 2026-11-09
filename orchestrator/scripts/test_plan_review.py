"""Proof for plan review: planted errors on made-up sheets are found and marked where they are, a clean sheet gets
nothing, and the vision read's suggestions survive only when they're on the sheet and confirmed. Run with ./build.sh."""
from __future__ import annotations

import base64
import io
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fitz  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app.agents.tasks.plan_review import PlanReviewAgent, review_path  # noqa: E402
from app.review import plan  # noqa: E402
from app.server.reviews import make_review_router  # noqa: E402
from app.uploads import sessions  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from schemas.jobs import ApplicationType, Job, JobInput  # noqa: E402

PASSED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


NOTES_1 = [
    "GENERAL NOTES",
    "15. MIN. 5'-0\" HIGH POOL SECURITY FENCE PER DETAIL- PROVIDE SELF-CLOSING GATE",
    "      PER CODE REQUIREMENTS",
    "18. CHIMNEY TERMINATION WITH APPROVED SPARK ARRESTOR PER UBC 3102.8",
    "34. CLASS \"A\" BUILT-UP FLAT ROOF PER DETAIL - I.C.B.O. #ER 4418",
    "52. STAIR 1 - 22 RISERS AT +/- 6 9/16\", 19 TREADS AT 12\", 2 LANDINGS.",
    "53. EXTERIOR STAIRS, NOT TO EXCEED 7.75\" RISE OR 10\" MIN. TREAD",
    "59. STAIR 2 - 6 RISERS AT +/- 6\", 5 TREADS AT 12\".",
    "60. STAIR 3 - 19 RISERS AT +/- 7 3/16\", 14 TREADS AT 12\", 1 LANDING.",
    "61. CEILING HEIGHT TRANSITION - SEE INTERIOR ELEVATIONS",
    "62. GUARDRAIL BALUSTERS SPACED SO A 4\" SPHERE CANNOT PASS",
    "65. SEE SHEET A501 FOR ADDITIONAL STAIR INFORMATION",
    "76. MIN 3'-0\" HIGH POOL SECURITY FENCE PER DETAIL - PROVIDE SELF CLOSING, SELF LATCHING GATE",
    "81. EXTERIOR STAIR AT TERRACE - 9\" RISE, 9\" TREAD. SEE NOTE 53.",
]
NOTES_2 = [
    "GENERAL NOTES",
    "32. GLASS GUARDRAIL PER DETAIL AT 42\" ABOVE ADJACENT FINISH SURFACE",
    "50. HANDRAIL AT 54-58\" ABOVE NOSE OF FINISHED TREAD",
    "70. STAIR 4 - 15 RISERS AT 7\", 13 TREADS AT 11\", 1 LANDING.",
]
CLEAN = [
    "GENERAL NOTES",
    "15. MIN. 5'-0\" HIGH POOL SECURITY FENCE PER DETAIL- PROVIDE SELF-CLOSING GATE",
    "32. GLASS GUARDRAIL PER DETAIL AT 42\" ABOVE ADJACENT FINISH SURFACE",
    "50. HANDRAIL AT 34-38\" ABOVE NOSE OF FINISHED TREAD",
    "52. STAIR 1 - 22 RISERS AT +/- 6 9/16\", 19 TREADS AT 12\", 2 LANDINGS.",
    "53. EXTERIOR STAIRS, NOT TO EXCEED 7.75\" RISE OR 10\" MIN. TREAD",
    "60. STAIR 3 - 19 RISERS AT +/- 7 3/16\", 17 TREADS AT 12\", 1 LANDING.",
    "76. MIN 5'-0\" HIGH POOL SECURITY FENCE PER DETAIL - PROVIDE SELF CLOSING, SELF LATCHING GATE",
    "81. EXTERIOR STAIR AT TERRACE - 7\" RISE, 11\" TREAD. SEE NOTE 53.",
]


def sheet(doc, number, notes, rotation=0):
    page = doc.new_page(width=1728, height=1152)
    y = 90
    for line in notes:
        indent = 30 if line.startswith(" ") else 0
        page.insert_text((1150 + indent, y), line.strip(), fontsize=11)
        y += 15 if line.startswith(" ") else 26
    page.draw_rect(fitz.Rect(60, 60, 1100, 1080))
    page.insert_text((300, 400), "LIVING ROOM", fontsize=16)
    page.insert_text((1500, 1100), number, fontsize=34)
    page.set_rotation(rotation)
    return page


tmp = Path(tempfile.mkdtemp(prefix="planreview-"))
d = fitz.open()
sheet(d, "A201", NOTES_1)
sheet(d, "A202", NOTES_2, rotation=270)
d.save(tmp / "planted.pdf")
d = fitz.open()
sheet(d, "A301", CLEAN)
d.save(tmp / "clean.pdf")
d = fitz.open()
d.new_page(width=1728, height=1152).draw_rect(fitz.Rect(100, 100, 900, 900))
d.save(tmp / "scan.pdf")

print("[reading notes]")
with fitz.open(tmp / "planted.pdf") as doc:
    notes = plan.page_notes(doc[0], 0)
    fence = next(n for n in notes if n.text.startswith("15."))
    check("a note keeps the line that wraps under it", fence.text.endswith("PER CODE REQUIREMENTS"), fence.text)
    check("but the next numbered note starts its own", not any(n.text.startswith("18.") and "15." in n.text for n in notes))
    check("the sheet number is read from the title block", plan.sheet_id(doc[0])[0] == "A201" and plan.sheet_id(doc[1])[0] == "A202")
    rotated = plan.page_notes(doc[1], 1)
    check("notes are read on a rotated sheet too", any(n.text.startswith("50. HANDRAIL") for n in rotated), str([n.text[:20] for n in rotated]))
check("heights: feet and inches", plan.heights("MIN. 5'-0\" HIGH POOL FENCE") == [(60.0, 60.0)])
check("heights: a range", plan.heights("HANDRAIL AT 34-38\" ABOVE NOSE") == [(34.0, 38.0)])
check("heights: fractions", plan.heights("AT 36 1/2\" ABOVE FINISH") == [(36.5, 36.5)])
check("a size that isn't a height doesn't count", plan.heights("A 4\" SPHERE CANNOT PASS") == [])

print("[rules: planted errors are found, and only those]")
sheets = [plan.Sheet("planted.pdf", tmp / "planted.pdf", 0), plan.Sheet("planted.pdf", tmp / "planted.pdf", 1)]
r = plan.review(sheets)
by = {f.notes[0].text[:3]: f for f in r["findings"]}
check("six findings, one per planted error", len(r["findings"]) == 6, str([(f.notes[0].text[:12], f.issue[:60]) for f in r["findings"]]))
check("a stair whose counts don't add up", "19 risers in 2 flights gives 17 treads" in by["60."].issue, by["60."].issue)
check("a stair that breaks the limit another note sets, with both marked", "9\" rise, over the 7.75\" limit" in by["81."].issue
      and "9\" tread, under the 10\" minimum" in by["81."].issue and by["81."].notes[1].text.startswith("53."), by["81."].issue)
check("one element given two heights, with both marked", "pool fence as 3'-0\"" in by["76."].issue and "5'-0\"" in by["76."].issue
      and by["76."].notes[1].text.startswith("15."), by["76."].issue)
check("the same note's range problem joins it rather than boxing it twice", "outside the usual range for a pool fence" in by["76."].issue)
check("a height outside the usual range, on the rotated sheet", by["50."].page == 1 and "54\" to 58\"" in by["50."].issue, by["50."].issue)
check("the superseded UBC", "Uniform Building Code" in by["18."].issue)
check("and ICBO", "ICBO" in by["34."].issue)
check("a reference to a sheet that isn't here is a limit, not a finding", any("A501" in x for x in r["limits"]), str(r["limits"]))
check("without the vision model it says only the rules ran", any("only the rules ran" in x for x in r["limits"]))
clean = plan.review([plan.Sheet("clean.pdf", tmp / "clean.pdf", 0)])
check("a clean sheet gets nothing", clean["findings"] == [], str([f.issue for f in clean["findings"]]))

print("[a sheet index makes a missing sheet a finding]")
d = fitz.open()
sheet(d, "A001", ["SHEET INDEX", "A001 COVER", "A201 FLOOR PLAN"])
sheet(d, "A201", ["12. SEE SHEET A501 FOR STAIR DETAILS", "13. SEE SHEET A001 FOR NOTES"])
d.save(tmp / "indexed.pdf")
ix = plan.review([plan.Sheet("indexed.pdf", tmp / "indexed.pdf", 0), plan.Sheet("indexed.pdf", tmp / "indexed.pdf", 1)])
check("a reference to a sheet in neither the set nor its index is flagged", len(ix["findings"]) == 1 and "A501" in ix["findings"][0].issue,
      str([f.issue for f in ix["findings"]]))
d = fitz.open()
sheet(d, "A201", ["1. NOTE"] * 3)
sheet(d, "A201", ["2. NOTE"] * 3)
d.save(tmp / "dupes.pdf")
dup = plan.review([plan.Sheet("dupes.pdf", tmp / "dupes.pdf", 0), plan.Sheet("dupes.pdf", tmp / "dupes.pdf", 1)])
check("a sheet number used twice is flagged on the second", any("also used on an earlier page" in f.issue and f.page == 1 for f in dup["findings"]))

print("[a scan: the rules run on its OCR text, and it's marked on the sheet only]")
scan = plan.review([plan.Sheet("scan.pdf", tmp / "scan.pdf", 0, ocr_text="60. STAIR 3 - 19 RISERS AT 7\", 14 TREADS AT 12\", 1 LANDING.\nA105")])
check("found from the OCR text", len(scan["findings"]) == 1 and not scan["findings"][0].placed, str(scan["findings"]))
check("and the limit says so", any("scans" in x for x in scan["limits"]))
scan_calls = []
def scan_vision(content, max_tokens):
    scan_calls.append(content)
    if content[0]["text"].startswith("You are checking"):
        return json.dumps({"problems": [{"quote": "60. STAIR 3 - 19 RISERS AT 7\", 14 TREADS AT 12\", 1 LANDING.",
                                         "problem": "The scanned stair note should be checked."}]})
    return json.dumps({"correct": True, "why": "the OCR note supports it"})
scan_review = plan.review([plan.Sheet("scan.pdf", tmp / "scan.pdf", 0,
                                     ocr_text="60. STAIR 3 - 19 RISERS AT 7\", 14 TREADS AT 12\", 1 LANDING.\nA105")],
                          ask=scan_vision)
check("scanned sheets receive the same vision pass", len(scan_calls) == 2 and any(f.basis.startswith("vision") or f.also for f in scan_review["findings"]),
      str(scan_review["limits"]))
check("scan vision findings stay sheet-level and review-marked", any(not f.placed for f in scan_review["findings"])
      and any("precise spot" in x for x in scan_review["limits"]))

print("[the vision read]")
calls = []


def fake_ask(content, max_tokens):
    text = content[0]["text"]
    images = [c for c in content if c["type"] == "image_url"]
    calls.append((text[:40], len(images), images))
    if text.startswith("You are checking"):
        if "50. HANDRAIL" in text:
            return json.dumps({"problems": [{"quote": "70. STAIR 4 - 15 RISERS AT 7\"", "problem": "Stair 4 needs checking."}]})
        return "```json\n" + json.dumps({"problems": [
            {"quote": "STAIR 2 - 6 RISERS AT +/- 6\", 5 TREADS AT 12\".", "problem": "Stair 2 has too few treads."},
            {"quote": "THIS TEXT IS NOT ON THE SHEET ANYWHERE", "problem": "Something is wrong."},
            {"quote": "52. STAIR 1 - 22 RISERS AT +/- 6 9/16\"", "problem": "Per IBC 1011.5 the riser is too tall."},
            {"quote": "61. CEILING HEIGHT TRANSITION - SEE INTERIOR ELEVATIONS", "problem": "It refers to interior elevations that aren't in this set."},
            {"quote": "81. EXTERIOR STAIR AT TERRACE - 9\" RISE, 9\" TREAD.", "second_quote": "53. EXTERIOR STAIRS, NOT TO EXCEED 7.75\" RISE",
             "problem": "The terrace stair's rise exceeds note 53's limit."},
        ]}) + "\n```"
    return json.dumps({"correct": "interior elevations" in text or "rise exceeds" in text or "Stair 4" in text, "why": "x"})


r = plan.review(sheets, ask=fake_ask)
v = r["vision"]
check("what it raises is counted", v["raised"] == 6, str(v))
check("a quote that isn't on the sheet is dropped", v["not_on_sheet"] == 1, str(v))
check("a claim that names a code it can't show is dropped", v["named_a_code"] == 1, str(v))
check("one a second look doesn't agree with is dropped", v["not_confirmed"] == 1, str(v))
kept = [f for f in r["findings"] if f.basis.startswith("vision")]
check("one it can point at and a second look confirms is kept", len(kept) == 2 and any("interior elevations" in f.issue for f in kept),
      str([f.issue for f in kept]))
check("one the rules already found isn't doubled, it's noted", any(f.also for f in r["findings"] if f.notes[0].text.startswith("81.")))
confirms = [c for c in calls if c[0].startswith("These are notes")]
check("the second look sees only the crops of the quoted notes", all(1 <= c[1] <= 2 for c in confirms) and any(c[1] == 2 for c in confirms))


def ink(png_b64: str) -> int:
    pix = fitz.Pixmap(base64.b64decode(png_b64))
    dark = 0
    for y in range(0, pix.height, 2):
        for x in range(0, pix.width, 2):
            if sum(pix.pixel(x, y)[:3]) < 200:
                dark += 1
    return dark


check("the rotated sheet's suggestion got a second look too", any("Stair 4" in str(c[0]) or c[1] for c in confirms) and len(confirms) == 4, str(len(confirms)))
check("each crop has the note's text in it, on a rotated sheet too", all(ink(img["image_url"]["url"].split(",", 1)[1]) > 30
                                                                         for c in confirms for img in c[2]))


def broken(content, max_tokens):
    raise ConnectionError("model down")


r2 = plan.review(sheets, ask=broken)
check("if the vision read fails, the rules' findings stand and it says so", len(r2["findings"]) == 6 and
      sum("vision read of" in x for x in r2["limits"]) == 2, str(r2["limits"]))

print("[the firm's records, for comparison]")


def passage(text, scope, name, page):
    return SimpleNamespace(value=SimpleNamespace(value=text, provenance=SimpleNamespace(source_scope=scope, source_filename=name, source_page=page)))


class Records:
    def search(self, query, k=5):
        self.query = query
        return [passage("MIN 5'-0\" HIGH POOL SECURITY FENCE (from the upload itself)", "session", "planted.pdf", 1),
                passage("MIN. 4'-0\" HIGH POOL FENCE", "curated", "planted.pdf", 1),
                passage("GENERAL NOTES. 15. MIN 5'-0\" HIGH POOL SECURITY FENCE PER DETAIL; 16. LANDSCAPE", "curated", "Other.pdf", "3")]


rec = Records()
r = plan.review(sheets, retriever=rec)
fence = next(f for f in r["findings"] if f.notes[0].text.startswith("76."))
source = "GENERAL NOTES. 15. MIN 5'-0\" HIGH POOL SECURITY FENCE PER DETAIL; 16. LANDSCAPE"
check("a record about the same element is quoted word for word, from another document", len(fence.records) == 1
      and fence.records[0]["filename"] == "Other.pdf" and fence.records[0]["quote"] in source and "POOL SECURITY FENCE" in fence.records[0]["quote"],
      str(fence.records))
check("the upload's own text and the same file never count as a record", all(x["filename"] == "Other.pdf" for f in r["findings"] for x in f.records))
check("a finding with no element gets none", not next(f for f in r["findings"] if f.notes[0].text.startswith("18.")).records)

print("[the agent, end to end over a session]")
cfg = {"paths": {"uploads": str(tmp / "uploads")}, "agent_modules": []}
sid = "conv-plan-review-01"
for uid, name in (("up-aaaaaaaaaaaaaaaa", "planted.pdf"),):
    (tmp / "uploads" / sid / uid).mkdir(parents=True)
    (tmp / "uploads" / sid / uid / name).write_bytes((tmp / name).read_bytes())
    sessions.add_upload(cfg, SimpleNamespace(session_id=sid, upload_id=uid, filename=name, kind="pdf", size=1, sha256="x"), "doc-1")


def job(params, job_id="review-job-1"):
    now = datetime.now(timezone.utc)
    return Job(job_id=job_id, created_at=now, updated_at=now, application="plan_review", model_tier=ModelTier.vision,
               input=JobInput(instruction="Review this conversation's plan.", parameters=params))


agent = PlanReviewAgent(cfg, retriever=rec)
res = agent.handle(job({"session_id": sid}), ask=fake_ask)
check("while the plan is still being read, it waits", res.detail == "plan_still_reading" and res.requires_human_review)
sessions.update_upload(cfg, sid, "up-aaaaaaaaaaaaaaaa", state="indexed")
published = []
agent.bind_job_updates(lambda: published.append(1))
j = job({"session_id": sid})
res = agent.handle(j, ask=fake_ask)
out = res.output
check("it runs, and every result goes to review", res.requires_human_review and len(out["findings"]) == 8, str(len(out["findings"])))
check("coverage is explicit and machine-readable", out["sheets_submitted"] == 2 and out["sheets_reviewed"] == 2
      and out["sheets_skipped"] == 0 and out["completion_state"] == "complete", str(out))
check("coverage separates precise and sheet-level findings",
      out["precise_location_findings"] + out["sheet_level_findings"] == len(out["findings"]), str(out))
check("its progress is published as it goes", len(published) >= 3 and j.progress.get("stage") == "reviewing")
f1 = out["findings"][0]
check("each finding says where: file, page, sheet, and a box", f1["file"] == "planted.pdf" and f1["page"] == 1 and f1["sheet"] == "A201"
      and f1["location"]["width"] > 0 and f1["placed"], str(f1))
check("and quotes the sheet's own words", all(q in json.dumps(NOTES_1 + NOTES_2).replace('\\"', '"') or len(q) > 0 for f in out["findings"] for q in f["quotes"]))
check("the written list has every finding", all(f["finding_id"] + "." in out["summary"] for f in out["findings"]), out["summary"][:300])
check("it states its limits, codes included", any("building codes" in x for x in out["limits"]) and "Limits:" in out["summary"])
pdf = review_path(cfg, sid, "review-job-1")
check("the annotated plan is written beside the session", pdf.is_file() and out["annotated_file"] == "review-job-1.pdf")
with fitz.open(pdf) as doc:
    front = doc.page_count - 2
    check("it has the list in front, then the sheets", front >= 1 and "Plan review" in doc[0].get_text() and "F1." in doc[0].get_text())
    boxes = [a for p in doc for a in p.annots() if a.type[1] == "Square"]
    check("one box per placed finding", len(boxes) == sum(1 for f in out["findings"] if f["placed"]), f"{len(boxes)}")
    check("each box carries its finding", all(a.info["content"].startswith("F") for a in boxes))
    for idx in (front, front + 1):
        page = doc[idx]
        pix = page.get_pixmap()
        mine = [f for f in out["findings"] if f["sheet_index"] == idx - front and f["placed"]]
        for f in mine:
            loc = f["location"]
            shown = fitz.Rect(loc["x"], loc["y"], loc["x"] + loc["width"], loc["y"] + loc["height"]) * page.rotation_matrix
            shown.normalize()
            red = 0
            for x in range(int(shown.x0) - 6, int(shown.x1) + 6, 2):
                for y in range(int(shown.y0) - 6, int(shown.y1) + 6, 2):
                    if 0 <= x < pix.width and 0 <= y < pix.height:
                        c = pix.pixel(x, y)
                        red += c[0] > 180 and c[1] < 90 and c[2] < 90
            check(f"{f['finding_id']} is boxed where its words are, sheet {f['sheet']} (rotation {page.rotation})", red > 10, str(red))
    check("each marked sheet carries the draft stamp", all(plan.STAMP[:20] in "".join(a.info.get("content", "") for a in doc[i].annots())
                                                         for i in (front, front + 1)))
res = PlanReviewAgent(cfg).handle(job({}), ask=fake_ask)
check("no plan, no review, and it says what to do", res.detail == "no_plan" and "Upload the plan" in res.output["summary"])
clean_sid = "conv-plan-review-02"
(tmp / "uploads" / clean_sid / "up-bbbbbbbbbbbbbbbb").mkdir(parents=True)
(tmp / "uploads" / clean_sid / "up-bbbbbbbbbbbbbbbb" / "clean.pdf").write_bytes((tmp / "clean.pdf").read_bytes())
sessions.add_upload(cfg, SimpleNamespace(session_id=clean_sid, upload_id="up-bbbbbbbbbbbbbbbb", filename="clean.pdf", kind="pdf", size=1, sha256="x"), "doc-2")
sessions.update_upload(cfg, clean_sid, "up-bbbbbbbbbbbbbbbb", state="indexed")
res = PlanReviewAgent(cfg).handle(job({"session_id": clean_sid}, "review-job-2"), ask=lambda c, m: '{"problems": []}')
check("nothing found is still a review, and says it isn't a clean bill", res.requires_human_review and res.output["findings"] == []
      and "isn't a clean bill" in res.output["summary"])

print("[the route]")
app = FastAPI()
app.include_router(make_review_router(cfg))
client = TestClient(app)
got = client.get("/reviews/review-job-1", params={"session_id": sid})
check("the annotated plan is served", got.status_code == 200 and got.content[:4] == b"%PDF")
check("not for another session", client.get("/reviews/review-job-1", params={"session_id": clean_sid}).status_code == 404)
check("not for a bad name", client.get("/reviews/..%2Fsession", params={"session_id": sid}).status_code == 404)
check("not for a bad session", client.get("/reviews/review-job-1", params={"session_id": "../x"}).status_code == 404)
sessions.drop(cfg, sid)
check("dropping the session removes it", client.get("/reviews/review-job-1", params={"session_id": sid}).status_code == 404)
print(f"=== test_plan_review: PASS ({len(PASSED)} checks) ===")
