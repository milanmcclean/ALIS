"""External AI provider adapter (OpenAI-compatible HTTP).

Every call here sends data OUTSIDE the building. The caller is responsible for disclosing that to the
user and getting consent before routing any conversation content; this module only verifies a provider
and lists its models. The API key is never logged, never returned, and is redacted from any error
text. Supported account model: a user-owned API key against an OpenAI-compatible base URL. Consumer
chat subscriptions and browser session tokens are NOT supported and must not be used.
"""
from __future__ import annotations

import ipaddress
import os
import socket
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

import httpx

SUPPORTED_KINDS = ("openai_compatible",)


def enabled() -> bool:
    """External providers are off unless the deployment opts in (ALIS_AI_PROVIDERS_ENABLED=1)."""
    return os.getenv("ALIS_AI_PROVIDERS_ENABLED", "0") == "1"


def _vet(base_url: str) -> tuple[Optional[str], Optional[str]]:
    """(why the URL may not be called, or None; the vetted address to connect to, or None to connect by name).

    A provider is an external service, so its host must resolve only to public addresses. Without this,
    any signed-in user could make the BFF send requests to loopback services, the private network or a
    link-local metadata address. A deployment that runs its own OpenAI-compatible server on its network
    names that host in ALIS_AI_PROVIDER_PRIVATE_HOSTS (comma-separated, matched exactly); that host is
    connected to by name."""
    try:
        parts = urlsplit(base_url or "")
        port = parts.port
    except ValueError:
        return "a provider base URL must be a valid http(s) URL", None
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host:
        return "a provider base URL must be http(s) with a host", None
    permitted = {h.strip().lower() for h in os.getenv("ALIS_AI_PROVIDER_PRIVATE_HOSTS", "").split(",") if h.strip()}
    if host in permitted:
        return None, None
    try:
        infos = socket.getaddrinfo(host, port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError):
        return "the provider host could not be resolved", None
    addresses = []
    for info in infos:
        try:
            address = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        except ValueError:
            return "the provider host resolved to an address that could not be checked", None
        if not address.is_global:
            return "the provider host is a private or local address, which this deployment does not permit", None
        addresses.append(str(address))
    if not addresses:
        return "the provider host could not be resolved", None
    return None, addresses[0]


def destination_error(base_url: str) -> Optional[str]:
    """Why this provider URL may not be called, or None if it may."""
    return _vet(base_url)[0]


def _send(method: str, base: str, path: str, api_key: str, *, timeout: float, body: Optional[dict] = None):
    """Send one request to the provider, or return why it may not be sent.

    The connection goes to the exact address that was vetted: the URL carries that address, while the Host
    header and the TLS server name (which the certificate is checked against) carry the provider's name. The
    name is never resolved a second time, so a DNS answer that changes between the check and the request
    can't redirect it. Redirects are not followed."""
    refused, address = _vet(base)
    if refused:
        return refused, None
    parts = urlsplit(f"{base}{path}")
    headers = {"Authorization": f"Bearer {api_key}"}
    extensions = {}
    url = parts.geturl()
    if address is not None:
        literal = f"[{address}]" if ":" in address else address
        url = urlunsplit((parts.scheme, literal + (f":{parts.port}" if parts.port else ""), parts.path, parts.query, ""))
        headers["Host"] = parts.hostname + (f":{parts.port}" if parts.port else "")
        if parts.scheme == "https":
            extensions["sni_hostname"] = parts.hostname
    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        request = client.build_request(method, url, headers=headers, json=body, extensions=extensions)
        return None, client.send(request)


def _redact(text: str, key: str) -> str:
    if key and text:
        text = text.replace(key, "****")
    return text[:300]


def verify(base_url: str, api_key: str, *, timeout: float = 15.0) -> dict:
    """Confirm the provider answers and the key is accepted; return the discoverable model ids.
    Read-only: it lists models and sends no conversation content."""
    base = (base_url or "").rstrip("/")
    try:
        refused, r = _send("GET", base, "/models", api_key, timeout=timeout)
    except httpx.HTTPError as e:
        return {"ok": False, "error": f"unreachable: {type(e).__name__}"}
    if refused:
        return {"ok": False, "error": refused}
    if r.status_code in (401, 403):
        return {"ok": False, "error": "the provider rejected the key"}
    if r.status_code == 429:
        return {"ok": False, "error": "rate limited by the provider; try again later"}
    if r.status_code >= 400:
        return {"ok": False, "error": _redact(f"HTTP {r.status_code}: {r.text}", api_key)}
    try:
        data = r.json().get("data", [])
        models = [str(m.get("id")) for m in data if isinstance(m, dict) and m.get("id")][:200]
    except (ValueError, AttributeError):
        return {"ok": False, "error": "the provider returned a response that wasn't a model list"}
    return {"ok": True, "models": models}


def chat(base_url: str, api_key: str, model: str, messages: list, *,
         timeout: float = 60.0, max_tokens: int = 1024) -> dict:
    """Route one bounded, non-streaming chat request to the provider. The request LEAVES the building;
    the caller must have the user's explicit consent before calling this. Returns the assistant text or
    a clean, redacted error. A 429 is reported as retryable. No content or key is logged here."""
    base = (base_url or "").rstrip("/")
    try:
        refused, r = _send("POST", base, "/chat/completions", api_key, timeout=timeout,
                           body={"model": model, "messages": messages, "max_tokens": max_tokens, "stream": False})
    except httpx.TimeoutException:
        return {"ok": False, "error": "the provider timed out"}
    except httpx.HTTPError as e:
        return {"ok": False, "error": f"unreachable: {type(e).__name__}"}
    if refused:
        return {"ok": False, "error": refused}
    if r.status_code in (401, 403):
        return {"ok": False, "error": "the provider rejected the key"}
    if r.status_code == 429:
        return {"ok": False, "error": "rate limited by the provider; try again later", "retry": True}
    if r.status_code >= 400:
        return {"ok": False, "error": _redact(f"HTTP {r.status_code}: {r.text}", api_key)}
    try:
        data = r.json()
        content = data["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        return {"ok": False, "error": "the provider returned an unexpected response shape"}
    return {"ok": True, "content": str(content), "model": str(data.get("model", model))}
