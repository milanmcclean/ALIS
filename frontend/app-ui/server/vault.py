"""Each user's personal secrets, encrypted at rest: API keys and connected-account tokens.

AES-256-GCM, with a key derived per user from one master key, and bound to the user and the secret's name, so a row
copied to another user or another name simply won't decrypt. The master key is generated here on first use, in a
0600 file outside the application tree and away from the database, so a copy of the database alone reveals nothing.

What this does and doesn't promise: no route returns a secret, to its owner or the admin. The code that uses one on
the user's behalf reads it here. Someone with root on this machine can read the key file, so this protects against
the admin console, database copies, and backups, not against the machine's own administrator.
"""
from __future__ import annotations

import os
import secrets
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

KEY_BYTES = 32
NONCE_BYTES = 12


class VaultError(Exception):
    """A secret couldn't be read: the wrong user, a changed row, or a different master key."""


def key_path() -> Path:
    # MCCLEAN_VAULT_KEY_FILE is the live Dell overlay; do not generate a second key.
    return Path(os.getenv("ALIS_VAULT_KEY_FILE") or os.getenv("MCCLEAN_VAULT_KEY_FILE") or Path.home() / ".alis-secrets" / "vault.key")


def _master() -> bytes:
    path = key_path()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(secrets.token_bytes(KEY_BYTES))
    key = path.read_bytes()
    if len(key) != KEY_BYTES:
        raise VaultError(f"{path} isn't a vault key")
    return key


def _user_key(user_id: str) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=KEY_BYTES, salt=None, info=f"alis-vault:{user_id}".encode()).derive(_master())


def seal(user_id: str, name: str, value: str) -> bytes:
    nonce = secrets.token_bytes(NONCE_BYTES)
    return nonce + AESGCM(_user_key(user_id)).encrypt(nonce, value.encode("utf-8"), f"{user_id}|{name}".encode())


def unseal(user_id: str, name: str, blob: bytes) -> str:
    try:
        return AESGCM(_user_key(user_id)).decrypt(blob[:NONCE_BYTES], blob[NONCE_BYTES:], f"{user_id}|{name}".encode()).decode("utf-8")
    except (InvalidTag, ValueError) as e:
        raise VaultError("That secret can't be read.") from e
