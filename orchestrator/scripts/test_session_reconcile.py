"""Regressions for two session-state reconciliation defects:

document_ingest's upload_refused branch must mark the manifest row terminal (state="failed"), like the
      other failure branches. Otherwise the row stays "queued" and coverage() reports the conversation "still
      being read" forever (blocking Plan Review, flagging every later answer partial).

sweep() must drop a session's per-session Qdrant/stub collection even when the manifest is unreadable
      (the collection name is derived from the session id, not the manifest). Otherwise an aged-out session with
      a corrupt session.json leaves its collection orphaned while only the on-disk spool is removed.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PASSED: list[str] = []
FAILED: list[str] = []


def check(cond: bool, label: str) -> None:
    (PASSED if cond else FAILED).append(label)
    if not cond:
        print(f"  [FAIL] {label}")


# ---------------- upload_refused reconciles the manifest ----------------
import app.agents.tasks.document_ingest as di  # noqa: E402
from app.uploads import sessions  # noqa: E402
from app.uploads.policy import UploadRejected  # noqa: E402
from schemas.jobs import ApplicationType, Job, JobInput  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

_calls: list[tuple] = []
sessions.update_upload = lambda cfg, sid, uid, **f: _calls.append((sid, uid, f))  # type: ignore
di.resolve_upload_path = lambda f, cfg: (_ for _ in ()).throw(UploadRejected(400, "unsupported type"))

_now = datetime.now(timezone.utc)
job = Job(job_id="t-ingest", application=ApplicationType.document_ingest, model_tier=ModelTier.vision,
          created_at=_now, updated_at=_now,
          input=JobInput(files=["evil.exe"],
                         parameters={"session_id": "conv-reconcile000001", "upload_id": "up-1", "filename": "evil.exe"}))
res = di.DocumentIngestAgent({}).handle(job)
check(res.detail == "upload_refused", "refusal still returns detail=upload_refused")
check(any(f.get("state") == "failed" for _, _, f in _calls),
      "manifest row reconciled to state=failed on refusal (was never set before the fix)")
check(_calls and _calls[0][0] == "conv-reconcile000001" and _calls[0][1] == "up-1",
      "the correct session/upload id was reconciled")

# ---------------- sweep drops the collection when the manifest is unreadable ----------------
import app.uploads.retrieval as retrieval  # noqa: E402
from app.uploads.policy import session_collection  # noqa: E402

tmp = tempfile.mkdtemp(prefix="alis-sweep-")
cfg = {"vector_store_backend": "stub", "paths": {"uploads": tmp}, "upload": {"retain_days": 1}}
SID = "conv-sweeporphan0001"
coll = session_collection(cfg, SID)
retrieval._stub_stores[coll] = object()           # the orphaned collection exists
sess_dir = Path(tmp) / SID
sess_dir.mkdir(parents=True)
(sess_dir / "session.json").write_text("{ this is corrupt json")   # read() -> None
old = time.time() - 5 * 86400                      # well past retain_days=1
os.utime(sess_dir, (old, old))

check(coll in retrieval._stub_stores, "precondition — collection present before sweep")
sessions.sweep(cfg, now=time.time())
check(coll not in retrieval._stub_stores,
      "orphaned collection dropped by sweep despite unreadable manifest (leaked before the fix)")
check(not sess_dir.exists(), "aged-out spool directory also removed")

total = len(PASSED) + len(FAILED)
print(f"{'FAIL' if FAILED else 'PASS'}: test_session_reconcile ({len(PASSED)}/{total} passed, {len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
