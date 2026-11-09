#!/usr/bin/env python3
"""Cross-store integrity diagnostics on disposable SQLite.

Never opens production uiapi.db or Spark Redis.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FRONTEND = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(FRONTEND))

import store as store_mod  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="alis-integrity-"))
store_mod.DB_PATH = _TMP / "uiapi.db"
store_mod.Store.__init__.__defaults__ = (store_mod.DB_PATH,)
S = store_mod.Store(store_mod.DB_PATH)
FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


uid = S.create_user("int-owner", "pw-Owner-123!", email="int@example.test")
cid = S.create_conversation(uid, "integrity", "general_assist")
S.record_job("job-orphan-bff", cid, uid, "general_assist")
job = S.get_job("job-orphan-bff")
check("BFF can hold a job the orchestrator never saw", job is not None and job["job_id"] == "job-orphan-bff")
check("unsaved orphan job is not marked complete", int(job["saved"]) == 0)

msg = S.add_message(cid, "assistant", "roof is 6100", {
    "status": "needs_review", "requires_human_review": True, "job_id": "job-orphan-bff",
})
h = S.artifact_hash(msg["id"])
check("artifact hash is bound to message bytes", isinstance(h, str) and h.startswith("sha256:"))
S.record_review_decision(msg["id"], "approved", uid, "int-owner", h)
S.db.execute("UPDATE messages SET content = ? WHERE id = ?", ("roof is 9999", msg["id"]))
S.db.commit()
new_h = S.artifact_hash(msg["id"])
check("bytes change after sign-off produces a different hash", new_h != h)
try:
    S.record_review_decision(msg["id"], "approved", uid, "int-owner", h)
    refused = False
except store_mod.ReviewError as exc:
    refused = getattr(exc, "code", str(exc)) in {"artifact_changed", "not_found"} or "changed" in str(exc).lower()
check("stale sign-off cannot recertify changed bytes", refused)

# Upload manifest without a file on disk.
S.record_upload("up-1", cid, uid, "job-orphan-bff", "missing.pdf", 12, "deadbeef")
spool = _TMP / "missing.pdf"
check("upload row can exist without the spool file", S.db.execute(
    "SELECT 1 FROM uploads WHERE upload_id = ?", ("up-1",)).fetchone() is not None and not spool.exists())

print("[INFO] Redis restart persistence: test_queue_redis_ephemeral.py")
print("[INFO] Qdrant identity: test_qdrant_ephemeral.py")
print("[INFO] missing orchestrator result -> BFF 503: test_job_failure.py / fullstack")

if FAILED:
    raise SystemExit(1)
print("\n[PASS] disposable cross-store integrity diagnostics")
