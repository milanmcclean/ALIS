"""Unit tests for the airlock: spend-cap, allowlist, content-policy, and logging logic.

Uses a MOCKED outbound function — no real API call. Importable (run_checks) so the Spark
dry-run can exercise it, and runnable standalone (`python compute/airlock/test_airlock.py`).
"""
from __future__ import annotations

from datetime import datetime, timezone

from .airlock import (
    Airlock,
    AirlockDisabled,
    CorpusEgressRefused,
    EndpointNotAllowed,
    EscalationPayload,
    SpendCapExceeded,
)

ENDPOINT = "https://llm-endpoint.example"
_FIXED = datetime(2026, 6, 28, 12, 0, 0, tzinfo=timezone.utc)


def _mock_outbound_factory():
    calls = []

    def outbound(payload):
        calls.append(payload)
        return {"ok": True, "echo": payload.task}

    return outbound, calls


def _payload(cost, tokens=1000, purpose="escalation", escalation_only=True):
    return EscalationPayload(
        purpose=purpose, task="resolve an ambiguous clause interpretation",
        content="minimal escalation context only",
        estimated_cost_usd=cost, token_estimate=tokens, escalation_only=escalation_only,
    )


def _airlock(enabled=True, cap=25.0, outbound=None):
    return Airlock(
        enabled=enabled, allowlist_endpoint=ENDPOINT, spend_cap_usd=cap,
        outbound_fn=outbound, clock=lambda: _FIXED,
    )


def run_checks() -> list[tuple[str, bool, str]]:
    out: list[tuple[str, bool, str]] = []

    # 1. under-cap call succeeds, accrues spend, makes exactly one mocked outbound call
    outbound, calls = _mock_outbound_factory()
    al = _airlock(outbound=outbound)
    res = al.escalate(_payload(5.0), endpoint=ENDPOINT)
    out.append(("under-cap call allowed", res == {"ok": True, "echo": "resolve an ambiguous clause interpretation"}
                and al.spent_usd == 5.0 and len(calls) == 1, f"spent={al.spent_usd}"))

    # 2. accumulation then cap enforced BEFORE the call (no extra outbound invocation)
    al.escalate(_payload(15.0), endpoint=ENDPOINT)  # spent now 20
    before = len(calls)
    capped = False
    try:
        al.escalate(_payload(10.0), endpoint=ENDPOINT)  # 20+10 > 25
    except SpendCapExceeded:
        capped = True
    out.append(("spend cap enforced", capped and al.spent_usd == 20.0 and len(calls) == before,
                f"spent={al.spent_usd}, calls={len(calls)}"))

    # 3. non-allowlisted endpoint refused
    outbound, calls = _mock_outbound_factory()
    al = _airlock(outbound=outbound)
    refused = False
    try:
        al.escalate(_payload(1.0), endpoint="https://evil.example.com")
    except EndpointNotAllowed:
        refused = True
    out.append(("non-allowlisted endpoint refused", refused and len(calls) == 0, ""))

    # 4. corpus / non-escalation payload refused (corpus never egresses)
    outbound, calls = _mock_outbound_factory()
    al = _airlock(outbound=outbound)
    blocked = False
    try:
        al.escalate(_payload(1.0, escalation_only=False), endpoint=ENDPOINT)
    except CorpusEgressRefused:
        blocked = True
    out.append(("corpus egress refused", blocked and len(calls) == 0, ""))

    # 5. disabled airlock refuses everything (PC bench posture)
    al = _airlock(enabled=False, outbound=_mock_outbound_factory()[0])
    disabled = False
    try:
        al.escalate(_payload(1.0), endpoint=ENDPOINT)
    except AirlockDisabled:
        disabled = True
    out.append(("disabled airlock refuses", disabled, ""))

    # 6. logging captures timestamp, purpose, tokens, cost, allowed-flag for every attempt
    outbound, _ = _mock_outbound_factory()
    al = _airlock(outbound=outbound)
    al.escalate(_payload(2.0, purpose="p-allow"), endpoint=ENDPOINT)
    try:
        al.escalate(_payload(999.0, purpose="p-deny"), endpoint=ENDPOINT)
    except SpendCapExceeded:
        pass
    e0, e1 = al.log[0], al.log[1]
    log_ok = (e0.allowed and not e1.allowed and e0.purpose == "p-allow" and e1.purpose == "p-deny"
              and e0.tokens == 1000 and e0.cost_usd == 2.0 and e0.timestamp == _FIXED.isoformat())
    out.append(("logging complete", log_ok, f"entries={len(al.log)}"))

    # 7. a config that doesn't set the airlock up leaves it off, and no endpoint means no egress
    al = Airlock.from_config({})
    off_by_default = al.enabled is False and al.allowlist_endpoint == "" and al.spend_cap_usd == 0
    out.append(("off by default, with no endpoint", off_by_default, ""))
    outbound, calls = _mock_outbound_factory()
    al = Airlock(enabled=True, allowlist_endpoint="", spend_cap_usd=25.0, outbound_fn=outbound, clock=lambda: _FIXED)
    refused = False
    try:
        al.escalate(_payload(1.0), endpoint="")
    except EndpointNotAllowed:
        refused = True
    out.append(("enabled with no endpoint refuses", refused and len(calls) == 0, ""))

    return out


def main() -> int:
    rows = run_checks()
    print("=== airlock unit tests ===")
    for name, ok, detail in rows:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}{('  — ' + detail) if detail else ''}")
    return 0 if all(ok for _, ok, _ in rows) else 1


if __name__ == "__main__":
    import sys
    sys.exit(main())
