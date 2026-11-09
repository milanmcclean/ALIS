"""AUD-021: every (method, path) on the BFF is registered once."""
from __future__ import annotations

import os
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

import store  # noqa: E402

store.DB_PATH = Path(tempfile.mkdtemp(prefix="route-uniq-")) / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)
os.environ.setdefault("ALIS_ORCH_TOKEN", "test-only-token")

import main  # noqa: E402

seen: dict[tuple[str, str], int] = defaultdict(int)
for route in main.app.routes:
    path = getattr(route, "path", None)
    methods = getattr(route, "methods", None) or set()
    if not path:
        continue
    for method in methods:
        seen[(method, path)] += 1

dupes = [f"{method} {path}" for (method, path), count in sorted(seen.items()) if count > 1]
assert not dupes, "duplicate BFF routes: " + ", ".join(dupes)
cancel = seen.get(("POST", "/api/jobs/{job_id}/cancel"), 0)
assert cancel == 1, f"AUD-021: expected one POST cancel route, found {cancel}"
print("route uniqueness: ok")
