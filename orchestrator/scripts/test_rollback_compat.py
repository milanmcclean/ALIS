"""Rollback compatibility: files written by this code must still be usable by the code it replaces.

After an install, new uploads leave a `session.json` and `document_set.json` on disk, and reviews leave PlanReview
results in the result store. If the install is rolled back, the PREVIOUS code has to load them. This writes those
files with the current tree from a synthetic set, then, in a separate process that imports only the previous
tree, loads the session, reads the upload's saved text, validates the saved set and the stored review result, and runs a Plan Review over the session.

The previous tree is named by ALIS_BASELINE_ROOT (the orchestrator directory of the release being replaced).
Without it there is nothing to compare against, and the script says so and exits 2: that is "not run", not a pass.
Run: ALIS_BASELINE_ROOT=/path/to/previous/orchestrator .venv/bin/python scripts/test_rollback_compat.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

OLD_SIDE = r'''
import json, sys
from datetime import datetime, timezone
from pathlib import Path
root, uploads, sid, result_file = sys.argv[1:5]
sys.path.insert(0, root)
import app
assert Path(app.__file__).resolve().is_relative_to(Path(root).resolve()), app.__file__
from app.uploads import sessions
from app.agents.tasks.plan_review import PlanReviewAgent
from schemas.common import ModelTier
from schemas.document import DocumentSet
from schemas.jobs import Job, JobInput
from schemas.markup import PlanReview
cfg = {"paths": {"uploads": uploads}, "agent_modules": []}
out = {"app": app.__file__}
rec = sessions.read(cfg, sid)
out["session_loads"] = bool(rec) and list(rec["uploads"].values())[0]["state"] == "complete"
docs = sessions.documents(cfg, sid)
ds = docs["document_set"]
out["set_loads"] = ds is not None and docs["unavailable"] == [] and docs["pending"] == []
out["sheets"] = [(s.sheet_number, s.sheet_type.value, s.title_block.sheet_title.value if s.title_block.sheet_title else None) for s in ds.sheets]
out["callouts"] = sum(len(s.callouts) for s in ds.sheets)
out["flagged"] = ds.extraction_summary.values_flagged_unverified
out["coverage"] = sessions.coverage(cfg, sid)
out["texts"] = {k: len(v) for k, v in sessions.upload_texts(cfg, sid).items()}
raw = json.loads((Path(uploads) / sid / "document_set.json").read_text())
part = list(raw["uploads"].values())[0]["document_set"]
out["raw_validates"] = len(DocumentSet.model_validate(part).sheets)
out["round_trip"] = DocumentSet.model_validate(DocumentSet.model_validate(part).model_dump(mode="json")).project_id == part["project_id"]
stored = json.loads(Path(result_file).read_text())
review = PlanReview.model_validate(stored)
out["review_validates"] = (review.sheets_reviewed, len(review.findings), review.annotated_file)
out["review_round_trip"] = PlanReview.model_validate(review.model_dump(mode="json")).summary == stored["summary"]
now = datetime.now(timezone.utc)
job = Job(job_id="job-old-code", created_at=now, updated_at=now, application="plan_review", model_tier=ModelTier.vision,
          input=JobInput(instruction="Review this conversation's plan.", parameters={"session_id": sid}))
res = PlanReviewAgent(cfg).handle(job, ask=lambda content, max_tokens: '{"problems": []}')
out["old_review_runs"] = (res.detail, res.output.get("sheets_reviewed"), len(res.output.get("findings") or []))
print("RESULT " + json.dumps(out))
'''


def main() -> None:
    baseline = os.environ.get("ALIS_BASELINE_ROOT")
    if not baseline or not (Path(baseline) / "app" / "uploads" / "sessions.py").is_file():
        print("=== test_rollback_compat: NOT RUN (set ALIS_BASELINE_ROOT to the previous release's orchestrator directory) ===")
        sys.exit(2)
    from fixtures.plan_review import harness
    from fixtures.plan_review.make_plan_sets import build
    check = harness.Checks("test_rollback_compat")
    tmp = Path(tempfile.mkdtemp(prefix="rollback-compat-"))
    manifest = build(tmp / "sets")
    cfg = harness.config(tmp / "uploads")
    sid = "conv-rollback-compat-01"
    new = harness.ingest(cfg, sid, tmp / "sets" / manifest["level_conflict"]["file"])
    res, _ = harness.review(cfg, sid, "job-new-code")
    result_file = tmp / "stored-plan-review.json"
    result_file.write_text(json.dumps(res.output))
    saved = json.loads((Path(cfg["paths"]["uploads"]) / sid / "document_set.json").read_text())
    first = list(saved["uploads"].values())[0]["document_set"]["sheets"][1]
    check("the files under test really carry the new fields",
          "page" in first and "flags" in first and "occurrences" in first["callouts"][0] and "sheet_coverage" in res.output
          and "rejected_candidates" in res.output and len(res.output["findings"]) == 1)

    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    run = subprocess.run([sys.executable, "-c", OLD_SIDE, str(Path(baseline).resolve()), cfg["paths"]["uploads"], sid, str(result_file)],
                         capture_output=True, text=True, cwd=str(tmp), env=env, timeout=300)
    line = next((x for x in run.stdout.splitlines() if x.startswith("RESULT ")), None)
    if not check("the previous code runs over the new files without an error", run.returncode == 0 and line is not None,
                 (run.stderr or run.stdout)[-900:]):
        check.finish()
    old = json.loads(line[7:])
    print(f"  (previous code imported from {old['app']})")
    check("it loads the session manifest", old["session_loads"])
    check("it loads the saved document set, nothing reported unavailable", old["set_loads"])
    check("it sees the same sheets, numbers, types and titles the new code saved",
          [tuple(x) for x in old["sheets"]] == [(r["sheet_number"], r["sheet_type"], r["sheet_title"]) for r in new["sheets"]], str(old["sheets"]))
    check("it sees every callout and the same flagged count", old["callouts"] == sum(r["callouts"] for r in new["sheets"])
          and old["flagged"] == new["flagged"]["count"], f"{old['callouts']} {old['flagged']}")
    check("session coverage reads the same", old["coverage"]["sheets_indexed"] == 7 and old["coverage"]["pending"] == 0, str(old["coverage"]))
    check("the saved set validates against the previous schema, and survives a round trip through it", old["raw_validates"] == 7 and old["round_trip"])
    check("reading saved sheet text works (none is saved for text-layer sheets, as before)", old["texts"] == {}, str(old["texts"]))
    check("a stored PlanReview result validates against the previous schema", old["review_validates"] == [7, 1, "job-new-code.pdf"], str(old["review_validates"]))
    check("and round-trips through it", old["review_round_trip"])
    check("the previous Plan Review runs over the session and completes", old["old_review_runs"][0] == "plan review"
          and old["old_review_runs"][1] == 7, str(old["old_review_runs"]))
    check.finish()


if __name__ == "__main__":
    main()
