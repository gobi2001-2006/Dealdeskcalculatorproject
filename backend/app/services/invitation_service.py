"""Secure email invitation and password-setup service.

Handles:
- Cryptographically random invitation tokens (secrets.token_urlsafe(32))
- SHA-256 hashing for database storage (raw tokens are never persisted or logged)
- Configurable expiration via INVITE_EXPIRE_HOURS (default 24 hours)
- Plain-text + escaped HTML email construction using FRONTEND_BASE_URL
- SMTP TLS delivery via smtplib with safe EmailLog recording (sent / failed / simulated)
- Single-use validation, automatic revocation, server-side password policy,
  PostgreSQL row-level locking on resend and acceptance, rate limiting, and audit logs.
"""

from __future__ import annotations

import hashlib
import html
import logging
import os
import secrets
import smtplib
import ssl
import threading
import time
from collections import OrderedDict, defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Callable, Optional

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models.admin import EmailLog
from app.models.governance import AuditLog, Role, User, UserRole
from app.models.invitation import UserInvitation
from app.services.authentication import hash_password, normalize_email

logger = logging.getLogger(__name__)

NO_LOGIN_PASSWORD = "!ADMIN-CREATED-NO-LOGIN"
INVITATION_EVENT_CODE = "user_invitation"
INVITATION_SUBJECT = "Welcome to Adrenalin Deal Desk – Set Up Your Account"
GENERIC_INVITATION_ERROR = (
    "This invitation link is invalid or has expired. "
    "Please contact your administrator and request a new invitation."
)

MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_BYTES = 72
RESEND_COOLDOWN_SECONDS = 60
PUBLIC_RATE_LIMIT_MAX_ATTEMPTS = 20
PUBLIC_RATE_LIMIT_WINDOW_SECONDS = 60


class InvitationError(Exception):
    """Base domain error for invitations (400)."""


class InvalidInvitationError(InvitationError):
    """Invalid, expired, used, revoked, or inactive-user invitation (400)."""


class PasswordPolicyError(InvitationError):
    """Password fails server-side complexity/policy rules (400)."""


class InvitationStateError(InvitationError):
    """User cannot be invited due to account state (409)."""


class InvitationNotFoundError(InvitationError):
    """Target user not found (404)."""


class InvitationRateLimitError(InvitationError):
    """Rate limit exceeded (429)."""


class _SlidingWindowLimiter:
    """Thread-safe bounded in-memory sliding-window rate limiter."""

    def __init__(self, max_keys: int = 4096) -> None:
        self._lock = threading.Lock()
        self._max_keys = max_keys
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()

    def check_and_record(self, key: str, max_attempts: int, window_seconds: int) -> bool:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            bucket = self._hits.get(key)
            if bucket is None:
                if len(self._hits) >= self._max_keys:
                    stale = [
                        k for k, dq in self._hits.items()
                        if not dq or dq[-1] <= cutoff
                    ]
                    for k in stale:
                        del self._hits[k]
                    while len(self._hits) >= self._max_keys:
                        self._hits.popitem(last=False)
                bucket = deque()
                self._hits[key] = bucket
            else:
                self._hits.move_to_end(key)
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= max_attempts:
                return False
            bucket.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


_public_rate_limiter = _SlidingWindowLimiter()
_user_locks_guard = threading.Lock()
_user_locks: OrderedDict[int, threading.Lock] = OrderedDict()
_MAX_USER_LOCKS = 4096


def _user_tx_lock(user_id: int) -> threading.Lock:
    with _user_locks_guard:
        lock = _user_locks.get(user_id)
        if lock is not None:
            _user_locks.move_to_end(user_id)
            return lock
        if len(_user_locks) >= _MAX_USER_LOCKS:
            for uid in list(_user_locks):
                candidate = _user_locks[uid]
                if not candidate.locked():
                    del _user_locks[uid]
                    if len(_user_locks) < _MAX_USER_LOCKS:
                        break
        lock = threading.Lock()
        _user_locks[user_id] = lock
        return lock


def reset_rate_limits() -> None:
    """Reset in-memory public rate limits (intended for automated tests)."""
    _public_rate_limiter.reset()


def check_public_rate_limit(client_key: str, action: str) -> None:
    """Enforce basic sliding-window rate limiting on public invitation endpoints."""
    key = f"{action}:{client_key or 'unknown'}"
    allowed = _public_rate_limiter.check_and_record(
        key,
        max_attempts=PUBLIC_RATE_LIMIT_MAX_ATTEMPTS,
        window_seconds=PUBLIC_RATE_LIMIT_WINDOW_SECONDS,
    )
    if not allowed:
        raise InvitationRateLimitError("Too many requests. Please wait a moment and try again.")


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    username: str
    password: str
    from_email: str
    frontend_base_url: str

    @property
    def is_smtp_configured(self) -> bool:
        return bool(
            self.host
            and self.port > 0
            and self.username
            and self.password
            and self.from_email
        )


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def get_invite_expire_hours() -> int:
    raw = (os.getenv("INVITE_EXPIRE_HOURS", "24") or "24").strip()
    try:
        hours = int(raw)
    except ValueError:
        return 24
    return hours if hours > 0 else 24


def get_smtp_config() -> SmtpConfig:
    host = (os.getenv("SMTP_HOST", "") or "").strip()
    port_raw = (os.getenv("SMTP_PORT", "") or "").strip()
    try:
        port = int(port_raw) if port_raw else 0
    except ValueError:
        port = -1
    username = (os.getenv("SMTP_USERNAME", "") or "").strip()
    password = os.getenv("SMTP_PASSWORD", "") or ""
    from_email = (os.getenv("SMTP_FROM", "") or "").strip()
    frontend_base_url = (os.getenv("FRONTEND_BASE_URL", "") or "").strip().rstrip("/")
    return SmtpConfig(
        host=host,
        port=port,
        username=username,
        password=password,
        from_email=from_email,
        frontend_base_url=frontend_base_url,
    )


def generate_invitation_token() -> str:
    """Generate a cryptographically random URL-safe invitation token."""
    return secrets.token_urlsafe(32)


def hash_invitation_token(token: str) -> str:
    """Compute the SHA-256 hex digest of an invitation token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def is_password_set(user: User) -> bool:
    """Return True if the user has a usable password hash set (not a '!' no-login sentinel)."""
    if not user.password_hash:
        return False
    stripped = user.password_hash.strip()
    return bool(stripped) and stripped != NO_LOGIN_PASSWORD and not stripped.startswith("!")


def validate_password_policy(password: str, email: Optional[str] = None) -> None:
    """Enforce server-side password rules regardless of client validation."""
    if not isinstance(password, str) or not password or not password.strip():
        raise PasswordPolicyError("Password cannot be blank.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters long.")
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise PasswordPolicyError(f"Password must not exceed {MAX_PASSWORD_BYTES} UTF-8 bytes.")
    if email:
        try:
            normalized_email = normalize_email(email)
        except ValueError:
            normalized_email = email.strip().lower()
        if password.strip().lower() == normalized_email:
            raise PasswordPolicyError("Password cannot be the same as your email address.")


def _redact_secrets(text: str, *secrets_to_strip: str) -> str:
    """Strip any secret token, URL, or credential from error/log text (longest first)."""
    sanitized = text or ""
    for secret in sorted((s for s in secrets_to_strip if s), key=len, reverse=True):
        sanitized = sanitized.replace(secret, "[REDACTED]")
    return sanitized


def _primary_role_display(db: Session, user: User) -> tuple[Optional[str], str]:
    stmt = (
        select(Role.code, Role.name)
        .join(UserRole, UserRole.role_id == Role.id)
        .where(UserRole.user_id == user.id)
        .order_by(Role.id)
    )
    row = db.execute(stmt).first()
    if row is None:
        return None, "Team Member"
    return row[0], row[1]


def build_invitation_url(frontend_base_url: str, raw_token: str) -> str:
    """Build the invitation URL exclusively from FRONTEND_BASE_URL using a URL fragment."""
    base = (frontend_base_url or "").strip().rstrip("/")
    return f"{base}/set-password#token={raw_token}"


def render_invitation_email(
    *,
    full_name: str,
    email: str,
    role_label: str,
    invitation_url: str,
    expire_hours: int,
    expires_at: datetime,
) -> tuple[str, str]:
    """Return (plain_text_body, html_body) for the invitation email."""
    expires_str = _as_utc(expires_at).strftime("%Y-%m-%d %H:%M UTC")
    expiry_phrase = f"{expire_hours} hour{'s' if expire_hours != 1 else ''}"

    text_body = (
        f"Hi {full_name},\n\n"
        f"Welcome to Adrenalin Deal Desk. An administrator has created an account for you.\n\n"
        f"Account details:\n"
        f"- Name: {full_name}\n"
        f"- Email: {email}\n"
        f"- Assigned Role: {role_label}\n\n"
        f"Please set up your password using the link below:\n"
        f"{invitation_url}\n\n"
        f"This invitation link is single-use and expires in {expiry_phrase} ({expires_str}).\n\n"
        f"If you were not expecting this invitation, please ignore this email or contact your Deal Desk administrator.\n\n"
        f"— Adrenalin Deal Desk"
    )

    esc_name = html.escape(full_name, quote=True)
    esc_email = html.escape(email, quote=True)
    esc_role = html.escape(role_label, quote=True)
    esc_url = html.escape(invitation_url, quote=True)
    esc_expiry_phrase = html.escape(expiry_phrase, quote=True)
    esc_expires_str = html.escape(expires_str, quote=True)

    html_body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(INVITATION_SUBJECT, quote=True)}</title>
</head>
<body style="margin:0;padding:0;background-color:#eff3f8;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#38385c;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#eff3f8;padding:24px 12px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:600px;background-color:#ffffff;border:1px solid #d9e2ec;border-radius:10px;overflow:hidden;">
          <tr>
            <td style="background-color:#2c6691;padding:22px 28px;color:#ffffff;">
              <div style="font-size:18px;font-weight:700;letter-spacing:0.2px;">Adrenalin Deal Desk</div>
              <div style="font-size:13px;color:#e6ecf4;margin-top:4px;">Account Invitation</div>
            </td>
          </tr>
          <tr>
            <td style="padding:28px;">
              <h1 style="margin:0 0 14px;font-size:20px;line-height:1.3;color:#1e293b;">Welcome to Adrenalin Deal Desk, {esc_name}</h1>
              <p style="margin:0 0 16px;font-size:15px;line-height:1.6;color:#38385c;">
                An administrator has created a Deal Desk account for you. To get started, please create your password using the button below.
              </p>
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#f6f9fc;border:1px solid #cae3f3;border-radius:8px;margin-bottom:22px;">
                <tr>
                  <td style="padding:14px 16px;font-size:14px;line-height:1.6;">
                    <div><strong>Name:</strong> {esc_name}</div>
                    <div><strong>Registered Email:</strong> {esc_email}</div>
                    <div><strong>Assigned Role:</strong> {esc_role}</div>
                  </td>
                </tr>
              </table>
              <table role="presentation" cellspacing="0" cellpadding="0" border="0" style="margin:0 0 22px;">
                <tr>
                  <td align="center" style="border-radius:999px;background-color:#2c6691;">
                    <a href="{esc_url}" target="_blank" rel="noopener noreferrer"
                       style="display:inline-block;padding:13px 26px;font-size:14px;font-weight:700;color:#ffffff;text-decoration:none;border-radius:999px;">
                      Set Up Password
                    </a>
                  </td>
                </tr>
              </table>
              <p style="margin:0 0 12px;font-size:13px;line-height:1.5;color:#52606d;">
                This invitation link is single-use and expires in <strong>{esc_expiry_phrase}</strong> ({esc_expires_str}).
              </p>
              <p style="margin:0 0 14px;font-size:13px;line-height:1.5;color:#52606d;word-break:break-all;">
                If the button above does not work, copy and paste this link into your browser:<br />
                <a href="{esc_url}" style="color:#2c6691;">{esc_url}</a>
              </p>
              <hr style="border:0;border-top:1px solid #e2e8f0;margin:20px 0;" />
              <p style="margin:0;font-size:12.5px;line-height:1.5;color:#74748d;">
                If you were not expecting this invitation, you can safely ignore this email or contact your Deal Desk administrator for assistance.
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


def _build_redacted_log_body(
    *,
    full_name: str,
    email: str,
    role_label: str,
    expire_hours: int,
    expires_at: datetime,
) -> str:
    """Build a safe EmailLog body that never contains the raw token or full invitation URL."""
    expires_str = _as_utc(expires_at).strftime("%Y-%m-%d %H:%M UTC")
    return (
        f"Invitation email for {full_name} ({email}), role: {role_label}. "
        f"Set Up Password link: [REDACTED_INVITATION_LINK]. "
        f"Expires in {expire_hours} hour(s) ({expires_str})."
    )


def _send_smtp_tls(
    *,
    config: SmtpConfig,
    to_email: str,
    subject: str,
    text_body: str,
    html_body: str,
) -> None:
    """Send an email over SMTP with TLS using Python's smtplib."""
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = config.from_email
    msg["To"] = to_email
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    context = ssl.create_default_context()
    if config.port == 465:
        with smtplib.SMTP_SSL(config.host, config.port, timeout=15, context=context) as server:
            server.ehlo()
            server.login(config.username, config.password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(config.host, config.port, timeout=15) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(config.username, config.password)
            server.send_message(msg)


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
            entity_type="user_invitations",
            entity_id=str(entity_id),
            before=None,
            after=after,
        )
    )


def _lock_user(db: Session, user_id: int) -> Optional[User]:
    return db.execute(select(User).where(User.id == user_id).with_for_update()).scalars().first()


def revoke_open_invitations(
    db: Session,
    user_id: int,
    *,
    now: Optional[datetime] = None,
    exclude_invitation_id: Optional[int] = None,
) -> int:
    """Revoke all unused, unrevoked invitations for the user."""
    ts = now or _utcnow()
    stmt = (
        update(UserInvitation)
        .where(
            UserInvitation.user_id == user_id,
            UserInvitation.used_at.is_(None),
            UserInvitation.revoked_at.is_(None),
        )
        .values(revoked_at=ts)
    )
    if exclude_invitation_id is not None:
        stmt = stmt.where(UserInvitation.id != exclude_invitation_id)
    res = db.execute(stmt)
    return int(res.rowcount or 0)


def _enforce_resend_rate_limit(db: Session, user_id: int, now: datetime) -> None:
    cutoff = now - timedelta(seconds=RESEND_COOLDOWN_SECONDS)
    recent = (
        db.execute(
            select(AuditLog)
            .where(
                AuditLog.action == "INVITATION_RESENT",
                AuditLog.entity_type == "user_invitations",
                AuditLog.entity_id == str(user_id),
            )
            .order_by(AuditLog.id.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )
    if recent is not None and recent.occurred_at is not None and _as_utc(recent.occurred_at) >= cutoff:
        raise InvitationRateLimitError(
            "An invitation was already resent for this user within the last minute. Please wait before resending."
        )


def compute_account_invitation_status(
    user: User,
    invitations: list[UserInvitation],
    now: Optional[datetime] = None,
) -> str:
    """Derive account invitation_status: Active | Invited | Expired | Not Invited."""
    if is_password_set(user):
        return "Active"
    current = now or _utcnow()
    ordered = sorted(
        invitations,
        key=lambda inv: (_as_utc(inv.created_at) if inv.created_at else current, inv.id or 0),
        reverse=True,
    )
    for inv in ordered:
        if inv.used_at is None and inv.revoked_at is None:
            if _as_utc(inv.expires_at) > current:
                return "Invited"
            return "Expired"
    return "Not Invited"


def account_invitation_statuses_for_users(
    db: Session,
    users: list[User],
) -> dict[int, tuple[bool, str]]:
    """Return {user_id: (password_set, invitation_status)} in one batched query."""
    if not users:
        return {}
    user_ids = [u.id for u in users]
    rows = (
        db.execute(
            select(UserInvitation)
            .where(UserInvitation.user_id.in_(user_ids))
            .order_by(UserInvitation.created_at.desc(), UserInvitation.id.desc())
        )
        .scalars()
        .all()
    )
    by_user: dict[int, list[UserInvitation]] = defaultdict(list)
    for inv in rows:
        by_user[inv.user_id].append(inv)
    now = _utcnow()
    return {
        u.id: (
            is_password_set(u),
            compute_account_invitation_status(u, by_user.get(u.id, []), now=now),
        )
        for u in users
    }


def deliver_email_via_smtp(
    *,
    config: SmtpConfig,
    to_email: str,
    subject: str,
    text_body: str,
    html_body: str,
    secrets_to_redact: tuple[str, ...] = (),
    context_label: str = "Email",
    smtp_sender: Optional[Callable[..., None]] = None,
) -> tuple[str, Optional[str]]:
    """Shared SMTP TLS delivery helper returning (delivery_status, sanitized_error)."""
    if not config.is_smtp_configured and smtp_sender is None:
        return (
            "simulated",
            f"SMTP settings are not configured; {context_label.lower()} email was simulated (no email was sent).",
        )

    if not config.frontend_base_url or not config.frontend_base_url.lower().startswith(("http://", "https://")):
        return (
            "failed",
            f"FRONTEND_BASE_URL must be configured with http:// or https:// to send {context_label.lower()} emails.",
        )

    try:
        if smtp_sender is not None:
            smtp_sender(
                config=config,
                to_email=to_email,
                subject=subject,
                text_body=text_body,
                html_body=html_body,
            )
        else:
            _send_smtp_tls(
                config=config,
                to_email=to_email,
                subject=subject,
                text_body=text_body,
                html_body=html_body,
            )
        return "sent", None
    except Exception as exc:
        safe_err = _redact_secrets(
            str(exc) or exc.__class__.__name__,
            *secrets_to_redact,
            config.password,
        )
        logger.warning("%s SMTP delivery failed for user email %s: %s", context_label, to_email, safe_err)
        return "failed", f"Email delivery failed: {safe_err}"


def _deliver_invitation_email(
    *,
    config: SmtpConfig,
    to_email: str,
    full_name: str,
    role_label: str,
    raw_token: str,
    expire_hours: int,
    expires_at: datetime,
    smtp_sender: Optional[Callable[..., None]] = None,
) -> tuple[str, Optional[str]]:
    """Deliver invitation email via SMTP TLS or return simulated/failed status.

    Returns (delivery_status, sanitized_error).
    """
    if not config.is_smtp_configured and smtp_sender is None:
        return (
            "simulated",
            "SMTP settings are not configured; invitation email was simulated (no email was sent).",
        )

    if not config.frontend_base_url or not config.frontend_base_url.lower().startswith(("http://", "https://")):
        return (
            "failed",
            "FRONTEND_BASE_URL must be configured with http:// or https:// to send invitation emails.",
        )

    invitation_url = build_invitation_url(config.frontend_base_url, raw_token)
    text_body, html_body = render_invitation_email(
        full_name=full_name,
        email=to_email,
        role_label=role_label,
        invitation_url=invitation_url,
        expire_hours=expire_hours,
        expires_at=expires_at,
    )
    return deliver_email_via_smtp(
        config=config,
        to_email=to_email,
        subject=INVITATION_SUBJECT,
        text_body=text_body,
        html_body=html_body,
        secrets_to_redact=(raw_token, invitation_url),
        context_label="Invitation",
        smtp_sender=smtp_sender,
    )


def create_and_send_invitation(
    db: Session,
    *,
    user_id: int,
    actor_id: Optional[int],
    is_resend: bool = False,
    smtp_sender: Optional[Callable[..., None]] = None,
) -> str:
    """Create a new single-use invitation for an eligible user, send email, and log delivery.

    Returns delivery status: 'sent', 'failed', 'simulated', or 'not_sent'.
    Never raises on SMTP failure; failed deliveries revoke the unsent token and record EmailLog(status='failed').
    """
    now = _utcnow()
    with _user_tx_lock(user_id):
        user = _lock_user(db, user_id)
        if user is None:
            raise InvitationNotFoundError("User not found.")
        if not user.is_active:
            if is_resend:
                raise InvitationStateError("Cannot invite an inactive user.")
            return "not_sent"
        if is_password_set(user):
            if is_resend:
                raise InvitationStateError("This user has already set a password.")
            return "not_sent"

        if is_resend:
            _enforce_resend_rate_limit(db, user.id, now)

        revoke_open_invitations(db, user.id, now=now)

        expire_hours = get_invite_expire_hours()
        expires_at = now + timedelta(hours=expire_hours)
        raw_token = generate_invitation_token()
        token_hash = hash_invitation_token(raw_token)

        invitation = UserInvitation(
            user_id=user.id,
            token_hash=token_hash,
            expires_at=expires_at,
            created_by=actor_id,
        )
        db.add(invitation)
        db.flush()

        role_code, role_label = _primary_role_display(db, user)
        user_email = user.email
        user_full_name = user.full_name
        invitation_id = invitation.id
        audit_action = "INVITATION_RESENT" if is_resend else "INVITATION_CREATED"
        _audit(
            db,
            actor_id,
            audit_action,
            user.id,
            {
                "user_id": user.id,
                "invitation_id": invitation_id,
                "event_type": audit_action,
                "expires_at": expires_at.isoformat(),
                "timestamp": now.isoformat(),
            },
        )
        db.commit()

    config = get_smtp_config()
    delivery_status, safe_error = _deliver_invitation_email(
        config=config,
        to_email=user_email,
        full_name=user_full_name,
        role_label=role_label,
        raw_token=raw_token,
        expire_hours=expire_hours,
        expires_at=expires_at,
        smtp_sender=smtp_sender,
    )

    if delivery_status == "failed":
        invitation_row = db.get(UserInvitation, invitation_id)
        if invitation_row is not None and invitation_row.revoked_at is None:
            invitation_row.revoked_at = _utcnow()

    log = EmailLog(
        event_code=INVITATION_EVENT_CODE,
        proposal_id=None,
        recipient_role=role_code,
        recipient_name=user_full_name,
        recipient_email=user_email,
        cc_email=None,
        subject=INVITATION_SUBJECT,
        body=_build_redacted_log_body(
            full_name=user_full_name,
            email=user_email,
            role_label=role_label,
            expire_hours=expire_hours,
            expires_at=expires_at,
        ),
        status=delivery_status,
        error=safe_error,
        is_test=False,
    )
    db.add(log)
    db.commit()
    return delivery_status


def verify_invitation_token(db: Session, raw_token: str) -> dict[str, str]:
    """Validate an invitation token and return only safe display identity (full_name, email)."""
    token = (raw_token or "").strip()
    if not token:
        raise InvalidInvitationError(GENERIC_INVITATION_ERROR)

    token_hash = hash_invitation_token(token)
    inv = (
        db.execute(select(UserInvitation).where(UserInvitation.token_hash == token_hash))
        .scalars()
        .first()
    )
    if inv is None:
        raise InvalidInvitationError(GENERIC_INVITATION_ERROR)

    now = _utcnow()
    if inv.used_at is not None or inv.revoked_at is not None or _as_utc(inv.expires_at) <= now:
        raise InvalidInvitationError(GENERIC_INVITATION_ERROR)

    user = db.get(User, inv.user_id)
    if user is None or not user.is_active:
        raise InvalidInvitationError(GENERIC_INVITATION_ERROR)

    return {"full_name": user.full_name, "email": user.email}


def accept_invitation_token(db: Session, raw_token: str, password: str) -> User:
    """Validate token and password, lock rows, set bcrypt password hash, and consume token."""
    token = (raw_token or "").strip()
    if not token:
        raise InvalidInvitationError(GENERIC_INVITATION_ERROR)

    validate_password_policy(password)
    token_hash = hash_invitation_token(token)

    try:
        inv = (
            db.execute(
                select(UserInvitation)
                .where(UserInvitation.token_hash == token_hash)
                .with_for_update()
            )
            .scalars()
            .first()
        )
        if inv is None:
            raise InvalidInvitationError(GENERIC_INVITATION_ERROR)

        user = _lock_user(db, inv.user_id)
        now = _utcnow()
        if (
            user is None
            or not user.is_active
            or inv.used_at is not None
            or inv.revoked_at is not None
            or _as_utc(inv.expires_at) <= now
        ):
            raise InvalidInvitationError(GENERIC_INVITATION_ERROR)

        validate_password_policy(password, user.email)
        hashed = hash_password(password)

        claim = db.execute(
            update(UserInvitation)
            .where(
                UserInvitation.id == inv.id,
                UserInvitation.used_at.is_(None),
                UserInvitation.revoked_at.is_(None),
            )
            .values(used_at=now)
        )
        if (claim.rowcount or 0) != 1:
            raise InvalidInvitationError(GENERIC_INVITATION_ERROR)

        user.password_hash = hashed
        user.token_version = (user.token_version or 1) + 1
        revoke_open_invitations(
            db,
            user.id,
            now=now,
            exclude_invitation_id=inv.id,
        )
        _audit(
            db,
            user.id,
            "INVITATION_ACCEPTED",
            user.id,
            {
                "user_id": user.id,
                "invitation_id": inv.id,
                "event_type": "INVITATION_ACCEPTED",
                "timestamp": now.isoformat(),
            },
        )
        db.commit()
        db.refresh(user)
        return user
    except Exception:
        db.rollback()
        raise
