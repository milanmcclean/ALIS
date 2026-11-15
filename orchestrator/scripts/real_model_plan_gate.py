#!/usr/bin/env python3
"""Bounded real-model gate for sheet recognition and Plan Review. Run from a STAGED copy of the tree, never the
production run tree.

It reuses the safety functions of scripts/real_model_gate.py by import (the Redis fence, the before/after
snapshot, the spool-and-ingest step, the abort type); read that file's header for what those guarantee. On top
of them it runs up to five cases, one after another, each in its own throwaway upload session that must not
exist beforehand and is dropped in `finally`:

  1  ingest the drawing set (--pdf) through the real pipeline; judge recognition against the private criteria
  2  ingest the written document (--pdf2); judge that it is not taken for drawings and its flags are explained
  3  Plan Review on the session from case 1, with the real vision model; judge the result's structure and its
     honesty, and RECORD (never assert) what the model raised and what was kept
  4  (only with --with-ocr) a synthetic raster-only sheet through the real OCR service, then Plan Review
  5  a synthetic set with one seeded floor-level conflict, generated here; judge the rule finding, its marks
     and the size of the annotated export

Plan Review is run the way the orchestrator runs a "Review this conversation's plan." job: the same agent,
resolved the same way with the same retriever choice, inside the same admission lease. The one difference is
that the agent's own vision call is wrapped to count calls and stop at --max-vision-calls. The vision model is
shared with the office: calls are strictly sequential and the budget is a hard stop, not a warning.

Modes
  --preflight            read-only checks; uploads nothing, calls no model
  --execute              the real run (needs authorization for the node it runs on)
  --baseline-compatible  for a staged copy of the PREVIOUS release, with this file and real_model_gate.py copied
                         into its scripts/: ingests --pdf and runs only that release's Plan Review, recording what
                         the model raised, what was kept and the export's size. It asserts nothing about fields
                         the previous release does not produce, and needs no criteria file.

Pass criteria that quote the client's drawings are NOT in this file. They are loaded from --criteria, a JSON
file kept with the private evidence. Everything written to --out is private: it holds the model's replies.

Exit code: 0 every case passed and cleanup verified; 1 a case failed; 2 aborted, or cleanup not verified.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve()
TREE = HERE.parents[1]
sys.path.insert(0, str(TREE))
sys.path.insert(0, str(HERE.parent))

import real_model_gate as G  # noqa: E402  (safety functions are reused, not copied)

SESSION_PREFIX = "conv-plangate"
CASES = ("1", "2", "3", "4", "5")
# A 13-sheet private set + 7 synthetic sheets, one read each, and room for second looks (a 13-sheet set has
# taken 13 reads and 3 second looks). Each call is one request to the shared vision model.
DEFAULT_MAX_VISION_CALLS = 60
SEEDED_WORDS = "LOWER LEVEL: 457.50' F.F."


class VisionBudget:
    """Counts Plan Review's calls to the vision model, keeps each reply for the private record, and stops the run
    when the budget is spent. The stop is an Abort, which the review's own error handling does not swallow."""

    def __init__(self, budget: int):
        self.budget, self.calls = budget, []

    def wrap(self, ask, case: str):
        def counted(content, max_tokens):
            if len(self.calls) >= self.budget:
                raise G.Abort(f"vision-call budget of {self.budget} reached; stopping rather than load the shared model")
            kind = "sheet read" if str(content[0].get("text", "")).startswith("You are checking") else "second look"
            entry = {"case": case, "kind": kind, "images": sum(1 for c in content if c.get("type") == "image_url")}
            self.calls.append(entry)
            t0 = time.time()
            try:
                reply = ask(content, max_tokens)
            except Exception as e:  # noqa: BLE001 - recorded, then handled by the review as it would be in production
                entry.update(seconds=round(time.time() - t0, 1), error=type(e).__name__)
                raise
            entry.update(seconds=round(time.time() - t0, 1), reply=str(reply)[:6000])
            return reply
        return counted

    def of(self, case: str) -> list:
        return [c for c in self.calls if c["case"] == case]


def imported_from(baseline: bool) -> dict:
    """Where the code under test was imported from, and proof it is this tree."""
    import app
    import app.agents.tasks.plan_review as plan_review
    import app.review.plan as plan
    import app.uploads.pipeline as pipeline
    import config.loader as loader
    mods = [app, plan_review, plan, pipeline, loader]
    try:
        import app.parser.sheet_layout as sheet_layout
        mods.append(sheet_layout)
    except ImportError:
        if not baseline:
            G.fail("app.parser.sheet_layout is missing: this is not the corrected tree (use --baseline-compatible for the old one)")
    files = {m.__name__: str(Path(m.__file__).resolve()) for m in mods}
    outside = {k: v for k, v in files.items() if not v.startswith(str(TREE) + os.sep)}
    if outside:
        G.fail(f"modules were imported from outside the staged tree {TREE}: {outside}")
    return files


def load_criteria(path: str) -> dict:
    try:
        crit = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as e:
        G.fail(f"criteria file not readable: {e}")
    except ValueError as e:
        G.fail(f"criteria file is not valid JSON: {e}")
    for key, need in (("drawing_set", ("sha256", "indexed", "via_ocr", "flagged", "sheets", "callouts")),
                      ("written_document", ("sha256", "indexed", "flagged", "flag_code")),
                      ("review", ("coverage_records", "report_only_max_bytes"))):
        if not isinstance(crit.get(key), dict) or any(k not in crit[key] for k in need):
            G.fail(f"criteria file needs {key!r} with {list(need)}: a case that cannot fail proves nothing")
    return crit


def selected(args) -> list:
    if args.baseline_compatible:
        return ["3"]
    cases = [c.strip() for c in (args.only or "1,2,3,5").split(",") if c.strip()]
    unknown = [c for c in cases if c not in CASES]
    if unknown:
        G.fail(f"--only names unknown case(s): {unknown}; cases are {', '.join(CASES)}")
    if args.with_ocr and "4" not in cases:
        cases.append("4")
    if "4" in cases and not args.with_ocr:
        G.fail("case 4 calls the real OCR service; ask for it with --with-ocr")
    return sorted(set(cases))


def preflight(args, cfg: dict) -> tuple:
    """Every check that needs no write. Returns (snapshot, criteria, imported files, cases)."""
    files = imported_from(args.baseline_compatible)
    print("code under test imported from:")
    for name, path in files.items():
        print(f"  {name}: {path}")
    if os.path.realpath(str(TREE)) in [os.path.realpath(p) for p in args.forbid_root]:
        G.fail(f"this is the production run tree ({TREE}); run from a staged copy")
    from app.agents.core.base import resolve_tier
    from app.uploads.policy import uploads_root
    from schemas.common import ModelTier
    root = Path(os.path.realpath(uploads_root(cfg)))
    if not str(root).startswith(os.path.realpath(str(TREE)) + os.sep):
        G.fail(f"the uploads area {root} is outside the staged tree; this run must not write into another tree's data")
    print(f"uploads area: {root}")
    endpoint, model = resolve_tier(cfg, ModelTier.vision)
    print(f"Plan Review's vision calls go to: {endpoint}/chat/completions, model {model!r} (the vision tier)")
    print(f"sheets with no text layer are read by: vision_backend={cfg.get('vision_backend')!r}"
          + (f", parse endpoint {cfg.get('parse_endpoint')}" if cfg.get("parse_endpoint") else ""))
    cases = selected(args)
    crit = None if args.baseline_compatible else load_criteria(args.criteria) if args.criteria else None
    if crit is None and not args.baseline_compatible:
        G.fail("--criteria is required (omit it only with --baseline-compatible)")
    need = {"--pdf": (args.pdf, {"1", "3"}, "drawing_set"), "--pdf2": (args.pdf2, {"2"}, "written_document")}
    for flag, (path, used_by, key) in need.items():
        if not used_by & set(cases):
            continue
        if not path or not os.path.isfile(path):
            G.fail(f"{flag} is needed for case(s) {sorted(used_by & set(cases))} and was not found: {path}")
        digest = G.sha256_of(path)
        want = (crit or {}).get(key, {}).get("sha256")
        if want and want != digest:
            G.fail(f"{flag} sha256 {digest[:16]}... is not the one the criteria were written for ({want[:16]}...)")
        print(f"{flag}: {os.path.basename(path)} ({os.path.getsize(path)} bytes, sha256 {digest[:16]}...)"
              + (" - matches the criteria" if want else ""))
    if os.path.exists(args.out) and not os.path.isdir(args.out):
        G.fail(f"--out is not a directory: {args.out}")
    if {"4", "5"} & set(cases):
        try:
            from fixtures.plan_review import make_plan_sets  # noqa: F401
        except ImportError as e:
            G.fail(f"cases 4 and 5 need this tree's fixture generator: {e}")
    before = G.snapshot(cfg)
    print("before:", json.dumps(before))
    if before["runner_enabled"]:
        G.fail("the queue runner is enabled; this procedure requires it off")
    if before["curated_points"] is None:
        G.fail(f"curated collection {before['curated_collection']!r} does not exist; refusing to run")
    print(f"cases: {', '.join(cases)}; vision-call budget {args.max_vision_calls}"
          + ("; BASELINE-COMPATIBLE (records only what the previous release produces)" if args.baseline_compatible else ""))
    return before, crit, files, cases


# --------------------------------------------------------------------------------------------- running
def new_session(cfg: dict, before: dict, label: str, stamp: str) -> str:
    from app.uploads import sessions
    from app.uploads.policy import session_collection, uploads_root
    sid = f"{SESSION_PREFIX}{label}-{stamp.lower()}{uuid.uuid4().hex[:8]}"
    if sessions.read(cfg, sid) is not None or session_collection(cfg, sid) in before["collections"] \
            or (uploads_root(cfg) / sid).exists():
        G.fail(f"session {sid} already exists")
    return sid


def saved_read(cfg: dict, sid: str) -> dict:
    """What the ingest saved for the session, as the product reads it back: sheets, callouts, and flag reasons."""
    from app.uploads import sessions
    docs = sessions.documents(cfg, sid) or {}
    ds = docs.get("document_set")
    sheets = []
    for n, s in enumerate(ds.sheets if ds else [], 1):
        tb = s.title_block
        sheets.append({"page": getattr(s, "page", None) or n, "sheet_number": s.sheet_number,
                       "number_read": tb.sheet_number.value if tb.sheet_number else None,
                       "title": tb.sheet_title.value if tb.sheet_title else None, "type": s.sheet_type.value,
                       "callouts": [{"kind": c.kind.value, "label": getattr(c, "label", None), "value": c.value.value,
                                     "occurrences": getattr(c, "occurrences", 1)} for c in s.callouts]})
    return {"sheets": sheets, "flagged": ds.extraction_summary.values_flagged_unverified if ds else None,
            "flags": docs.get("flags"), "unread": docs.get("unread"), "unavailable": docs.get("unavailable")}


def review(cfg: dict, sid: str, curated, budget: VisionBudget, case: str, model, timeout_s: float, out_dir: str, name: str) -> dict:
    """One "Review this conversation's plan." job, handled the way Orchestrator.run_job handles it, minus the queue."""
    from types import SimpleNamespace

    import fitz

    from app.agents.core.base import MODEL_CHOICE
    from app.agents.tasks import resolve, tier_for
    from app.agents.tasks.plan_review import review_path
    from app.orchestrator import models
    from app.orchestrator.admission import admission_for
    from app.orchestrator.orchestrator import Orchestrator
    from schemas.common import ModelTier
    from schemas.jobs import Job

    parameters = {"session_id": sid, **({"model": model} if model else {})}
    now = datetime.now(timezone.utc)
    job = Job(job_id=f"gate-review-{uuid.uuid4().hex[:12]}", application="plan_review", model_tier=ModelTier.vision,
              created_at=now, updated_at=now, input={"instruction": "Review this conversation's plan.", "parameters": parameters})
    job.model_tier = tier_for(job.application) or job.model_tier
    shell = SimpleNamespace(cfg=cfg, retriever=curated, _DOCUMENT_RESTRICTED=Orchestrator._DOCUMENT_RESTRICTED)
    agent = resolve(job.application, cfg, retriever=Orchestrator._retriever_for(shell, job))
    ask = budget.wrap(agent._ask(), case)       # the agent's own vision call, counted
    box: dict = {}

    def run():
        token = MODEL_CHOICE.set(models.choice_for(cfg, parameters.get("model")))
        try:
            with admission_for(cfg).lease(float(cfg.get("model_admission_timeout_s", 300.0))):
                box["result"] = agent.handle(job, ask=ask)
        except BaseException as e:  # noqa: BLE001 - reported by the caller
            box["error"] = e
        finally:
            MODEL_CHOICE.reset(token)

    t0 = time.time()
    worker = threading.Thread(target=run, name="gate-review", daemon=True)
    worker.start()
    worker.join(timeout_s)
    if worker.is_alive():
        G.fail(f"Plan Review did not finish within {timeout_s:.0f}s (it is still holding the model lease; check the node)")
    if isinstance(box.get("error"), G.Abort):
        raise box["error"]
    if "error" in box:
        G.fail(f"Plan Review failed: {box['error']!r}")
    res = box["result"]
    out = res.output if isinstance(res.output, dict) else {}
    record = {"seconds": round(time.time() - t0, 1), "detail": res.detail, "provenance_summary": res.provenance_summary,
              "requires_human_review": bool(res.requires_human_review), "log": [str(x) for x in (res.log or [])],
              "output": out, "vision_calls": budget.of(case), "export": None}
    pdf = review_path(cfg, sid, job.job_id)
    if out.get("annotated_file") and pdf.is_file():
        with fitz.open(pdf) as doc:
            pages = [{"width": round(p.rect.width), "height": round(p.rect.height),
                      "annotations": [{"type": a.type[1], "content": (a.info.get("content") or "")[:300],
                                       "rect": [round(v, 1) for v in a.rect]} for a in p.annots()]} for p in doc]
            front_text = doc[0].get_text()[:3000] if doc.page_count else ""
        kept = os.path.join(out_dir, f"{name}-case{case}-export.pdf")
        shutil.copyfile(pdf, kept)              # private: the report names the client's sheets
        record["export"] = {"bytes": pdf.stat().st_size, "pages": pages, "front_text": front_text, "copy": kept}
    return record


# --------------------------------------------------------------------------------------------- judging
def judge_drawing_set(ingest: dict, read: dict, want: dict) -> list:
    bad = []
    if ingest["sheets_indexed"] != want["indexed"] or ingest["sheets_total"] != want["indexed"]:
        bad.append(f"indexed {ingest['sheets_indexed']} of {ingest['sheets_total']}, expected {want['indexed']}")
    if ingest["sheets_via_ocr"] != want["via_ocr"]:
        bad.append(f"{ingest['sheets_via_ocr']} sheet(s) via OCR, expected {want['via_ocr']}")
    if read["flagged"] != want["flagged"] or len(read["flags"] or []) != want["flagged"]:
        bad.append(f"flagged count {read['flagged']} with {len(read['flags'] or [])} reason(s), expected {want['flagged']}")
    got = [(s["page"], s["number_read"], s["title"], s["type"]) for s in read["sheets"]]
    exp = [(s["page"], s["number"], s["title"], s["type"]) for s in want["sheets"]]
    for g, e in zip(got, exp):
        if g != e:
            bad.append(f"page {e[0]}: read {g[1:]}, expected {e[1:]}")
    if len(got) != len(exp):
        bad.append(f"{len(got)} sheets saved, expected {len(exp)}")
    by_sheet = {s["number_read"]: s["callouts"] for s in read["sheets"]}
    total = sum(len(s["callouts"]) for s in read["sheets"])
    if total != len(want["callouts"]):
        bad.append(f"{total} callouts, expected {len(want['callouts'])}")
    for c in want["callouts"]:
        if not any(x["label"] == c["label"] and x["value"] == c["value"] and x["occurrences"] == c["occurrences"]
                   for x in by_sheet.get(c["sheet"], [])):
            bad.append(f"sheet {c['sheet']}: no callout {c['label']} {c['value']} x{c['occurrences']}")
    return bad


def judge_written_document(ingest: dict, read: dict, want: dict) -> list:
    bad = []
    if ingest["sheets_indexed"] != want["indexed"]:
        bad.append(f"indexed {ingest['sheets_indexed']}, expected {want['indexed']}")
    codes = [f["code"] for f in read["flags"] or []]
    if read["flagged"] != want["flagged"] or codes != [want["flag_code"]] * want["flagged"]:
        bad.append(f"flagged {read['flagged']} with reasons {codes}, expected {want['flagged']} x {want['flag_code']}")
    if any(not (f.get("message") or "").strip() for f in read["flags"] or []):
        bad.append("a flagged page has no explanation")
    named = [s["page"] for s in read["sheets"] if s["number_read"] or s["title"] or s["sheet_number"] != f"p{s['page']}"]
    if named:
        bad.append(f"page(s) {named} were given a sheet number or title")
    return bad


def judge_review(rec: dict, want_records: int, max_report_bytes: int) -> list:
    """Structure and honesty of a review result. What the model said is recorded elsewhere, never judged."""
    out, bad = rec["output"], []
    cov = out.get("sheet_coverage") or []
    if len(cov) != want_records:
        bad.append(f"{len(cov)} coverage record(s), expected {want_records}")
    states = [next((k["status"] for k in c["checks"] if k["check"] == "vision_read"), None) for c in cov]
    if any(s != "completed" for s in states):
        bad.append(f"the vision read did not complete on every sheet: {states}")
    vision, rejected, findings = out.get("vision") or {}, out.get("rejected_candidates") or [], out.get("findings") or []
    kept = sum(1 for f in findings if str(f.get("basis", "")).startswith("vision") or "vision read raised it too" in str(f.get("basis", "")))
    if vision.get("raised") != kept + len(rejected):
        bad.append(f"vision raised {vision.get('raised')}, but kept {kept} + rejected {len(rejected)}")
    if len(rejected) != sum(int(vision.get(k) or 0) for k in ("not_on_sheet", "named_a_code", "not_confirmed")):
        bad.append(f"{len(rejected)} rejected record(s) do not match the drop tally {vision}")
    for r in rejected:
        if not r.get("page") or not (r.get("claim") or "").strip() or r.get("reason") not in ("not_on_sheet", "named_a_code", "not_confirmed"):
            bad.append(f"rejected record {r.get('candidate_id')} lacks its page, claim or reason")
        if (r.get("claim") or "").strip() and r["claim"] in (out.get("summary") or ""):
            bad.append(f"rejected claim {r.get('candidate_id')} appears in the conversation text")
        if any(r.get("claim") and r["claim"] in line for line in rec["log"]):
            bad.append(f"rejected claim {r.get('candidate_id')} appears in the job log")
    reads = sum(1 for c in rec["vision_calls"] if c["kind"] == "sheet read")
    if reads != want_records:
        bad.append(f"{reads} sheet read(s) sent to the vision model, expected {want_records}")
    if "What was checked:" not in (out.get("summary") or "") or not out.get("not_checked"):
        bad.append("the result does not say what was and was not checked")
    export = rec["export"]
    if export is None:
        bad.append("no export was written")
    elif not findings:
        sheets = [p for p in export["pages"] if p["width"] > 1000]
        if out.get("export_kind") != "report_only" or sheets or export["bytes"] > max_report_bytes \
                or any(p["annotations"] for p in export["pages"]) or out.get("annotations_added") != 0:
            bad.append(f"nothing was found, but the export is {out.get('export_kind')!r}, {export['bytes']} bytes, "
                       f"{len(sheets)} drawing page(s)")
    elif out.get("export_kind") != "annotated_plan":
        bad.append(f"{len(findings)} finding(s), but the export is {out.get('export_kind')!r}")
    return bad


def judge_seeded(rec: dict, source: Path) -> list:
    """The synthetic set's one seeded conflict: found by the rule, marked at the words, compared on the other sheet."""
    import fitz
    out, bad = rec["output"], []
    hits = [f for f in out.get("findings") or [] if "level_elevations" in (f.get("checks") or [])]
    if len(hits) != 1:
        return [f"{len(hits)} level-elevation finding(s), expected exactly 1"]
    f = hits[0]
    with fitz.open(source) as doc:
        spots = doc[5].search_for(SEEDED_WORDS)
    loc = f["location"]
    box = fitz.Rect(loc["x"], loc["y"], loc["x"] + loc["width"], loc["y"] + loc["height"])
    if (f["page"], f["sheet"], f["placed"]) != (6, "A401", True) or not any(box.intersects(s) for s in spots):
        bad.append(f"the finding is on page {f['page']} sheet {f['sheet']} at {loc}, not at the seeded words on A401 p.6")
    related = f.get("related") or []
    if not related or related[0].get("sheet") != "A100" or related[0].get("page") != 2:
        bad.append(f"the note it is compared against is not given as A100 p.2: {related}")
    export = rec["export"]
    if export is None or out.get("export_kind") != "annotated_plan":
        return bad + [f"no annotated export ({out.get('export_kind')!r})"]
    sheets = [p for p in export["pages"] if p["width"] > 1000]
    if len(sheets) != 7:
        return bad + [f"{len(sheets)} drawing pages in the export, expected 7"]
    marks = lambda i: " ".join(a["content"] for a in sheets[i]["annotations"])  # noqa: E731
    if not any(a["type"] == "Square" and a["content"].startswith(f["finding_id"] + ":") for a in sheets[5]["annotations"]):
        bad.append("the finding is not boxed on A401")
    if f"{f['finding_id']} (compare)" not in marks(1):
        bad.append("the compared note is not labelled on A100")
    if f"{f['finding_id']} (sheet A401, p.6)" not in marks(5):
        bad.append("A401 does not say what the mark is")
    ratio = export["bytes"] / source.stat().st_size
    rec["export"]["ratio_to_source"] = round(ratio, 3)
    if ratio > 1.25:
        bad.append(f"the annotated export is {ratio:.2f}x its source, over the 1.25x bound")
    return bad


def judge_scan(ingest: dict, rec: dict) -> list:
    out, bad = rec["output"], []
    if ingest["sheets_via_ocr"] != 1:
        bad.append(f"{ingest['sheets_via_ocr']} sheet(s) read by OCR, expected 1")
    cov = out.get("sheet_coverage") or []
    if len(cov) != 1 or cov[0].get("extraction_method") != "ocr_text":
        bad.append(f"the review did not read the scan from its OCR text: {[c.get('extraction_method') for c in cov]}")
    if any(f.get("placed") for f in out.get("findings") or []):
        bad.append("a finding on a scan claims a precise spot")
    return bad


def baseline_record(rec: dict) -> dict:
    out = rec["output"]
    return {"sheets_reviewed": out.get("sheets_reviewed"), "findings": len(out.get("findings") or []),
            "vision_tally_from_log": rec["log"], "limits": out.get("limits"),
            "export_bytes": (rec["export"] or {}).get("bytes"), "export_pages": len((rec["export"] or {}).get("pages") or [])}


# --------------------------------------------------------------------------------------------- main
def parse_args(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true", help="read-only checks; uploads nothing, calls no model")
    mode.add_argument("--execute", action="store_true", help="the real run")
    ap.add_argument("--pdf", help="the drawing set (cases 1 and 3)")
    ap.add_argument("--pdf2", help="the written document (case 2)")
    ap.add_argument("--out", required=True, help="directory for the result files (private)")
    ap.add_argument("--criteria", help="JSON file with the private pass criteria (not needed with --baseline-compatible)")
    ap.add_argument("--config", help="config file to load read-only (sets ALIS_CONFIG_PATH)")
    ap.add_argument("--only", help="comma-separated cases to run, from 1,2,3,4,5 (default 1,2,3,5)")
    ap.add_argument("--with-ocr", action="store_true", help="also run case 4: one synthetic scan through the real OCR service")
    ap.add_argument("--baseline-compatible", action="store_true",
                    help="previous release: ingest --pdf, run its Plan Review, record what it raised and the export size")
    ap.add_argument("--model", help="model name to request, as the BFF passes the user's selection (default: none)")
    ap.add_argument("--max-vision-calls", type=int, default=DEFAULT_MAX_VISION_CALLS,
                    help=f"hard stop on calls to the vision model across the whole run (default {DEFAULT_MAX_VISION_CALLS})")
    ap.add_argument("--ingest-timeout", type=float, default=600.0)
    ap.add_argument("--review-timeout", type=float, default=1800.0)
    ap.add_argument("--forbid-root", action="append", default=list(G.DEFAULT_FORBIDDEN_ROOTS),
                    help="a tree this must never run from (repeatable)")
    return ap.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.config:
        os.environ["ALIS_CONFIG_PATH"] = args.config
    os.environ.setdefault("ALIS_CONFIG", "spark")
    redis_guard = G.RedisGuard()
    try:
        from config.loader import load_config
        cfg = load_config()
        print(f"config: environment {cfg.get('_environment')!r}, project root {cfg.get('_project_root')}")
        redis_guard.install()
        before, crit, files, cases = preflight(args, cfg)
        if args.preflight:
            print("PREFLIGHT OK - nothing uploaded, no model called")
            return 0
        return execute(args, cfg, before, crit, files, cases, redis_guard)
    except G.Abort as e:
        print(f"ABORT: {e}")
        return 2
    finally:
        redis_guard.remove()


def execute(args, cfg, before, crit, files, cases, redis_guard) -> int:
    from app.uploads import sessions
    from app.uploads.policy import uploads_root

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    os.makedirs(args.out, exist_ok=True)
    name = f"real-model-plan-gate-{stamp}-{uuid.uuid4().hex[:8]}"
    json_path, text_path = os.path.join(args.out, f"{name}.json"), os.path.join(args.out, f"{name}.summary.txt")
    for p in (json_path, text_path):
        if os.path.exists(p):
            G.fail(f"output already exists: {p}")
    budget = VisionBudget(args.max_vision_calls)
    run = {"started": stamp, "tree": str(TREE), "imported_from": files, "config_environment": cfg.get("_environment"),
           "baseline_compatible": bool(args.baseline_compatible), "cases_selected": cases, "before": before,
           "sessions": [], "cases": {}, "aborted": None}
    made: list = []
    scratch = None
    t_run = time.time()

    def close(case: str, title: str, failures: list, **record) -> None:
        run["cases"][case] = {"title": title, "verdict": "PASS" if not failures else "FAIL", "failures": failures, **record}
        print(f"  [{run['cases'][case]['verdict']}] case {case} {title}" + "".join(f"\n         FAILED: {x}" for x in failures), flush=True)

    def session(label: str, pdf: str) -> tuple:
        sid = new_session(cfg, before, label, stamp)
        made.append(sid)
        run["sessions"].append(sid)
        info = G.ingest(cfg, sid, pdf, args.ingest_timeout)
        print(f"ingest ({label}): {json.dumps(info)}", flush=True)
        return sid, info

    try:
        try:
            from training.rag.retrieval import make_retriever
            curated = make_retriever(cfg)
            if {"4", "5"} & set(cases):
                from fixtures.plan_review import make_plan_sets
                uploads_root(cfg).parent.mkdir(parents=True, exist_ok=True)
                scratch = Path(tempfile.mkdtemp(prefix="plan-gate-fixture-", dir=str(uploads_root(cfg).parent)))
            if {"1", "3"} & set(cases):
                sid, info = session("1", args.pdf)
                read = saved_read(cfg, sid)
                if "1" in cases:
                    close("1", "drawing set: recognition at ingest", judge_drawing_set(info, read, crit["drawing_set"]),
                          ingest=info, read=read)
                if "3" in cases:
                    print("case 3: Plan Review with the real vision model ...", flush=True)
                    rec = review(cfg, sid, curated, budget, "3", args.model, args.review_timeout, args.out, name)
                    if args.baseline_compatible:
                        close("3", "previous release: Plan Review (recorded, not judged)", [], ingest=info,
                              review=rec, recorded=baseline_record(rec))
                    else:
                        close("3", "Plan Review: coverage, rejected candidates, honest export",
                              judge_review(rec, crit["review"]["coverage_records"], crit["review"]["report_only_max_bytes"]),
                              ingest=info, review=rec)
            if "2" in cases:
                sid, info = session("2", args.pdf2)
                read = saved_read(cfg, sid)
                close("2", "written document: not drawings, flags explained",
                      judge_written_document(info, read, crit["written_document"]), ingest=info, read=read)
            if "5" in cases:
                built = make_plan_sets.build(scratch / "sets")
                source = make_plan_sets.with_shared_image(scratch / "sets" / built["level_conflict"]["file"],
                                                          scratch / "level_conflict.pdf")
                sid, info = session("5", str(source))
                print("case 5: Plan Review of the synthetic seeded set ...", flush=True)
                rec = review(cfg, sid, curated, budget, "5", args.model, args.review_timeout, args.out, name)
                close("5", "synthetic seeded conflict: found, marked, export size",
                      judge_review(rec, 7, 10 ** 9) + judge_seeded(rec, source), ingest=info, review=rec,
                      source_bytes=source.stat().st_size)
            if "4" in cases:
                source = make_plan_sets.raster_only_sheet(scratch / "scan_sheet.pdf")
                try:
                    sid, info = session("4", str(source))
                    print("case 4: Plan Review of the synthetic scan ...", flush=True)
                    rec = review(cfg, sid, curated, budget, "4", args.model, args.review_timeout, args.out, name)
                    texts = sessions.upload_texts(cfg, sid)
                    close("4", "synthetic scan: real OCR, then review", judge_scan(info, rec), ingest=info, review=rec,
                          ocr_text_chars=sum(len(t) for pages in texts.values() for t in pages.values()),
                          read=saved_read(cfg, sid))
                except G.Abort as e:
                    if "budget" in str(e):
                        raise
                    close("4", "synthetic scan: real OCR, then review", [f"did not complete: {e}"])
        except G.Abort as e:
            run["aborted"] = str(e)
        except Exception as e:  # noqa: BLE001 - recorded; cleanup and the report still happen
            run["aborted"] = f"{type(e).__name__}: {e}"
    finally:
        for sid in made:
            try:
                sessions.drop(cfg, sid)
                print(f"temporary session {sid} dropped")
            except Exception as e:  # noqa: BLE001 - reported below, never masks the run's own outcome
                print(f"WARNING: cleanup of {sid} failed: {e!r} - remove it manually")
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)

    after = G.snapshot(cfg)
    problems = []
    if after["runner_enabled"]:
        problems.append("queue runner policy reads enabled after the run")
    if after["collections"] != before["collections"]:
        problems.append(f"vector collections changed: {sorted(set(after['collections']) ^ set(before['collections']))}")
    if after["curated_points"] != before["curated_points"]:
        problems.append(f"curated point count changed: {before['curated_points']} -> {after['curated_points']}")
    left = [sid for sid in made if (uploads_root(cfg) / sid).exists()]
    if left:
        problems.append(f"temporary spool directories still present: {left}")
    if scratch is not None and scratch.exists():
        problems.append(f"fixture directory still present: {scratch}")
    if redis_guard.refused:
        problems.append(f"this process attempted Redis command(s): {sorted(set(redis_guard.refused))}")

    failed = [c for c, r in run["cases"].items() if r["verdict"] == "FAIL"]
    not_run = [c for c in cases if c not in run["cases"]]
    run.update(after=after, cleanup_problems=problems, vision_calls=len(budget.calls), vision_budget=budget.budget,
               vision_seconds=round(sum(c.get("seconds", 0) for c in budget.calls), 1),
               wall_seconds=round(time.time() - t_run, 1), redis_refused=len(redis_guard.refused), cases_not_run=not_run)
    if run["aborted"] or problems or not_run:
        run["result"] = "ABORTED" if run["aborted"] or not_run else "CLEANUP NOT VERIFIED"
        code = 2
    elif failed:
        run["result"], code = f"FAIL ({len(failed)} of {len(cases)}: {', '.join(failed)})", 1
    else:
        run["result"], code = f"PASS ({len(cases)} of {len(cases)})", 0
    with open(json_path, "x", encoding="utf-8") as f:           # 'x': never overwrite an earlier record
        json.dump(run, f, default=str, indent=2, ensure_ascii=False)
    with open(text_path, "x", encoding="utf-8") as f:
        f.write(summary_text(run))
    print(f"after:  {json.dumps(after)}")
    if not_run:
        print(f"  NOT RUN: {', '.join(not_run)}")
    if run["aborted"]:
        print(f"ABORT: {run['aborted']}")
    for p in problems:
        print(f"CLEANUP PROBLEM: {p}")
    print(f"vision calls: {len(budget.calls)} of {budget.budget} ({run['vision_seconds']}s in the model); wall {run['wall_seconds']}s")
    print(f"results (private): {json_path}")
    print(f"RESULT: {run['result']}")
    return code


def summary_text(run: dict) -> str:
    """The private, readable record: verdicts, the coverage table, and what the model raised, kept and dropped."""
    lines = [f"real-model plan gate  {run['started']}  tree {run['tree']}",
             f"cases {', '.join(run['cases_selected'])}{'  BASELINE-COMPATIBLE' if run['baseline_compatible'] else ''}",
             f"vision calls {run['vision_calls']} of {run['vision_budget']} ({run['vision_seconds']}s in the model); "
             f"wall {run['wall_seconds']}s; redis commands refused {run['redis_refused']}", ""]
    for case, r in sorted(run["cases"].items()):
        lines.append(f"[{r['verdict']}] case {case}  {r['title']}")
        lines += [f"       FAILED: {x}" for x in r["failures"]]
        if r.get("ingest"):
            lines.append(f"       ingest: {json.dumps(r['ingest'])}")
        for s in (r.get("read") or {}).get("sheets") or []:
            calls = "; ".join(f"{c['label'] or c['kind']} {c['value']} x{c['occurrences']}" for c in s["callouts"])
            lines.append(f"       p{s['page']:>2}  {str(s['number_read']):<8} {str(s['title']):<44} {s['type']:<10} {calls}")
        for f in (r.get("read") or {}).get("flags") or []:
            lines.append(f"       flagged p{f['page']}: {f['code']}")
        rec = r.get("review")
        if rec:
            out = rec["output"]
            calls = rec["vision_calls"]
            lines.append(f"       review: {rec['seconds']}s; vision calls {len(calls)} "
                         f"({sum(1 for c in calls if c['kind'] == 'sheet read')} reads, "
                         f"{sum(1 for c in calls if c['kind'] == 'second look')} second looks); tally {out.get('vision') or rec['log']}")
            lines.append(f"       sheets: indexed {out.get('sheets_indexed')}, examined {out.get('sheets_examined')}, "
                         f"checked {out.get('sheets_checked')}; export {out.get('export_kind')} "
                         f"{(rec['export'] or {}).get('bytes')} bytes")
            for c in out.get("sheet_coverage") or []:
                did = ", ".join(f"{k['check']}({k['examined']})" for k in c["checks"] if k["status"] == "completed")
                off = ", ".join(f"{k['check']}:{k['status']}" for k in c["checks"] if k["status"] in ("skipped", "failed"))
                lines.append(f"       p{c['page']:>2}  {str(c['sheet']):<8} {str(c['sheet_title'])[:40]:<40} {c['category']:<13} "
                             f"{c['extraction_method']:<10} indexed={c['indexed']} examined={c['examined']} checked={c['checked']} "
                             f"-> {c['result']}  [{did}] {off}")
            for f in out.get("findings") or []:
                lines.append(f"       KEPT {f['finding_id']} p{f['page']} sheet {f.get('sheet')} ({f['basis']}): {f['issue']}")
            for x in out.get("rejected_candidates") or []:
                lines.append(f"       DROPPED {x['candidate_id']} p{x['page']} sheet {x.get('sheet')} [{x['reason']}]: {x['claim']}")
                if x.get("verifier_note"):
                    lines.append(f"               second look: {x['verifier_note']}")
            if run["baseline_compatible"]:
                lines.append("       raw replies of the vision model (the previous release keeps no record of them):")
                for c in calls:
                    lines.append(f"         [{c['kind']}, {c.get('seconds')}s] {str(c.get('reply') or c.get('error'))[:1200]}")
        lines.append("")
    lines.append("cleanup: " + ("verified" if not run["cleanup_problems"] else "; ".join(run["cleanup_problems"])))
    lines.append(f"RESULT: {run['result']}")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    sys.exit(main())
