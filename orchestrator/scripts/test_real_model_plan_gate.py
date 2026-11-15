"""Local proof for scripts/real_model_plan_gate.py - everything that can be exercised without the real stack.

Covered here: argument handling and preflight refusals; the criteria judges, each shown able to fail; and full
--execute runs in which the REAL spool, ingest pipeline, sheet reading, Plan Review agent (resolved and leased the
way the orchestrator does it), rules, export and session cleanup run in-process over synthetic PDFs. Only the
outside world is replaced: the vector store and embeddings are trivial, the vision model's HTTP endpoint and the
OCR backend are scripted, and the Redis/Qdrant snapshot is a stub.
NOT covered here (needs the Spark): the real vision model and what it raises, the real OCR service, real
embeddings and Qdrant, the real snapshot calls, the production configuration, and the client's two documents
judged against the private criteria file.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))
sys.path.insert(0, str(HERE.parent))

PASSED: list = []
FAILED: list = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {str(detail)[-900:]}"))


def main() -> int:
    import real_model_gate as G
    import real_model_plan_gate as P
    from app.agents.tasks import plan_review as agent_module
    from app.parser.vision import VisionResult
    from app.uploads import retrieval as up_retrieval
    from app.uploads.policy import uploads_root
    from fixtures.plan_review import make_plan_sets

    tmp = Path(tempfile.mkdtemp(prefix="plan-gate-test-"))
    out = tmp / "out"
    cfg_path = tmp / "config.yaml"
    cfg_path.write_text("vector_store_backend: stub\nvector_store_url: http://127.0.0.1:1\n"
                        "vector_store_collection: fictional_kb\nqueue_url: redis://127.0.0.1:1\n"
                        "model_endpoint: http://127.0.0.1:1/v1\nmodel_name: none\nvision_backend: stub\n"
                        "upload:\n  disk_reserve_bytes: 0\n  extract_workers: 1\n  vllm_guard_endpoint: null\npaths: {}\n")
    built = make_plan_sets.build(tmp / "sets")
    drawings, written = tmp / "sets" / "clean.pdf", tmp / "sets" / "narrative_estimate.pdf"

    def criteria(**change) -> str:
        crit = {"drawing_set": {"sha256": G.sha256_of(str(drawings)), "indexed": 7, "via_ocr": 0, "flagged": 0,
                                "sheets": [{"page": t["page"], "number": t["number"], "title": t["title"],
                                            "type": "civil" if t["number"].startswith("C") else "building"}
                                           for t in built["clean"]["sheets"]],
                                "callouts": [{"sheet": "A001", "label": "TOTAL FLOOR AREA", "value": "4,250", "occurrences": 1},
                                             {"sheet": "A100", "label": "REAR YARD SETBACK", "value": "25'-0\"", "occurrences": 1},
                                             {"sheet": "A100", "label": "SIDE YARD SETBACK", "value": "10'-0\"", "occurrences": 1},
                                             {"sheet": "A100", "label": "SIDE YARD SETBACK", "value": "5'-0\"", "occurrences": 1},
                                             {"sheet": "A201", "label": "REAR YARD SETBACK", "value": "25'-0\"", "occurrences": 1},
                                             {"sheet": "A201", "label": "SIDE YARD SETBACK", "value": "10'-0\"", "occurrences": 1},
                                             {"sheet": "A201", "label": "TOTAL FLOOR AREA", "value": "4,250", "occurrences": 1},
                                             {"sheet": "A301", "label": "MAX BUILDING HEIGHT", "value": "28'-0\"", "occurrences": 1},
                                             {"sheet": "A401", "label": "MAX BUILDING HEIGHT", "value": "28'-0\"", "occurrences": 1}]},
                "written_document": {"sha256": G.sha256_of(str(written)), "indexed": 3, "flagged": 3, "flag_code": "no_fields_text_page"},
                "review": {"coverage_records": 7, "report_only_max_bytes": 100000}}
        for key, value in change.items():
            section, field = key.split("__")
            crit[section][field] = value
        p = tmp / f"criteria-{len(list(tmp.glob('criteria-*')))}.json"
        p.write_text(json.dumps(crit))
        return str(p)

    state = {"runner": False, "curated": 2169, "collections": ["fictional_kb", "alis_session_conv-someone-else"]}
    G.snapshot = lambda cfg: {"runner_enabled": state["runner"], "redis_dbsize": 426, "collections": sorted(state["collections"]),
                              "curated_collection": "fictional_kb",
                              "curated_points": state["curated"] if "fictional_kb" in state["collections"] else None}

    def run(*argv):
        saved = dict(os.environ)
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                try:
                    code = P.main(list(argv))
                except SystemExit as e:
                    code = e.code
        finally:
            os.environ.clear()
            os.environ.update(saved)
        return code, buf.getvalue()

    base = ["--pdf", str(drawings), "--pdf2", str(written), "--out", str(out), "--config", str(cfg_path)]
    root = uploads_root({"_project_root": str(HERE.parents[1])})
    existing = set(p.name for p in root.iterdir()) if root.is_dir() else set()

    def latest(pattern: str) -> Path:
        return max(out.glob(pattern), key=lambda p: p.stat().st_mtime_ns)

    def leftovers() -> list:
        here = set(p.name for p in root.iterdir()) if root.is_dir() else set()
        return sorted(here - existing) + [p.name for p in root.parent.glob("plan-gate-fixture-*")]

    print("== arguments and preflight ==")
    code, text = run(*base)
    check("a mode is required", code == 2 and "one of the arguments --preflight --execute is required" in text, text)
    code, text = run("--preflight", *base, "--criteria", criteria())
    check("preflight passes, and writes nothing", code == 0 and "PREFLIGHT OK" in text and not out.exists() and not leftovers(), text)
    check("it proves which code is under test", "app.review.plan: " + str(HERE.parents[1]) in text and "app.parser.sheet_layout" in text, text)
    check("it says where the vision calls and the OCR go", "Plan Review's vision calls go to: http://127.0.0.1:1/v1/chat/completions" in text
          and "vision_backend='stub'" in text, text)
    code, text = run("--preflight", *base)
    check("no criteria: refused", code == 2 and "--criteria is required" in text, text)
    code, text = run("--preflight", *base, "--criteria", criteria(drawing_set__sha256="0" * 64))
    check("a document the criteria were not written for: refused", code == 2 and "not the one the criteria were written for" in text, text)
    broken = tmp / "broken.json"
    broken.write_text(json.dumps({"drawing_set": {"sha256": "x"}}))
    code, text = run("--preflight", *base, "--criteria", str(broken))
    check("criteria that cannot fail: refused", code == 2 and "a case that cannot fail proves nothing" in text, text)
    code, text = run("--preflight", *base, "--criteria", criteria(), "--only", "1,9")
    check("an unknown case: refused", code == 2 and "unknown case" in text, text)
    code, text = run("--preflight", *base, "--criteria", criteria(), "--only", "4")
    check("the OCR case must be asked for by name", code == 2 and "--with-ocr" in text, text)
    code, text = run("--preflight", "--pdf", str(tmp / "missing.pdf"), "--out", str(out), "--config", str(cfg_path), "--criteria", criteria())
    check("a missing document: refused", code == 2 and "was not found" in text, text)
    code, text = run("--preflight", *base, "--criteria", criteria(), "--forbid-root", str(HERE.parents[1]))
    check("the production run tree: refused", code == 2 and "production run tree" in text, text)
    outside = tmp / "outside.yaml"
    outside.write_text(cfg_path.read_text().replace("paths: {}", f"paths:\n  uploads: {tmp / 'elsewhere'}"))
    code, text = run("--preflight", "--pdf", str(drawings), "--pdf2", str(written), "--out", str(out), "--config", str(outside), "--criteria", criteria())
    check("an uploads area outside the tree: refused", code == 2 and "outside the staged tree" in text, text)
    state["runner"] = True
    code, text = run("--preflight", *base, "--criteria", criteria())
    state["runner"] = False
    check("the queue runner enabled: refused", code == 2 and "queue runner is enabled" in text, text)

    print("\n== full --execute runs, outside world stubbed ==")
    stores: dict = {}

    class Store:
        def upsert(self, points):
            return len(points)

    up_retrieval.session_store = lambda cfg, sid: stores.setdefault(sid, Store())
    up_retrieval.session_embed_fn = lambda cfg: (lambda texts: [[0.0] * 8 for _ in texts])
    import app.uploads.pipeline as pipeline
    pipeline.session_store, pipeline.session_embed_fn = up_retrieval.session_store, up_retrieval.session_embed_fn
    import training.rag.retrieval as rag_retrieval
    from app.agents.core.researcher import Retriever
    rag_retrieval.make_retriever = lambda cfg, embed_fn=None: Retriever()

    claims = {"ghost": "The gallery door swings into the stair.", "unsure": "The guardrail height conflicts with the ceiling height."}
    script = {"posts": 0, "mode": "drops"}

    def post(url, timeout=None, json=None):
        script["posts"] += 1
        text = json["messages"][0]["content"][0]["text"]
        if not text.startswith("You are checking"):
            reply = {"correct": False, "why": "The notes describe different things."}
        elif script["mode"] == "drops" and "GLASS GUARDRAIL AT 42" in text and "CEILING HEIGHT 9" in text:
            reply = {"problems": [{"quote": "THESE WORDS ARE NOT ON THE SHEET", "problem": claims["ghost"]},
                                  {"quote": "32. GLASS GUARDRAIL AT 42\" ABOVE ADJACENT FINISH SURFACE.", "problem": claims["unsure"]}]}
        else:
            reply = {"problems": []}
        body = {"choices": [{"message": {"content": __import__("json").dumps(reply)}}]}
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)

    agent_module.requests = SimpleNamespace(post=post)

    code, text = run("--execute", *base, "--criteria", criteria())
    data = json.loads(latest("real-model-plan-gate-*.json").read_text())
    cases = data.get("cases", {})
    check("exit 0 and RESULT: PASS (4 of 4)", code == 0 and "RESULT: PASS (4 of 4)" in text, text)
    check("cases 1, 2, 3 and 5 ran by default, the OCR case did not", sorted(cases) == ["1", "2", "3", "5"])
    check("case 1 judged the saved read: 7 sheets and 9 callouts", cases["1"]["verdict"] == "PASS"
          and len(cases["1"]["read"]["sheets"]) == 7 and cases["1"]["ingest"]["sheets_via_ocr"] == 0)
    check("case 2 judged the written document's flags", cases["2"]["verdict"] == "PASS" and len(cases["2"]["read"]["flags"]) == 3)
    rev = cases["3"]["review"]
    check("case 3 went through the real agent and the scripted vision endpoint: 7 reads and 1 second look",
          [c["kind"] for c in rev["vision_calls"]].count("sheet read") == 7 and [c["kind"] for c in rev["vision_calls"]].count("second look") == 1)
    check("what the model raised and what was dropped are in the private record",
          {r["claim"] for r in rev["output"]["rejected_candidates"]} == set(claims.values())
          and all(c.get("reply") for c in rev["vision_calls"]))
    check("and nowhere in the conversation text", not any(c in rev["output"]["summary"] for c in claims.values()))
    check("nothing kept: the export is the report alone, copied to the private output", rev["output"]["export_kind"] == "report_only"
          and rev["export"]["bytes"] < 100000 and Path(rev["export"]["copy"]).is_file())
    five = cases["5"]
    check("case 5 generated its set, found the seeded conflict and judged the annotated export's size",
          five["verdict"] == "PASS" and five["review"]["output"]["export_kind"] == "annotated_plan"
          and five["review"]["export"]["ratio_to_source"] <= 1.25, str(five.get("failures")))
    check("vision calls are counted across the run and the wall time is recorded",
          data["vision_calls"] == script["posts"] == 16 and data["wall_seconds"] > 0, f"{data.get('vision_calls')} {script['posts']}")
    check("three sessions were used and all are gone, with the fixture directory", len(data["sessions"]) == 3 and not leftovers()
          and data["cleanup_problems"] == [] and data["redis_refused"] == 0, str(leftovers()))
    summary = latest("*.summary.txt").read_text()
    check("the summary carries the coverage table and the dropped candidates", "DROPPED C1" in summary and "p 3  A201" in summary
          and "RESULT: PASS" in summary, summary[:600])

    print("\n== the judges can fail ==")
    script["mode"] = "quiet"
    code, text = run("--execute", *base, "--only", "1,2", "--criteria", criteria(written_document__flagged=2))
    check("a wrong expectation fails its case and the run exits 1", code == 1 and "[FAIL] case 2" in text and "[PASS] case 1" in text
          and "RESULT: FAIL (1 of 2: 2)" in text, text)
    wrong = json.loads(Path(criteria()).read_text())
    wrong["drawing_set"]["sheets"][2]["title"] = "UPPER LEVEL PLAN"
    wrong["drawing_set"]["callouts"][1]["value"] = "10'-0\""
    p = tmp / "wrong.json"
    p.write_text(json.dumps(wrong))
    code, text = run("--execute", *base, "--only", "1", "--criteria", str(p))
    check("a wrong title and a wrong callout are both reported", code == 1 and "page 3: read" in text
          and "no callout REAR YARD SETBACK 10'-0\"" in text, text)
    code, text = run("--execute", *base, "--only", "3", "--criteria", criteria(review__coverage_records=9))
    check("case 3 alone ingests the set without judging case 1, and fails on the wrong record count",
          code == 1 and "[FAIL] case 3" in text and "case 1" not in text and "7 coverage record(s), expected 9" in text, text)
    bad = P.judge_review({"output": {"sheet_coverage": [], "findings": [], "summary": "x", "vision": {"raised": 2},
                                     "rejected_candidates": [{"candidate_id": "C1", "claim": "x", "reason": "not_confirmed"}]},
                          "log": [], "vision_calls": [], "export": None}, 1, 10)
    check("a review whose tally doesn't add up, whose rejected claim leaks, and which wrote no export fails on each",
          any("kept 0 + rejected 1" in b for b in bad) and any("appears in the conversation text" in b for b in bad)
          and any("lacks its page" in b for b in bad) and any("no export" in b for b in bad), str(bad))

    print("\n== the vision budget is a hard stop ==")
    before_posts = script["posts"]
    code, text = run("--execute", *base, "--only", "3", "--criteria", criteria(), "--max-vision-calls", "4")
    check("the run aborts at the budget, exits 2, and still cleans up", code == 2 and "vision-call budget of 4 reached" in text
          and script["posts"] - before_posts == 4 and not leftovers() and "RESULT: ABORTED" in text, text)

    print("\n== the previous release's mode ==")
    script["mode"] = "drops"
    code, text = run("--execute", "--baseline-compatible", "--pdf", str(drawings), "--out", str(out), "--config", str(cfg_path))
    data = json.loads(latest("real-model-plan-gate-*.json").read_text())
    summary = latest("*.summary.txt").read_text()
    check("it needs no criteria, runs only the review, and records instead of judging", code == 0 and list(data["cases"]) == ["3"]
          and data["cases"]["3"]["recorded"]["export_bytes"] > 0 and "recorded, not judged" in text, text)
    check("the model's raw replies are in the private summary", claims["ghost"] in summary and "raw replies of the vision model" in summary)

    print("\n== the optional OCR case ==")
    class Reader:
        name = "scripted-ocr"

        def read_blind_page(self, page):
            return VisionResult(resolved=True, ocr_text="GENERAL NOTES\n32. GLASS GUARDRAIL AT 42\" ABOVE ADJACENT FINISH SURFACE.\n"
                                                        "60. STAIR 3 - 19 RISERS AT 7\", 14 TREADS AT 12\", 1 LANDING.\nA201")
    pipeline.make_vision_fallback = lambda cfg: Reader()
    script["mode"] = "quiet"
    code, text = run("--execute", *base, "--only", "4", "--with-ocr", "--criteria", criteria())
    data = json.loads(latest("real-model-plan-gate-*.json").read_text())
    four = data["cases"].get("4", {})
    check("a synthetic scan goes through the OCR path and the review reads its OCR text", code == 0 and four.get("verdict") == "PASS"
          and four["ingest"]["sheets_via_ocr"] == 1 and four["ocr_text_chars"] > 50
          and four["review"]["output"]["sheet_coverage"][0]["extraction_method"] == "ocr_text", text)
    check("what it finds on a scan is not given a spot", [f["placed"] for f in four["review"]["output"]["findings"]] == [False], str(four.get("review", {}).get("output", {}).get("findings")))
    check("nothing is left behind after any run", not leftovers(), str(leftovers()))

    total = len(PASSED) + len(FAILED)
    print(f"\n=== test_real_model_plan_gate: {'PASS' if not FAILED else 'FAIL'} ({len(PASSED)}/{total} passed, {len(FAILED)} failed) ===")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
