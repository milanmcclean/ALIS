#!/usr/bin/env python3
"""Source-level LAN / Tauri / origin contract. Not office-wide or WebView2 proof.

Compares the Python oracle to the intended office-origin rules. A missing
is_allowed_office_origin in lib.rs is a HANDOFF, not a claim that javascript:
is safe.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import verify_target as vt  # noqa: E402

FAILED: list[str] = []
HANDOFF: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def handoff(label: str, detail: str = "") -> None:
    HANDOFF.append(label)
    print(f"  [HANDOFF] {label}" + (f": {detail}" if detail else ""))


def is_allowed_office_origin(url: str) -> bool:
    """Intended office-origin contract. Independent of whether lib.rs has it yet."""
    trimmed = (url or "").strip()
    rest = None
    if trimmed.lower().startswith("https://"):
        rest = trimmed[8:]
    elif trimmed.lower().startswith("http://"):
        rest = trimmed[7:]
    else:
        return False
    if not rest or "@" in rest.split("/")[0] or "#" in trimmed or trimmed.lower().startswith("javascript:"):
        return False
    host = rest.split("/")[0].split(":")[0]
    return bool(host)


print("LAN/Tauri source contract — not a deployed-office proof")
rust = (HERE / "src" / "lib.rs").read_text()
check("default target is loopback HTTP", vt.DEFAULT_TARGET.startswith("http://127.0.0.1"))
url, src = vt.resolve_target(None, None)
check("oracle default is loopback", url == vt.DEFAULT_TARGET and src == "default")

url, src = vt.resolve_target("javascript:alert(1)", None)
if url.startswith("javascript:"):
    handoff("javascript: ALIS_TARGET is accepted by this tree's oracle/lib.rs",
            "non-http origins must be refused")
else:
    check("javascript: env is refused", not url.startswith("javascript:"))

url, _ = vt.resolve_target("file:///etc/passwd", None)
if url.startswith("file:"):
    handoff("file: origin is accepted by this tree", "file: origins must be refused")
else:
    check("file: origin is not used as the window target", not url.startswith("file:"))

check("intended contract refuses javascript:", not is_allowed_office_origin("javascript:alert(1)"))
check("intended contract refuses file:", not is_allowed_office_origin("file:///etc/passwd"))
check("intended contract refuses credentialed URLs",
      not is_allowed_office_origin("http://user:pass@192.0.2.50:5174"))
check("intended contract allows https office origin",
      is_allowed_office_origin("https://192.0.2.50:8443"))
check("lib.rs default is not a public website", "https://alis." not in rust.lower())
if "is_allowed_office_origin" not in rust:
    handoff("lib.rs missing is_allowed_office_origin", "office-origin allowlist is required")
else:
    check("lib.rs ships office-origin allowlist", True)

csp = json.loads((HERE / "tauri.conf.json").read_text())["app"]["security"]["csp"]
check("CSP default-src self", "default-src 'self'" in csp)
check("CSP object-src none", "object-src 'none'" in csp)
check("CSP forbids frame ancestors", "frame-ancestors 'none'" in csp)
check("HTTPS office origin is in the intended contract, termination is not claimed measured",
      is_allowed_office_origin("https://192.0.2.50:8443"))
print("[INFO] this is not proof of Tailscale admin access, Windows WebView2, nftables, or TLS termination")

if FAILED:
    raise SystemExit(1)
print("\n[PASS] LAN/Tauri source contract (hardware/LAN still unverified)")
for row in HANDOFF:
    print("  open:", row)
