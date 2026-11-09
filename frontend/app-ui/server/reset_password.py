#!/usr/bin/env python3
"""Admin password reset — SEALED, no email egress.

Resets are admin-only and the box stays sealed: NOTHING is emailed. The admin runs this
ON the machine, sets (or auto-generates) a new password, and conveys it to the user
OUT-OF-BAND (in person / phone). No SMTP, no transactional email, no outbound at all.
The full admin-facing reset UI comes in the next (admin-console) pass; this CLI makes
accounts recoverable now.

Usage (from app-ui/server/ with the project venv):
    ~/alis-frontend/.venv/bin/python reset_password.py <email-or-username> [new-password]

If new-password is omitted, a strong one is generated and printed for the admin to relay.
Existing sessions for that user are revoked so the old password can't ride a live token.
"""
import secrets
import string
import sys

from store import RegistrationError, Store


def _generate() -> str:
    # 16 chars from a readable alphabet; satisfies the password policy by construction.
    alphabet = string.ascii_letters + string.digits
    return "Md-" + "".join(secrets.choice(alphabet) for _ in range(13))


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    identifier = sys.argv[1]
    new_password = sys.argv[2] if len(sys.argv) > 2 else _generate()
    generated = len(sys.argv) <= 2

    store = Store()
    try:
        ok = store.admin_reset_password(identifier, new_password)
    except RegistrationError as e:
        print(f"Refused: {e}")
        sys.exit(2)
    if not ok:
        print(f"No user found for {identifier!r}. Nothing changed.")
        sys.exit(3)

    print(f"Password reset for {identifier!r}. Existing sessions revoked.")
    if generated:
        print(f"  New password: {new_password}")
        print("  Convey this to the user in person/by phone — it was NOT emailed (sealed box).")
    else:
        print("  New password set (the one you supplied).")


if __name__ == "__main__":
    main()
