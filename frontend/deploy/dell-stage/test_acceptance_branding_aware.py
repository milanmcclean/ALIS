#!/usr/bin/env python3
"""The acceptance runner takes the deployed identity record as the authority for the served bundle.

A deployment may preserve a private UI overlay whose bundle names and hashes differ from the stock
build. When an expected-identity.json is deployed beside the runner, the runner must expect exactly
the assets that record names and must not expect the stock ALIS bundle, so a preserved customization
is accepted rather than failed. With no record, the stock defaults still apply.

Each case loads the runner with a chosen identity record (or none) beside a copy of the module and
reads back the identity the runner resolved, in an isolated subprocess.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE / "post_install_acceptance.py"
PASSED: list[str] = []
FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(label)
    print(f"  {'ok  ' if ok else 'FAIL'}  {label}" + (f": {detail}" if detail and not ok else ""))


READ_IDENTITY = r"""
import importlib.util, json, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("acceptance", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
print(json.dumps({
    "spa": mod.SPA,
    "js": mod.EXPECTED_JS_ASSET,
    "css": mod.EXPECTED_CSS_ASSET,
    "qualified": mod.QUALIFIED,
}))
"""


def resolve_identity(record: dict | None) -> dict:
    """Copy the runner into a scratch dir next to the given record (or none) and read what it resolved."""
    scratch = Path(tempfile.mkdtemp(prefix="alis-branding-"))
    try:
        shutil.copy2(TOOL, scratch / "post_install_acceptance.py")
        if record is not None:
            (scratch / "expected-identity.json").write_text(json.dumps(record))
        proc = subprocess.run(
            [sys.executable, "-I", "-c", READ_IDENTITY, str(scratch / "post_install_acceptance.py")],
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise SystemExit(f"FAIL: loading the runner failed: {proc.stderr.strip()}")
        return json.loads(proc.stdout.strip().splitlines()[-1])
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def main() -> int:
    # A private overlay: different hashed bundle names and a differently named brand mark.
    branded = {
        "qualified_release": "a" * 40,
        "spa": {
            "frontend/app-ui/dist/index.html": "11" * 32,
            "frontend/app-ui/dist/assets/index-BrAnDeD1.js": "22" * 32,
            "frontend/app-ui/dist/assets/index-BrAnDeD2.css": "33" * 32,
            "frontend/app-ui/dist/house-mark.png": "44" * 32,
        },
    }
    got = resolve_identity(branded)
    spa = got["spa"]

    check("root hash comes from the record", spa.get("/") == "11" * 32, str(spa.get("/")))
    check("branded JS asset is expected", got["js"] == "/assets/index-BrAnDeD1.js", got["js"])
    check("branded CSS asset is expected", got["css"] == "/assets/index-BrAnDeD2.css", got["css"])
    check("branded JS asset is in the SPA set", spa.get("/assets/index-BrAnDeD1.js") == "22" * 32)
    check("branded CSS asset is in the SPA set", spa.get("/assets/index-BrAnDeD2.css") == "33" * 32)
    check("branded mark is in the SPA set at its served path", spa.get("/house-mark.png") == "44" * 32)
    check("qualified release comes from the record", got["qualified"] == "a" * 40, got["qualified"])

    # The overlay's assets must not be measured against the stock ALIS bundle it does not serve.
    check("stock JS asset is not expected", "/assets/index-D0QLCSdB.js" not in spa)
    check("stock CSS asset is not expected", "/assets/index-BzEjWoZo.css" not in spa)
    check("stock brand mark is not expected", "/brand-mark.png" not in spa)
    check("no stock asset leaked into the SPA set", len(spa) == 4, str(sorted(spa)))

    # With no record deployed, the stock defaults still apply unchanged.
    default = resolve_identity(None)
    dspa = default["spa"]
    check("default keeps the stock JS asset", "/assets/index-D0QLCSdB.js" in dspa)
    check("default keeps the stock CSS asset", "/assets/index-BzEjWoZo.css" in dspa)
    check("default expects the stock JS asset", default["js"] == "/assets/index-D0QLCSdB.js", default["js"])
    check("default expects the stock CSS asset", default["css"] == "/assets/index-BzEjWoZo.css", default["css"])
    check("default keeps the stock brand mark", "/brand-mark.png" in dspa)

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
