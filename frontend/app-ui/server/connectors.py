"""Validation for record-only workstation connector metadata.

This module performs no network access. A future MCP transport must use a separate
DNS-pinning/private-address guard before opening a socket; saving a record is not a
connection attempt.
"""
from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit


PUBLIC_KEYS = frozenset(("url", "workstation", "scopes"))
SECRET_KEY = re.compile(r"(?:secret|token|password|passwd|pwd|api[_-]?key|authorization|auth|credential|private|bearer|cookie|session|client[_-]?secret)", re.I)
SCOPE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
MAX_CONFIG_DEPTH = 8


def _bad(message: str):
    from store import UserError
    raise UserError(message)


def _walk_keys(value, depth: int = 0) -> None:
    if depth > MAX_CONFIG_DEPTH:
        _bad("Connector configuration is too deeply nested.")
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str) or SECRET_KEY.search(key) or key not in PUBLIC_KEYS:
                _bad("Connector configuration may contain only url, workstation, and scopes; credentials are not accepted.")
            _walk_keys(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _walk_keys(child, depth + 1)


def _public_config(config: dict) -> dict:
    if not isinstance(config, dict):
        _bad("Connector configuration must be an object.")
    _walk_keys(config)
    out: dict = {}
    for key in ("url", "workstation"):
        value = config.get(key)
        if value is not None:
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > 512:
                _bad(f"Connector {key} must be a short text value.")
            out[key] = value.strip()
    if "scopes" in config:
        scopes = config["scopes"]
        if not isinstance(scopes, list) or len(scopes) > 64 or any(not isinstance(s, str) for s in scopes):
            _bad("Connector scopes must be a list of labels.")
        normalized = []
        for scope in scopes:
            label = scope.strip()
            if not label or len(label) > 128 or not SCOPE.fullmatch(label):
                _bad("Connector scopes contain an invalid label.")
            if label not in normalized:
                normalized.append(label)
        out["scopes"] = normalized
    return out


def validate_public_config(config: dict) -> dict:
    """Validate and normalize the only configuration accepted from the browser."""
    out = _public_config(config)
    url = out.get("url")
    if url:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            _bad("Connector URL must be an http or https address with a hostname.")
        if parsed.username or parsed.password or parsed.fragment:
            _bad("Connector URL cannot contain credentials or a fragment.")
        try:
            if parsed.port is not None and not (1 <= parsed.port <= 65535):
                _bad("Connector URL has an invalid port.")
        except ValueError:
            _bad("Connector URL has an invalid port.")
        # Literal special-use addresses are refused at the record boundary. Hostnames are
        # accepted for workstation records, but a future request path must resolve and pin
        # every address and reject private/loopback/link-local answers before connecting.
        try:
            address = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            address = None
        if address is not None and (address.is_loopback or address.is_link_local or address.is_multicast or address.is_unspecified):
            _bad("Connector URL cannot use a loopback, link-local, multicast, or unspecified address.")
        # Private/LAN addresses are INTENTIONALLY allowed: a connector targets a workstation MCP server on the
        # office network (e.g. http://desk-pc:9000). But a few hostnames are never a workstation and only ever a
        # request-forgery target — the BFF's own host, or a cloud instance-metadata service — so refuse those by
        # name at the record boundary too. (The connect-time transport, when built, must still resolve-and-pin
        # every address per the deployment's egress policy; see _vet in ai_providers.py.)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        if hostname == "localhost" or hostname.endswith(".localhost") or hostname in _FORBIDDEN_HOSTS:
            _bad("Connector URL cannot target localhost or a cloud metadata host.")
    return out


# Hostnames that are never a legitimate workstation connector and only ever an SSRF target.
_FORBIDDEN_HOSTS = {"metadata", "metadata.google.internal", "instance-data", "metadata.goog"}


def public_legacy_config(config) -> dict:
    """Best-effort public projection used while migrating old records."""
    if not isinstance(config, dict):
        return {}
    return {key: config[key] for key in PUBLIC_KEYS if key in config and key != "scopes" or key == "scopes" and isinstance(config.get(key), list)}
