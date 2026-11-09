"""Task-agent registry: application name -> handler, derived from what the agents declare (declare.py).

Discovery is deliberately narrow. It imports the modules of this package, and the dotted module names an
operator lists in the config under `agent_modules`. There's no path loading, no entry points, and nothing
outside that list is ever imported, which keeps a sealed box sealed. An allowlisted module must already be
importable from the service's own sys.path.

A broken in-package module stops startup, as any import error here always has: it's shipped code, and
build.sh catches it. A broken allowlisted module is an operator's addition on a box that may have no
console, so it's rolled back and reported through /capabilities and /health. Its applications are refused.

knowledge_qa and research are general_assist interface MODES (dispatched inside GeneralAssistAgent), and
are also reachable directly by name through AGENTS_BY_NAME.
"""
from __future__ import annotations

import importlib
import pkgutil
import re
import sys
from enum import Enum
from typing import Callable, Optional

from schemas.common import ModelTier

from app.agents.core import Retriever, solve as core_solve
from app.obs import get_logger
from app.plugins import available, forget_tool, list_tools

from . import declare
from .base import TaskAgent
from .declare import AGENTS_BY_NAME, APPLICATION_MAP, CAPABILITIES, Capability

_log = get_logger(__name__)

# A dotted Python module name. Rules out paths and anything else importlib would treat specially.
_MODULE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*")

_loaded_modules: set[str] = set()
_module_errors: dict[str, str] = {}


def _load_package_modules() -> None:
    """Import every module in this package, so a new agent file needs no list to join."""
    for module in pkgutil.iter_modules(sys.modules[__package__].__path__):
        importlib.import_module(f"{__package__}.{module.name}")


def _refuse_module(entry, why: str) -> None:
    _module_errors[str(entry)] = why
    _log.error("agent module %r not loaded: %s", entry, why)


def _load_one(entry: str) -> None:
    saved, tools_before = declare.snapshot(), set(available("tool"))
    try:
        importlib.import_module(entry)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - one bad addition must not strand the box
        declare.restore(saved)
        for name in set(available("tool")) - tools_before:
            forget_tool(name)
        _refuse_module(entry, f"import failed ({type(e).__name__}); see the service log")
        _log.error("agent module %r import failed: %r", entry, e, exc_info=True)
        return
    if declare.snapshot() == saved and set(available("tool")) == tools_before:
        _refuse_module(entry, "declares no capability or tool")


def load_allowlisted(cfg: dict) -> None:
    """Import the config's `agent_modules`, each at most once. Only a plain dotted module name is taken."""
    entries = cfg.get("agent_modules") or []
    if not isinstance(entries, list):
        _refuse_module("agent_modules", "must be a list of dotted module names")
        return
    for entry in entries:
        if not isinstance(entry, str) or not _MODULE_NAME.fullmatch(entry) or entry.endswith(".py"):
            _refuse_module(entry, "not a dotted module name, and paths aren't accepted")
            continue
        if entry in _loaded_modules:
            continue
        _loaded_modules.add(entry)
        _load_one(entry)


def module_errors() -> list[dict]:
    """Allowlisted modules that didn't load, and why."""
    return [{"module": m, "error": why} for m, why in sorted(_module_errors.items())]


def _name(application) -> str:
    return application.value if isinstance(application, Enum) else application


def capability_for(application) -> Optional[Capability]:
    return CAPABILITIES.get(_name(application))


def tier_for(application) -> Optional[ModelTier]:
    """The tier the application's agent declared, or None if it isn't registered."""
    cap = capability_for(application)
    return cap.tier if cap else None


def resolve(application, cfg: dict, *,
            solve: Callable = core_solve, retriever: Retriever | None = None) -> TaskAgent:
    """Construct the task agent for an application name. Raises KeyError if unknown (never silent)."""
    name = _name(application)
    if name not in APPLICATION_MAP:
        raise KeyError(f"no task agent registered for application {name!r}")
    return APPLICATION_MAP[name](cfg, solve=solve, retriever=retriever)


def supported_applications() -> list[str]:
    return list(APPLICATION_MAP)


def on_hold(capability: Capability, cfg: dict) -> bool:
    """A capability behind a feature flag that's off. Its code stays, and it's absent from everything a user sees."""
    return bool(capability.feature) and not cfg.get(capability.feature)


def capabilities_report(cfg: dict) -> dict:
    """The body of GET /capabilities. `module_errors` is how a failed addition stays visible."""
    held = {c.application for c in CAPABILITIES.values() if on_hold(c, cfg)}
    return {
        "applications": [{"application": c.application, "agent": c.agent.name, "tier": c.tier.value,
                          "job_submittable": not c.created_by and c.application not in held,
                          "created_by": c.created_by, "on_hold": c.application in held,
                          "module": c.agent.__module__,
                          "modes": [m.id or c.application for m in c.modes]}
                         for _, c in sorted(CAPABILITIES.items())],
        "modes": [m for m in declare.mode_rows() if m["application"] not in held],
        "tools": list_tools(),
        "module_errors": module_errors(),
    }


_load_package_modules()
