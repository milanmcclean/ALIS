# SearXNG — self-hosted search backend (deployment stand-up)

The chosen web-search backend: a **self-hosted SearXNG metasearch instance on the Spark**, free
and **zero third-party query disclosure** — the organization's queries never leave infrastructure the operator
controls until SearXNG fetches results. It is a **confined component behind the existing search
airlock + nftables firewall**, not an egress bypass.

## Architecture (two egress contexts)
1. **Agent → local SearXNG** — the agent reaches EXACTLY the local SearXNG endpoint and nothing
   else (`LocalEndpointGuard`; even orchestrator :8200 / Qdrant :6333 are denied). The agent never
   touches the open web.
2. **SearXNG → public web** — SearXNG fetches results; that outbound is **public-only**, confined
   by `searxng-egress-firewall.nft` (deny loopback/RFC1918/link-local/IPv6-ULA/tailnet 100.64-10/
   internal ports). Proven at the code layer by `PublicEgressGuard`.

## Stand up on the Spark (deploy — NOT in WSL)
1. Set `search_airlock.provider: searxng` and `search_airlock.searxng_url: http://127.0.0.1:8888`
   in `config/config.spark.yaml` (already templated).
2. Edit `settings.yml`: generate a strong `server.secret_key`; trim/confirm the engine set.
   Keep `bind_address: 127.0.0.1`, `image_proxy: false`, `formats: [json]` (do NOT relax these).
3. `docker compose -f searxng/docker-compose.yml up -d` — binds `127.0.0.1:8888` (localhost only;
   NOT exposed on the network).
4. Apply the egress firewall on the host to the SearXNG container's egress chain:
   `sudo nft -f searxng-egress-firewall.nft` (set the controlled DNS resolver line first).
5. Verify (on the Spark): the airlock can reach `http://127.0.0.1:8888/search?q=test&format=json`;
   SearXNG CANNOT reach `127.0.0.1:8200` / `:6333` / a tailnet `100.x` address (firewall drops it);
   web search stays OFF until this is verified, then admin-enable if wanted.

## Hardening (already in settings.yml)
- localhost-only bind; no telemetry/metrics; **image_proxy off** (no result sub-resource fetch);
  JSON-only output; small deliberate engine set; no API-key engines (no third-party account/log);
  bounded outgoing timeouts. Container: cap_drop ALL, no-new-privileges, read-only rootfs.

## Proven now vs. deployment
- **Proven now (code layer, `test_searxng.py`):** the adapter (SearxngProvider parse, no
  sub-resource fetch), agent confinement (LocalEndpointGuard), SearXNG web-egress policy
  (PublicEgressGuard: public-only, redirect re-validation per hop, IPv6 edges, fail-closed), and
  all airlock guarantees re-confirmed with the adapter in place.
- **deployment (deploy-host-verified):** the live SearXNG instance + the nftables firewall
  enforcement on the host. NOT claimed running in WSL.
