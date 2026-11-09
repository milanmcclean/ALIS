#!/usr/bin/env python3
"""Runnable proof of the native shell's connection-target resolution.

This mirrors EXACTLY the precedence + default in src/lib.rs `resolve_target` (the native
binary itself builds on the Windows host, so this oracle is how the logic is proven here).
Precedence (highest first):
    1. env  ALIS_TARGET
    2. conf  alis-shell.conf.json  ("target_url")
    3. default  http://127.0.0.1:5174

Run: python3 verify_target.py
"""
import json
import os
import tempfile
from urllib.parse import urlparse

DEFAULT_TARGET = "http://127.0.0.1:5174"   # MUST match lib.rs DEFAULT_TARGET
CONF_FILENAME = "alis-shell.conf.json"


def origin_prefix(url):
    """Identical to lib.rs origin_prefix."""
    trimmed = (url or "").strip()
    if trimmed.startswith("https://"):
        scheme, rest = "https://", trimmed[len("https://"):]
    elif trimmed.startswith("http://"):
        scheme, rest = "http://", trimmed[len("http://"):]
    else:
        return ""
    hostport = rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    return f"{scheme}{hostport}" if hostport else ""


def navigation_allowed(target, href):
    """Identical to lib.rs navigation_allowed."""
    href = (href or "").strip()
    if href == "about:blank" or href.startswith("blob:"):
        return True
    origin = origin_prefix(target)
    if not origin:
        return False
    return href == origin or href.startswith(origin + "/") or href.startswith(origin + "?")


def is_allowed_office_origin(url):
    """Identical to lib.rs is_allowed_office_origin: http(s), host, no credentials or fragment."""
    try:
        parsed = urlparse((url or "").strip())
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if parsed.username or parsed.password or parsed.fragment:
        return False
    if not parsed.hostname:
        return False
    return True


def resolve_target(env_val, conf_path):
    """Identical logic to Rust resolve_target(env_val, conf_path) → (url, source)."""
    if env_val is not None:
        v = env_val.strip()
        if v and is_allowed_office_origin(v):
            return v, "env:ALIS_TARGET"
    if conf_path and os.path.exists(conf_path):
        try:
            with open(conf_path) as f:
                conf = json.load(f)
            t = (conf.get("target_url") or "").strip()
            if t and is_allowed_office_origin(t):
                return t, f"conf:{conf_path}"
        except Exception:
            pass
    return DEFAULT_TARGET, "default"


def _write_conf(target):
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump({"target_url": target}, f)
    return path


def run_checks():
    out = []

    def check(name, cond, detail=""):
        out.append((name, bool(cond), detail))

    # 1. no env, no conf → compiled default (LOCAL, no hardcoded-elsewhere URL)
    url, src = resolve_target(None, None)
    check("default = local loopback (no env, no conf)", url == DEFAULT_TARGET and src == "default", f"{url} [{src}]")
    check("default is a LOCAL address", url.startswith("http://127.0.0.1") or url.startswith("http://localhost"), url)

    # 2. conf override → points the app elsewhere (e.g. the front-end PC LAN IP at deploy)
    lan = "http://192.0.2.50:5174"
    conf = _write_conf(lan)
    url, src = resolve_target(None, conf)
    check("conf override re-points the target (LAN, no rebuild)", url == lan and src.startswith("conf:"), f"{url} [{src}]")

    # 3. conf override → any other address
    ts = "http://198.51.100.10:5174"
    conf_ts = _write_conf(ts)
    url, src = resolve_target(None, conf_ts)
    check("conf can be any address", url == ts, f"{url} [{src}]")

    # 4. env beats conf (ops/testing override)
    url, src = resolve_target("http://10.0.0.9:5174", conf)
    check("env ALIS_TARGET wins over conf", url == "http://10.0.0.9:5174" and src == "env:ALIS_TARGET", f"{url} [{src}]")

    # 5. blank values fall through (don't accidentally blank the target)
    blank = _write_conf("")
    url, src = resolve_target("   ", blank)
    check("blank env + blank conf → falls back to default", url == DEFAULT_TARGET and src == "default", f"{url} [{src}]")

    # 6. the shipped conf file in this repo defaults to LOCAL (no hardcoded remote)
    repo_conf = os.path.join(os.path.dirname(__file__), CONF_FILENAME)
    url, src = resolve_target(None, repo_conf)
    check("shipped alis-shell.conf.json defaults LOCAL", url.startswith("http://127.0.0.1"), f"{url} [{src}]")

    url, src = resolve_target("javascript:alert(1)", conf)
    check("javascript env is refused and does not become the window", url == lan and src.startswith("conf:"), f"{url} [{src}]")
    bad = _write_conf("file:///etc/passwd")
    url, src = resolve_target(None, bad)
    check("file conf is refused and falls back to default", url == DEFAULT_TARGET and src == "default", f"{url} [{src}]")
    url, src = resolve_target("http://user:pass@192.0.2.50:5174", None)
    check("credentialed origin is refused", url == DEFAULT_TARGET, f"{url} [{src}]")
    url, src = resolve_target("https://192.0.2.50:8443", None)
    check("https office origin is allowed", url == "https://192.0.2.50:8443" and src == "env:ALIS_TARGET", f"{url} [{src}]")
    office = "https://192.0.2.50:8443"
    check("same-origin path navigation is allowed", navigation_allowed(office, office + "/app"))
    check("blob downloads are allowed", navigation_allowed(office, "blob:https://192.0.2.50:8443/abc"))
    check("about:blank is allowed", navigation_allowed(office, "about:blank"))
    check("other http host is refused", not navigation_allowed(office, "https://evil.example/"))
    check("javascript navigation is refused", not navigation_allowed(office, "javascript:alert(1)"))
    check("file navigation is refused", not navigation_allowed(office, "file:///etc/passwd"))
    os.unlink(bad)

    for p in (conf, conf_ts, blank):
        os.unlink(p)
    return out


def main():
    rows = run_checks()
    print("=== ALIS shell — connection-target resolution (oracle for lib.rs) ===")
    p = sum(ok for _, ok, _ in rows)
    for name, ok, detail in rows:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}  — {detail}")
    print(f"\n{p}/{len(rows)} checks passed")
    return 0 if p == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
