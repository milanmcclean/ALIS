#!/usr/bin/env python3
"""External AI provider adapter + endpoints against a MOCK OpenAI-compatible server. Proves the
deployment opt-in, the destination guard (no loopback, private or link-local hosts unless the deployment
names them), verify and model discovery, per-user encrypted key storage (never returned), verification
status, per-user isolation, and revocation. No real provider, no real key; the server is a local throwaway.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
FRONTEND = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(FRONTEND))

_TMP = Path(tempfile.mkdtemp(prefix="alis-aip-"))
os.environ["ALIS_VAULT_KEY_FILE"] = str(_TMP / "vault.key")
os.environ["ALIS_ORCH_URL"] = "http://127.0.0.1:9"
os.environ["ALIS_ORCH_TOKEN"] = "test-only-token"
os.environ.pop("ALIS_AI_PROVIDERS_ENABLED", None)
os.environ.pop("ALIS_AI_PROVIDER_PRIVATE_HOSTS", None)

import store as store_mod  # noqa: E402

store_mod.DB_PATH = _TMP / "uiapi.db"
store_mod.Store.__init__.__defaults__ = (store_mod.DB_PATH,)

import ai_providers  # noqa: E402
import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

GOOD_KEY = "sk-good-key-123"
HITS = {"n": 0}  # every request the mock provider receives


class MockProvider(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code); self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def do_GET(self):
        HITS["n"] += 1
        if self.path.endswith("/models"):
            if self.headers.get("Authorization", "") != f"Bearer {GOOD_KEY}":
                self.send_response(401); self.end_headers(); return
            return self._json(200, {"data": [{"id": "mock-small"}, {"id": "mock-large"}]})
        self.send_response(404); self.end_headers()

    def do_POST(self):
        HITS["n"] += 1
        if not self.path.endswith("/chat/completions"):
            self.send_response(404); self.end_headers(); return
        if self.headers.get("Authorization", "") != f"Bearer {GOOD_KEY}":
            return self._json(401, {"error": "bad key"})
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        model = body.get("model")
        msg = (body.get("messages") or [{}])[-1].get("content", "")
        if model == "ratelimited":
            return self._json(429, {"error": "rate limit"})
        return self._json(200, {"model": model, "choices": [{"message": {"role": "assistant", "content": f"echo: {msg}"}}]})


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); return int(s.getsockname()[1])


PORT = free_port()
srv = ThreadingHTTPServer(("127.0.0.1", PORT), MockProvider)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{PORT}/v1"

S = main.store
client = TestClient(main.app, follow_redirects=False)
PW = "pw-Prov-123!"
FAILED: list[str] = []


def check(label, ok, detail=""):
    print(f"  {'[PASS]' if ok else '[FAIL]'} {label}" + (f": {detail}" if detail and not ok else ""))
    if not ok:
        FAILED.append(label)


ann = S.create_user("aip-ann", PW, email="aip-ann@example.test")
ben = S.create_user("aip-ben", PW, email="aip-ben@example.test")
A = {"Authorization": f"Bearer {S.create_session(ann)}"}
B = {"Authorization": f"Bearer {S.create_session(ben)}"}

# Deployment opt-in: off unless the deployment turns it on.
off = client.get("/api/me/ai-providers", headers=A)
check("providers are off by default and say so", off.status_code == 200 and off.json().get("enabled") is False, off.text[:140])
r = client.post("/api/me/ai-providers", json={"name": "Mock", "base_url": BASE, "api_key": GOOD_KEY}, headers=A)
check("adding a provider while off is refused (403)", r.status_code == 403, str(r.status_code))
check("nothing is stored while off", not client.get("/api/me/ai-providers", headers=A).json()["providers"])
os.environ["ALIS_AI_PROVIDERS_ENABLED"] = "1"

# Destination guard: a provider is an external service, so loopback, private and link-local hosts are
# refused before any connection is made, unless the deployment names the host.
before = HITS["n"]
for label, url in (("loopback by name", f"http://localhost:{PORT}/v1"), ("loopback address", BASE),
                   ("IPv6 loopback", f"http://[::1]:{PORT}/v1"), ("private network", "http://10.0.0.5/v1"),
                   ("link-local metadata", "http://169.254.169.254/latest")):
    check(f"adapter refuses a {label} provider", ai_providers.verify(url, GOOD_KEY).get("ok") is False
          and "private or local" in ai_providers.verify(url, GOOD_KEY).get("error", ""), str(ai_providers.verify(url, GOOD_KEY)))
check("refused destinations are never contacted", HITS["n"] == before, f"{HITS['n'] - before} request(s)")
r = client.post("/api/me/ai-providers", json={"name": "LAN", "base_url": "http://10.0.0.5/v1", "api_key": GOOD_KEY}, headers=A)
check("registering a private-network provider is refused (400)", r.status_code == 400, f"{r.status_code} {r.text[:120]}")
check("a refused registration stores nothing", not client.get("/api/me/ai-providers", headers=A).json()["providers"])

# The connection goes to the address that was checked. A DNS answer that changes between the check and the
# request (public first, then loopback) can't redirect it, because the name is resolved once and the request
# is sent to that address with the provider's name in the Host header and the TLS server name.
import httpx  # noqa: E402
answers = iter(["8.8.8.8", "127.0.0.1", "127.0.0.1"])
lookups = []
sent = []
real_getaddrinfo, real_send = ai_providers.socket.getaddrinfo, httpx.Client.send


def rebinding_getaddrinfo(host, port, *a, **k):
    lookups.append(host)
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (next(answers), port))]


def capture_send(self, request, **k):
    sent.append(request)
    return httpx.Response(200, json={"data": [{"id": "pinned-model"}]}, request=request)


ai_providers.socket.getaddrinfo, httpx.Client.send = rebinding_getaddrinfo, capture_send
try:
    pinned = ai_providers.verify("https://provider.example:8443/v1", GOOD_KEY)
finally:
    ai_providers.socket.getaddrinfo, httpx.Client.send = real_getaddrinfo, real_send
req = sent[0] if sent else None
check("a provider request goes to the vetted address, resolved once",
      pinned.get("ok") is True and len(sent) == 1 and req.url.host == "8.8.8.8" and req.url.port == 8443
      and lookups == ["provider.example"], f"{pinned} {[str(r.url) for r in sent]} lookups={lookups}")
check("the pinned request carries the provider's name for Host and TLS",
      req is not None and req.headers.get("host") == "provider.example:8443"
      and req.extensions.get("sni_hostname") == "provider.example",
      f"host={req and req.headers.get('host')} sni={req and req.extensions.get('sni_hostname')}")
os.environ["ALIS_AI_PROVIDER_PRIVATE_HOSTS"] = "127.0.0.1"

# adapter
check("adapter verify ok lists models", ai_providers.verify(BASE, GOOD_KEY).get("models") == ["mock-small", "mock-large"])
check("adapter verify rejects a bad key", ai_providers.verify(BASE, "nope").get("error") == "the provider rejected the key")
check("adapter verify handles an unreachable host", ai_providers.verify("http://127.0.0.1:9/v1", GOOD_KEY).get("ok") is False)

# register + verify
r = client.post("/api/me/ai-providers", json={"name": "Mock", "base_url": BASE, "api_key": GOOD_KEY}, headers=A)
check("register returns 201 and a connected verification",
      r.status_code == 201 and r.json()["verification"]["status"] == "connected"
      and r.json()["verification"]["models"] == ["mock-small", "mock-large"], r.text[:140])
pid = r.json()["provider"]["id"]
check("the registration response carries no api key", "api_key" not in json.dumps(r.json()) and GOOD_KEY not in json.dumps(r.json()))
check("provider is marked external", r.json()["provider"]["external"] is True)

listed = client.get("/api/me/ai-providers", headers=A).json()
check("listing shows metadata only, never the key", GOOD_KEY not in json.dumps(listed) and listed["providers"][0]["id"] == pid)
check("listing discloses the external data boundary", "outside the building" in listed["disclosure"])
check("listing reports the deployment has providers on", listed.get("enabled") is True)

# verify endpoint
v = client.post(f"/api/me/ai-providers/{pid}/verify", headers=A)
check("verify endpoint reports connected", v.status_code == 200 and v.json()["status"] == "connected")

# isolation
check("another user can't see the provider", not client.get("/api/me/ai-providers", headers=B).json()["providers"])
check("another user can't verify it (404)", client.post(f"/api/me/ai-providers/{pid}/verify", headers=B).status_code == 404)

# bad registration
check("a non-http base URL is refused", client.post("/api/me/ai-providers", json={"name": "x", "base_url": "ftp://x", "api_key": "k"}, headers=A).status_code == 400)

# revocation
d = client.delete(f"/api/me/ai-providers/{pid}", headers=A)
check("delete revokes the provider", d.status_code == 200)
check("the key secret is gone after revocation", S.read_secret(ann, f"aiprovider:{pid}") is None)
check("verify after revocation is 404", client.post(f"/api/me/ai-providers/{pid}/verify", headers=A).status_code == 404)

# ---- external conversation routing: a real HTTP round-trip to the disposable provider ----
reg = client.post("/api/me/ai-providers", json={"name": "Mock2", "base_url": BASE, "api_key": GOOD_KEY}, headers=A)
pid2 = reg.json()["provider"]["id"]
nc = client.post(f"/api/me/ai-providers/{pid2}/chat", json={"model": "mock-small", "message": "hi", "consent": False}, headers=A)
check("chat without consent is refused (403)", nc.status_code == 403, str(nc.status_code))
ok = client.post(f"/api/me/ai-providers/{pid2}/chat", json={"model": "mock-small", "message": "hello there", "consent": True}, headers=A)
check("chat with consent routes and returns content", ok.status_code == 200 and ok.json().get("content") == "echo: hello there" and ok.json().get("external") is True, ok.text[:160])
rl = client.post(f"/api/me/ai-providers/{pid2}/chat", json={"model": "ratelimited", "message": "x", "consent": True}, headers=A)
check("provider rate limit surfaces as 429", rl.status_code == 429, str(rl.status_code))
big = client.post(f"/api/me/ai-providers/{pid2}/chat", json={"model": "mock-small", "message": "x" * 16001, "consent": True}, headers=A)
check("an oversized external message is bounded (413)", big.status_code == 413, str(big.status_code))
bch = client.post(f"/api/me/ai-providers/{pid2}/chat", json={"model": "mock-small", "message": "hi", "consent": True}, headers=B)
check("another user can't chat through the provider (404)", bch.status_code == 404, str(bch.status_code))

# A stored provider whose host is no longer permitted is not contacted.
os.environ["ALIS_AI_PROVIDER_PRIVATE_HOSTS"] = ""
before = HITS["n"]
blocked = client.post(f"/api/me/ai-providers/{pid2}/chat", json={"model": "mock-small", "message": "hi", "consent": True}, headers=A)
check("chat to a host that is no longer permitted is refused", blocked.status_code == 502 and HITS["n"] == before, f"{blocked.status_code} {HITS['n'] - before}")
os.environ["ALIS_AI_PROVIDER_PRIVATE_HOSTS"] = "127.0.0.1"

# Turning providers off stops use but still lets a user remove what they stored.
os.environ["ALIS_AI_PROVIDERS_ENABLED"] = "0"
check("chat while off is refused (403)", client.post(f"/api/me/ai-providers/{pid2}/chat", json={"model": "mock-small", "message": "hi", "consent": True}, headers=A).status_code == 403)
check("verify while off is refused (403)", client.post(f"/api/me/ai-providers/{pid2}/verify", headers=A).status_code == 403)
check("removing a provider still works while off", client.delete(f"/api/me/ai-providers/{pid2}", headers=A).status_code == 200)
check("the removed provider's key is gone", S.read_secret(ann, f"aiprovider:{pid2}") is None)

# audit carries no secret and no content
audit_text = json.dumps([dict(r) for r in S.db.execute("SELECT * FROM audit")])
check("the audit log never contains the key", GOOD_KEY not in audit_text)
check("the audit log never contains the message content", "hello there" not in audit_text and "echo:" not in audit_text)

srv.shutdown()
print(f"\n{'FAIL' if FAILED else 'PASS'}: test_ai_providers ({len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
