"""What a task agent says about itself: its application name, tier, and optional UI modes.

The registry, the tier policy, and GET /capabilities are all derived from these declarations, so adding
an agent is one file. A name that's already taken is refused rather than replaced: a module can add a
capability, but it can't take over one that exists (document_ingest above all, whose jobs only POST
/uploads may create). This only records. Which modules get imported is decided in registry.py.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

from schemas.common import ModelTier
from schemas.jobs import APPLICATION_NAME_PATTERN

from .base import TaskAgent

INPUT_KINDS = ("text", "file")


@dataclass(frozen=True)
class UIMode:
    """How an application appears in the UI. `id` defaults to the application name, and `parameters` are
    the Job parameters this mode sends. `hidden` keeps a routing target out of the capability list, and
    `order` sets where it sits among the others."""
    label: str
    blurb: str
    input: str = "text"
    id: Optional[str] = None
    parameters: dict = field(default_factory=dict)
    hidden: bool = False
    order: int = 100


@dataclass(frozen=True)
class Capability:
    application: str
    agent: type
    tier: ModelTier
    modes: tuple = ()
    created_by: Optional[str] = None  # set when only that route may create these jobs, never POST /jobs
    feature: Optional[str] = None     # a config key that must be true, or this is on hold: unlisted and refused


# Live tables. registry.py re-exports them, and every declaration below fills them.
CAPABILITIES: dict[str, Capability] = {}
APPLICATION_MAP: dict[str, type[TaskAgent]] = {}
AGENTS_BY_NAME: dict[str, type[TaskAgent]] = {}


def _same_class(a: type, b: type) -> bool:
    """A re-imported module redefines its class. That's the same declaration, not a takeover."""
    return (a.__module__, a.__qualname__) == (b.__module__, b.__qualname__)


def _claim_agent_name(cls: type, name: str) -> None:
    holder = AGENTS_BY_NAME.get(name)
    if holder is not None and not _same_class(holder, cls):
        raise ValueError(f"agent name {name!r} is already declared by {holder.__module__}")


def _require_agent(cls) -> None:
    if not (isinstance(cls, type) and issubclass(cls, TaskAgent)):
        raise TypeError(f"{cls!r} is not a TaskAgent subclass")


def _check_mode(application: str, mode: UIMode, seen: set[str], cls: type) -> None:
    mode_id = mode.id or application
    if mode.input not in INPUT_KINDS:
        raise ValueError(f"mode {mode_id!r}: input must be one of {INPUT_KINDS}, not {mode.input!r}")
    if not (mode.label.strip() and mode.blurb.strip()):
        raise ValueError(f"mode {mode_id!r} needs a label and a blurb")
    if mode_id in seen:
        raise ValueError(f"mode {mode_id!r} is declared twice")
    seen.add(mode_id)
    for cap in CAPABILITIES.values():
        if _same_class(cap.agent, cls) and cap.application == application:
            continue
        if any((m.id or cap.application) == mode_id for m in cap.modes):
            raise ValueError(f"mode {mode_id!r} is already declared by application {cap.application!r}")


def capability(application, *, tier: ModelTier, mode: Optional[UIMode] = None, modes: tuple = (),
               created_by: Optional[str] = None, feature: Optional[str] = None):
    """Class decorator: this agent serves `application` at `tier`. Stack it for an agent that serves two.
    Everything is checked before anything is recorded, so a refused declaration leaves no trace."""
    name = application.value if isinstance(application, Enum) else application
    declared = tuple(modes) + ((mode,) if mode else ())

    def deco(cls: type) -> type:
        _require_agent(cls)
        if not (isinstance(name, str) and re.fullmatch(APPLICATION_NAME_PATTERN, name)):
            raise ValueError(f"bad application name {name!r}: must match {APPLICATION_NAME_PATTERN}")
        if not isinstance(tier, ModelTier):
            raise TypeError(f"application {name!r}: tier must be a ModelTier, not {tier!r}")
        if created_by and declared:
            raise ValueError(f"application {name!r} is created by {created_by} only, so it can't offer a UI mode")
        holder = CAPABILITIES.get(name)
        if holder is not None and not _same_class(holder.agent, cls):
            raise ValueError(f"application {name!r} is already declared by {holder.agent.__module__}")
        agent_name = name if cls.name == TaskAgent.name else cls.name
        _claim_agent_name(cls, agent_name)
        seen: set[str] = set()
        for m in declared:
            _check_mode(name, m, seen, cls)

        cls.name = agent_name
        if "application" not in cls.__dict__:
            cls.application = name
        CAPABILITIES[name] = Capability(name, cls, tier, declared, created_by, feature)
        APPLICATION_MAP[name] = cls
        AGENTS_BY_NAME[agent_name] = cls
        return cls
    return deco


def named_agent(cls: type) -> type:
    """Class decorator: reachable by name only. For an agent another agent dispatches to, with no
    application of its own."""
    _require_agent(cls)
    _claim_agent_name(cls, cls.name)
    AGENTS_BY_NAME[cls.name] = cls
    return cls


def mode_rows() -> list[dict]:
    """Every declared UI mode, in `order`, in the shape the BFF serves to the UI."""
    rows = []
    for cap in CAPABILITIES.values():
        for m in cap.modes:
            row = {"id": m.id or cap.application, "label": m.label, "application": cap.application,
                   "parameters": dict(m.parameters), "blurb": m.blurb, "input": m.input}
            if m.hidden:
                row["hidden"] = True
            if cap.feature:
                row["feature"] = cap.feature
            rows.append((m.order, row["id"], row))
    return [r for _, _, r in sorted(rows, key=lambda x: x[:2])]


def snapshot() -> tuple:
    return dict(CAPABILITIES), dict(APPLICATION_MAP), dict(AGENTS_BY_NAME)


def restore(saved: tuple) -> None:
    for table, old in zip((CAPABILITIES, APPLICATION_MAP, AGENTS_BY_NAME), saved):
        table.clear()
        table.update(old)
