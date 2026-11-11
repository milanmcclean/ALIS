#!/usr/bin/env python3
"""BFF checks for the web-search unavailable response, the per-user dismissed-suggestions setting
and the connector transport probe. Disposable SQLite, stubbed orchestrator URL, no production contact.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FRONTEND = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(FRONTEND))

_TMP = Path(tempfile.mkdtemp(prefix="alis-mbff-"))
os.environ["ALIS_VAULT_KEY_FILE"] = str(_TMP / "vault.key")
os.environ["ALIS_ORCH_URL"] = "http://127.0.0.1:9"
os.environ["ALIS_ORCH_TOKEN"] = "test-only-token"
os.environ.pop("ALIS_WEBSEARCH_ENABLED", None)

import store as store_mod  # noqa: E402

store_mod.DB_PATH = _TMP / "uiapi.db"
store_mod.Store.__init__.__defaults__ = (store_mod.DB_PATH,)

import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app, follow_redirects=False)
PW = "pw-Bff-123!"
FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'[PASS]' if ok else '[FAIL]'} {label}" + (f": {detail}" if detail and not ok else ""))
    if not ok:
        FAILED.append(label)


ann = S.create_user("bff-ann", PW, email="bff-ann@example.test")
ben = S.create_user("bff-ben", PW, email="bff-ben@example.test")
A = {"Authorization": f"Bearer {S.create_session(ann)}"}
B = {"Authorization": f"Bearer {S.create_session(ben)}"}

# ---- Web search: never a 500; honest unavailable ----
os.environ.pop("ALIS_WEBSEARCH_ENABLED", None)
r = client.post("/api/websearch", json={"query": "hello"}, headers=A)
check("websearch disabled is 503 (not 500)", r.status_code == 503, f"status={r.status_code}")

os.environ["ALIS_WEBSEARCH_ENABLED"] = "1"  # enabled, but the search-airlock module is not on this host
r = client.post("/api/websearch", json={"query": "hello"}, headers=A)
check("websearch enabled but unavailable is 503 (not 500)", r.status_code == 503, f"status={r.status_code}")
os.environ.pop("ALIS_WEBSEARCH_ENABLED", None)

r = client.post("/api/websearch", json={"query": "  "}, headers=A)
check("websearch empty query is 400", r.status_code == 400, f"status={r.status_code}")

r = client.post("/api/websearch", json={"query": "hello"})
check("websearch without a session is 401", r.status_code == 401, f"status={r.status_code}")

# ---- Per-user dismissed-suggestions setting ----
r = client.put("/api/me/settings/dismissed_suggestions", json={"value": ["checklist.v1", "plan.v1"]}, headers=A)
check("dismissed_suggestions accepts a string list", r.status_code == 200, f"status={r.status_code}")
got = client.get("/api/me/settings", headers=A).json().get("settings", {}).get("dismissed_suggestions")
check("dismissed_suggestions persists", got == ["checklist.v1", "plan.v1"], str(got))

r = client.put("/api/me/settings/dismissed_suggestions", json={"value": "not-a-list"}, headers=A)
check("dismissed_suggestions refuses a non-list", r.status_code == 400, f"status={r.status_code}")

r = client.put("/api/me/settings/dismissed_suggestions", json={"value": ["x" * 81]}, headers=A)
check("dismissed_suggestions refuses an over-long id", r.status_code == 400, f"status={r.status_code}")

r = client.put("/api/me/settings/not_allowed", json={"value": True}, headers=A)
check("an un-allowlisted setting key is refused", r.status_code == 400, f"status={r.status_code}")

ben_got = client.get("/api/me/settings", headers=B).json().get("settings", {})
check("another user does not see the first user's dismissals", "dismissed_suggestions" not in ben_got, str(ben_got))

# ---- Connector MCP transport test endpoint ----
S.set_connector_type("mcp", True, "admin")  # admin approves the type
added = client.post("/api/me/connectors", json={"type": "mcp", "name": "My MCP", "config": {}}, headers=A)
check("a connector of an approved type can be added", added.status_code == 201, str(added.status_code))
cid = added.json().get("connector", {}).get("id")

os.environ.pop("ALIS_MCP_COMMANDS", None)
r = client.post(f"/api/me/connectors/{cid}/test", headers=A)
check("connector test with no transport configured answers honestly (not connected)",
      r.status_code == 200 and r.json().get("ok") is False and r.json().get("status") == "no_transport", r.text[:140])

os.environ["ALIS_MCP_COMMANDS"] = json.dumps({"mcp": [sys.executable, str(HERE / "mcp_echo_server.py")]})
r = client.post(f"/api/me/connectors/{cid}/test", headers=A)
check("connector test with a vetted transport reports connected + tools",
      r.status_code == 200 and r.json().get("status") == "connected" and r.json().get("tool_count") == 3, r.text[:140])
os.environ.pop("ALIS_MCP_COMMANDS", None)

r = client.post(f"/api/me/connectors/{cid}/test", headers=B)
check("another user cannot test the first user's connector (404)", r.status_code == 404, str(r.status_code))

print(f"\n{'FAIL' if FAILED else 'PASS'}: test_bff_settings_and_probes ({len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
