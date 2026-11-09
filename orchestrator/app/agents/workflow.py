"""Small, observable workflow trace used by multi-step task agents.

This is deliberately not chain-of-thought storage.  It records only the public execution
contract: step identity, dependencies, state, attempts, and a bounded outcome summary.  The
caller persists the projection in ``Job.progress`` after every transition, so reconnecting
clients see real work rather than a fabricated percentage.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import time
from typing import Callable


TERMINAL = {"completed", "failed", "skipped"}


@dataclass
class WorkflowStep:
    id: str
    label: str
    depends_on: list[str] = field(default_factory=list)
    state: str = "pending"
    attempts: int = 0
    outcome: str | None = None
    receipt: str | None = None
    deadline: float | None = None

    def public(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "depends_on": list(self.depends_on),
            "state": self.state,
            "attempts": self.attempts,
            **({"outcome": self.outcome} if self.outcome else {}),
            **({"receipt": self.receipt} if self.receipt else {}),
            **({"deadline": self.deadline} if self.deadline is not None else {}),
        }


class WorkflowTrace:
    """Dependency-aware, bounded workflow state with an optional persistence callback."""

    def __init__(self, workflow_id: str, persist: Callable[[dict], None] | None = None,
                 data: dict | None = None):
        self.workflow_id = workflow_id
        self.persist = persist or (lambda _state: None)
        self.steps: list[WorkflowStep] = []
        self.data: dict = dict(data or {})

    @classmethod
    def restore(cls, state: dict, persist: Callable[[dict], None] | None = None) -> "WorkflowTrace":
        """Rehydrate only the public checkpoint; no process-local agent objects are retained."""
        trace = cls(str(state.get("id") or "workflow"), persist, state.get("data") or {})
        for raw in state.get("steps") or []:
            step = WorkflowStep(
                id=str(raw["id"]), label=str(raw.get("label") or raw["id"]),
                depends_on=[str(dep) for dep in raw.get("depends_on") or []],
                state=str(raw.get("state") or "pending"), attempts=int(raw.get("attempts") or 0),
                outcome=str(raw["outcome"])[:240] if raw.get("outcome") else None,
                receipt=str(raw["receipt"]) if raw.get("receipt") else None,
                deadline=float(raw["deadline"]) if raw.get("deadline") is not None else None,
            )
            trace.steps.append(step)
        return trace

    def add(self, step_id: str, label: str, depends_on: list[str] | None = None) -> WorkflowStep:
        if any(step.id == step_id for step in self.steps):
            raise ValueError(f"duplicate workflow step: {step_id}")
        deps = list(depends_on or [])
        known = {step.id for step in self.steps}
        if any(dep not in known for dep in deps):
            raise ValueError(f"unknown workflow dependency for {step_id}: {deps}")
        step = WorkflowStep(step_id, label, deps)
        self.steps.append(step)
        self._save()
        return step

    def start(self, step_id: str, *, timeout_s: float | None = None) -> WorkflowStep:
        step = self._get(step_id)
        if any(self._get(dep).state != "completed" for dep in step.depends_on):
            raise RuntimeError(f"workflow dependencies are incomplete for {step_id}")
        if step.state == "waiting_approval":
            raise RuntimeError(f"workflow step awaits approval: {step_id}")
        if step.state in TERMINAL:
            return step
        step.state = "running"
        step.attempts += 1
        step.deadline = time.time() + float(timeout_s) if timeout_s is not None else None
        self._save()
        return step

    def finish(self, step_id: str, outcome: str, *, state: str = "completed") -> WorkflowStep:
        if state not in TERMINAL:
            raise ValueError(f"invalid terminal workflow state: {state}")
        step = self._get(step_id)
        step.state = state
        step.outcome = " ".join(str(outcome).split())[:240] or None
        step.deadline = None
        step.receipt = hashlib.sha256(f"{step.id}|{step.attempts}|{step.outcome or ''}".encode()).hexdigest()[:24]
        self._save()
        return step

    def completed(self, step_id: str) -> bool:
        return self._get(step_id).state == "completed"

    def set_data(self, key: str, value) -> None:
        """Store bounded, structured recovery data, never hidden model reasoning."""
        if not isinstance(key, str) or not key or len(key) > 64:
            raise ValueError("invalid workflow data key")
        self.data[key] = value
        self._save()

    def fail(self, step_id: str, outcome: str) -> WorkflowStep:
        return self.finish(step_id, outcome, state="failed")

    def needs_approval(self, step_id: str, reason: str) -> WorkflowStep:
        step = self._get(step_id)
        if step.state in TERMINAL:
            return step
        step.state = "waiting_approval"
        step.outcome = "approval required: " + " ".join(str(reason).split())[:220]
        self._save()
        return step

    def approve(self, step_id: str, approver: str) -> WorkflowStep:
        step = self._get(step_id)
        if step.state != "waiting_approval":
            raise RuntimeError(f"workflow step is not awaiting approval: {step_id}")
        step.state = "pending"
        step.outcome = "approved by " + " ".join(str(approver).split())[:120]
        self._save()
        return step

    def reject(self, step_id: str, reason: str) -> WorkflowStep:
        step = self._get(step_id)
        if step.state != "waiting_approval":
            raise RuntimeError(f"workflow step is not awaiting approval: {step_id}")
        return self.finish(step_id, "rejected: " + str(reason), state="failed")

    def retry(self, step_id: str) -> WorkflowStep:
        step = self._get(step_id)
        if step.state != "failed":
            raise RuntimeError(f"only failed workflow steps can be retried: {step_id}")
        step.state, step.outcome, step.receipt, step.deadline = "pending", "retry scheduled", None, None
        self._save()
        return step

    def expired(self, step_id: str, *, now: float | None = None) -> bool:
        step = self._get(step_id)
        return step.state == "running" and step.deadline is not None and (now or time.time()) >= step.deadline

    def enforce_deadline(self, step_id: str, *, now: float | None = None) -> bool:
        """Convert an expired running step into a durable retryable failure."""
        if not self.expired(step_id, now=now):
            return False
        self.fail(step_id, "step deadline exceeded")
        return True

    def public(self) -> dict:
        state = "failed" if any(s.state == "failed" for s in self.steps) else (
            "waiting_approval" if any(s.state == "waiting_approval" for s in self.steps) else (
                "completed" if self.steps and all(s.state in TERMINAL for s in self.steps) else "running"))
        return {"id": self.workflow_id, "state": state, "steps": [step.public() for step in self.steps],
                **({"data": self.data} if self.data else {})}

    def _get(self, step_id: str) -> WorkflowStep:
        for step in self.steps:
            if step.id == step_id:
                return step
        raise KeyError(step_id)

    def _save(self) -> None:
        self.persist(self.public())
