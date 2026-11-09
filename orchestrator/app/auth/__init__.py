"""SERVICE auth for the Spark orchestrator — NOT user auth.

Human authentication (roster, bcrypt, sessions, admin role) lives in the BFF on the
FRONT-END PC: see alis-frontend/docs/AUTH.md. This package only proves that the caller
of :8200 IS that BFF. See app/auth/service_token.py for the full rule.
"""
from .service_token import (
    ServiceTokenNotConfigured,
    load_service_token,
    token_fingerprint,
    verify_token,
)

__all__ = [
    "ServiceTokenNotConfigured",
    "load_service_token",
    "token_fingerprint",
    "verify_token",
]
