"""A real, minimal MCP (Model Context Protocol) client over a sandboxed stdio subprocess transport.

Scope and security model:
  * The MCP server runs as a child process started WITHOUT a shell, in its own process group, with a
    restricted environment (only PATH plus any keys the caller allowlists), so a connector launch
    cannot inherit the BFF's secrets or be shell-expanded.
  * Every request has a deadline; a slow or wedged server is abandoned, not waited on forever.
  * Tool descriptions and tool outputs are returned as DATA. This module never executes, evals or
    follows anything a server returns. A server cannot widen its own permissions through its output.
  * Output is size-bounded so a server cannot exhaust memory.
Stronger OS-level isolation (namespaces, seccomp) is a Linux deployment hardening layered on top of
this; it is out of scope for the transport itself.

This is the client half. `mcp_echo_server.py` is a disposable server used only to test it.
"""
from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import threading
import time
from typing import Any, Optional

PROTOCOL_VERSION = "2024-11-05"
MAX_LINE_BYTES = 1 << 20   # 1 MiB per message
MAX_TOTAL_BYTES = 16 << 20  # 16 MiB per session, then the server is cut off


class MCPError(Exception):
    """Any transport, protocol or tool error. Carries a short, safe message."""


def _safe_env(allow: Optional[dict] = None) -> dict:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    # Keep a stable locale/home-less environment; add only explicitly allowed keys.
    for key in ("LANG", "LC_ALL", "SystemRoot"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    if allow:
        for k, v in allow.items():
            if isinstance(k, str) and isinstance(v, str) and len(v) <= 4096:
                env[k] = v
    return env


class MCPSession:
    """One live session with a stdio MCP server. Not thread-safe for concurrent requests; callers
    serialize, which also makes cancellation (close) unambiguous."""

    def __init__(self, command: list[str], *, env_allow: Optional[dict] = None,
                 cwd: Optional[str] = None, default_timeout: float = 20.0):
        if not command or not all(isinstance(c, str) for c in command):
            raise MCPError("a connector command must be a non-empty list of strings")
        self.default_timeout = default_timeout
        self._id = 0
        self._read = 0
        self._q: "queue.Queue[Optional[bytes]]" = queue.Queue()
        try:
            self._proc = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env=_safe_env(env_allow), cwd=cwd, shell=False, start_new_session=True, bufsize=0,
            )
        except (OSError, ValueError) as e:
            raise MCPError(f"the connector server could not be started: {type(e).__name__}") from None
        self._reader = threading.Thread(target=self._pump, daemon=True)
        self._reader.start()

    def _pump(self) -> None:
        try:
            while True:  # newline-delimited JSON-RPC
                # Bounded read: a message longer than the cap (or a stream that never sends a newline)
                # is cut off here instead of being buffered until a newline arrives.
                raw = self._proc.stdout.readline(MAX_LINE_BYTES + 1)
                if not raw:
                    return
                self._read += len(raw)
                if len(raw) > MAX_LINE_BYTES or self._read > MAX_TOTAL_BYTES:
                    self._q.put(None)  # the server is being abusive; stop
                    return
                self._q.put(raw)
        except (ValueError, OSError):
            pass
        finally:
            self._q.put(None)  # EOF sentinel

    def _send(self, message: dict) -> None:
        if self._proc.poll() is not None:
            raise MCPError("the connector server has exited")
        try:
            self._proc.stdin.write((json.dumps(message) + "\n").encode())
            self._proc.stdin.flush()
        except (BrokenPipeError, OSError) as e:
            raise MCPError(f"the connector server stopped reading: {type(e).__name__}") from None

    def _request(self, method: str, params: Optional[dict] = None, timeout: Optional[float] = None) -> Any:
        self._id += 1
        rid = self._id
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
        deadline = time.monotonic() + (timeout if timeout is not None else self.default_timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MCPError(f"{method} timed out")
            try:
                raw = self._q.get(timeout=remaining)
            except queue.Empty:
                raise MCPError(f"{method} timed out") from None
            if raw is None:
                raise MCPError("the connector server closed the connection")
            try:
                msg = json.loads(raw)
            except (ValueError, TypeError):
                continue  # ignore a non-JSON line rather than trust it
            if not isinstance(msg, dict):
                continue
            if msg.get("id") != rid:
                continue  # a notification or another id; keep waiting for ours
            if "error" in msg:
                err = msg["error"] if isinstance(msg["error"], dict) else {}
                raise MCPError(str(err.get("message", "the connector returned an error"))[:300])
            return msg.get("result")

    def _notify(self, method: str, params: Optional[dict] = None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def initialize(self, timeout: Optional[float] = None) -> dict:
        result = self._request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "alis-connector-client", "version": "1"},
        }, timeout=timeout)
        self._notify("notifications/initialized")
        return result if isinstance(result, dict) else {}

    def list_tools(self, timeout: Optional[float] = None) -> list[dict]:
        result = self._request("tools/list", {}, timeout=timeout)
        tools = (result or {}).get("tools") if isinstance(result, dict) else None
        # Returned as data: names and schemas are untrusted and are never executed here.
        return tools if isinstance(tools, list) else []

    def call_tool(self, name: str, arguments: Optional[dict] = None, timeout: Optional[float] = None) -> dict:
        if not isinstance(name, str) or not name:
            raise MCPError("a tool name is required")
        result = self._request("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)
        # The content is untrusted data handed back to the caller verbatim.
        return result if isinstance(result, dict) else {"content": [], "isError": True}

    def close(self) -> None:
        """Immediate, final revocation of this session: the child process group is terminated."""
        try:
            if self._proc.poll() is None:
                try:
                    os.killpg(os.getpgid(self._proc.pid), signal.SIGTERM)
                except (ProcessLookupError, PermissionError, OSError):
                    self._proc.terminate()
                try:
                    self._proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(os.getpgid(self._proc.pid), signal.SIGKILL)
                    except OSError:
                        self._proc.kill()
        finally:
            for stream in (self._proc.stdin, self._proc.stdout):
                try:
                    stream and stream.close()
                except OSError:
                    pass

    def __enter__(self) -> "MCPSession":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def connectivity_test(command: list[str], *, env_allow: Optional[dict] = None,
                      cwd: Optional[str] = None, timeout: float = 15.0) -> dict:
    """Launch, initialize and list tools, then close. A safe read-only probe: it starts a session and
    discovers capability, and never calls a tool. Returns a redacted, structured status."""
    session = None
    try:
        session = MCPSession(command, env_allow=env_allow, cwd=cwd, default_timeout=timeout)
        info = session.initialize()
        tools = session.list_tools()
        server = info.get("serverInfo") if isinstance(info, dict) else {}
        return {
            "ok": True,
            "server": {"name": str((server or {}).get("name", ""))[:80],
                       "version": str((server or {}).get("version", ""))[:40]},
            "protocol": str((info or {}).get("protocolVersion", ""))[:20],
            "tool_count": len(tools),
            "tools": [str(t.get("name", ""))[:80] for t in tools][:50],
        }
    except MCPError as e:
        return {"ok": False, "error": str(e)[:300]}
    finally:
        if session is not None:
            session.close()
