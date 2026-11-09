# ALIS front-door autostart (systemd units)

These bring up the BFF (:8250) and the front-end (:5174) on boot, ordered after the
orchestrator (`alis-orchestrator.service`, in the spark tree). Reproducible install:

```bash
sudo cp deploy/systemd/alis-uiapi.service    /etc/systemd/system/
sudo cp deploy/systemd/alis-frontend.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now alis-uiapi.service alis-frontend.service
```

- `alis-uiapi.service` → `app-ui/server/run.sh` (BFF, FastAPI/uvicorn :8250).
- `alis-frontend.service` → `app-ui/serve.sh` (`vite build` then `vite preview` of the
  built `dist/` on :5174, with `/api` proxied to the BFF).
- Chain: front-end → BFF → orchestrator → model endpoint (Ollama or vLLM on the compute node).
  `Wants=` makes starting the front-end pull up the chain, and the units are `enabled` so
  `multi-user.target` starts them at boot.
- `dev.sh` remains the HMR dev runtime (not boot-managed).
- `../auth/alis-frontend-restart.sudoers` lets the service user manage these two units without a password. The offline installer installs it.
- Caveat: an attached USB drive can hijack BIOS boot order — keep it unplugged post-install.
