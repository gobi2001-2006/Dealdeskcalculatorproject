"""Self-service Forgot Password / Reset Password service.

Reuses cryptographic token generation/SHA-256 hashing, password complexity rules,
SMTP TLS delivery/redaction, bounded IP rate limiting, and row-locking helpers
from invitation_service and authentication without duplicating security logic.
"""

from __future__ import annotations

import html
import os
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models.admin import EmailLog
from app.models.governance import AuditLog, User
from app.models.password_reset import PasswordResetToken
from app.services import invitation_service
from app.services.authentication import hash_password, normalize_email

RESET_EVENT_CODE = "password_reset"
RESET_SUBJECT = "Reset Your Adrenalin Deal Desk Password"

GENERIC_RESET_REQUEST_MESSAGE = (
    "If an eligible account exists, password reset instructions will be sent."
)
GENERIC_RESET_TOKEN_ERROR = (
    "This password reset link is invalid or has expired. "
    "Please request a new password reset."
)
RESET_COOLDOWN_DEFAULT_SECONDS = 60
RESET_EXPIRE_DEFAULT_MINUTES = 30
RESET_IP_MAX_ATTEMPTS = 20
RESET_IP_WINDOW_SECONDS = 60

_reset_ip_limiter = invitation_service._SlidingWindowLimiter(max_keys=4096)


class PasswordResetError(Exception):
    """Base domain error for password resets (400)."""


class InvalidPasswordResetError(PasswordResetError):
    """Invalid, expired, used, revoked, inactive, or ineligible password reset token."""


class PasswordResetRateLimitError(PasswordResetError):
    """Rate limit exceeded (429)."""


def reset_rate_limits() -> None:
    """Reset in-memory IP rate limits (intended for automated tests)."""
    _reset_ip_limiter.reset()


def get_reset_expire_minutes() -> int:
    """Read configurable token TTL in minutes from PASSWORD_RESET_EXPIRE_MINUTES."""
    raw = (os.getenv("PASSWORD_RESET_EXPIRE_MINUTES", str(RESET_EXPIRE_DEFAULT_MINUTES)) or "").strip()
    try:
        minutes = int(raw) if raw else RESET_EXPIRE_DEFAULT_MINUTES
    except ValueError:
        return RESET_EXPIRE_DEFAULT_MINUTES
    return minutes if minutes > 0 else RESET_EXPIRE_DEFAULT_MINUTES


def get_reset_cooldown_seconds() -> int:
    """Read per-account reset cooldown in seconds from PASSWORD_RESET_COOLDOWN_SECONDS."""
    raw = (os.getenv("PASSWORD_RESET_COOLDOWN_SECONDS", str(RESET_COOLDOWN_DEFAULT_SECONDS)) or "").strip()
    try:
        secs = int(raw) if raw else RESET_COOLDOWN_DEFAULT_SECONDS
    except ValueError:
        return RESET_COOLDOWN_DEFAULT_SECONDS
    return secs if secs >= 0 else RESET_COOLDOWN_DEFAULT_SECONDS


def is_ip_throttled(client_key: str, action: str) -> bool:
    """Record an attempt for client_key + action; return True if limit exceeded."""
    key = f"{action}:{client_key or 'unknown'}"
    return not _reset_ip_limiter.check_and_record(
        key,
        max_attempts=RESET_IP_MAX_ATTEMPTS,
        window_seconds=RESET_IP_WINDOW_SECONDS,
    )


def check_reset_rate_limit(client_key: str, action: str) -> None:
    """Enforce bounded sliding-window rate limit on verify/confirm endpoints (429)."""
    if is_ip_throttled(client_key, action):
        raise PasswordResetRateLimitError("Too many requests. Please wait a moment and try again.")


def build_password_reset_url(frontend_base_url: str, raw_token: str) -> str:
    """Build reset link exclusively from FRONTEND_BASE_URL using a URL fragment."""
    base = (frontend_base_url or "").strip().rstrip("/")
    return f"{base}/reset-password#token={raw_token}"


def _format_expiry_phrase(expire_minutes: int) -> str:
    if expire_minutes % 60 == 0 and expire_minutes >= 60:
        hours = expire_minutes // 60
        return f"{hours} hour{'s' if hours != 1 else ''}"
    return f"{expire_minutes} minute{'s' if expire_minutes != 1 else ''}"


def render_password_reset_email(
    *,
    full_name: str,
    email: str,
    reset_url: str,
    expire_minutes: int,
    expires_at: datetime,
) -> tuple[str, str]:
    """Return (plain_text_body, html_body) for a password reset email."""
    expires_str = invitation_service._as_utc(expires_at).strftime("%Y-%m-%d %H:%M UTC")
    expiry_phrase = _format_expiry_phrase(expire_minutes)

    text_body = (
        f"Hi {full_name},\n\n"
        f"We received a request to reset the password for your Adrenalin Deal Desk account ({email}).\n\n"
        f"Use the link below to create a new password:\n"
        f"{reset_url}\n\n"
        f"This password reset link is single-use and expires in {expiry_phrase} ({expires_str}).\n\n"
        f"If you did not request a password reset, you can safely ignore this email — "
        f"your password and active sessions will remain unchanged.\n\n"
        f"— Adrenalin Deal Desk"
    )

    esc_name = html.escape(full_name, quote=True)
    esc_email = html.escape(email, quote=True)
    esc_url = html.escape(reset_url, quote=True)
    esc_expiry = html.escape(expiry_phrase, quote=True)
    esc_expires_str = html.escape(expires_str, quote=True)

    html_body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(RESET_SUBJECT, quote=True)}</title>
</head>
<body style="margin:0;padding:0;background-color:#eff3f8;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#38385c;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#eff3f8;padding:24px 12px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:600px;background-color:#ffffff;border:1px solid #d9e2ec;border-radius:10px;overflow:hidden;">
          <tr>
            <td style="background-color:#2c6691;padding:22px 28px;color:#ffffff;">
              <div style="font-size:18px;font-weight:700;letter-spacing:0.2px;">Adrenalin Deal Desk</div>
              <div style="font-size:13px;color:#e6ecf4;margin-top:4px;">Password Reset Request</div>
            </td>
          </tr>
          <tr>
            <td style="padding:28px;">
              <h1 style="margin:0 0 14px;font-size:20px;line-height:1.3;color:#1e293b;">Reset your password, {esc_name}</h1>
              <p style="margin:0 0 16px;font-size:15px;line-height:1.6;color:#38385c;">
                We received a request to reset the password for your Deal Desk account (<strong>{esc_email}</strong>).
              </p>
              <table role="presentation" cellspacing="0" cellpadding="0" border="0" style="margin:0 0 22px;">
                <tr>
                  <td align="center" style="border-radius:999px;background-color:#2c6691;">
                    <a href="{esc_url}" target="_blank" rel="noopener noreferrer"
                       style="display:inline-block;padding:13px 26px;font-size:14px;font-weight:700;color:#ffffff;text-decoration:none;border-radius:999px;">
                      Reset Password
                    </a>
                  </td>
                </tr>
              </table>
              <p style="margin:0 0 12px;font-size:13px;line-height:1.5;color:#52606d;">
                This password reset link is single-use and expires in <strong>{esc_expiry}</strong> ({esc_expires_str}).
              </p>
              <p style="margin:0 0 14px;font-size:13px;line-height:1.5;color:#52606d;word-break:break-all;">
                If the button above does not work, copy and paste this link into your browser:<br />
                <a href="{esc_url}" style="color:#2c6691;">{esc_url}</a>
              </p>
              <hr style="border:0;border-top:1px solid #e2e8f0;margin:20px 0;" />
              <p style="margin:0;font-size:12.5px;line-height:1.5;color:#74748d;">
                If you did not request this password reset, you can safely ignore this email. Your existing password and sessions remain unchanged.
              </p>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""
    return text_body, html_body


def _build_redacted_reset_log_body(
    *,
    full_name: str,
    email: str,
    expire_minutes: int,
    expires_at: datetime,
) -> str:
    expires_str = invitation_service._as_utc(expires_at).strftime("%Y-%m-%d %H:%M UTC")
    return (
        f"Password reset email for {full_name} ({email}). "
        f"Reset link: [REDACTED_RESET_LINK]. "
        f"Expires in {_format_expiry_phrase(expire_minutes)} ({expires_str})."
    )


def _audit(
    db: Session,
    actor_user_id: Optional[int],
    action: str,
    entity_id: int | str,
    after: Optional[dict] = None,
) -> None:
    db.add(
        AuditLog(
            actor_user_id=actor_user_id,
            action=action,
            entity_type="password_reset_tokens",
            entity_id=str(entity_id),
            before=None,
            after=after,
        )
    )


def revoke_open_reset_tokens(
    db: Session,
    user_id: int,
    *,
    now: Optional[datetime] = None,
    exclude_token_id: Optional[int] = None,
) -> int:
    """Revoke all unused, unrevoked password reset tokens for the user."""
    ts = now or invitation_service._utcnow()
    stmt = (
        update(PasswordResetToken)
        .where(
            PasswordResetToken.user_id == user_id,
            PasswordResetToken.used_at.is_(None),
            PasswordResetToken.revoked_at.is_(None),
        )
        .values(revoked_at=ts)
    )
    if exclude_token_id is not None:
        stmt = stmt.where(PasswordResetToken.id != exclude_token_id)
    res = db.execute(stmt)
    return int(res.rowcount or 0)


def _within_user_cooldown(db: Session, user_id: int, now: datetime) -> bool:
    cooldown = get_reset_cooldown_seconds()
    if cooldown <= 0:
        return False
    cutoff = now - timedelta(seconds=cooldown)
    latest = (
        db.execute(
            select(PasswordResetToken)
            .where(PasswordResetToken.user_id == user_id)
            .order_by(PasswordResetToken.created_at.desc(), PasswordResetToken.id.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )
    if latest is None or latest.created_at is None:
        return False
    return invitation_service._as_utc(latest.created_at) >= cutoff


def request_password_reset(
    db: Session,
    *,
    email: str,
    client_key: str = "unknown",
    smtp_sender: Optional[Callable[..., None]] = None,
) -> str:
    """Handle password reset request with strict non-enumeration guarantees.

    Always returns GENERIC_RESET_REQUEST_MESSAGE for unknown emails, inactive accounts,
    uninvited/placeholder-password accounts, IP rate limits, cooldown hits, and SMTP failures.
    """
    if is_ip_throttled(client_key, "password_reset_request"):
        return GENERIC_RESET_REQUEST_MESSAGE

    normalized = normalize_email(email)
    candidate = (
        db.execute(select(User).where(func.lower(User.email) == normalized))
        .scalars()
        .first()
    )
    if candidate is None or not candidate.is_active or not invitation_service.is_password_set(candidate):
        return GENERIC_RESET_REQUEST_MESSAGE

    now = invitation_service._utcnow()
    with invitation_service._user_tx_lock(candidate.id):
        user = invitation_service._lock_user(db, candidate.id)
        if user is None or not user.is_active or not invitation_service.is_password_set(user):
            return GENERIC_RESET_REQUEST_MESSAGE

        if _within_user_cooldown(db, user.id, now):
            return GENERIC_RESET_REQUEST_MESSAGE

        revoke_open_reset_tokens(db, user.id, now=now)

        expire_minutes = get_reset_expire_minutes()
        expires_at = now + timedelta(minutes=expire_minutes)
        raw_token = invitation_service.generate_invitation_token()
        token_hash = invitation_service.hash_invitation_token(raw_token)

        reset_row = PasswordResetToken(
            user_id=user.id,
            token_hash=token_hash,
            expires_at=expires_at,
        )
        db.add(reset_row)
        db.flush()

        reset_id = reset_row.id
        user_id = user.id
        user_email = user.email
        user_full_name = user.full_name

        _audit(
            db,
            None,
            "PASSWORD_RESET_REQUESTED",
            user_id,
            {
                "user_id": user_id,
                "reset_token_id": reset_id,
                "event_type": "PASSWORD_RESET_REQUESTED",
                "expires_at": expires_at.isoformat(),
                "timestamp": now.isoformat(),
            },
        )
        db.commit()

    config = invitation_service.get_smtp_config()
    reset_url = build_password_reset_url(config.frontend_base_url, raw_token)
    text_body, html_body = render_password_reset_email(
        full_name=user_full_name,
        email=user_email,
        reset_url=reset_url,
        expire_minutes=expire_minutes,
        expires_at=expires_at,
    )
    delivery_status, safe_error = invitation_service.deliver_email_via_smtp(
        config=config,
        to_email=user_email,
        subject=RESET_SUBJECT,
        text_body=text_body,
        html_body=html_body,
        secrets_to_redact=(raw_token, reset_url),
        context_label="Password reset",
        smtp_sender=smtp_sender,
    )

    if delivery_status == "failed":
        persisted = db.get(PasswordResetToken, reset_id)
        if persisted is not None and persisted.revoked_at is None:
            persisted.revoked_at = invitation_service._utcnow()

    log = EmailLog(
        event_code=RESET_EVENT_CODE,
        proposal_id=None,
        recipient_role=None,
        recipient_name=user_full_name,
        recipient_email=user_email,
        cc_email=None,
        subject=RESET_SUBJECT,
        body=_build_redacted_reset_log_body(
            full_name=user_full_name,
            email=user_email,
            expire_minutes=expire_minutes,
            expires_at=expires_at,
        ),
        status=delivery_status,
        error=safe_error,
        is_test=False,
    )
    db.add(log)
    db.commit()
    return GENERIC_RESET_REQUEST_MESSAGE


def verify_password_reset_token(db: Session, raw_token: str) -> dict[str, object]:
    """Validate a password reset token without revealing user details."""
    token = (raw_token or "").strip()
    if not token:
        raise InvalidPasswordResetError(GENERIC_RESET_TOKEN_ERROR)

    token_hash = invitation_service.hash_invitation_token(token)
    reset_row = (
        db.execute(select(PasswordResetToken).where(PasswordResetToken.token_hash == token_hash))
        .scalars()
        .first()
    )
    if reset_row is None:
        raise InvalidPasswordResetError(GENERIC_RESET_TOKEN_ERROR)

    now = invitation_service._utcnow()
    if (
        reset_row.used_at is not None
        or reset_row.revoked_at is not None
        or invitation_service._as_utc(reset_row.expires_at) <= now
    ):
        raise InvalidPasswordResetError(GENERIC_RESET_TOKEN_ERROR)

    user = db.get(User, reset_row.user_id)
    if user is None or not user.is_active or not invitation_service.is_password_set(user):
        raise InvalidPasswordResetError(GENERIC_RESET_TOKEN_ERROR)

    return {"valid": True, "message": "Password reset link is valid."}


def confirm_password_reset(db: Session, raw_token: str, password: str) -> None:
    """Validate token and password, consume token atomically, update password, and bump token_version."""
    token = (raw_token or "").strip()
    if not token:
        raise InvalidPasswordResetError(GENERIC_RESET_TOKEN_ERROR)

    invitation_service.validate_password_policy(password)
    token_hash = invitation_service.hash_invitation_token(token)

    try:
        reset_row = (
            db.execute(
                select(PasswordResetToken)
                .where(PasswordResetToken.token_hash == token_hash)
                .with_for_update()
            )
            .scalars()
            .first()
        )
        if reset_row is None:
            raise InvalidPasswordResetError(GENERIC_RESET_TOKEN_ERROR)

        user = invitation_service._lock_user(db, reset_row.user_id)
        now = invitation_service._utcnow()
        if (
            user is None
            or not user.is_active
            or not invitation_service.is_password_set(user)
            or reset_row.used_at is not None
            or reset_row.revoked_at is not None
            or invitation_service._as_utc(reset_row.expires_at) <= now
        ):
            raise InvalidPasswordResetError(GENERIC_RESET_TOKEN_ERROR)

        invitation_service.validate_password_policy(password, user.email)
        hashed = hash_password(password)

        claim = db.execute(
            update(PasswordResetToken)
            .where(
                PasswordResetToken.id == reset_row.id,
                PasswordResetToken.used_at.is_(None),
                PasswordResetToken.revoked_at.is_(None),
            )
            .values(used_at=now)
        )
        if (claim.rowcount or 0) != 1:
            raise InvalidPasswordResetError(GENERIC_RESET_TOKEN_ERROR)

        user.password_hash = hashed
        user.token_version = (user.token_version or 1) + 1
        revoke_open_reset_tokens(
            db,
            user.id,
            now=now,
            exclude_token_id=reset_row.id,
        )
        _audit(
            db,
            user.id,
            "PASSWORD_RESET_COMPLETED",
            user.id,
            {
                "user_id": user.id,
                "reset_token_id": reset_row.id,
                "event_type": "PASSWORD_RESET_COMPLETED",
                "timestamp": now.isoformat(),
            },
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
