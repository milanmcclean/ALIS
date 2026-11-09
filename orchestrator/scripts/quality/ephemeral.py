"""Disposable Redis 7 and Qdrant instances owned by the quality-engineering suite.

Isolation is the container, not a Redis database number. Production Spark Redis
(even database 15) and the curated `mcclean_kb` collection are never used.

A test receives a URL only after the helper:
  1. starts a dedicated container bound to 127.0.0.1 on a kernel-assigned port
  2. writes a unique ownership token to that instance
  3. reads the token back and refuses the endpoint if it does not match

Cleanup always runs, including on exceptions and interpreter exit.
"""
from __future__ import annotations

import atexit
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen


REDIS_IMAGE = os.environ.get("ALIS_QE_REDIS_IMAGE", "redis:7-alpine")
QDRANT_IMAGE = os.environ.get("ALIS_QE_QDRANT_IMAGE", "qdrant/qdrant:v1.13.6")
OWNER_KEY = "alis:qe:owner"
FORBIDDEN_COLLECTIONS = frozenset({"mcclean_kb", "alis_kb"})


class PrerequisiteMissing(Exception):
    """A required test dependency is absent. Developer builds may skip; qualification must fail."""


class IsolationError(Exception):
    """The candidate endpoint is not the disposable instance this suite started."""


def require_ephemeral() -> bool:
    return os.environ.get("ALIS_REQUIRE_EPHEMERAL", "").strip() in {"1", "true", "yes"}


def skip_or_fail(exc: PrerequisiteMissing) -> None:
    message = (
        f"[SKIP] {exc}\n"
        "Release qualification must fail rather than certify an unrun required suite.\n"
        "Re-run with ALIS_REQUIRE_EPHEMERAL=1 (or ./quality/qualify.sh) after installing Docker."
    )
    if require_ephemeral():
        raise SystemExit(f"[FAIL] required integration suite unavailable: {exc}")
    print(message)


def _docker_bin() -> str:
    path = shutil.which("docker")
    if not path:
        raise PrerequisiteMissing(
            "Docker is not on PATH. Ephemeral Redis/Qdrant tests need Docker Desktop "
            "or an equivalent engine. They will not fall back to the live ALIS Redis or Qdrant."
        )
    return path


def docker_available() -> tuple[bool, str]:
    try:
        binary = _docker_bin()
    except PrerequisiteMissing as exc:
        return False, str(exc)
    probe = subprocess.run(
        [binary, "info"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if probe.returncode != 0:
        detail = (probe.stderr or probe.stdout or "docker info failed").strip().splitlines()[-1:]
        return False, (
            "Docker is installed but the daemon is not reachable "
            f"({detail[0] if detail else 'docker info failed'}). "
            "Start Docker Desktop (or equivalent). Tests will not use production Redis/Qdrant."
        )
    return True, binary


def _run(args: list[str], *, timeout: int = 60) -> subprocess.CompletedProcess:
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        raise IsolationError(
            f"command failed ({result.returncode}): {' '.join(args)}\n"
            f"{(result.stderr or result.stdout).strip()[-2000:]}"
        )
    return result


def _host_port(container: str, inner: int) -> int:
    fmt = f"{{{{(index (index .NetworkSettings.Ports \"{inner}/tcp\") 0).HostPort}}}}"
    port = _run(["docker", "inspect", "--format", fmt, container]).stdout.strip()
    if not port.isdigit():
        raise IsolationError(f"container {container!r} did not publish {inner}/tcp (got {port!r})")
    return int(port)


def _wait_tcp(host: str, port: int, timeout_s: float = 20.0) -> None:
    deadline = time.monotonic() + timeout_s
    last = None
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.4):
                return
        except OSError as exc:
            last = exc
            time.sleep(0.05)
    raise IsolationError(f"{host}:{port} did not accept connections: {last}")


@dataclass
class EphemeralService:
    kind: str
    name: str
    host: str
    port: int
    token: str
    image: str
    datadir: Optional[Path] = None
    diagnostics_dir: Optional[Path] = None
    _stopped: bool = False

    @property
    def url(self) -> str:
        if self.kind == "redis":
            return f"redis://:{quote(self.token, safe='')}@{self.host}:{self.port}/0"
        return f"http://{self.host}:{self.port}"

    def dump_diagnostics(self, reason: str = "stop") -> None:
        dest = self.diagnostics_dir
        if dest is None:
            return
        dest.mkdir(parents=True, exist_ok=True)
        log = subprocess.run(
            ["docker", "logs", "--tail", "200", self.name],
            capture_output=True, text=True, timeout=15,
        )
        (dest / f"{self.name}.{reason}.log").write_text(
            f"reason={reason}\nexit_stdout={log.stdout}\nexit_stderr={log.stderr}\n"
        )

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        try:
            self.dump_diagnostics("stop")
        except Exception:
            pass
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, text=True, timeout=30)


class EphemeralRedis(EphemeralService):
    def verify_owned(self) -> None:
        verify_redis_endpoint(self.url, self.token)

    def interrupt(self) -> None:
        _run(["docker", "pause", self.name])

    def restore(self) -> None:
        _run(["docker", "unpause", self.name])
        _wait_tcp(self.host, self.port)
        self.verify_owned()


class EphemeralQdrant(EphemeralService):
    collection: str = ""

    def verify_owned(self) -> None:
        verify_qdrant_endpoint(self.url, self.token)

    def interrupt(self) -> None:
        _run(["docker", "pause", self.name])

    def restore(self) -> None:
        _run(["docker", "unpause", self.name])
        _wait_tcp(self.host, self.port)
        self.verify_owned()


_LIVE: list[EphemeralService] = []


_SIGNALS_INSTALLED = False


def _install_signal_cleanup() -> None:
    global _SIGNALS_INSTALLED
    if _SIGNALS_INSTALLED:
        return
    _SIGNALS_INSTALLED = True

    def _handler(signum, _frame):
        stop_all()
        raise SystemExit(128 + int(signum))

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _handler)
        except (ValueError, OSError):
            pass


def stop_all() -> None:
    for service in list(_LIVE):
        try:
            service.stop()
        except Exception:
            pass
    _LIVE.clear()


def janitor_stale(*, prefix: str = "alis-qe-") -> int:
    """Remove leftover quality-engineering containers from interrupted runs."""
    listed = subprocess.run(
        ["docker", "ps", "-aq", "--filter", "label=alis.quality=1"],
        capture_output=True, text=True, timeout=20,
    )
    if listed.returncode != 0 or not listed.stdout.strip():
        return 0
    ids = [line for line in listed.stdout.splitlines() if line.strip()]
    removed = 0
    for cid in ids:
        inspect = subprocess.run(
            ["docker", "inspect", "--format", "{{.Name}}", cid],
            capture_output=True, text=True, timeout=10,
        )
        name = inspect.stdout.strip().lstrip("/")
        if name.startswith(prefix):
            subprocess.run(["docker", "rm", "-f", cid], capture_output=True, text=True, timeout=20)
            removed += 1
    return removed


def _register(service: EphemeralService) -> None:
    _LIVE.append(service)
    atexit.register(service.stop)
    _install_signal_cleanup()


def platform_info() -> dict:
    return {
        "machine": platform.machine().lower(),
        "system": platform.system().lower(),
        "supported_arch": platform.machine().lower() in {"arm64", "aarch64", "x86_64", "amd64"},
    }


def _start_container(
    *,
    name: str,
    image: str,
    inner_port: int,
    command: list[str],
    memory: str = "128m",
    cpus: str = "1.0",
    volume: Optional[tuple[Path, str]] = None,
    env: Optional[dict[str, str]] = None,
) -> tuple[str, int]:
    ok, detail = docker_available()
    if not ok:
        raise PrerequisiteMissing(detail)
    _run(["docker", "pull", image], timeout=180)
    args = [
        "docker", "run", "-d", "--rm",
        "--name", name,
        "--label", "alis.quality=1",
        "--label", f"alis.quality.name={name}",
        "--memory", memory,
        "--cpus", cpus,
        "--pids-limit", "256",
        "-p", f"127.0.0.1:0:{inner_port}",
    ]
    if volume:
        host, inner = volume
        host.mkdir(parents=True, exist_ok=True)
        args.extend(["-v", f"{host}:{inner}"])
    for key, value in (env or {}).items():
        args.extend(["-e", f"{key}={value}"])
    args.append(image)
    args.extend(command)
    try:
        _run(args)
    except IsolationError:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, text=True, timeout=15)
        raise
    try:
        port = _host_port(name, inner_port)
        _wait_tcp("127.0.0.1", port)
        return "127.0.0.1", port
    except Exception:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, text=True, timeout=15)
        raise


def _rundir() -> Path:
    root = Path(tempfile.mkdtemp(prefix="alis-qe-"))
    os.chmod(root, 0o700)
    return root


def start_redis(*, rundir: Optional[Path] = None) -> EphemeralRedis:
    """Start Redis 7 on a loopback-only kernel-assigned port with a unique password."""
    token = uuid.uuid4().hex
    name = f"alis-qe-redis-{token[:12]}"
    root = rundir or _rundir()
    datadir = root / "redis-data"
    host, port = _start_container(
        name=name,
        image=REDIS_IMAGE,
        inner_port=6379,
        memory="128m",
        volume=(datadir, "/data"),
        # Host publish is 127.0.0.1 only. Docker Desktop NATs that into a bridge
        # address, so Redis protected-mode would refuse the loopback client.
        command=[
            "redis-server", "--save", "", "--appendonly", "no",
            "--protected-mode", "no", "--requirepass", token,
        ],
    )
    service = EphemeralRedis(kind="redis", name=name, host=host, port=port, token=token, image=REDIS_IMAGE)
    service.datadir = datadir
    service.diagnostics_dir = root / "diagnostics"
    _register(service)
    _write_redis_owner(service.url, token)
    service.verify_owned()
    return service


def start_qdrant(*, rundir: Optional[Path] = None) -> EphemeralQdrant:
    """Start Qdrant on a loopback-only kernel-assigned port with a unique collection name."""
    token = uuid.uuid4().hex
    name = f"alis-qe-qdrant-{token[:12]}"
    root = rundir or _rundir()
    datadir = root / "qdrant-data"
    host, port = _start_container(
        name=name,
        image=QDRANT_IMAGE,
        inner_port=6333,
        memory="512m",
        volume=(datadir, "/qdrant/storage"),
        command=[],
    )
    service = EphemeralQdrant(kind="qdrant", name=name, host=host, port=port, token=token, image=QDRANT_IMAGE)
    service.collection = f"alis_qe_{token[:16]}"
    service.datadir = datadir
    service.diagnostics_dir = root / "diagnostics"
    _register(service)
    _write_qdrant_owner(service.url, token)
    service.verify_owned()
    if service.collection in FORBIDDEN_COLLECTIONS:
        service.stop()
        raise IsolationError("refusing a production collection name")
    return service


@dataclass
class IsolatedStack:
    """Redis + Qdrant + temp dirs owned by one test run."""
    root: Path
    redis: EphemeralRedis
    qdrant: EphemeralQdrant
    sqlite: Path
    extra: dict = field(default_factory=dict)

    def close(self) -> None:
        self.redis.stop()
        self.qdrant.stop()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
        return False


def start_stack() -> IsolatedStack:
    root = _rundir()
    redis = start_redis(rundir=root)
    qdrant = start_qdrant(rundir=root)
    sqlite = root / "uiapi.db"
    return IsolatedStack(root=root, redis=redis, qdrant=qdrant, sqlite=sqlite)


def _write_redis_owner(url: str, token: str) -> None:
    import redis
    last = None
    for _ in range(40):
        client = redis.from_url(url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
        try:
            if not client.set(OWNER_KEY, token, nx=True, ex=3600):
                raise IsolationError(f"Redis at {url} already has an owner token; refusing to share it")
            if client.get(OWNER_KEY) != token:
                raise IsolationError(f"Redis at {url} did not accept the quality-engineering owner token")
            return
        except IsolationError:
            raise
        except Exception as exc:
            last = exc
            time.sleep(0.05)
        finally:
            client.close()
    raise IsolationError(f"Redis at {url} never accepted the owner token: {last}")


def verify_redis_endpoint(url: str, token: str) -> None:
    """Refuse anything that is not the disposable instance identified by `token`."""
    parsed = urlparse(url)
    if parsed.scheme != "redis":
        raise IsolationError(f"Redis URL must be redis://..., not {url!r}")
    host = (parsed.hostname or "").lower()
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise IsolationError(f"Redis endpoint host {host!r} is not loopback; refusing")
    if parsed.username:
        raise IsolationError("Redis test URLs must not carry a username")
    if parsed.password != token:
        raise IsolationError("Redis test URL password must be the instance owner token")
    # Database number is never treated as isolation. The ownership token is.
    import redis
    client = redis.from_url(url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
    try:
        info = client.info("server")
        if not str(info.get("redis_version", "")).startswith("7."):
            raise IsolationError(
                f"ephemeral Redis must be version 7.x, got {info.get('redis_version')!r}"
            )
        if client.get(OWNER_KEY) != token:
            raise IsolationError(
                "Redis endpoint is not the disposable instance started by this suite "
                "(owner token mismatch). Database number is not isolation."
            )
    except IsolationError:
        raise
    except Exception as exc:
        raise IsolationError(f"Redis endpoint {url} failed ownership verification: {exc}") from exc
    finally:
        client.close()


def _write_qdrant_owner(url: str, token: str) -> None:
    payload = {
        "vectors": {"size": 4, "distance": "Cosine"},
    }
    last = None
    for _ in range(40):
        try:
            _http_json("PUT", f"{url}/collections/_alis_qe_owner", payload)
            point = {
                "points": [{
                    "id": 1,
                    "vector": [0.1, 0.2, 0.3, 0.4],
                    "payload": {"token": token, "purpose": "alis-quality-engineering-owner"},
                }]
            }
            _http_json("PUT", f"{url}/collections/_alis_qe_owner/points?wait=true", point)
            return
        except Exception as exc:
            last = exc
            time.sleep(0.1)
    raise IsolationError(f"Qdrant at {url} never accepted the owner marker: {last}")


def verify_qdrant_endpoint(url: str, token: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise IsolationError(f"Qdrant URL must be http(s)://..., not {url!r}")
    host = (parsed.hostname or "").lower()
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise IsolationError(f"Qdrant endpoint host {host!r} is not loopback; refusing")
    try:
        ready = _http_text("GET", f"{url}/readyz")
        if "ok" not in ready.lower() and ready.strip() != "":
            # Some Qdrant builds return empty 200 on /readyz.
            pass
        body = _http_json("POST", f"{url}/collections/_alis_qe_owner/points/scroll",
                          {"limit": 1, "with_payload": True, "with_vector": False})
        points = body.get("result", {}).get("points") or []
        if not points or (points[0].get("payload") or {}).get("token") != token:
            raise IsolationError(
                "Qdrant endpoint is not the disposable instance started by this suite "
                "(owner token mismatch). The curated production collection is never used."
            )
    except IsolationError:
        raise
    except Exception as extra:
        raise IsolationError(f"Qdrant endpoint {url} failed ownership verification: {extra}") from extra


def assert_safe_collection(name: str) -> None:
    if name in FORBIDDEN_COLLECTIONS or name.startswith("mcclean_"):
        raise IsolationError(f"refusing production collection name {name!r}")


def refuse_inherited_live_urls(env: Optional[dict] = None) -> None:
    """Tests must not inherit Spark/Dell connection strings."""
    source = env if env is not None else os.environ
    forbidden = (
        "ALIS_QUEUE_URL", "MCCLEAN_QUEUE_URL", "REDIS_URL", "REDIS_URI",
        "ALIS_QDRANT_URL", "MCCLEAN_QDRANT_URL", "QDRANT_URL",
        "ALIS_ORCH_URL", "MCCLEAN_ORCH_URL",
    )
    inherited = [key for key in forbidden if source.get(key)]
    if inherited:
        raise IsolationError(
            "refusing to inherit live service URLs in a disposable test: "
            + ", ".join(inherited)
        )


def isolated_env(base: Optional[dict] = None) -> dict:
    """Copy the process environment with live service URLs stripped."""
    env = dict(base or os.environ)
    for key in list(env):
        upper = key.upper()
        if upper in {
            "ALIS_QUEUE_URL", "MCCLEAN_QUEUE_URL", "REDIS_URL", "REDIS_URI",
            "ALIS_QDRANT_URL", "MCCLEAN_QDRANT_URL", "QDRANT_URL",
            "ALIS_ORCH_URL", "MCCLEAN_ORCH_URL",
        }:
            env.pop(key, None)
    env["ALIS_QE"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def write_isolated_config(source: Path, dest: Path, updates: dict) -> Path:
    """Materialize a config file under dest (must be outside the repository)."""
    import yaml
    dest = Path(dest)
    if _inside_repo(dest):
        raise IsolationError(f"refusing to write test config inside the source tree: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    cfg = yaml.safe_load(Path(source).read_text())
    cfg.update(updates)
    dest.write_text(yaml.safe_dump(cfg, sort_keys=False))
    return dest


def _inside_repo(path: Path) -> bool:
    try:
        repo = Path(__file__).resolve().parents[3]
        path.resolve().relative_to(repo)
        return True
    except ValueError:
        return False


def _http_json(method: str, url: str, payload: Optional[dict] = None) -> dict:
    data = None if payload is None else json.dumps(payload).encode()
    req = Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=5) as resp:
        raw = resp.read()
    return json.loads(raw.decode()) if raw else {}


def _http_text(method: str, url: str) -> str:
    req = Request(url, method=method)
    with urlopen(req, timeout=5) as resp:
        return resp.read().decode()
