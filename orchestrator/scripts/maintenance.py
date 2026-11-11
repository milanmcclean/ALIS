#!/usr/bin/env python3
"""Put the compute node in or out of maintenance, or show its state.

    ALIS_CONFIG=spark .venv/bin/python scripts/maintenance.py on --reason "redeploy" [--until 2026-01-01T03:00:00+00:00]
    ALIS_CONFIG=spark .venv/bin/python scripts/maintenance.py off
    ALIS_CONFIG=spark .venv/bin/python scripts/maintenance.py status

While the flag exists the orchestrator refuses new jobs and uploads with this reason (HTTP 503 with a
Retry-After) and `GET /ready` answers 503; work already running finishes and stays readable. No token
and no HTTP are involved: the flag is a file the service reads on every submission, at the path
`maintenance_flag_path` names in the configuration (default `data/maintenance.json`).

Exit status: 0 after `on` or `off`; for `status`, 0 when new work is admitted and 3 when in maintenance.
"""
from __future__ import annotations

import argparse
import getpass
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.loader import load_config  # noqa: E402
from app.orchestrator.gate import maintenance_flag_for  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    on = sub.add_parser("on", help="refuse new work until `off`")
    on.add_argument("--reason", required=True, help="shown to users and operators, so say what and roughly how long")
    on.add_argument("--until", default=None, help="ISO 8601 time the work is expected to finish (sets Retry-After)")
    on.add_argument("--by", default=getpass.getuser(), help="who set it (default: the current OS user)")
    sub.add_parser("off", help="admit new work again")
    sub.add_parser("status", help="print the flag, if any")
    args = parser.parse_args(argv)

    flag = maintenance_flag_for(load_config())
    if args.command == "on":
        if args.until:
            try:
                datetime.fromisoformat(args.until)
            except ValueError:
                parser.error("--until must be an ISO 8601 timestamp, for example 2026-01-01T03:00:00+00:00")
        data = flag.set(args.reason, by=args.by, until=args.until)
        print(json.dumps({"maintenance": data, "flag": str(flag.path)}, indent=2))
        return 0
    if args.command == "off":
        removed = flag.clear()
        print(json.dumps({"maintenance": None, "removed": removed, "flag": str(flag.path)}, indent=2))
        return 0
    status = flag.status()
    print(json.dumps({"maintenance": status, "flag": str(flag.path)}, indent=2))
    return 3 if status else 0


if __name__ == "__main__":
    raise SystemExit(main())
