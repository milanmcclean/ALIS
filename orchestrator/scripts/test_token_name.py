"""Proof that the service token has one name, everywhere, and that rotating it can't split it.

The name is read off every source file, so a new spelling anywhere fails here. The orchestrator, the BFF and
the rotate script are then run for real against a temporary secrets file. No real token is involved.
Run with ./build.sh.
"""
from __future__ import annotations

import contextlib
import io
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "orchestrator"))
sys.path.insert(0, str(ROOT / "orchestrator" / "scripts"))

import gen_service_token as gen  # noqa: E402
from app.auth import service_token as st  # noqa: E402

CANONICAL = "ALIS_ORCH_TOKEN"
SKIP_DIRS = {".git", ".venv", "node_modules", "dist", "dist-admin", "__pycache__", ".local"}
NAME = re.compile(r"\b[A-Za-z0-9_]+_ORCH_TOKEN\b")
PASSED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


names: dict[str, set[str]] = {}
readers: set[str] = set()
for folder, dirs, files in os.walk(ROOT):
    dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
    for file in files:
        path = Path(folder) / file
        if path.suffix in {".pdf", ".png", ".jpg", ".lock", ".zip", ".gz", ".ico", ".svg"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for found in NAME.findall(text):
            names.setdefault(found, set()).add(str(path.relative_to(ROOT)))
        if CANONICAL in text and path.suffix == ".py":
            readers.add(str(path.relative_to(ROOT)))

check("the tree spells it one way", set(names) == {CANONICAL}, str({k: sorted(v)[:3] for k, v in names.items()
                                                                     if k != CANONICAL}))
for code in ("orchestrator/app/auth/service_token.py", "frontend/gateway/gateway.py",
             "frontend/app-ui/server/uploads.py"):
    check(f"{code} reads that name", code in readers)
check("the orchestrator's env var and secrets key are the same", st.ENV_VAR == st.SECRET_KEY == CANONICAL)
check("the rotate script writes that key", gen.SECRET_KEY == CANONICAL)

tmp = Path(tempfile.mkdtemp(prefix="token-name-")) / "secrets" / "secrets.env"
tmp.parent.mkdir(parents=True)
OLD = "o" * 43
STALE = "OLD" + "_ORCH_TOKEN"  # split, so the scan above doesn't find it here
tmp.write_text(f"{CANONICAL}={OLD}\n{STALE}={OLD}\nOTHER_SECRET=kept\n")
os.chmod(tmp, 0o600)
gen.load_config = lambda: {"secrets_path": str(tmp)}
sys.argv = ["gen_service_token.py", "--rotate"]
os.environ.pop(CANONICAL, None)
with contextlib.redirect_stdout(io.StringIO()):
    code = gen.main()
check("the rotation ran", code == 0)
after = st._parse_env_file(tmp)
check("it leaves the token under one name", sorted(k for k in after if k.endswith("_ORCH_TOKEN")) == [CANONICAL],
      str(sorted(after)))
check("and keeps other secrets", after.get("OTHER_SECRET") == "kept")
check("with a new value", after[CANONICAL] != OLD and len(after[CANONICAL]) >= st.MIN_TOKEN_LEN)
check("still owner-only", stat.S_IMODE(tmp.stat().st_mode) == 0o600)
check("and the orchestrator loads that value", st.load_service_token({"secrets_path": str(tmp)}) == after[CANONICAL])

print(f"=== test_token_name: PASS ({len(PASSED)} checks) ===")
