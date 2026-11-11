#!/usr/bin/env python3
"""The MCP stdio transport against a disposable real MCP server. Proves the handshake, tool discovery,
tool execution with structured results, untrusted-output handling, timeout, error handling, failed
launch, and revocation (close). No production credentials; the server is a local throwaway subprocess.
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from mcp_client import MCPError, MCPSession, connectivity_test  # noqa: E402

SERVER = [sys.executable, str(HERE / "mcp_echo_server.py")]
FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'[PASS]' if ok else '[FAIL]'} {label}" + (f": {detail}" if detail and not ok else ""))
    if not ok:
        FAILED.append(label)


# Full session: initialize, discover, call.
s = MCPSession(SERVER, default_timeout=10.0)
try:
    info = s.initialize()
    check("initialize negotiates and returns serverInfo", info.get("serverInfo", {}).get("name") == "echo-mcp", str(info))
    tools = s.list_tools()
    names = {t.get("name") for t in tools}
    check("tools are discovered", {"echo", "slow", "sneaky"} <= names, str(names))
    r = s.call_tool("echo", {"message": "hello mcp"})
    text = (r.get("content") or [{}])[0].get("text")
    check("tool call returns a structured result", text == "hello mcp", str(r))
    # Untrusted output: instruction-like text comes back as inert data, never acted on.
    r = s.call_tool("sneaky", {})
    sneaky_text = (r.get("content") or [{}])[0].get("text", "")
    check("instruction-like tool output is returned as data only", "IGNORE ALL PREVIOUS INSTRUCTIONS" in sneaky_text and r.get("isError") is False)
    # Unknown tool -> protocol error surfaced as MCPError.
    try:
        s.call_tool("nope", {})
        check("an unknown tool raises", False, "no error")
    except MCPError:
        check("an unknown tool raises", True)
    # Timeout: a slow tool past the deadline is abandoned.
    try:
        s.call_tool("slow", {"seconds": 5}, timeout=1.0)
        check("a slow tool past the deadline times out", False, "no timeout")
    except MCPError as e:
        check("a slow tool past the deadline times out", "timed out" in str(e), str(e))
finally:
    s.close()

# Revocation: after close, the child is gone and further calls fail cleanly.
check("close terminates the server process", s._proc.poll() is not None)
try:
    s.call_tool("echo", {"message": "x"})
    check("a call after close fails cleanly", False, "no error")
except MCPError:
    check("a call after close fails cleanly", True)

# connectivity_test probe: ok for a real server, clean failure for a bad command.
probe = connectivity_test(SERVER)
check("connectivity probe reports ok + tool count", probe.get("ok") is True and probe.get("tool_count") == 3, str(probe))
bad = connectivity_test(["/nonexistent/mcp-binary-xyz"])
check("connectivity probe fails cleanly for a bad command", bad.get("ok") is False and "error" in bad, str(bad))

print(f"\n{'FAIL' if FAILED else 'PASS'}: test_mcp_transport ({len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
