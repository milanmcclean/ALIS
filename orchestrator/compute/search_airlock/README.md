# Search airlock

Optional web search, off by default, confined so a compromised search agent can't reach the corpus or internal services. Design and threat model
are in [docs/WEB-SEARCH-SECURITY.md](../../../docs/WEB-SEARCH-SECURITY.md).

| Piece | Role |
|---|---|
| `egress_guard.py` | Address validation: resolve then connect, pin, and deny private, loopback, link-local, tailnet, and internal-port targets |
| `search_airlock.py` | Budgets, query policy, and capability-bounded hand-off to the orchestrator |
| `searxng.py`, `searxng/` | Self-hosted search backend, so queries involve no third-party search API |
| `pipeline.py` | The connected path from query to cited, untrusted results |
| `egress-firewall.nft`, `searxng-egress-firewall.nft`, `run-search-sandbox.sh` | OS sandbox and firewalls for the agent and for SearXNG |

Run the negative tests with `python -m compute.search_airlock.test_search_airlock` (also `test_phase2`, `test_phase3`, `test_searxng`).

**Status:** the code layer is tested. The live SearXNG container and the firewall rules still need verifying on the deployment host before
enabling this.
