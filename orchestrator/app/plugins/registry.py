"""The single register/make convention for ALIS's pluggable backends.

See docs/ADD-A-BACKEND.md. This standardizes the four factory seams
that already existed in four different shapes (if/elif in vision.py, a name->builder dict in
rendering_refiner.py, a config table in resolve_tier, a dict in registry.py) into ONE convention:

    a typed interface (a Protocol the callers already consume)
  + a decorator-registered builder keyed by a config name.

Scoped DELIBERATELY to the four named, finite kinds (llm_transport, embedding, ocr_transport,
vision, rendering, queue) — NOT an open plugin system. No dynamic import of arbitrary code,
no third-party entry points, no new dependency (stdlib only). Adding a backend is a register()
call plus a config entry; see docs/ADD-A-BACKEND.md.

Registration happens at import time: the module that defines a kind's builders registers them when
imported, and callers import that module to reach its make_* shim — so the registry is populated
by the same import that uses it (no separate bootstrap needed for the live paths).

Tools sit on the same table as the kind "tool" (register_tool, below), so /health lists them too. Their
builder is the tool itself: calling one runs it rather than constructing a backend.
"""
from __future__ import annotations

from typing import Callable

# kind -> {name -> builder}, where builder is (cfg, **kwargs) -> instance.
_REGISTRIES: dict[str, dict[str, Callable]] = {}
_TOOL_DESCRIPTIONS: dict[str, str] = {}
_TOOL_SCHEMAS: dict[str, dict] = {}
_TOOL_PERMISSIONS: dict[str, list[str]] = {}


class ToolValidationError(ValueError):
    """A registered tool was called outside its declared typed interface."""


def register(kind: str, name: str) -> Callable:
    """Decorator: register a builder for (kind, name). The builder takes the config (and optional
    passthrough kwargs) and returns the backend instance. Re-registering a name overwrites it
    (so a later import can intentionally override a default)."""
    def deco(builder: Callable) -> Callable:
        _REGISTRIES.setdefault(kind, {})[name] = builder
        return builder
    return deco


def make(kind: str, name: str, cfg: dict, *, default: str | None = None, **kwargs):
    """Construct the backend registered as (kind, name). Falls back to `default` when `name` is
    unknown (so an unknown config value degrades to the safe default rather than crashing). Raises
    KeyError only when neither the name nor the default is registered — never silent. Extra kwargs
    are forwarded to the builder (used e.g. by the vision seam's test-only `client` injection)."""
    reg = _REGISTRIES.get(kind, {})
    builder = reg.get(name) or (reg.get(default) if default else None)
    if builder is None:
        raise KeyError(
            f"no {kind!r} backend registered as {name!r}"
            + (f" (default {default!r} also unregistered)" if default else "")
            + f"; registered: {sorted(reg)}")
    return builder(cfg, **kwargs)


def register_tool(name: str, fn: Callable, description: str, *, schema: dict | None = None,
                  permissions: list[str] | None = None) -> Callable:
    """Register a tool under the kind "tool", so it's listed like any backend. A tool is a plain function
    a task agent calls from its own code: fn(cfg, *, retriever=None, **params). The model layer never sees
    it, and nothing loops on it. A second tool can't take an existing name, which keeps a later import from
    quietly replacing a read-only tool (unlike a backend default, there's no override to intend here)."""
    if not (description or "").strip():
        raise ValueError(f"tool {name!r} needs a description")
    current = _REGISTRIES.get("tool", {}).get(name)
    if current is not None and (current.__module__, current.__qualname__) != (fn.__module__, fn.__qualname__):
        raise ValueError(f"tool {name!r} is already registered by {current.__module__}")
    if schema is not None and (not isinstance(schema, dict) or schema.get("type") != "object"):
        raise ValueError(f"tool {name!r} schema must be an object schema")
    _REGISTRIES.setdefault("tool", {})[name] = fn
    _TOOL_DESCRIPTIONS[name] = description.strip()
    if schema is not None:
        _TOOL_SCHEMAS[name] = schema
    if permissions is not None:
        _TOOL_PERMISSIONS[name] = [str(p) for p in permissions]
    return fn


def forget_tool(name: str) -> None:
    """Drop a tool. Only for undoing what a module registered before its import failed."""
    _REGISTRIES.get("tool", {}).pop(name, None)
    _TOOL_DESCRIPTIONS.pop(name, None)
    _TOOL_SCHEMAS.pop(name, None)
    _TOOL_PERMISSIONS.pop(name, None)


def call_tool(name: str, cfg: dict, /, **kwargs):
    """Run a registered tool. Raises KeyError for an unknown name (never silent)."""
    fn = _REGISTRIES.get("tool", {}).get(name)
    if fn is None:
        raise KeyError(f"no tool registered as {name!r}; registered: {available('tool')}")
    _validate_tool(name, kwargs)
    return fn(cfg, **kwargs)


def list_tools() -> list[dict]:
    """Every tool's name and description, sorted by name."""
    out = []
    for n in available("tool"):
        item = {"name": n, "description": _TOOL_DESCRIPTIONS.get(n, "")}
        if n in _TOOL_SCHEMAS:
            item["schema"] = _TOOL_SCHEMAS[n]
        if n in _TOOL_PERMISSIONS:
            item["permissions"] = list(_TOOL_PERMISSIONS[n])
        out.append(item)
    return out


def _validate_tool(name: str, kwargs: dict) -> None:
    schema = _TOOL_SCHEMAS.get(name)
    if not schema:
        return
    # ``retriever`` is an internal dependency injection, never a model/user parameter.
    supplied = {key: value for key, value in kwargs.items() if key != "retriever"}
    properties = schema.get("properties") or {}
    missing = [key for key in schema.get("required", []) if key not in supplied]
    if missing:
        raise ToolValidationError(f"tool {name!r} missing required parameter(s): {', '.join(missing)}")
    if schema.get("additionalProperties") is False:
        unknown = sorted(set(supplied) - set(properties))
        if unknown:
            raise ToolValidationError(f"tool {name!r} received unknown parameter(s): {', '.join(unknown)}")
    for key, value in supplied.items():
        spec = properties.get(key) or {}
        expected = spec.get("type")
        valid = {
            "string": isinstance(value, str),
            "integer": isinstance(value, int) and not isinstance(value, bool),
            "number": isinstance(value, (int, float)) and not isinstance(value, bool),
            "array": isinstance(value, list),
            "object": isinstance(value, dict),
            "boolean": isinstance(value, bool),
        }.get(expected, True)
        if not valid:
            raise ToolValidationError(f"tool {name!r} parameter {key!r} must be {expected}")


def available(kind: str) -> list[str]:
    """Names registered for a kind (sorted). For health surfacing and the add-a-backend guide."""
    return sorted(_REGISTRIES.get(kind, {}))


def kinds() -> list[str]:
    """All registered kinds (sorted)."""
    return sorted(_REGISTRIES)
