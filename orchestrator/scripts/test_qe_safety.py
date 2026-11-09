#!/usr/bin/env python3
"""Safety rails for isolated tests: no inherited live URLs, no in-tree config writes."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from quality.ephemeral import IsolationError, isolated_env, refuse_inherited_live_urls, write_isolated_config  # noqa: E402

FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


try:
    refuse_inherited_live_urls({"ALIS_QUEUE_URL": "redis://127.0.0.1:6379/0"})
    inherited = False
except IsolationError:
    inherited = True
check("inherited ALIS_QUEUE_URL is refused", inherited)

cleaned = isolated_env({"ALIS_QUEUE_URL": "redis://x", "PATH": "/usr/bin", "ALIS_CONFIG": "local"})
check("isolated_env strips live Redis URLs", "ALIS_QUEUE_URL" not in cleaned and cleaned.get("PATH") == "/usr/bin")

in_tree = ROOT / "config" / "config.must_not_write.yaml"
blocked = False
try:
    write_isolated_config(ROOT / "config" / "config.local.yaml", in_tree, {"queue_backend": "memory"})
except IsolationError:
    blocked = True
check("writing test config into the source tree is refused", blocked and not in_tree.exists())

with tempfile.TemporaryDirectory(prefix="alis-cfg-") as tmp:
    dest = Path(tmp) / "config.yaml"
    write_isolated_config(ROOT / "config" / "config.local.yaml", dest, {
        "queue_backend": "memory",
        "queue_url": "redis://127.0.0.1:59999/0",
    })
    os.environ["ALIS_CONFIG_PATH"] = str(dest)
    os.environ["ALIS_IGNORE_DEPLOY_OVERLAY"] = "1"
    from config.loader import load_config
    cfg = load_config()
    check("ALIS_CONFIG_PATH loads an out-of-tree file", cfg["queue_url"].endswith(":59999/0"))
    check("isolated config does not use production Redis db heuristics", cfg["queue_url"].endswith("/0"))

retired = subprocess.run(
    [sys.executable, str(ROOT / "scripts" / "test_queue_real.py")],
    capture_output=True, text=True,
)
check("retired test_queue_real.py refuses to connect", retired.returncode == 2)
check("retired script names the replacement", "test_queue_redis_ephemeral.py" in retired.stderr)

live = subprocess.run(
    ["bash", str(ROOT / "scripts" / "run_live_suites.sh")],
    capture_output=True, text=True,
)
check("run_live_suites.sh fails closed without owner confirmation", live.returncode == 2)
check("run_live_suites.sh does not mention database 15 as safety",
      "database 15" in (live.stdout + live.stderr).lower() or "not isolation" in (live.stdout + live.stderr).lower())

if FAILED:
    print(f"\n{len(FAILED)} safety check(s) failed")
    raise SystemExit(1)
print("\n[PASS] quality-engineering safety rails")
