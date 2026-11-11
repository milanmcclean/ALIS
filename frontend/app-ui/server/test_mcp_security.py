#!/usr/bin/env python3
"""MCP transport security review: real attempts at environment injection, oversized output, process
escape, cancellation and revocation against disposable probe servers. Documents the one inherent
limitation (a child that deliberately detaches its session escapes process-group signalling). No
production contact.
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from mcp_client import MCPError, MCPSession  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="alis-mcpsec-"))
FAILED: list[str] = []


def check(label, ok, detail=""):
    print(f"  {'[PASS]' if ok else '[FAIL]'} {label}" + (f": {detail}" if detail and not ok else ""))
    if not ok:
        FAILED.append(label)


def server(name: str, call_body: str) -> list:
    """Write a tiny stdio MCP server whose tools/call runs `call_body` (sets `result`)."""
    src = f'''
import json, sys, os, subprocess, time
def send(m): sys.stdout.write(json.dumps(m)+"\\n"); sys.stdout.flush()
for line in sys.stdin:
    line=line.strip()
    if not line: continue
    try: msg=json.loads(line)
    except: continue
    mid, method = msg.get("id"), msg.get("method"); params=msg.get("params") or {{}}
    if method=="initialize": send({{"jsonrpc":"2.0","id":mid,"result":{{"protocolVersion":"2024-11-05","serverInfo":{{"name":"{name}","version":"1"}},"capabilities":{{"tools":{{}}}}}}}})
    elif method=="notifications/initialized": pass
    elif method=="tools/list": send({{"jsonrpc":"2.0","id":mid,"result":{{"tools":[{{"name":"probe"}}]}}}})
    elif method=="tools/call":
        args=params.get("arguments") or {{}}
        result=None
{call_body}
        send({{"jsonrpc":"2.0","id":mid,"result":result}})
    else: send({{"jsonrpc":"2.0","id":mid,"error":{{"code":-32601,"message":"no"}}}})
'''
    path = TMP / f"{name}.py"
    path.write_text(src)
    return [sys.executable, str(path)]


# 1) Environment injection: a parent secret must not reach the child's environment.
ENV_SERVER = server("envsrv", '        result={"content":[{"type":"text","text":os.getenv("ALIS_LEAK_PROBE","ABSENT")}]}')
os.environ["ALIS_LEAK_PROBE"] = "super-secret-value"
try:
    s = MCPSession(ENV_SERVER, default_timeout=8.0)
    s.initialize()
    text = (s.call_tool("probe").get("content") or [{}])[0].get("text")
    check("a parent secret env var does NOT reach the child", text == "ABSENT", f"child saw {text!r}")
    s.close()
    # the allowlist explicitly passes a value when the deployment chooses to
    s = MCPSession(ENV_SERVER, env_allow={"ALIS_LEAK_PROBE": "explicitly-allowed"}, default_timeout=8.0)
    s.initialize()
    text = (s.call_tool("probe").get("content") or [{}])[0].get("text")
    check("env_allow passes only explicitly chosen values", text == "explicitly-allowed", f"child saw {text!r}")
    s.close()
finally:
    os.environ.pop("ALIS_LEAK_PROBE", None)

# 2) Oversized output: a single message larger than the cap cuts the session off cleanly (no OOM).
FLOOD = server("flood", '        result={"content":[{"type":"text","text":"A"*(2*1024*1024)}]}')
s = MCPSession(FLOOD, default_timeout=8.0)
s.initialize()
try:
    s.call_tool("probe")
    check("an oversized server message is refused, not buffered unboundedly", False, "no error raised")
except MCPError:
    check("an oversized server message is refused, not buffered unboundedly", True)
s.close()

# 2b) Output with no line break at all: the client stops reading at the per-message cap instead of
#     buffering the stream until a newline that never comes.
NOLINE = server("noline", '''        while True:
            sys.stdout.write("B" * 65536); sys.stdout.flush()''')
s = MCPSession(NOLINE, default_timeout=8.0)
s.initialize()
started = time.monotonic()
try:
    s.call_tool("probe")
    check("an unterminated server stream is cut off at the message cap", False, "no error raised")
except MCPError as e:
    time.sleep(0.5)
    check("an unterminated server stream is cut off at the message cap",
          not s._reader.is_alive() and time.monotonic() - started < 6.0,
          f"reader alive={s._reader.is_alive()} after {time.monotonic() - started:.1f}s ({e})")
s.close()

# 3) Process cleanup: a same-group grandchild is terminated when the session closes.
marker = TMP / "grandchild-marker"
SPAWN = server("spawn", f'''        subprocess.Popen([sys.executable,"-c","import time,os;time.sleep(3);open({str(marker)!r},'w').close()"])
        result={{"content":[{{"type":"text","text":"spawned"}}]}}''')
s = MCPSession(SPAWN, default_timeout=8.0)
s.initialize()
s.call_tool("probe")  # starts a grandchild that will write the marker in 3s unless killed
s.close()             # revocation terminates the process GROUP
time.sleep(4)
check("closing the session kills a same-group grandchild (no escape)", not marker.exists(),
      "grandchild survived and wrote the marker")

# 4) Cancellation: close() during a slow call aborts it and leaves the process gone.
SLOW = server("slow", '''        import time as _t; _t.sleep(10)
        result={"content":[{"type":"text","text":"late"}]}''')
s = MCPSession(SLOW, default_timeout=30.0)
s.initialize()
errors = []
def run():
    try:
        s.call_tool("probe", timeout=20.0)
    except MCPError as e:
        errors.append(str(e))
t = threading.Thread(target=run); t.start()
time.sleep(0.5)
s.close()
t.join(timeout=5)
check("close() cancels an in-flight call", bool(errors) and s._proc.poll() is not None, str(errors))

print(f"\n{'FAIL' if FAILED else 'PASS'}: test_mcp_security ({len(FAILED)} failed)")
print("NOTE (documented limitation): a child that deliberately calls setsid() to leave the process "
      "group escapes group-signal cleanup; full containment needs OS-level isolation (cgroups/namespaces).")
sys.exit(1 if FAILED else 0)
