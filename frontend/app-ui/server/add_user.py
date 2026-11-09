#!/usr/bin/env python3
"""Onboard a user into the ALIS UI (multi-user auth store).

Usage:
    python add_user.py <username> <password> "<Display Name>" [email] [--admin]

Examples:
    python add_user.py user1 changeme "Example User" user1@example.com
    python add_user.py user2   changeme "Second User"

Each user gets their own login, display name (shown in the greeting), and
private conversation history. Run this from app-ui/server/ with the project venv:
    ~/alis-frontend/.venv/bin/python add_user.py ...

Onboarding the organization: run once per user. They sign in with username (or
email) + password; tell them to change the password on first use. The seed
`admin`/`admin` account is TEMPORARY and must be removed/rotated before deploy.

--admin makes the deployment's one admin. This is the only way to make one: sign-up and the roster never
grant it, and the database refuses a second.
"""
import sqlite3
import sys

from store import ADMIN_ROLE, MEMBER_ROLE, Store


def main() -> None:
    args = [a for a in sys.argv[1:] if a != "--admin"]
    role = ADMIN_ROLE if "--admin" in sys.argv[1:] else MEMBER_ROLE
    if len(args) < 3:
        print(__doc__)
        sys.exit(1)
    username, password, display_name = args[0], args[1], args[2]
    email = args[3] if len(args) > 3 else ""

    store = Store()
    existing = store._find_user(username)
    if existing:
        print(f"User {username!r} already exists ({existing['id']}). Nothing changed.")
        sys.exit(2)

    try:
        uid = store.create_user(username, password, email=email, display_name=display_name, role=role)
    except sqlite3.IntegrityError:
        print("This deployment already has its admin. There can be only one. Nothing changed.")
        sys.exit(3)
    print(f"Created user: {display_name} (username={username}, id={uid})")


if __name__ == "__main__":
    main()
