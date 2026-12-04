"""Symmetric encryption (Fernet / AES-128-CBC + HMAC-SHA256) for sensitive DB settings."""

from __future__ import annotations

import base64
import hashlib
import hmac
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session

from .auth import get_or_create_jwt_secret

ENCRYPTED_PREFIX = "enc:v1:"
_DERIVE_CONTEXT = b"mexc-ai-setup-scanner:db-secrets:v1"


def _build_fernet(db: Session) -> Fernet:
    master_secret = get_or_create_jwt_secret(db)
    raw_key = hmac.new(master_secret.encode("utf-8"), _DERIVE_CONTEXT, hashlib.sha256).digest()
    fernet_key = base64.urlsafe_b64encode(raw_key)
    return Fernet(fernet_key)


def is_encrypted_value(value: Optional[str]) -> bool:
    return bool(value and str(value).startswith(ENCRYPTED_PREFIX))


def encrypt_secret(db: Session, plaintext: Optional[str]) -> str:
    """Encrypt a plaintext secret for storage in app_settings; returns empty string if blank."""
    clean = (plaintext or "").strip()
    if not clean:
        return ""
    if clean.startswith(ENCRYPTED_PREFIX):
        return clean
    token = _build_fernet(db).encrypt(clean.encode("utf-8")).decode("ascii")
    return f"{ENCRYPTED_PREFIX}{token}"


def decrypt_secret(db: Optional[Session], stored: Optional[str]) -> str:
    """Decrypt an encrypted app_settings value; returns empty string if missing or invalid."""
    raw = (stored or "").strip()
    if not raw:
        return ""
    if not raw.startswith(ENCRYPTED_PREFIX):
        return raw
    if db is None:
        return ""
    token = raw[len(ENCRYPTED_PREFIX) :]
    try:
        return _build_fernet(db).decrypt(token.encode("ascii")).decode("utf-8").strip()
    except (InvalidToken, ValueError, TypeError):
        return ""
