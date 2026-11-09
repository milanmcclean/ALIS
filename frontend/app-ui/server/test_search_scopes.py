"""Proof for find-your-work's Documents and Knowledge: your own uploads, and the archive by name. Run with ./build.sh."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
TMP = Path(tempfile.mkdtemp(prefix="scopes-"))
os.environ["ALIS_VAULT_KEY_FILE"] = str(TMP / "vault.key")

import store  # noqa: E402

store.DB_PATH = TMP / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app)
PASSED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


ann, ben = S.create_user("ann", "correct-horse-battery"), S.create_user("ben", "correct-horse-battery")
ANN = {"Authorization": f"Bearer {S.create_session(ann)}"}
BEN = {"Authorization": f"Bearer {S.create_session(ben)}"}
conv = S.create_conversation(ann, "Pool fence check", "plan_review")
S.record_upload("up-1", conv, ann, "j1", "Sample Residence A201.pdf", 10, "a" * 64)
asked = []
main.uploads.archive_documents = lambda url, q: asked.append(q) or [{"source": "Firm/Jobs/Varrow A207.pdf", "filename": "Varrow A207.pdf", "folder": "Firm/Jobs"}]

g = client.get("/api/search", params={"q": "residence"}, headers=ANN).json()["groups"]
check("your uploads are found by name, and open their conversation", g["documents"]["status"] == "ok"
      and g["documents"]["items"] == [{"id": "up-1", "conversation_id": conv, "title": "Sample Residence A201.pdf",
                                        "snippet": 'In "Pool fence check"', "mode": "plan_review", "kind": "upload"}], str(g["documents"]))
g_ann = g
check("nobody else's", client.get("/api/search", params={"q": "residence"}, headers=BEN).json()["groups"]["documents"]["items"] == [])
check("the archive is searched by name on the compute node", g_ann["knowledge"]["status"] == "ok" and asked == ["residence", "residence"]
      and g_ann["knowledge"]["items"][0] == {"id": "Firm/Jobs/Varrow A207.pdf", "title": "Varrow A207.pdf", "snippet": "Firm/Jobs", "kind": "archive"}, str(g["knowledge"]) + str(asked))
g = client.get("/api/search", params={"q": ""}, headers=ANN).json()["groups"]
check("with nothing typed, it says to type, and doesn't ask the node", g["knowledge"]["status"] == "empty" and "Type a name" in g["knowledge"]["note"] and len(asked) == 2)
main.uploads.archive_documents = lambda url, q: None
g = client.get("/api/search", params={"q": "x"}, headers=ANN).json()["groups"]
check("when the archive can't be reached, it says so", g["knowledge"]["status"] == "not_loaded" and "couldn't be reached" in g["knowledge"]["note"])
check("no group claims something that isn't there", all(k in g for k in ("conversations", "documents", "knowledge", "results", "reviews")))
flagged_conv = S.create_conversation(ann, "Needs sign-off", "plan_review")
S.add_message(flagged_conv, "assistant", "2 possible issue(s) on sheet A1", meta={"requires_human_review": True, "job_id": "job-review"})
g = client.get("/api/search", params={"q": "sign-off"}, headers=ANN).json()["groups"]
check("flagged reviews are a distinct search group", g["reviews"]["status"] == "ok"
      and any(item["title"] == "Needs sign-off" for item in g["reviews"]["items"]), str(g["reviews"]))
check("another user does not see those reviews", client.get("/api/search", params={"q": "sign-off"}, headers=BEN).json()["groups"]["reviews"]["items"] == [])
print(f"=== test_search_scopes: PASS ({len(PASSED)} checks) ===")
