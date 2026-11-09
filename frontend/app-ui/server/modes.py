"""The platform's capabilities, presented as named modes (not model ids).

Each mode maps to a backend application name (+ optional Job parameters). The UI
renders `label`/`blurb`; the BFF uses `application`/`parameters` to build the Job.
`input` tells the UI whether the mode expects a text instruction or a file (file
modes are wired but file upload is stubbed in the skeleton — see PREBUILD-LOG).

The orchestrator is the source of truth: its agents declare their modes, and LiveModes
serves those from GET /capabilities. MODES below is the fallback that keeps the UI
loading while the orchestrator is down. It's a copy of what the built-in agents
declare, and orchestrator/scripts/test_registry.py fails if the two drift apart.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Optional

log = logging.getLogger("uvicorn.error")

MODES = [
    {
        # The general assistant. This is NOT a sidebar capability — it IS the
        # neutral home. Kept here only as the routing target for prompts sent
        # from the home (and to restore old general-assist conversations);
        # `hidden` keeps it out of the sidebar CAPABILITIES list.
        "id": "general_assist",
        "label": "Assistant",
        "application": "general_assist",
        "parameters": {},
        "blurb": "General help, grounded in the corpus.",
        "input": "text",
        "hidden": True,
    },
    {
        "id": "knowledge_qa",
        "label": "Grounded Q&A",
        "application": "general_assist",
        "parameters": {"mode": "knowledge_qa"},
        "blurb": "Answers grounded in the private corpus, with citations.",
        "input": "text",
    },
    {
        "id": "research",
        "label": "Research",
        "application": "general_assist",
        "parameters": {"mode": "research"},
        "blurb": "Compare past work in the organization's archive. Web search is not enabled here.",
        "input": "text",
    },
    {
        "id": "checklist_draft",
        "label": "Checklist Drafting",
        "application": "checklist_draft",
        "parameters": {},
        "blurb": "Check a document set against a checklist and draft from it.",
        "input": "text",
    },
    {
        "id": "plan_review",
        "label": "Plan Review",
        "application": "plan_review",
        "parameters": {},
        "blurb": "Flags possible problems on an uploaded plan, marked where they are, for you to check.",
        "input": "text",
    },
    {
        "id": "document_read",
        "label": "Document Extraction",
        "application": "document_read",
        "parameters": {},
        "blurb": "Ingest documents and extract structured fields, sheet by sheet.",
        "input": "file",
    },
    {
        "id": "rendering_refinement",
        "label": "Image Refinement",
        "application": "rendering_refinement",
        "parameters": {},
        "blurb": "Refine images on a local model.",
        "input": "file",
        "feature": "image_refinement_enabled",
    },
]

MODES_BY_ID = {m["id"]: m for m in MODES}
# Without the orchestrator, nothing says a feature flag is on, so those modes stay out of the list.
UNFLAGGED_MODES = [m for m in MODES if not m.get("feature")]


def _valid_mode(row: Any) -> bool:
    return (isinstance(row, dict)
            and all(isinstance(row.get(k), str) and row[k].strip() for k in ("id", "label", "application", "blurb"))
            and isinstance(row.get("parameters"), dict)
            and row.get("input") in ("text", "file")
            and isinstance(row.get("hidden", False), bool))


def clean_modes(body: Any) -> Optional[list[dict]]:
    """The usable modes from a /capabilities body, or None if there are none. Never trusts the shape."""
    rows = body.get("modes") if isinstance(body, dict) else None
    if not isinstance(rows, list):
        return None
    good = [r for r in rows if _valid_mode(r)]
    if len(good) < len(rows):
        log.warning("/capabilities: ignored %d malformed mode(s)", len(rows) - len(good))
    return good or None


class LiveModes:
    """The orchestrator's modes when it's reachable, else the static MODES. Cached, so a page load neither
    waits on a down orchestrator nor adds traffic per request. One thread refreshes at a time, and the
    others keep serving the current list. A failed fetch is cached too, more briefly."""

    def __init__(self, fetch: Callable[[], Any], ttl_live: float = 30.0, ttl_down: float = 10.0,
                 clock: Callable[[], float] = time.monotonic):
        self.fetch, self.ttl_live, self.ttl_down, self.clock = fetch, ttl_live, ttl_down, clock
        self._modes: Optional[list[dict]] = None
        self._expires = float("-inf")
        self._lock = threading.Lock()

    def _refresh(self) -> None:
        if not self._lock.acquire(blocking=False):
            return
        try:
            try:
                live = clean_modes(self.fetch())
            except Exception as e:  # noqa: BLE001 - any failure at all means the static list
                log.info("/capabilities unavailable, serving static modes: %r", e)
                live = None
            self._modes = live
            self._expires = self.clock() + (self.ttl_live if live else self.ttl_down)
        finally:
            self._lock.release()

    def current(self) -> list[dict]:
        if self.clock() >= self._expires:
            self._refresh()
        return self._modes or UNFLAGGED_MODES

    def by_id(self, mode_id: str) -> Optional[dict]:
        """A mode by id, from the current list, or the static one for a built-in id it doesn't carry."""
        for row in self.current():
            if row["id"] == mode_id:
                return row
        return MODES_BY_ID.get(mode_id)
