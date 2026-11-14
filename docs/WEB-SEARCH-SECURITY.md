# Safe Web Search: security design and build status

Web Search is an intended product capability, in development. The implementation lives in `compute/search_airlock/`. **The app doesn't offer it yet:** the BFF's `/api/websearch` route answers 503 unless `ALIS_WEBSEARCH_ENABLED=1` and the airlock is installed on the host, and even then it runs the placeholder provider, which returns canned text and makes no outbound request. The UI's search components (`WebSearchPanel.tsx`, `WebSearchTrigger.tsx`) exist but aren't mounted. Standing up SearXNG, wiring the route to it and offering it in the UI is the remaining work.

## Backend: self-hosted SearXNG
The backend is **self-hosted SearXNG on the compute node**: free, and **zero third-party query disclosure**
(the organization's queries never leave infrastructure the organization controls until SearXNG fetches results). Self-hosting
removes the third-party query-log surface entirely. SearXNG is a **confined component behind the existing
airlock + nftables firewall**, not an egress bypass. Two egress contexts:
- **Agent → local SearXNG** — confined to EXACTLY the local SearXNG endpoint (`LocalEndpointGuard`);
  the agent cannot reach the corpus / orchestrator :8200 / Qdrant :6333 / tailnet / the open web.
- **SearXNG → public web** — public-only (`PublicEgressGuard` + `searxng-egress-firewall.nft`):
  cannot reach loopback/RFC1918/link-local/IPv6-ULA/tailnet 100.64-10/internal ports.
Implementation: `compute/search_airlock/searxng.py` (+ `searxng/` config, `searxng-egress-firewall.nft`).
The negatives are covered by `compute/search_airlock/test_searxng.py` and the other airlock suites, all run by `./build.sh`; `scripts/spark_dryrun.py` also folds them into its search checks.
Live SearXNG stand-up + the OS firewall = **deployment** (see `searxng/README.md`). OFF by default.
The `placeholder` provider remains as a seam for a third-party snippet API, but the active backend is
`provider: searxng`.

## Design decisions
1. **Backend:** self-hosted SearXNG (see Backend above). The forward-proxy + EgressGuard
   confinement also serves SearXNG's web egress.
2. **Scrubber:** block agent/corpus-derived query material; user-typed identifier → consent +
   audit-log (needs query token-provenance).
3. **Loop shape:** single-shot / intent-only refinement — returned web content never steers the
   next query.
4. **Trigger:** user-initiated ONLY; the model never opens the search airlock.
5. **Caps:** query ≤256 chars; 3 fetches/query; 10s/fetch + 30s total; ≤50KB returned/query;
   15 searches/session; 100/day; daily spend cap mirroring the airlock; fail-closed; local,
   append-only, read-restricted audit log that is itself never an egress.
+ **Default OFF / admin-enabled.**

## Architecture (why it stays sealed)
A **second, separate airlock**, no shared trust with the external-LLM airlock (`compute/airlock/`). Safety from capability
confinement enforced at the **sandbox + network + code** layers — never by instruction. Governing
truth: an LLM can't enforce a data/instruction boundary, so guarantees come from (a) capability
poverty, (b) code-enforced checks outside the model, (c) structural data-flow isolation.

Key invariants:
- **Query-former is corpus-blind AND orchestrator-blind:** the query is built from
  the user's literal input, isolated from the orchestrator's (organization-doc + possibly-injected-web)
  context. One-way flow: `user → query-former → search airlock`; `web summary → orchestrator
  (untrusted, cited, human-reviewed)` does NOT feed the query-former.
- **The orchestrator hand-off is safe because the orchestrator is capability-poor** — produces
  human-reviewed drafts; no send/write/execute/delete, no corpus-write, no autonomous egress or
  search. Worst case from a fully-injected hand-off = a biased draft a human reviews. **GUARDRAIL:
  if the orchestrator ever gains an action capability, this threat model MUST be reopened.**
- **The "untrusted" tag gates CODE PATHS** (no corpus-ingest source, no query source, no tool
  trigger, citation required) — not just the model.

## Build phasing (gated, prove-the-negatives)
The code layer (sandbox, egress chokepoint, proxy, hand-off, UI sanitization, SearXNG adapter) is implemented with negative tests. The live SearXNG container and the host firewalls must be verified on the deployment host before enabling.

## Negative acceptance
agent cannot reach 127.0.0.1 / RFC1918 / 100.64-tailnet / real orchestrator(:8200) / Qdrant(:6333);
DNS-rebinding blocked at connect (pinning); fail-closed on resolver failure; non-allowlisted host /
non-https / non-443 refused; IPv4-mapped-IPv6 and mixed-answer bypasses denied; disabled-by-default;
model-initiated refused; agent/corpus-derived query refused; user identifier → consent+log;
length/fetch/budget caps; credential isolated to the fetch fn; refusals audit-logged.
