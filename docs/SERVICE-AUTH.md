# Service authentication: BFF to orchestrator

The orchestrator has no user accounts. Users sign in to the BFF on the front-end PC, and the BFF proves its identity to
the orchestrator with one service token. A second user store on the compute node was rejected because it would drift from the
front-end's.

## Two layers

| Layer | Defends against | Where |
|---|---|---|
| Network | A leaked token | `deploy/nftables/alis-orch.nft`: only the front-end PC reaches :8200 |
| Bearer token | Anyone who reaches the port | `app/auth/`: required on every endpoint, including `/health` |

Neither is sufficient alone. `/health` is guarded because it exposes model config and queue state.

## Failure behaviour

- **No token configured:** the orchestrator refuses to start, naming the remedy.
- **Missing or wrong token:** 401. The caller learns nothing more. The server log records client IP, method, path, reason, and a
  token fingerprint, never the token.
- **Comparison** is constant-time. Rate limits apply per route.

## Which address is the front-end?

There are two remote parties with different needs:

- **The BFF** needs :8200 from the office LAN, with Tailscale as the fallback path.
- **An administrator** needs :22 only and reaches :8200 through loopback after SSH. Don't add a VPN range to the firewall; that would
  hand :8200 to every device on the VPN pool.

`FRONTEND_V4` is one host (`/32`), never the whole subnet. The ruleset's policy is accept, with DROPs scoped to `tcp dport 8200`, so it
cannot lock anyone out of SSH. Everything else already binds loopback. Default-deny is possible but should be applied only at a console.

## Token handling

```bash
ALIS_CONFIG=spark .venv/bin/python scripts/gen_service_token.py            # first time
ALIS_CONFIG=spark .venv/bin/python scripts/gen_service_token.py --rotate   # replace
```

- Prints the value once. Carry it by hand; never store it on install media or print it anywhere that logs terminal output.
- Don't read it with `grep KEY file | cut`: comments can match and yield a multi-line value, which becomes a malformed header and a
  confusing 400. Use `--show`, or source the file.

**Rotating:** run `--rotate`, set the same value on the BFF, restart the BFF, then restart `alis-orchestrator`. In between, the BFF gets a
clean 401.

## Bringing it up

1. Generate or rotate the token.
2. Set `FRONTEND_V4` to the front-end PC's real address, then `sudo nft -c -f deploy/nftables/alis-orch.nft`.
3. Apply with a dead-man timer armed (see INSTALLATION.md).
4. Confirm SSH from a new session and disarm.
5. Move the orchestrator's bind off loopback.
6. Set the token in the BFF's environment and restart it.
7. **Verify from the front-end PC:** no token gives 401, a valid token gives 200. **From any other machine:** a timeout.

Timeout means firewall; 401 means token.

## Verification

`scripts/test_service_auth.py` runs a real server over real HTTP: fail-closed startup, the secrets-file path, wrong and missing tokens,
every route guarded. `scripts/test_nftables_netns.sh` checks the firewall logic in a network namespace. Neither can prove the production
ruleset against a real front-end address; check that at deployment.

## Known limits

- The token is clear text on the LAN path; the host-scoped firewall is the mitigation.
- `/docs`, `/redoc`, and `/openapi.json` are off unless `ALIS_DEBUG=1`. In debug they answer without a token, because the
  app-wide dependency doesn't cover FastAPI's built-in routes, so never set it on a deployed node. See SECURITY.md.
