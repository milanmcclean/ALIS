"""Deterministic contract tests for persisted, public multi-step workflow state."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.workflow import WorkflowTrace

saved = []
trace = WorkflowTrace("research", saved.append)
trace.add("plan", "Plan")
trace.add("lookup", "Retrieve evidence", ["plan"])
trace.add("verify", "Verify provenance", ["lookup"])
assert saved[-1]["steps"][1]["state"] == "pending"
try:
    trace.start("lookup")
except RuntimeError:
    pass
else:
    raise AssertionError("a dependent step started before its prerequisite")
trace.start("plan")
trace.finish("plan", "two bounded steps planned")
trace.start("lookup")
trace.finish("lookup", "3 source passages; supported")
trace.start("verify")
trace.finish("verify", "provenance recorded")
public = trace.public()
assert public["state"] == "completed"
assert [step["state"] for step in public["steps"]] == ["completed"] * 3
assert all(len(step.get("outcome", "")) <= 240 for step in public["steps"])
assert "reasoning" not in str(public).lower()
print("[PASS] workflow trace dependencies, transitions, bounded outcomes, and public serialization")

approval = WorkflowTrace("approval", saved.append)
approval.add("read", "Read source")
approval.add("export", "Export report", ["read"])
approval.start("read", timeout_s=5)
approval.finish("read", "source evidence collected")
assert approval._get("read").receipt
approval.needs_approval("export", "human sign-off is required before export")
assert approval.public()["state"] == "waiting_approval"
try:
    approval.start("export")
except RuntimeError:
    pass
else:
    raise AssertionError("approval-gated step started without approval")
approval.approve("export", "reviewer-1")
approval.start("export")
approval.fail("export", "artifact service unavailable")
assert approval.expired("export") is False
approval.retry("export")
approval.start("export", timeout_s=0.01)
assert approval.expired("export", now=10**12)
assert approval.enforce_deadline("export", now=10**12)
assert approval.public()["state"] == "failed"
approval.retry("export")
approval.start("export")
approval.finish("export", "report validated")
assert approval.public()["state"] == "completed"
restored = WorkflowTrace.restore(approval.public())
assert restored.public() == approval.public()
print("[PASS] workflow approval, receipts, retry, deadlines, and restart restoration")
