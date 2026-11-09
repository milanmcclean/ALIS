#!/usr/bin/env bash
# =============================================================================
# run-search-sandbox.sh — launch the web-search agent in the confined sandbox.
# The OS-LAYER "belt" around the code-layer EgressGuard "suspenders". Enforcement
# here is at the container/network layer; VERIFY ON THE SANDBOX HOST at deploy
# (the negative tests in test_search_airlock.py prove the code layer with no network).
#
# Confinement (least privilege):
#   * egress ONLY to the forward proxy (no direct internet; proxy enforces allowlist +
#     private/tailnet deny + TLS-pin + fail-closed) — see egress-firewall.nft
#   * read-only rootfs; scratch tmpfs noexec,nosuid,nodev; non-root; no-new-privileges
#   * ALL Linux caps dropped; no docker socket; NO host mounts (esp. not data/ or
#     seed_staging/ — the corpus is never visible to the search agent)
#   * ephemeral (--rm); resource caps
# =============================================================================
set -euo pipefail

IMAGE="${SEARCH_AGENT_IMAGE:-alis/search-agent:local}"
PROXY_ADDR="${SEARCH_PROXY_ADDR:-127.0.0.1:8443}"   # the forward proxy (the ONLY reachable egress)

# A dedicated, locked-down docker network would be created out-of-band with NO default
# route except to the proxy; here we also block direct egress via --dns 0.0.0.0 (no DNS
# in the sandbox — the proxy resolves) and an internal network. The agent reaches the
# proxy over a host-gateway alias only.
exec docker run --rm \
  --name alis-search-agent \
  --network alis-search-egress \
  --read-only \
  --tmpfs /scratch:rw,noexec,nosuid,nodev,size=32m \
  --user 65534:65534 \
  --security-opt no-new-privileges \
  --cap-drop ALL \
  --pids-limit 128 \
  --memory 512m --cpus 1 \
  --dns 0.0.0.0 \
  -e HTTPS_PROXY="http://${PROXY_ADDR}" \
  -e HTTP_PROXY="http://${PROXY_ADDR}" \
  -e NO_PROXY="" \
  "$IMAGE" "$@"

# Notes (verify on host):
#  - `alis-search-egress` is an internal docker network whose ONLY route out is the
#    forward proxy; create it with egress-firewall.nft applied so RFC1918/loopback/
#    link-local/100.64.0.0-10/internal ports are unreachable even if the proxy is bypassed.
#  - NO `-v` host mounts: the search agent cannot read the corpus, data/, or seed_staging/.
#  - The provider credential is NOT passed here; it lives in the proxy.
