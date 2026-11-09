#!/usr/bin/env python3
"""Safety properties of the disposable infrastructure platform, not just happy paths."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

from quality.ephemeral import (  # noqa: E402
    IsolationError,
    PrerequisiteMissing,
    docker_available,
    platform_info,
    refuse_inherited_live_urls,
    skip_or_fail,
    start_qdrant,
    start_redis,
    start_stack,
    verify_qdrant_endpoint,
    verify_redis_endpoint,
)

FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def main() -> int:
    info = platform_info()
    check("host architecture is recorded", info["machine"] != "")
    check("ARM64 and x86-64 are accepted test hosts", info["supported_arch"], str(info))

    refused = False
    try:
        refuse_inherited_live_urls({"REDIS_URL": "redis://127.0.0.1:6379/15"})
    except IsolationError:
        refused = True
    check("database 15 on localhost is not treated as isolation", refused)

    for bad in (
        "redis://127.0.0.1:6379/0",
        "redis://127.0.0.1:6379/15",
        "redis://compute-node.example.test:6379/0",
        "redis://:not-the-token@127.0.0.1:6379/0",
    ):
        raised = False
        try:
            verify_redis_endpoint(bad, "owner-token")
        except IsolationError:
            raised = True
        check(f"unverified Redis URL is refused ({bad})", raised)

    for bad in ("http://127.0.0.1:6333", "http://spark:6333"):
        raised = False
        try:
            verify_qdrant_endpoint(bad, "owner-token")
        except IsolationError:
            raised = True
        check(f"unverified Qdrant URL is refused ({bad})", raised)

    try:
        redis_a = start_redis()
        redis_b = start_redis()
        qdrant = start_qdrant()
    except PrerequisiteMissing as exc:
        skip_or_fail(exc)
        return 0

    try:
        pa, pb = urlparse(redis_a.url), urlparse(redis_b.url)
        check("parallel Redis instances use different loopback ports", pa.port != pb.port)
        check("parallel Redis instances use different owner tokens", redis_a.token != redis_b.token)
        check("Redis URL carries the instance password", pa.password == redis_a.token)
        check("Redis data directory is outside the repository",
              redis_a.datadir is not None and "alis-qe-" in str(redis_a.datadir))
        inspect = os.popen(f"docker inspect --format '{{{{.HostConfig.Memory}}}}' {redis_a.name}").read().strip()
        check("Redis container has a memory limit", inspect.isdigit() and int(inspect) > 0, inspect)
        check("Qdrant collection is not a production name",
              qdrant.collection not in {"mcclean_kb", "alis_kb"})
        redis_a.verify_owned()
        redis_b.verify_owned()
        qdrant.verify_owned()
        crossed = False
        try:
            verify_redis_endpoint(redis_a.url, redis_b.token)
        except IsolationError:
            crossed = True
        check("ownership token from instance B cannot claim instance A", crossed)
    finally:
        redis_a.stop()
        redis_b.stop()
        qdrant.stop()

    try:
        with start_stack() as stack:
            check("isolated stack exposes sqlite path under the run dir",
                  stack.sqlite.parent == stack.root)
            stack.redis.verify_owned()
            stack.qdrant.verify_owned()
    except PrerequisiteMissing as exc:
        skip_or_fail(exc)
        return 0
    except IsolationError as exc:
        check("isolated stack starts Redis+Qdrant together", False, str(exc))

    if FAILED:
        print(f"\n{len(FAILED)} platform safety check(s) failed")
        return 1
    print("\n[PASS] disposable infrastructure platform safety")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
