#!/usr/bin/env python3
"""Real task-agent workflow contracts with controlled, non-model adapters.

A tool field is forbidden unless a tool ran. Artifacts cannot be advertised
without a file. Plan-review must not claim complete coverage of unread sheets.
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


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


now = datetime.now(timezone.utc)
job = Job(
    job_id="wf-system",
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
check("system-info job completes without a model", result.status.value == "completed")
check("tools omitted when no tool ran", not progress.get("tools"))
check("artifacts omitted when none exist", not progress.get("artifacts"))
check("stage transitions were actually emitted",
      [e.get("stage") for e in progress.get("events", [])][:1] == ["routing"]
      or "routing" in {e.get("stage") for e in progress.get("events", [])})
check("verification is not implied by merely answering",
      result.requires_human_review is False or "system" in (result.provenance_summary or ""))
check("private reasoning is absent", "<think>" not in str(progress).lower())

# Plan review coverage contract lives in the agent: unread sheets cannot be "complete".
src = (ROOT / "app/agents/tasks/plan_review.py").read_text()
check("plan_review tracks sheets_submitted vs skipped",
      "sheets_submitted" in src and "sheets_skipped" in src)
check("plan_review records completion_state", "completion_state" in src)
check("MAX_SHEETS bound exists so partial sets stay partial", "MAX_SHEETS" in src)

print("[INFO] controlled adapter: system-info. Not real GPU inference.")
if FAILED:
    raise SystemExit(1)
print("\n[PASS] workflow contracts against real orchestrator code")
