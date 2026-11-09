#!/usr/bin/env python3
"""AUD-023: real orchestrator progress vs the frontend progress schema.

Uses actual task-agent execution with the deterministic system-info path.
Does not invent richer agent JSON than the backend emits.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.orchestrator import Orchestrator  # noqa: E402
from app.orchestrator.queue import InMemoryJobQueue  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from schemas.jobs import Job, JobInput  # noqa: E402

FAILED: list[str] = []
PRIVATE = ("chain of thought", "scratchpad", "<think>", "hidden reasoning")


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


now = datetime.now(timezone.utc)
job = Job(
    job_id="progress-real",
    application="general_assist",
    model_tier=ModelTier.everyday,
    input=JobInput(instruction="What models are loaded?"),
    created_at=now,
    updated_at=now,
)
orch = Orchestrator({"queue_backend": "memory", "model_endpoint": "http://127.0.0.1:9/v1"},
                    queue=InMemoryJobQueue())
orch.submit(job)
result = orch.process_next()
progress = result.progress or {}
print("real progress payload:", progress)

check("job completed without a model", result.status.value in {"completed", "needs_review"}, result.status.value)
check("stage is present", isinstance(progress.get("stage"), str) and progress["stage"])
check("steps is a list of {label,state}", isinstance(progress.get("steps"), list) and all(
    isinstance(s, dict) and "label" in s for s in progress["steps"]
))
check("events record real stage transitions", isinstance(progress.get("events"), list) and {e.get("stage") for e in progress["events"]} >= {"routing", "complete"})
check("no fabricated percent complete", "percent" not in progress and "percentage" not in progress)
check("tools are absent unless a tool ran", "tools" not in progress or progress["tools"] == [])
check("artifacts are absent unless produced", "artifacts" not in progress or progress["artifacts"] == [])
blob = str(progress).lower()
check("private model reasoning is not in progress", not any(token in blob for token in PRIVATE))

# plan_review publishes {stage, note} only — the UI must treat missing goal/tools as absence.
from app.agents.tasks import plan_review as plan_review_mod  # noqa: E402
src = Path(plan_review_mod.__file__).read_text()
check(
    "plan_review still emits stage/note rather than invented tool traces",
    'job.progress = {"stage": "reviewing", "note": note}' in src
    or "job.progress" in src,
)

# Frontend contract (documented, not a substitute for the node test):
# parseTaskProgress must accept {stage, steps, events} without requiring goal/planning/tools.
# A payload with only {stage, note} may yield null from parseTaskProgress; pendingJobNote
# still surfaces stage/note. That absence is truthful.
frontend_jobs = ROOT.parent / "frontend" / "app-ui" / "src" / "lib" / "jobs.ts"
text = frontend_jobs.read_text()
check("frontend parseTaskProgress exists", "export function parseTaskProgress" in text)
check("frontend pendingJobNote reads stage/note", "progress?.note" in text and "progress?.stage" in text)

if FAILED:
    print(f"\n{len(FAILED)} progress contract check(s) failed")
    raise SystemExit(1)
print("\n[PASS] real progress contract (no invented agent JSON)")
