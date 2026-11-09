"""Typed, permission-labelled tool registration and invocation contract."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.plugins import call_tool, list_tools, register_tool  # noqa: E402
from app.plugins.registry import ToolValidationError  # noqa: E402


def probe(cfg, *, retriever=None, query: str = ""):
    return {"query": query, "retriever": retriever is not None}


register_tool("typed_probe", probe, "Read-only typed probe for qualification.",
              schema={"type": "object", "properties": {"query": {"type": "string"}},
                      "required": ["query"], "additionalProperties": False},
              permissions=["read:test"])
listed = next(item for item in list_tools() if item["name"] == "typed_probe")
assert listed["permissions"] == ["read:test"]
assert listed["schema"]["required"] == ["query"]
assert call_tool("typed_probe", {}, query="ok", retriever=object())["retriever"] is True
for params in ({}, {"query": 3}, {"query": "ok", "extra": True}):
    try:
        call_tool("typed_probe", {}, **params)
    except ToolValidationError:
        pass
    else:
        raise AssertionError(f"invalid typed tool call was accepted: {params!r}")
print("[PASS] typed tool schemas, permissions, internal dependency injection, and negative validation")
