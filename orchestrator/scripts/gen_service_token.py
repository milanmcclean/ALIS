#!/usr/bin/env python
"""Generate the BFF<->orchestrator service token and write it to secrets_path (0600).

This is the SERVICE credential — it proves the caller of :8200 is the BFF. It is NOT a user
password; users' passwords live in the BFF's SQLite on the front-end PC.

  Generate (first time):   .venv/bin/python scripts/gen_service_token.py
  Rotate (replace):        .venv/bin/python scripts/gen_service_token.py --rotate
  Show current value:      .venv/bin/python scripts/gen_service_token.py --show

CARRYING IT TO THE FRONT-END PC — by hand, in person. A token is a credential: never store it on install media.
AUTH.md has the admin convey reset passwords out-of-band the same way. The
box is sealed — there is no egress to send it over, and it must not ride the USB.

ROTATION IS A TWO-MACHINE OPERATION and the order matters:
  1. --rotate here            2. put the new value in the front-end PC's env/secrets
  3. restart the BFF          4. restart alis-orchestrator
Between 1 and 4 the BFF presents the OLD token and gets a clean 401. That is a brief, LOUD,
self-announcing outage — not silent breakage. Do it deliberately, not at 5pm on a Friday.
"""
from __future__ import annotations

import argparse
import os
import secrets
import stat
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.auth.service_token import MIN_TOKEN_LEN, SECRET_KEY, _parse_env_file  # noqa: E402
from config.loader import load_config  # noqa: E402

TOKEN_BYTES = 32  # -> 43 url-safe chars, comfortably over MIN_TOKEN_LEN


def _write_secrets(path: Path, values: dict[str, str]) -> None:
    """Write KEY=VALUE lines atomically at 0600, never widening the mode."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)

    # NOTE the comments deliberately avoid spelling the key name. A comment containing the
    # bare key breaks the obvious `grep KEY file | cut -d= -f2` — it matches the comment too
    # and yields a multi-line string, which becomes a malformed HTTP header and a confusing
    # 400 rather than an auth error. Read the value with: gen_service_token.py --show
    body = [
        "# ALIS secrets — 0600, owner-only. NEVER commit, never put on the USB.",
        "# Service token for the BFF<->orchestrator boundary (app/auth/).",
        "# Read this value with:  .venv/bin/python scripts/gen_service_token.py --show",
        "",
    ]
    body += [f"{k}={v}" for k, v in sorted(values.items())]
    text = "\n".join(body) + "\n"

    # Write to a temp file in the same dir with a tight mode, then rename. A rename is atomic,
    # so a reader never sees a half-written token, and the secret is never briefly world-readable.
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate/rotate the service token.")
    ap.add_argument("--rotate", action="store_true",
                    help="replace an existing token (requires confirmation of the 2-machine dance)")
    ap.add_argument("--show", action="store_true", help="print the current token and exit")
    args = ap.parse_args()

    cfg = load_config()
    sp = cfg.get("secrets_path")
    if not sp:
        print("ERROR: secrets_path is not set in config. Cannot place the token.", file=sys.stderr)
        return 2
    path = Path(os.path.expanduser(str(sp)))

    existing: dict[str, str] = {}
    if path.exists():
        mode = path.stat().st_mode
        if mode & (stat.S_IRGRP | stat.S_IWGRP | stat.S_IROTH | stat.S_IWOTH):
            print(f"WARNING: {path} was accessible beyond its owner "
                  f"(mode {stat.S_IMODE(mode):04o}); tightening to 0600.", file=sys.stderr)
        existing = _parse_env_file(path)

    current = existing.get(SECRET_KEY, "").strip()

    if args.show:
        if not current:
            print(f"No {SECRET_KEY} in {path}.", file=sys.stderr)
            return 1
        print(current)
        return 0

    if current and not args.rotate:
        print(f"{SECRET_KEY} already exists in {path} ({len(current)} chars).")
        print("Refusing to overwrite silently — a surprise rotation 401s the BFF until the")
        print("front-end PC is updated too. Use --rotate if that is what you mean, or --show to read it.")
        return 1

    token = secrets.token_urlsafe(TOKEN_BYTES)
    assert len(token) >= MIN_TOKEN_LEN

    # Preserve any other secret in the file, but not this one under another name. Nothing reads that copy,
    # and after this rotation it would hold the old value.
    existing = {k: v for k, v in existing.items() if not k.endswith("_ORCH_TOKEN")}
    existing[SECRET_KEY] = token
    _write_secrets(path, existing)

    final_mode = stat.S_IMODE(path.stat().st_mode)
    print(f"{'Rotated' if current else 'Generated'} {SECRET_KEY} -> {path} (mode {final_mode:04o})")
    print()
    print("  " + token)
    print()
    print("Carry this to the front-end PC BY HAND (in person). Do NOT put it on the USB, do not")
    print("email it — the box is sealed and a key is a credential (INSTALLATION.md).")
    print("On the front-end PC, the BFF reads it as ALIS_ORCH_TOKEN. Then restart the BFF, then")
    print("restart alis-orchestrator here.")
    if current:
        print()
        print("ROTATION: the BFF will get a clean 401 until it carries the new value. Loud, not silent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
