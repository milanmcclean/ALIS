#!/usr/bin/env python3
"""Pre-load the user-email ROSTER that authorizes self-registration.

Seeding the roster AUTHORIZES self-registration — it does NOT create accounts. An
user whose email is on the roster can sign up and set their own password; an
email not on the roster is rejected server-side. Run BEFORE deployment so every
user can register themselves on first use.

Usage (from app-ui/server/ with the project venv):
    ~/alis-frontend/.venv/bin/python seed_roster.py roster.csv
    ~/alis-frontend/.venv/bin/python seed_roster.py user1@example.com "Example User"

CSV/file format (one per line; display name + role optional):
    email[,Display Name[,role]]
    # lines starting with '#' are ignored
"""
import sys
from pathlib import Path

from store import Store


def _parse_file(path: Path) -> list[dict]:
    entries = []
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split(",")]
        email = parts[0]
        entries.append({
            "email": email,
            "display_name": parts[1] if len(parts) > 1 else "",
            "role": parts[2] if len(parts) > 2 else "member",
        })
    return entries


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    arg = sys.argv[1]
    if "@" in arg:  # single email on the command line
        entries = [{"email": arg,
                    "display_name": sys.argv[2] if len(sys.argv) > 2 else "",
                    "role": sys.argv[3] if len(sys.argv) > 3 else "member"}]
    else:           # a roster file
        p = Path(arg)
        if not p.exists():
            print(f"Roster file not found: {p}")
            sys.exit(1)
        entries = _parse_file(p)

    store = Store()
    added = store.seed_roster(entries)
    total = len(store.list_roster())
    print(f"Roster seeded: {added} new email(s) authorized; {total} on the roster total.")
    print("Authorized emails can now self-register (set their own password). No accounts were created.")


if __name__ == "__main__":
    main()
