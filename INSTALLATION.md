# Installation

Install in this order: compute node, front-end PC, then each client workstation. Addresses below are examples; replace them.

## 1. Compute node (ARM64)

Run the commands in this section from the orchestrator tree on the compute node.

```bash
cd orchestrator && uv sync
docker compose -f compute/containers/docker-compose.yml up -d    # Qdrant and Redis
```

Then serve the models listed in `compute/models.yaml`: Ollama for the tiers in `config/config.spark.yaml`, and
`compute/serving/nemotron_parse/` for OCR. The older offline kit (`stage-spark-assets.sh`, `install-spark.sh`) predates the
current model plan and needs updating before use.

1. **Mount the organization's files read-only** and set `source_root` in `config/config.spark.yaml`. Set `corpus_root` to the same mount so "what's newest in the archive" can come from the files' own dates. See
   [docs/READ-ONLY-SOURCE.md](docs/READ-ONLY-SOURCE.md).
2. **Generate the service token**, in your own terminal:
   ```bash
   ALIS_CONFIG=spark .venv/bin/python scripts/gen_service_token.py
   ```
3. **Install the service:** copy `compute/systemd/alis-orchestrator.service` to `/etc/systemd/system/`, adjust `User=` and
   the paths, then `systemctl enable --now alis-orchestrator`. It binds loopback until the firewall step.
4. **Verify:**
   ```bash
   curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8200/health   # 401 without a token
   ALIS_CONFIG=spark .venv/bin/python scripts/baseline.py                  # all checks pass
   ```

## 2. Knowledge index

Curate first: the index should hold the organization's picked sets, not everything on a drive. `ingest_corpus.py` has no junk filter,
so don't aim `--full` at a backup of a user profile.

```bash
ALIS_CONFIG=spark .venv/bin/python scripts/ingest_corpus.py --preflight
ALIS_CONFIG=spark .venv/bin/python scripts/ingest_corpus.py --project "<folder>"
ALIS_CONFIG=spark .venv/bin/python scripts/ingest_blind.py --full --project "<folder>"
```

Don't run a heavy vLLM model and ingest together; these scripts don't check for it. OCR runs at about 18 seconds per page and is resumable. Files on the deployment's exclusion list are skipped. See [docs/PARSING.md](docs/PARSING.md).

## 3. Front-end PC (Windows, x86-64, WSL2)

1. Enable SSH. Optionally join Tailscale for remote administration and the BFF-to-orchestrator fallback; users don't use it.
2. Reserve the PC's LAN address.
3. Install from the deployment USB's `1-FRONT-END-PC` folder (these scripts are in `frontend/deploy/offline-install/`, and expect `alis-frontend/` and `assets-frontend/` beside them): in WSL, run `ORCH_URL=http://192.0.2.10:8200 bash install-frontend.sh`. It needs Ubuntu 24.04 or 26.04 with systemd, and sudo. uv and Node come from the kit, and rsync is optional. It refuses any URL that isn't on :8200, and installs a sudoers rule that lets the installing user manage only `alis-uiapi` and `alis-frontend` without a password.
   - **Python:** the BFF's `.venv` is Python 3.12, whatever the distro's own `python3` is, because the kit's wheels are built for it. A re-install keeps `.venv` and the BFF database; don't delete `.venv` to refresh it.
   - **With internet and no full kit:** `USE_INSTALLED_TOOLS=1 ONLINE=1` uses the uv and Node already installed, and fetches wheels at the versions the tree locks. An existing `node_modules` is kept, and `npm ci` runs only if there is none.
   - **Without a sudo password:** from Windows, `wsl -u root` with `RUN_USER=<account>` installs for that account, and nothing in the tree ends up owned by root.
   - **Without a token yet:** the units are installed and left disabled, because the BFF refuses to start without one.
4. Create `/etc/alis/uiapi.env` with mode 0600:
   ```ini
   ALIS_ORCH_TOKEN=<the 43-character token>
   ALIS_ORCH_URL=http://192.0.2.10:8200
   ```
5. Start the services: `sudo systemctl enable --now alis-uiapi alis-frontend`.
6. Make the deployment's one admin, on this PC: `cd frontend/app-ui/server && ../../.venv/bin/python add_user.py <username> <password> "<Name>" <email> --admin`. Nothing else can grant the role.
7. If a database was carried forward, disable any development account, such as `admin`, before section 5. Accounts survive a re-install, and section 5 puts `:5174` on the LAN.

**DWG conversion (optional):** install the ODA File Converter from opendesign.com on this PC, and upload the converted DXF. Conversion isn't automatic yet. See
[docs/EXTENDING.md](docs/EXTENDING.md).

## 4. Firewall (compute node)

The token defends against anyone who reaches the port. This defends against a leaked token.

```bash
sudo install -m 0644 deploy/nftables/alis-orch.nft /etc/alis-orch.nft
sudo sed -i 's/^define FRONTEND_V4 = .*/define FRONTEND_V4 = 192.0.2.20/' /etc/alis-orch.nft
sudo nft -c -f /etc/alis-orch.nft
sudo systemd-run --on-active=5min --unit=alis-nft-deadman /usr/sbin/nft delete table inet alis
sudo nft -f /etc/alis-orch.nft
# confirm SSH still works from a genuinely new connection (ssh -S none HOST true), then:
sudo systemctl stop alis-nft-deadman.timer
```

Persist the rules with their own unit. Avoid enabling the stock `nftables` service unless you've checked
`/etc/nftables.conf`: if it begins with `flush ruleset`, it wipes Docker's rules.

```bash
sudo tee /etc/systemd/system/alis-nft.service >/dev/null <<'UNIT'
[Unit]
Description=ALIS :8200 firewall
Before=alis-orchestrator.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f /etc/alis-orch.nft

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload && sudo systemctl enable --now alis-nft.service
```

Only after the firewall is live, make the orchestrator require it, so it can't start without the firewall, and change its
`--host` to an address the front-end PC can reach:

```bash
UNIT=/etc/systemd/system/alis-orchestrator.service
sudo mkdir -p "$UNIT.d"
printf '[Unit]\nRequires=alis-nft.service\nAfter=alis-nft.service\n' | sudo tee "$UNIT.d/10-firewall.conf" >/dev/null
sudo sed -i 's/--host 127\.0\.0\.1/--host 0.0.0.0/' "$UNIT"
sudo systemctl daemon-reload && sudo systemctl restart alis-orchestrator
```

Timeout means firewall; 401 means token.

## 5. Office LAN access (front-end PC)

Users reach the front-end PC over the office LAN, but the UI runs in WSL2, which isn't reachable from the LAN by default. **Follow
[docs/WSL2-LAN-ACCESS.md](docs/WSL2-LAN-ACCESS.md). This is the one step that must be validated on the target PC before go-live.** It prefers mirrored networking
on Windows 11 22H2+, with a portproxy fallback for older Windows. It opens only TCP 5174, on every network profile, so a network Windows treats as Public needs no profile change. The Windows Firewall rule is limited to the local subnet, but the Hyper-V rule has no source filter, so check reachability from outside the subnet too.

The admin console shares :5174, so a port rule can't separate it from the users. The admin-role guard is the enforcing layer unless you add a path-level rule.

## 6. Each client workstation (Windows)

Follow `frontend/deploy/client-install/INSTALL-ON-THIS-PC.txt`.

The PC must be on the office network. The installer contains only the app. **The connection target is set per deployment:** set `target_url` in
`alis-shell.conf.json` beside `SET-OFFICE-ADDRESS.bat` to the front-end PC's LAN address (for example `http://192.0.2.20:5174`), then run that script. Without this step the app opens `127.0.0.1` and finds
nothing. `CHECK-IT-WORKS.bat` confirms the install.

## 7. Verify end to end

- [ ] A user signs in; a knowledge question returns an answer with sources.
- [ ] An off-topic question is refused rather than answered.
- [ ] A document dropped into the app shows its sheets as they're read, and a question about it cites the uploaded sheet. This needs a compute node redeployed from this repository. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).
- [ ] `:8200` is reachable only from the front-end PC, and SSH still works.
- [ ] A user's device cannot reach the compute node.

## 8. Rotate the token and reduce privilege

Do these in a terminal that doesn't log its output, because rotation prints the token. Carry the new value to `/etc/alis/uiapi.env` by hand and restart `alis-uiapi`.

```bash
ALIS_CONFIG=spark .venv/bin/python scripts/gen_service_token.py --rotate
sudo systemctl restart alis-orchestrator
```

Then replace any broad sudo rule with the scoped restart rule from `deploy/auth/`. **Keep a root shell open on a physical console,** and first prove your sudo password works with `sudo -k && sudo -v`, because removing the rule without it locks you out of root.

```bash
sudo visudo -cf deploy/auth/alis-restart.sudoers
sudo install -m 0440 deploy/auth/alis-restart.sudoers /etc/sudoers.d/alis-restart
sudo visudo -c
# remove the broad rule from /etc/sudoers.d/ here, keeping a backup outside that directory
sudo visudo -c
sudo gpasswd -d alis docker      # this group is root-equivalent; containers keep running
```

**Check from a new connection** (`ssh -S none HOST`):

```bash
sudo -k
sudo -n systemctl restart alis-orchestrator && echo RESTART-OK    # works without a password
sudo -n true; echo "rc=$?"                                        # must fail with rc=1
sudo -v                                                           # must prompt
```

Reboot once, and confirm `systemctl is-active alis-nft alis-orchestrator docker` and that the front-end PC still reaches the orchestrator.

## Advanced: remote machines

**Administrator note: not the default, and not needed for in-office users.** Changing `target_url` re-points a machine without a rebuild, so a remote
machine could reach the front-end PC over a private overlay network. That is outside the standard install and needs its own access controls.
