"""Authentication & Security Service.

Implements:
1. Secure password hashing and verification using bcrypt with salt rounds.
2. Email normalization.
3. Secret redaction helper for audit logging.
4. JWT token generation and verification.
"""

import os
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import bcrypt
import jwt

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "480"))  # 8 hours
MIN_JWT_SECRET_BYTES = 32

_PLACEHOLDER_SECRETS = {
    "CHANGE_ME_GENERATE_A_STRONG_RANDOM_SECRET",
    "CHANGE_ME",
}
_EPHEMERAL_LOCK = threading.Lock()
_EPHEMERAL_TEST_SECRET: Optional[str] = None


def get_jwt_secret() -> str:
    """Return configured JWT_SECRET_KEY (>= 32 bytes), or an ephemeral test secret under pytest."""
    global _EPHEMERAL_TEST_SECRET
    configured = (os.getenv("JWT_SECRET_KEY") or "").strip()
    if configured and configured.upper() not in _PLACEHOLDER_SECRETS:
        if len(configured.encode("utf-8")) < MIN_JWT_SECRET_BYTES:
            raise RuntimeError(
                f"JWT_SECRET_KEY must be at least {MIN_JWT_SECRET_BYTES} bytes (256 bits) for HS256."
            )
        return configured
    if os.getenv("PYTEST_CURRENT_TEST"):
        with _EPHEMERAL_LOCK:
            if _EPHEMERAL_TEST_SECRET is None:
                _EPHEMERAL_TEST_SECRET = secrets.token_urlsafe(32)
            return _EPHEMERAL_TEST_SECRET
    raise RuntimeError(
        "JWT_SECRET_KEY is required outside automated tests. "
        "Set a strong random JWT_SECRET_KEY (>= 32 bytes) in backend/.env before starting the server."
    )

SENSITIVE_FIELD_PATTERNS = {
    "password",
    "password_hash",
    "token",
    "access_token",
    "refresh_token",
    "secret",
    "api_key",
    "authorization",
    "credential",
}


def normalize_email(email: str) -> str:
    """Normalize user email to lowercase and stripped whitespace."""
    if not email:
        raise ValueError("Email cannot be empty")
    return email.strip().lower()


def hash_password(plain_password: str) -> str:
    """Hash plaintext password using bcrypt with standard work factor."""
    if not plain_password or len(plain_password.strip()) == 0:
        raise ValueError("Password cannot be empty")
    salt = bcrypt.gensalt(rounds=12)
    hashed = bcrypt.hashpw(plain_password.encode("utf-8"), salt)
    return hashed.decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify plaintext password against bcrypt hash."""
    if not plain_password or not hashed_password:
        return False
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8"),
            hashed_password.encode("utf-8"),
        )
    except Exception:
        return False


def create_access_token(
    data: dict[str, Any],
    expires_delta: Optional[timedelta] = None,
) -> str:
    """Create signed HS256 JWT access token."""
    to_encode = data.copy()
    now = datetime.now(timezone.utc)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire, "iat": now})
    return jwt.encode(to_encode, get_jwt_secret(), algorithm=ALGORITHM)


def create_user_access_token(
    user: Any,
    *,
    method: str = "password",
    remember_me: bool = False,
    expires_delta: Optional[timedelta] = None,
) -> str:
    """Create signed HS256 JWT bound to the DB User's current token_version (`tv`)."""
    tv = getattr(user, "token_version", None)
    if type(tv) is not int or tv < 1:
        raise ValueError("User has an invalid token_version")
    return create_access_token(
        {
            "sub": str(user.id),
            "email": user.email,
            "method": method,
            "remember": remember_me,
            "tv": tv,
        },
        expires_delta=expires_delta,
    )


def decode_access_token(token: str) -> dict[str, Any]:
    """Decode and validate JWT access token."""
    try:
        return jwt.decode(token, get_jwt_secret(), algorithms=[ALGORITHM])
    except jwt.PyJWTError as e:
        raise ValueError("Invalid or expired authentication token") from e


def authenticate_token_user(db: Any, token: str) -> Any:
    """Decode JWT and verify active DB User existence and matching `tv` == User.token_version."""
    from sqlalchemy import select

    from app.models.governance import User

    payload = decode_access_token(token)
    sub = payload.get("sub")
    if sub is None or isinstance(sub, bool):
        raise ValueError("Invalid or expired authentication token")
    try:
        user_id = int(sub)
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid or expired authentication token") from exc

    tv = payload.get("tv")
    if type(tv) is not int:
        raise ValueError("Invalid or expired authentication token")

    user = (
        db.execute(
            select(User)
            .where(User.id == user_id)
            .execution_options(populate_existing=True)
        )
        .scalars()
        .first()
    )
    if user is None or not user.is_active:
        raise ValueError("Invalid or expired authentication token")
    if type(user.token_version) is not int or tv != user.token_version:
        raise ValueError("Invalid or expired authentication token")
    return user


def redact_sensitive_data(payload: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Recursively redact passwords, tokens, and credentials from audit payloads."""
    if payload is None:
        return None
    if not isinstance(payload, dict):
        return payload

    sanitized: dict[str, Any] = {}
    for key, value in payload.items():
        key_lower = key.lower()
        if any(pat in key_lower for pat in SENSITIVE_FIELD_PATTERNS):
            sanitized[key] = "[REDACTED]"
        elif isinstance(value, dict):
            sanitized[key] = redact_sensitive_data(value)
        elif isinstance(value, list):
            sanitized[key] = [
                redact_sensitive_data(item) if isinstance(item, dict) else item
                for item in value
            ]
        else:
            sanitized[key] = value
    return sanitized
