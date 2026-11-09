#!/usr/bin/env python3
"""RETIRED. This entry point used to connect to localhost Redis and DELETE canonical keys.

AUD-019: using database 15 on the production Redis server is not isolation.
The replacement is scripts/test_queue_redis_ephemeral.py, which starts a
disposable Redis 7 container, verifies ownership, and destroys only that instance.

This file refuses to run so `run_live_suites.sh` and muscle memory cannot
accidentally wipe `alis:jobs:*` on Spark.
"""
from __future__ import annotations

import sys

print(
    "[RETIRED] orchestrator/scripts/test_queue_real.py will not connect to Redis.\n"
    "It used to DELETE alis:jobs:interactive, alis:jobs:heavy, and the active lists,\n"
    "and treated Redis database 15 as isolation. That is not safe.\n"
    "Use: uv run python scripts/test_queue_redis_ephemeral.py\n"
    "That suite starts a disposable Redis 7 container bound to 127.0.0.1 on a\n"
    "kernel-assigned port and never uses the live ALIS Redis connection string.",
    file=sys.stderr,
)
raise SystemExit(2)
