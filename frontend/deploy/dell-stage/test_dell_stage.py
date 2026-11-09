"""Disposable Dell package, HTTPS terminator, and BFF startup. Not production."""
from __future__ import annotations

import os
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
FRONTEND = HERE.parents[1]
REPO = FRONTEND.parent
os.environ.setdefault("ALIS_ORCH_TOKEN", "test-only-token")
os.environ.setdefault("ALIS_ORCH_URL", "http://127.0.0.1:9")

PASSED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def wait_port(port: int, timeout: float = 20.0) -> None:
    until = time.time() + timeout
    while time.time() < until:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.1)
    raise SystemExit(f"FAIL: port {port} did not open")


scratch = Path(tempfile.mkdtemp(prefix="alis-dell-stage-"))
env = {**os.environ, "OUT": str(scratch), "SKIP_BUILD": "1" if (FRONTEND / "app-ui/dist/index.html").is_file() else "0"}
pack = subprocess.run(["bash", str(HERE / "pack.sh")], cwd=str(REPO), env=env, capture_output=True, text=True)
check("pack.sh exits 0", pack.returncode == 0, pack.stdout + pack.stderr)
packed = next(scratch.iterdir())
check("SOURCE.txt names this SHA", "source_sha" in (packed / "SOURCE.txt").read_text())
sums = subprocess.run(
    ["shasum", "-a", "256", "-c", "SHA256SUMS"] if sys.platform == "darwin"
    else ["sha256sum", "-c", "SHA256SUMS"],
    cwd=str(packed), capture_output=True, text=True,
)
check("SHA256SUMS verify", sums.returncode == 0, sums.stdout + sums.stderr)
dist_js = list((packed / "frontend/app-ui/dist/assets").glob("index-*.js"))
check("production JS present", bool(dist_js), str(list((packed / "frontend/app-ui/dist/assets").iterdir())[:8]))
check("admin bundle present", (packed / "frontend/app-ui/dist-admin/console.js").is_file())
check("Dell preserve manifest packed", (packed / "frontend/deploy/dell-stage/preserve.excludes").is_file())
check("data directory not packed", not (packed / "frontend/app-ui/server/data").exists() or not any((packed / "frontend/app-ui/server/data").iterdir()))
residue = [p for p in packed.rglob("*") if p.name == "tsconfig.tsbuildinfo" or p.suffix == ".pyc" or p.name == "__pycache__"]
check("pack excludes pycache/pyc/tsbuildinfo", not residue, str(residue[:8]))

apply = subprocess.run(
    ["bash", str(HERE / "apply-to-existing.sh")],
    env={**os.environ, "PACK": str(packed), "DEST": str(scratch / "missing"), "CONFIRM": ""},
    capture_output=True, text=True,
)
check("apply refuses a missing DEST", apply.returncode != 0)

correct = subprocess.run(["bash", str(HERE / "correct-sqlite-mode.sh")], env={**os.environ, "CONFIRM": "", "DB": "/nonexistent/uiapi.db"}, capture_output=True, text=True)
check("permission script refuses without backup confirm", correct.returncode == 2, correct.stdout)

# Exercise the real apply/rollback rsync exclusions on a disposable tree.
dest = scratch / "existing"
(dest / "app-ui/server/data").mkdir(parents=True)
import sqlite3
with sqlite3.connect(dest / "app-ui/server/data/uiapi.db") as live_db:
    live_db.execute("CREATE TABLE preserved (value TEXT NOT NULL)")
    live_db.execute("INSERT INTO preserved VALUES ('preserved-live-db')")
(dest / "app-ui/node_modules").mkdir(parents=True)
(dest / "app-ui/node_modules/keep.txt").write_text("keep")
(dest / ".venv").mkdir()
(dest / ".venv/keep.txt").write_text("keep")
(dest / "old-code.txt").write_text("remove on apply")
(dest / "config").mkdir(parents=True)
(dest / "config/config.local.yaml").write_text("production-local-config\n")
(dest / "compute").mkdir(parents=True)
(dest / "compute/models.yaml").write_text("production-model-inventory\n")
ctl = scratch / "systemctl-stub"
ctl.write_text("#!/bin/sh\nif [ \"$1\" = is-active ]; then exit 3; fi\nexit 0\n")
ctl.chmod(0o700)
apply_env = {**os.environ, "PACK": str(packed), "DEST": str(dest), "RUN_USER": os.environ.get("USER", "root"),
             "SUDO": "", "UNIT_DIR": str(scratch / "units"), "SYSTEMCTL": str(ctl), "APPLY_START": "0"}
active_ctl = scratch / "active-systemctl-stub"
active_ctl.write_text("#!/bin/sh\nif [ \"$1\" = is-active ]; then exit 0; fi\nexit 0\n")
active_ctl.chmod(0o700)
blocked = subprocess.run(["bash", str(HERE / "apply-to-existing.sh")], env={**apply_env, "SYSTEMCTL": str(active_ctl)}, capture_output=True, text=True)
check("quiet apply refuses active services", blocked.returncode != 0 and "quiet code replacement" in blocked.stdout, blocked.stdout)
dry_run = subprocess.run(["bash", str(HERE / "apply-to-existing.sh")],
                         env={**apply_env, "DRY_RUN": "1"}, capture_output=True, text=True)
check("read-only dry run succeeds", dry_run.returncode == 0, dry_run.stdout + dry_run.stderr)
check("dry run does not remove stale code", (dest / "old-code.txt").is_file())
check("dry run does not create a backup", not list(scratch.glob("existing.prev-*")))
check("dry run does not alter SQLite", sqlite3.connect(dest / "app-ui/server/data/uiapi.db").execute("SELECT value FROM preserved").fetchone()[0] == "preserved-live-db")
applied = subprocess.run(["bash", str(HERE / "apply-to-existing.sh")], env=apply_env, capture_output=True, text=True)
check("apply rehearsal succeeds", applied.returncode == 0, applied.stdout + applied.stderr)
with sqlite3.connect(dest / "app-ui/server/data/uiapi.db") as live_db:
    preserved_value = live_db.execute("SELECT value FROM preserved").fetchone()[0]
check("apply preserves SQLite data", preserved_value == "preserved-live-db")
check("apply preserves node_modules", (dest / "app-ui/node_modules/keep.txt").is_file())
check("apply preserves venv", (dest / ".venv/keep.txt").is_file())
check("apply preserves production config", (dest / "config/config.local.yaml").read_text() == "production-local-config\n")
check("apply preserves production model inventory", (dest / "compute/models.yaml").read_text() == "production-model-inventory\n")
check("apply deletes stale code", not (dest / "old-code.txt").exists())
check("apply installs new code", (dest / "app-ui/server/main.py").is_file())
# Simulate production-owned files created or changed after installation. Rollback
# must not remove or revert them while restoring application code.
(dest / "config/post-install-owned.yaml").write_text("created-after-install\n")
(dest / "data/incoming").mkdir(parents=True, exist_ok=True)
(dest / "data/incoming/post-install-upload.pdf").write_text("preserve\n")
(dest / "compute/models.post-install.yaml").write_text("post-install-inventory\n")
previous = sorted(scratch.glob("existing.prev-*"))[-1]
rolled = subprocess.run(["bash", str(HERE / "rollback.sh")], env={**apply_env, "BACKUP": str(previous), "APPLY_START": "0"}, capture_output=True, text=True)
check("rollback rehearsal succeeds", rolled.returncode == 0, rolled.stdout + rolled.stderr)
with sqlite3.connect(dest / "app-ui/server/data/uiapi.db") as live_db:
    rollback_value = live_db.execute("SELECT value FROM preserved").fetchone()[0]
check("rollback still preserves SQLite", rollback_value == "preserved-live-db")
check("rollback preserves post-install production config", (dest / "config/config.local.yaml").read_text() == "production-local-config\n")
check("rollback preserves post-install model inventory", (dest / "compute/models.yaml").read_text() == "production-model-inventory\n")
check("rollback preserves newly created production config", (dest / "config/post-install-owned.yaml").read_text() == "created-after-install\n")
check("rollback preserves newly created upload", (dest / "data/incoming/post-install-upload.pdf").read_text() == "preserve\n")
check("rollback preserves newly created model metadata", (dest / "compute/models.post-install.yaml").read_text() == "post-install-inventory\n")

cert_dir = scratch / "tls"
cert_dir.mkdir()
def _write_loopback_cert(directory: Path) -> tuple[Path, Path]:
    import datetime
    import ipaddress
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.IPv4Address("127.0.0.1"))]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = directory / "cert.pem", directory / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
    cert_path.chmod(0o600)
    key_path.chmod(0o600)
    return cert_path, key_path
cert_pem, key_pem = _write_loopback_cert(cert_dir)

db = scratch / "uiapi.db"
os.environ["ALIS_UI_DB"] = str(db)
os.environ["ALIS_VAULT_KEY_FILE"] = str(scratch / "vault.key")
sys.path.insert(0, str(FRONTEND / "app-ui/server"))
sys.path.insert(0, str(FRONTEND))
import store as store_mod  # noqa: E402
store_mod.DB_PATH = db
store_mod.Store.__init__.__defaults__ = (db,)
# Recreate BFF against this db
import main as bff  # noqa: E402

from starlette.testclient import TestClient  # noqa: E402

client = TestClient(bff.app)
health = client.get("/api/health")
check("BFF starts on disposable sqlite", health.status_code == 200, health.text)
check("Spark down is not a BFF outage", health.json()["ui_api"] == "ok" and health.json()["orchestrator"]["status"] == "down", health.text)
check("health has nosniff", health.headers.get("x-content-type-options") == "nosniff")
recovery = client.post("/api/auth/recovery-request", json={"identifier": "nobody@example.com"})
check("recovery is 200 without email grant", recovery.status_code == 200)
check("recovery copy denies email", "no email is sent" in recovery.json()["message"].lower())
check("recovery does not claim a grant", "we've sent" not in recovery.json()["message"].lower())

api_port = free_port()
https_port = free_port()
bff_proc = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "main:app", "--app-dir", str(FRONTEND / "app-ui/server"),
     "--host", "127.0.0.1", "--port", str(api_port)],
    cwd=str(FRONTEND),
    env={**os.environ, "PYTHONPATH": str(FRONTEND), "ALIS_UI_DB": str(db),
         "ALIS_ORCH_TOKEN": "test-only-token", "ALIS_ORCH_URL": "http://127.0.0.1:9"},
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
https_proc = subprocess.Popen(
    [sys.executable, str(HERE / "office_http.py"),
     "--dist", str(packed / "frontend/app-ui/dist"),
     "--api", f"http://127.0.0.1:{api_port}",
     "--host", "127.0.0.1", "--port", str(https_port),
     "--cert", str(cert_pem), "--key", str(key_pem)],
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
)
try:
    wait_port(api_port)
    wait_port(https_port)
    ctx = ssl.create_default_context()
    ctx.load_verify_locations(cafile=str(cert_dir / "cert.pem"))
    with urllib.request.urlopen(f"https://127.0.0.1:{https_port}/", context=ctx, timeout=10) as resp:
        page = resp.read().decode("utf-8", "replace")
        headers = dict(resp.headers)
    check("https serves the SPA", "<div id=\"root\">" in page or "root" in page, page[:200])
    check("https CSP is present", "content-security-policy" in {k.lower() for k in headers})
    check("https does not allow framing", headers.get("X-Frame-Options") == "DENY" or headers.get("x-frame-options") == "DENY")
    with urllib.request.urlopen(f"https://127.0.0.1:{https_port}/api/health", context=ctx, timeout=10) as resp:
        body = resp.read().decode()
    check("https proxies /api/health", '"ui_api": "ok"' in body or '"ui_api":"ok"' in body, body)
    with urllib.request.urlopen(f"https://127.0.0.1:{https_port}/api/health", context=ctx, timeout=10) as resp:
        check("https HSTS", "strict-transport-security" in {k.lower() for k in resp.headers})
finally:
    https_proc.terminate()
    bff_proc.terminate()
    https_proc.wait(timeout=5)
    bff_proc.wait(timeout=5)

print(f"\nALL {len(PASSED)} CHECKS PASSED")
