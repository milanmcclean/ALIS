"""External AI providers, as the admin is shown them and as the BFF holds them: off, and server-managed.

The admin's view is read-only on purpose. This proves that it tells the truth about the one switch
(ALIS_AI_PROVIDERS_ENABLED, exactly "1"), that reading it contacts nothing, that it is the admin's alone, that
there is no route anywhere that changes the switch, and that with the switch off every provider route that
could send anything out of the building refuses before it resolves a name or opens a connection.

The switch is never turned on here. Every outbound connection and name lookup is refused and recorded.

Run:  PYTHONPATH=frontend uv run --project frontend python frontend/app-ui/server/test_admin_ai_providers.py
"""
from __future__ import annotations

import ast
import inspect
import json
import os
import socket
import sys
import tempfile
import textwrap
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
TMP = Path(tempfile.mkdtemp(prefix="admin-providers-"))
os.environ["ALIS_VAULT_KEY_FILE"] = str(TMP / "keys" / "test-master.bin")
os.environ.setdefault("ALIS_ORCH_TOKEN", "test-only-token")
os.environ.pop("ALIS_AI_PROVIDERS_ENABLED", None)
os.environ.pop("ALIS_AI_PROVIDER_PRIVATE_HOSTS", None)

import store  # noqa: E402

store.DB_PATH = TMP / "data" / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import ai_providers  # noqa: E402
import main  # noqa: E402
from fastapi.routing import APIRoute  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app, follow_redirects=False)
PW = "correct-horse-battery"
PASSED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


# ── refuse and record anything that would leave this process ─────────────────
EGRESS: list[str] = []


def _no_connect(self, address, *a, **kw):
    EGRESS.append(f"connect {address!r}")
    raise OSError("outbound connections are refused in this test")


def _no_resolve(host, *a, **kw):
    EGRESS.append(f"resolve {host!r}")
    raise socket.gaierror("name resolution is refused in this test")


def _no_send(*a, **kw):
    EGRESS.append("provider request")
    raise AssertionError("a provider request was attempted")


socket.socket.connect = _no_connect
socket.getaddrinfo = _no_resolve
ai_providers._send = _no_send

ann = S.create_user("ann", PW, email="ann@example.com")
ben = S.create_user("ben", PW, email="ben@example.com")
ops = S.create_user("ops", PW, email="ops@example.com", role="admin")
ANN, BEN, OPS = ({"Authorization": f"Bearer {S.create_session(u)}"} for u in (ann, ben, ops))
URL = "/api/admin/ai-providers"

# ── the admin's view, with the switch absent (the deployed state) ────────────
res = client.get(URL, headers=OPS)
view = res.json()
check("the admin can read the provider state", res.status_code == 200, res.text)
check("it says providers are off", view["enabled"] is False and view["enabled"] is ai_providers.enabled())
check("it says local inference is the default", view["default_inference"] == "local")
check("it says the state is the server's configuration, with no switch here",
      view["managed_by"] == "server_configuration" and view["runtime_toggle"] is False and view["restart_required"] is True)
check("it names the setting and the value that turns it on", view["setting"]["name"] == "ALIS_AI_PROVIDERS_ENABLED"
      and view["setting"]["on_value"] == "1" and view["setting"]["present"] is False)
check("it lists the approved provider types, which are the adapter's own", [k["id"] for k in view["kinds"]] == list(ai_providers.SUPPORTED_KINDS)
      and all(k["label"] and k["description"] for k in view["kinds"]))
check("it carries the data-egress warning users are shown", "outside the building" in view["disclosure"]
      and view["disclosure"] == client.get("/api/me/ai-providers", headers=ANN).json()["disclosure"])
check("nothing is stored yet", view["usage"] == {"users": [], "providers": 0, "stored_keys": 0} and view["private_hosts"] == [])
check("reading it contacted nothing", EGRESS == [], str(EGRESS))

# ── only the exact value "1" is on, and the view follows the environment on every read ──
for value in ("0", "", "true", "yes", "on", "01", "1 ", " 1", "2", "enabled"):
    os.environ["ALIS_AI_PROVIDERS_ENABLED"] = value
    got = client.get(URL, headers=OPS).json()
    check(f"the setting {value!r} is not on", got["enabled"] is False and got["setting"]["present"] is True and ai_providers.enabled() is False)
    check(f"and the provider routes still refuse with it set to {value!r}",
          client.post("/api/me/ai-providers", headers=ANN, json={"name": "x", "base_url": "https://api.provider.example/v1", "api_key": "k"}).status_code == 403)
os.environ.pop("ALIS_AI_PROVIDERS_ENABLED", None)
check("with it absent again, off", client.get(URL, headers=OPS).json()["setting"]["present"] is False)
os.environ["ALIS_AI_PROVIDER_PRIVATE_HOSTS"] = " LLM.office.example , ,other.office.example"
check("the permitted on-network hosts are shown as configured", client.get(URL, headers=OPS).json()["private_hosts"] == ["llm.office.example", "other.office.example"])
os.environ.pop("ALIS_AI_PROVIDER_PRIVATE_HOSTS", None)
check("none of that contacted anything", EGRESS == [], str(EGRESS))

# ── there is nothing to flip ─────────────────────────────────────────────────
routes = [r for r in main.app.routes if isinstance(r, APIRoute)]
check("the admin's provider route is read-only", sorted(m for r in routes if r.path == URL for m in r.methods) == ["GET"])
check("no admin route writes provider configuration", [r.path for r in routes if "provider" in r.path and main._is_admin_path(r.path)] == [URL])
for method in ("POST", "PUT", "PATCH", "DELETE"):
    r = client.request(method, URL, headers=OPS, json={"enabled": True})
    check(f"{method} to it changes nothing", r.status_code == 405 and ai_providers.enabled() is False, str(r.status_code))
gate = inspect.getsource(ai_providers.enabled)
check("the switch is read from the environment and from nowhere else", "os.getenv(\"ALIS_AI_PROVIDERS_ENABLED\"" in gate
      and "store" not in gate and "setting" not in gate and S.get_system_setting("ai_providers_enabled") is None, gate)
S.set_system_setting("ai_providers_enabled", True, "ops")
check("even one written straight into the database", ai_providers.enabled() is False and client.get(URL, headers=OPS).json()["enabled"] is False
      and client.get("/api/me/ai-providers", headers=ANN).json()["enabled"] is False)

# ── the admin's alone ────────────────────────────────────────────────────────
unknown = client.get("/api/no-such-route-here", headers=BEN)
for who, headers in (("a member", BEN), ("nobody", {}), ("a bad token", {"Authorization": "Bearer nope"})):
    for method in ("GET", "POST", "PUT", "DELETE"):
        r = client.request(method, URL, headers=headers, json={"enabled": True} if method != "GET" else None)
        check(f"{who}: {method} {URL} doesn't exist", (r.status_code, r.content) == (unknown.status_code, unknown.content), f"{r.status_code} {r.text[:80]}")

# ── what the BFF does with the switch off, on every provider route ───────────
PROVIDER, KEY = "b" * 32, "sk-test-not-a-real-key-000000"
S.set_setting(ann, "ai_providers", [{"id": PROVIDER, "name": "Stored before", "base_url": "https://api.provider.example/v1",
                                     "kind": "openai_compatible", "external": True}])
S.put_secret(ann, f"aiprovider:{PROVIDER}", KEY)
before = len(EGRESS)
mine = client.get("/api/me/ai-providers", headers=ANN)
check("a user is told providers are off, and still sees one stored earlier", mine.status_code == 200 and mine.json()["enabled"] is False
      and [p["id"] for p in mine.json()["providers"]] == [PROVIDER] and KEY not in mine.text)
add = client.post("/api/me/ai-providers", headers=ANN, json={"name": "New", "base_url": "https://api.provider.example/v1", "api_key": "sk-another-test-key"})
check("adding one is refused", add.status_code == 403 and "turned off" in add.json()["detail"], add.text)
check("and stored nothing", len(S.get_settings(ann)["ai_providers"]) == 1 and [s["name"] for s in S.list_secrets(ann)] == [f"aiprovider:{PROVIDER}"])
check("verifying a stored one is refused", client.post(f"/api/me/ai-providers/{PROVIDER}/verify", headers=ANN).status_code == 403)
chat = client.post(f"/api/me/ai-providers/{PROVIDER}/chat", headers=ANN, json={"model": "m", "message": "confidential text", "consent": True})
check("sending a message to one is refused, even with consent", chat.status_code == 403, chat.text)
check("the refusals resolved no name, opened no connection and built no provider request", EGRESS[before:] == [], str(EGRESS[before:]))
GATED = (main.my_ai_provider_add, main.my_ai_provider_verify, main.my_ai_provider_chat)


def first_statement(fn) -> str:
    body = ast.parse(textwrap.dedent(inspect.getsource(fn))).body[0].body
    if isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):   # the docstring
        body = body[1:]
    return ast.unparse(body[0])


check("each of those routes calls the gate before anything else", all(first_statement(fn) == "_require_ai_providers()" for fn in GATED),
      str([first_statement(fn) for fn in GATED]))
callers = [name for name, fn in vars(main).items() if inspect.isfunction(fn) and fn.__module__ == main.__name__
           and any(call in inspect.getsource(fn) for call in ("ai_providers.verify(", "ai_providers.chat("))]
check("and no other function in the BFF calls a provider", sorted(callers) == ["my_ai_provider_add", "my_ai_provider_chat", "my_ai_provider_verify"], str(callers))

# ── the admin sees how much is stored, never what ────────────────────────────
S.set_setting(ben, "ai_providers", [])
usage = client.get(URL, headers=OPS)
check("the admin sees counts per user", usage.json()["usage"] == {"users": [{"username": "ann", "providers": 1}], "providers": 1, "stored_keys": 1}, usage.text)
check("and no name, address or key", not any(x in usage.text for x in (KEY, "Stored before", "api.provider.example", PROVIDER)))
check("a stored provider can still be removed while providers are off", client.delete(f"/api/me/ai-providers/{PROVIDER}", headers=ANN).status_code == 200
      and S.read_secret(ann, f"aiprovider:{PROVIDER}") is None)
check("and the counts follow", client.get(URL, headers=OPS).json()["usage"] == {"users": [], "providers": 0, "stored_keys": 0})
audit = json.dumps([dict(r) for r in S.db.execute("SELECT * FROM audit")])
check("no key is in the audit log", KEY not in audit and "sk-another-test-key" not in audit)
check("providers were off throughout, and nothing left the process", ai_providers.enabled() is False and EGRESS == [], str(EGRESS))

print(f"=== test_admin_ai_providers: PASS ({len(PASSED)} checks) ===")
