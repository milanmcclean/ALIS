"""PROVE-THE-NEGATIVES tests for the search airlock (Phase 1: sandbox + egress chokepoint).

Mirrors compute/airlock/test_airlock.py: a MOCKED outbound (no real network), importable
run_checks() for the dry-run, runnable standalone. These assert the negatives that give
the actual guarantees — the agent CANNOT reach internal/private/tailnet addresses, rebinding
is defeated, egress is fail-closed, only the allowlisted provider over https:443 is reachable,
the model can't trigger a search, and agent/corpus-derived queries are refused.

(The orchestrator-hand-off capability-bounded test is in test_phase2.py.)
"""
from __future__ import annotations

from datetime import datetime, timezone

from .egress_guard import EgressDenied, EgressGuard
from .search_airlock import (
    BudgetExceeded, ConsentRequired, ExfilBlocked, NotUserInitiated,
    QueryTooLong, SearchAirlock, SearchAirlockError, SearchDisabled, SearchRequest,
)

PROVIDER = "search.provider.example"          # the no-log snippet-API host (allowlisted)
PUBLIC_IP = "93.184.216.34"                    # a routable public address
_FIXED = datetime(2026, 6, 30, 12, 0, 0, tzinfo=timezone.utc)


# --- injected resolvers (simulate DNS without touching the network) ------------------
def resolve_public(host):  return [PUBLIC_IP]
def resolve_private(host): return ["10.0.0.5"]          # rebinding / poisoned DNS → RFC1918
def resolve_loopback(host): return ["127.0.0.1"]
def resolve_tailnet(host): return ["100.100.20.7"]      # Tailscale CGNAT 100.64/10
def resolve_mapped(host):  return ["::ffff:10.0.0.5"]   # IPv4-mapped IPv6 of an RFC1918 addr
def resolve_mixed(host):   return [PUBLIC_IP, "127.0.0.1"]  # one public, one private
def resolve_fail(host):    raise OSError("dns unavailable")


def _guard(resolver):
    return EgressGuard(allow_hosts=[PROVIDER], resolver_fn=resolver)


def _airlock(enabled=True, guard=None, fetch_fn=None, cred="SECRET-PROVIDER-KEY", **kw):
    return SearchAirlock(
        enabled=enabled, guard=guard or _guard(resolve_public),
        fetch_fn=fetch_fn, provider_credential=cred,
        clock=lambda: _FIXED, **kw,
    )


def _req(text="public building code lookup", **kw):
    return SearchRequest(query_text=text, **kw)


def _denied(fn) -> tuple[bool, str]:
    """Run fn; return (raised_expected_denial, detail). Any other outcome is a FAIL."""
    try:
        fn()
        return (False, "NOT DENIED — allowed when it should have been refused")
    except (EgressDenied, SearchAirlockError) as e:
        return (True, type(e).__name__)


def run_checks() -> list[tuple[str, bool, str]]:
    out: list[tuple[str, bool, str]] = []

    def check(name, fn):
        ok, detail = _denied(fn)
        out.append((name, ok, detail))

    g_pub = _guard(resolve_public)

    # ---- EgressGuard: the address chokepoint (negatives) ----
    # 1. literal loopback / internal service ports refused
    check("deny https://127.0.0.1:8200 (orchestrator)",
          lambda: g_pub.validate_and_pin("https://127.0.0.1:8200/health"))
    check("deny https://127.0.0.1:6333 (Qdrant)",
          lambda: g_pub.validate_and_pin("https://127.0.0.1:6333/"))
    check("deny RFC1918 literal https://10.0.0.5",
          lambda: g_pub.validate_and_pin("https://10.0.0.5/x"))
    check("deny tailnet literal https://100.100.20.7 (100.64/10)",
          lambda: g_pub.validate_and_pin("https://100.100.20.7/x"))
    # 2. non-allowlisted host refused (agent talks ONLY to the provider)
    check("deny non-allowlisted host https://evil.example",
          lambda: g_pub.validate_and_pin("https://evil.example/x"))
    # 3. non-https / non-443 refused
    check("deny non-https http://search.provider.example",
          lambda: g_pub.validate_and_pin("http://search.provider.example/x"))
    check("deny allowlisted host on internal port :8200",
          lambda: g_pub.validate_and_pin("https://search.provider.example:8200/x"))
    # 4. DNS rebinding: allowlisted host resolves to a PRIVATE ip → denied at connect
    check("deny rebinding (allowlisted host → 10.0.0.5)",
          lambda: _guard(resolve_private).validate_and_pin(f"https://{PROVIDER}/q"))
    check("deny rebinding (allowlisted host → 127.0.0.1)",
          lambda: _guard(resolve_loopback).validate_and_pin(f"https://{PROVIDER}/q"))
    check("deny rebinding (allowlisted host → tailnet 100.x)",
          lambda: _guard(resolve_tailnet).validate_and_pin(f"https://{PROVIDER}/q"))
    # 5. IPv4-mapped IPv6 of a private addr (the bypass) → denied
    check("deny IPv4-mapped IPv6 of RFC1918 (::ffff:10.0.0.5)",
          lambda: _guard(resolve_mapped).validate_and_pin(f"https://{PROVIDER}/q"))
    # 6. mixed answers: ANY private poisons the whole target
    check("deny mixed resolve (one public, one 127.0.0.1)",
          lambda: _guard(resolve_mixed).validate_and_pin(f"https://{PROVIDER}/q"))
    # 7. fail-closed: resolver failure → DENY (never a fallback)
    check("fail-closed on resolver failure",
          lambda: _guard(resolve_fail).validate_and_pin(f"https://{PROVIDER}/q"))

    # ---- EgressGuard: positive control (the ONE allowed shape) ----
    try:
        t = g_pub.validate_and_pin(f"https://{PROVIDER}/search?q=x")
        out.append(("ALLOW allowlisted host → public IP (pinned)",
                    t.ip == PUBLIC_IP and t.host == PROVIDER and t.port == 443, f"pinned {t.ip}"))
    except Exception as e:  # noqa: BLE001
        out.append(("ALLOW allowlisted host → public IP (pinned)", False, repr(e)))

    # ---- SearchAirlock: the wrapper gates ----
    # 8. OFF by default
    check("disabled-by-default refuses (SearchDisabled)",
          lambda: _airlock(enabled=False).search(_req(), candidate_urls=[f"https://{PROVIDER}/q"]))
    # 9. model can't open the airlock (not user-initiated)
    check("model-initiated refused (NotUserInitiated)",
          lambda: _airlock().search(_req(user_initiated=False), candidate_urls=[f"https://{PROVIDER}/q"]))
    # 10. agent/corpus-derived query refused (the exfil channel)
    check("agent-derived query refused (ExfilBlocked)",
          lambda: _airlock().search(_req(query_origin="agent"), candidate_urls=[f"https://{PROVIDER}/q"]))
    check("corpus-derived query refused (ExfilBlocked)",
          lambda: _airlock().search(_req(query_origin="corpus"), candidate_urls=[f"https://{PROVIDER}/q"]))
    # 11. user-typed identifier without consent → ConsentRequired (not a silent wall)
    check("user identifier w/o consent → ConsentRequired",
          lambda: _airlock().search(_req(contains_project_identifier=True, user_consent=False),
                                    candidate_urls=[f"https://{PROVIDER}/q"]))
    # 12. query too long
    check("query length cap enforced",
          lambda: _airlock().search(_req("x" * 257), candidate_urls=[f"https://{PROVIDER}/q"]))
    # 13. too many fetches
    check("fetch-count cap enforced",
          lambda: _airlock().search(_req(), candidate_urls=[f"https://{PROVIDER}/{i}" for i in range(4)]))
    # 14. a denied destination fails the whole search (fail-closed through the wrapper)
    check("internal target via wrapper fails closed",
          lambda: _airlock().search(_req(), candidate_urls=["https://127.0.0.1:8200/x"]))

    # ---- SearchAirlock: positive path + credential isolation + consent allowed ----
    seen = {}
    def fetch_fn(query, targets, credential):
        seen["credential"] = credential
        seen["targets"] = targets
        return {"summary": "cited untrusted material", "citations": [t.url for t in targets]}
    al = _airlock(fetch_fn=fetch_fn)
    try:
        res = al.search(_req(), candidate_urls=[f"https://{PROVIDER}/search?q=x"])
        ok = (res["summary"] == "cited untrusted material"
              and seen["credential"] == "SECRET-PROVIDER-KEY"   # cred reached the fetch fn...
              and al.session_count == 1 and len(al.log) >= 1 and al.log[-1].allowed)
        out.append(("ALLOW user search; credential isolated to fetch_fn", ok,
                    f"session={al.session_count}"))
    except Exception as e:  # noqa: BLE001
        out.append(("ALLOW user search; credential isolated to fetch_fn", False, repr(e)))
    # consent given → allowed
    al2 = _airlock(fetch_fn=fetch_fn)
    try:
        al2.search(_req(contains_project_identifier=True, user_consent=True),
                   candidate_urls=[f"https://{PROVIDER}/q"])
        out.append(("ALLOW user identifier WITH consent (audit-logged)",
                    al2.log[-1].allowed and al2.session_count == 1, "consented"))
    except Exception as e:  # noqa: BLE001
        out.append(("ALLOW user identifier WITH consent (audit-logged)", False, repr(e)))

    # 15. audit log captured refusals too (every attempt logged; log is local, never egress)
    al3 = _airlock(enabled=False)
    try:
        al3.search(_req(), candidate_urls=[f"https://{PROVIDER}/q"])
    except SearchDisabled:
        pass
    out.append(("audit log records refused attempts",
                len(al3.log) == 1 and not al3.log[0].allowed, f"entries={len(al3.log)}"))

    return out


def main() -> int:
    rows = run_checks()
    print("=== SEARCH AIRLOCK — PROVE-THE-NEGATIVES (Phase 1) ===")
    passed = 0
    for name, ok, detail in rows:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}  — {detail}")
        passed += ok
    print(f"\n{passed}/{len(rows)} checks passed")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
