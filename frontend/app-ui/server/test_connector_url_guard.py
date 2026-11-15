"""Regression: validate_public_config must accept LAN/private workstation connector URLs (a connector targets an
MCP server on the office network) while rejecting the hostnames that are never a workstation and only ever a
request-forgery target: the BFF's own host (localhost / *.localhost) and cloud instance-metadata services.
Literal loopback/link-local/multicast/unspecified IPs stay rejected (pre-existing).

Run: python test_connector_url_guard.py  (from server/, with the frontend venv)
"""
import sys

import connectors as C

ALLOW = [
    "http://desk-pc:9000",          # workstation by LAN name
    "http://192.168.1.50:9000",     # RFC1918 workstation
    "http://10.0.0.5:9000",         # RFC1918 workstation
    "http://172.16.4.4:8080",       # RFC1918 workstation
    "https://api.example.com/v1",   # public
]
REJECT = [
    "http://localhost:8200",            # SSRF to the BFF host
    "http://api.localhost/",            # *.localhost
    "http://metadata.google.internal/", # cloud metadata
    "http://instance-data/latest/",     # cloud metadata alias
    "http://169.254.169.254/",          # link-local metadata (literal)
    "http://127.0.0.1:8250",            # loopback
    "ftp://desk/",                      # non-http scheme
]

PASS, FAIL = [], []


def check(cond, label):
    (PASS if cond else FAIL).append(label)
    if not cond:
        print(f"  [FAIL] {label}")


def allowed(url):
    try:
        C.validate_public_config({"url": url})
        return True
    except Exception:
        return False


for u in ALLOW:
    check(allowed(u) is True, f"allow LAN/public workstation URL: {u}")
for u in REJECT:
    check(allowed(u) is False, f"reject SSRF-target URL: {u}")

total = len(PASS) + len(FAIL)
print(f"{'FAIL' if FAIL else 'PASS'}: test_connector_url_guard ({len(PASS)}/{total} passed, {len(FAIL)} failed)")
sys.exit(1 if FAIL else 0)
