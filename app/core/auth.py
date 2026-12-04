"""Database-backed user authentication with PBKDF2-SHA256 password hashing and HS256 Bearer JWT."""

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..config import settings
from ..models import AppSetting, User

AUTH_SECRET_SETTING_KEY = "auth_jwt_secret"
PBKDF2_ITERATIONS = 260_000


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def hash_password(password: str) -> str:
    """Hash a plaintext password using PBKDF2-HMAC-SHA256 with a random 16-byte salt."""
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${_b64url_encode(salt)}${_b64url_encode(dk)}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored PBKDF2-HMAC-SHA256 hash."""
    try:
        scheme, iter_str, salt_b64, dk_b64 = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        salt = _b64url_decode(salt_b64)
        expected_dk = _b64url_decode(dk_b64)
    except (ValueError, TypeError):
        return False

    computed_dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(computed_dk, expected_dk)


def get_or_create_jwt_secret(db: Session) -> str:
    """Return signing secret from .env override or persistent app_settings row."""
    env_secret = (settings.auth_secret_key or "").strip()
    if env_secret:
        return env_secret

    row = db.query(AppSetting).filter(AppSetting.key == AUTH_SECRET_SETTING_KEY).first()
    if row and row.value and row.value.strip():
        return row.value.strip()

    generated = secrets.token_urlsafe(48)
    if row:
        row.value = generated
    else:
        db.add(
            AppSetting(
                key=AUTH_SECRET_SETTING_KEY,
                value=generated,
                description="Secret key otomatis untuk signing Bearer JWT token login",
            )
        )
    db.commit()
    return generated


def create_access_token(
    user: User,
    secret: str,
    expire_hours: Optional[int] = None,
) -> tuple[str, int]:
    """Create an HS256 JWT Bearer token and return (token, expires_in_seconds)."""
    ttl_hours = expire_hours if expire_hours is not None else settings.auth_token_expire_hours
    expires_in = max(300, int(ttl_hours) * 3600)
    now = int(time.time())

    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": user.username,
        "uid": user.id,
        "iat": now,
        "exp": now + expires_in,
    }
    header_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    token = f"{header_b64}.{payload_b64}.{_b64url_encode(sig)}"
    return token, expires_in


def decode_access_token(token: str, secret: str) -> Optional[dict[str, Any]]:
    """Validate HS256 signature and expiration; return payload dict or None."""
    if not token or not secret:
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    header_b64, payload_b64, sig_b64 = parts
    try:
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        expected_sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
        provided_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, provided_sig):
            return None

        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        exp = int(payload.get("exp") or 0)
        if exp <= int(time.time()):
            return None
        return payload
    except Exception:
        return None


def authenticate_user(db: Session, username: str, password: str) -> Optional[User]:
    """Authenticate an active user from the database by username & password."""
    clean_username = (username or "").strip()
    if not clean_username or not password:
        return None
    user = (
        db.query(User)
        .filter(User.username == clean_username, User.is_active.is_(True))
        .first()
    )
    if not user:
        return None
    if not verify_password(password, user.password_hash):
        return None
    return user


def resolve_user_from_token(db: Session, token: Optional[str]) -> Optional[User]:
    """Validate a raw JWT access token and return the active User or None."""
    clean_token = (token or "").strip()
    if not clean_token:
        return None

    secret = get_or_create_jwt_secret(db)
    payload = decode_access_token(clean_token, secret)
    if not payload:
        return None

    uid = payload.get("uid")
    sub = payload.get("sub")
    if uid is None or not sub:
        return None
    return (
        db.query(User)
        .filter(User.id == int(uid), User.username == str(sub), User.is_active.is_(True))
        .first()
    )


def resolve_user_from_bearer(db: Session, auth_header: Optional[str]) -> Optional[User]:
    """Extract Bearer token from Authorization header and return active User or None."""
    if not auth_header:
        return None
    parts = auth_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    return resolve_user_from_token(db, parts[1])
