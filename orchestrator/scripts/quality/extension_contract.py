"""Quality-owned extension descriptor contract around existing register/make.

This is not a new plugin loader. A future descriptor runtime is out of scope here.
Unknown backends must fail closed unless the caller passed an explicit default.
"""
from __future__ import annotations

import json
import re
from typing import Any

SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
KINDS = frozenset({"llm_transport", "embedding", "vision", "queue", "rendering", "tool", "ocr_transport"})
UNTRUSTED_HINTS = ("filesystem-write", "network-egress", "exec", "install-pip")


def parse_semver(text: str) -> tuple[int, int, int] | None:
    match = SEMVER.fullmatch((text or "").strip())
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def compatible(required: str, have: str) -> bool:
    r, h = parse_semver(required), parse_semver(have)
    return bool(r and h and h[0] == r[0] and (h[1], h[2]) >= (r[1], r[2]))


def validate_descriptor(raw: Any, *, alis_version: str = "0.1.0") -> list[str]:
    issues: list[str] = []
    if not isinstance(raw, dict):
        return ["descriptor is not an object"]
    for field in ("name", "version", "kind", "backend"):
        if not raw.get(field):
            issues.append(f"missing {field}")
    if raw.get("kind") not in KINDS:
        issues.append(f"unknown kind {raw.get('kind')!r}")
    if parse_semver(str(raw.get("version") or "")) is None:
        issues.append("malformed version")
    required = str(raw.get("requires_alis") or "0.1.0")
    if not compatible(required, alis_version):
        issues.append(f"requires_alis {required} incompatible with {alis_version}")
    perms = raw.get("permissions") or []
    if not isinstance(perms, list):
        issues.append("permissions must be a list")
    else:
        for p in perms:
            if p in UNTRUSTED_HINTS:
                issues.append(f"untrusted permission {p}")
    secrets = raw.get("secrets") or []
    if secrets:
        issues.append("secret requirements must be declared to an administrator before activation")
    resources = raw.get("resources") or {}
    if resources.get("gpu") and not resources.get("admitted"):
        issues.append("gpu resource declared but not admitted")
    return issues


def activation_allowed(descriptor: dict, *, alis_version: str = "0.1.0") -> bool:
    return not validate_descriptor(descriptor, alis_version=alis_version)


def dumps(descriptor: dict) -> str:
    return json.dumps(descriptor, indent=2, sort_keys=True)
