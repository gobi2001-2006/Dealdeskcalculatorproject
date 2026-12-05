"""Comprehensive backend unit and API tests for Forgot Password / Reset Password (SQLite)."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.admin import EmailLog, RolePermission
from app.models.governance import AuditLog, Role, User, UserRole
from app.models.password_reset import PasswordResetToken
from app.services import invitation_service, password_reset_service
from app.services.authentication import decode_access_token, hash_password

EXISTING_PASS = "Existing-Sales-2026!"
NEW_PASS = "Updated-Reset-Pass-2026!"


@pytest.fixture(autouse=True)
def _clear_rate_limits():
    invitation_service.reset_rate_limits()
    password_reset_service.reset_rate_limits()
    yield
    invitation_service.reset_rate_limits()
    password_reset_service.reset_rate_limits()


@pytest.fixture
def reset_env(monkeypatch):
    monkeypatch.delenv("DEALDESK_DEMO_LOGIN", raising=False)
    monkeypatch.delenv("DEALDESK_ALLOW_USER_ID_HEADER", raising=False)
    for key in ("SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "SMTP_PASSWORD", "SMTP_FROM"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("FRONTEND_BASE_URL", "https://dealdesk.example.test")
    monkeypatch.setenv("PASSWORD_RESET_EXPIRE_MINUTES", "30")
    monkeypatch.setenv("PASSWORD_RESET_COOLDOWN_SECONDS", "60")

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    with Session() as db:
        role = Role(id=1, code="sales_lead", name="Sales")
        db.add(role)
        db.flush()

        users = {
            "active": User(
                id=1,
                email="alice.active@example.test",
                full_name="Alice Active",
                password_hash=hash_password(EXISTING_PASS),
                is_active=True,
            ),
            "inactive": User(
                id=2,
                email="ian.inactive@example.test",
                full_name="Ian Inactive",
                password_hash=hash_password(EXISTING_PASS),
                is_active=False,
            ),
            "nologin": User(
                id=3,
                email="new.invited@example.test",
                full_name="New Uninvited",
                password_hash=invitation_service.NO_LOGIN_PASSWORD,
                is_active=True,
            ),
        }
        db.add_all(users.values())
        db.flush()
        db.add(UserRole(user_id=1, role_id=1))
        db.add(RolePermission(role_id=1, permission_code="proposal.view"))
        db.commit()

    def override_get_db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        yield SimpleNamespace(client=TestClient(app), Session=Session, engine=engine)
    finally:
        app.dependency_overrides.pop(get_db, None)
        engine.dispose()


def _enable_smtp(monkeypatch) -> list[dict]:
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USERNAME", "mailer@example.test")
    monkeypatch.setenv("SMTP_PASSWORD", "super-secret-smtp-password")
    monkeypatch.setenv("SMTP_FROM", "dealdesk@example.test")
    monkeypatch.setenv("FRONTEND_BASE_URL", "https://dealdesk.example.test")

    sent: list[dict] = []
    monkeypatch.setattr(invitation_service, "_send_smtp_tls", lambda **kw: sent.append(kw))
    return sent


def _extract_reset_token(text_body: str) -> str:
    assert "/reset-password#token=" in text_body
    return text_body.split("/reset-password#token=", 1)[1].splitlines()[0].strip()


def _login(client: TestClient, email: str, password: str):
    return client.post("/api/auth/login", json={"email": email, "password": password, "remember_me": False})


def test_request_returns_generic_response_and_protects_non_eligible_accounts(reset_env, monkeypatch):
    sent = _enable_smtp(monkeypatch)
    expected_msg = password_reset_service.GENERIC_RESET_REQUEST_MESSAGE

    # Unknown, inactive, and placeholder-password accounts must get the exact same 200 generic message
    for email in (
        "unknown.person@example.test",
        "ian.inactive@example.test",
        "new.invited@example.test",
    ):
        res = reset_env.client.post("/api/auth/password-reset/request", json={"email": email})
        assert res.status_code == 200
        assert res.json() == {"message": expected_msg}

    assert len(sent) == 0
    with reset_env.Session() as db:
        assert db.execute(select(PasswordResetToken)).scalars().all() == []
        assert db.execute(select(EmailLog)).scalars().all() == []

    # Eligible active user with uppercase/whitespace email succeeds and stores ONLY SHA-256 hash
    res_ok = reset_env.client.post(
        "/api/auth/password-reset/request",
        json={"email": "  ALICE.ACTIVE@Example.TEST  "},
    )
    assert res_ok.status_code == 200
    assert res_ok.json() == {"message": expected_msg}
    assert len(sent) == 1

    mail = sent[0]
    assert mail["to_email"] == "alice.active@example.test"
    assert "https://dealdesk.example.test/reset-password#token=" in mail["text_body"]
    assert "https://dealdesk.example.test/reset-password#token=" in mail["html_body"]
    raw_token = _extract_reset_token(mail["text_body"])
    expected_hash = invitation_service.hash_invitation_token(raw_token)

    with reset_env.Session() as db:
        rows = db.execute(select(PasswordResetToken)).scalars().all()
        assert len(rows) == 1
        assert rows[0].token_hash == expected_hash
        assert rows[0].token_hash != raw_token
        assert rows[0].used_at is None
        assert rows[0].revoked_at is None

        # Verify TTL (~30 minutes)
        delta_s = (
            invitation_service._as_utc(rows[0].expires_at)
            - invitation_service._as_utc(rows[0].created_at)
        ).total_seconds()
        assert 29 * 60 <= delta_s <= 31 * 60

        logs = db.execute(select(EmailLog).where(EmailLog.event_code == "password_reset")).scalars().all()
        assert len(logs) == 1
        assert logs[0].status == "sent"
        assert raw_token not in logs[0].body
        assert "reset-password#token=" not in logs[0].body
        assert "[REDACTED_RESET_LINK]" in logs[0].body

        audits = db.execute(select(AuditLog).where(AuditLog.entity_type == "password_reset_tokens")).scalars().all()
        assert len(audits) == 1
        assert raw_token not in str(audits[0].after)


def test_request_cooldown_and_ip_rate_limiting_suppress_silently(reset_env, monkeypatch):
    sent = _enable_smtp(monkeypatch)
    expected_msg = password_reset_service.GENERIC_RESET_REQUEST_MESSAGE

    # 1. Per-account cooldown suppresses duplicate emails within cooldown window while returning 200
    r1 = reset_env.client.post("/api/auth/password-reset/request", json={"email": "alice.active@example.test"})
    r2 = reset_env.client.post("/api/auth/password-reset/request", json={"email": "alice.active@example.test"})
    assert r1.status_code == 200 and r1.json() == {"message": expected_msg}
    assert r2.status_code == 200 and r2.json() == {"message": expected_msg}
    assert len(sent) == 1

    # Bypass cooldown to test re-issuance revokes prior open tokens and IP rate limiting kicks in cleanly
    monkeypatch.setenv("PASSWORD_RESET_COOLDOWN_SECONDS", "0")
    # 2 attempts already recorded for this IP; use remaining budget then verify throttling
    remaining = password_reset_service.RESET_IP_MAX_ATTEMPTS - 2
    for _ in range(remaining):
        r = reset_env.client.post("/api/auth/password-reset/request", json={"email": "alice.active@example.test"})
        assert r.status_code == 200
        assert r.json() == {"message": expected_msg}

    sent_before_limit = len(sent)
    assert sent_before_limit == 1 + remaining

    # Next attempt from same IP exceeds IP throttle -> suppressed with same generic 200
    throttled = reset_env.client.post("/api/auth/password-reset/request", json={"email": "alice.active@example.test"})
    assert throttled.status_code == 200
    assert throttled.json() == {"message": expected_msg}
    assert len(sent) == sent_before_limit

    with reset_env.Session() as db:
        tokens = db.execute(
            select(PasswordResetToken).where(PasswordResetToken.user_id == 1).order_by(PasswordResetToken.id)
        ).scalars().all()
        assert len(tokens) == sent_before_limit
        assert all(t.revoked_at is not None for t in tokens[:-1])
        assert tokens[-1].revoked_at is None


def test_request_smtp_failure_revokes_token_and_redacts_secrets(reset_env, monkeypatch, caplog):
    _enable_smtp(monkeypatch)

    def broken_smtp(**kw):
        tok = _extract_reset_token(kw["text_body"])
        raise RuntimeError(f"SMTP rejected auth password=super-secret-smtp-password link=https://dealdesk.example.test/reset-password#token={tok}")

    monkeypatch.setattr(invitation_service, "_send_smtp_tls", broken_smtp)

    with caplog.at_level(logging.WARNING):
        res = reset_env.client.post("/api/auth/password-reset/request", json={"email": "alice.active@example.test"})

    # Public response remains generic and never reveals SMTP errors
    assert res.status_code == 200
    assert res.json() == {"message": password_reset_service.GENERIC_RESET_REQUEST_MESSAGE}

    with reset_env.Session() as db:
        rows = db.execute(select(PasswordResetToken)).scalars().all()
        assert len(rows) == 1
        assert rows[0].revoked_at is not None

        logs = db.execute(select(EmailLog).where(EmailLog.event_code == "password_reset")).scalars().all()
        assert len(logs) == 1
        assert logs[0].status == "failed"
        assert "super-secret-smtp-password" not in (logs[0].error or "")
        assert "reset-password#token=" not in (logs[0].error or "")
        assert "[REDACTED]" in (logs[0].error or "")

    assert "super-secret-smtp-password" not in caplog.text
    assert "reset-password#token=" not in caplog.text


def test_verify_validates_status_and_rejects_expired_used_revoked_inactive_and_placeholder(reset_env, monkeypatch):
    sent = _enable_smtp(monkeypatch)
    monkeypatch.setenv("PASSWORD_RESET_COOLDOWN_SECONDS", "0")

    # Request token 1
    assert reset_env.client.post("/api/auth/password-reset/request", json={"email": "alice.active@example.test"}).status_code == 200
    tok1 = _extract_reset_token(sent[-1]["text_body"])

    # Valid token returns generic response without email/user details
    v_ok = reset_env.client.post("/api/auth/password-reset/verify", json={"token": tok1})
    assert v_ok.status_code == 200
    assert v_ok.json() == {"valid": True, "message": "Password reset link is valid."}
    assert "alice" not in v_ok.text.lower()

    # Request token 2 -> automatically revokes token 1
    assert reset_env.client.post("/api/auth/password-reset/request", json={"email": "alice.active@example.test"}).status_code == 200
    tok2 = _extract_reset_token(sent[-1]["text_body"])
    assert reset_env.client.post("/api/auth/password-reset/verify", json={"token": tok1}).status_code == 400
    assert reset_env.client.post("/api/auth/password-reset/verify", json={"token": tok2}).status_code == 200

    # Invalid / empty tokens
    assert reset_env.client.post("/api/auth/password-reset/verify", json={"token": "not-a-valid-token"}).status_code == 400
    assert reset_env.client.post("/api/auth/password-reset/verify", json={"token": "   "}).status_code == 400

    # Expired token
    with reset_env.Session() as db:
        row2 = db.execute(
            select(PasswordResetToken).where(
                PasswordResetToken.token_hash == invitation_service.hash_invitation_token(tok2)
            )
        ).scalars().first()
        row2.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    assert reset_env.client.post("/api/auth/password-reset/verify", json={"token": tok2}).status_code == 400

    # Restore expiry, then mark used -> rejected
    with reset_env.Session() as db:
        row2 = db.execute(
            select(PasswordResetToken).where(
                PasswordResetToken.token_hash == invitation_service.hash_invitation_token(tok2)
            )
        ).scalars().first()
        row2.expires_at = datetime.now(timezone.utc) + timedelta(minutes=20)
        row2.used_at = datetime.now(timezone.utc)
        db.commit()
    assert reset_env.client.post("/api/auth/password-reset/verify", json={"token": tok2}).status_code == 400

    # Direct inactive / placeholder-password token records must also be rejected
    with reset_env.Session() as db:
        exp = datetime.now(timezone.utc) + timedelta(minutes=20)
        db.add(PasswordResetToken(user_id=2, token_hash=invitation_service.hash_invitation_token("tok-inactive-user"), expires_at=exp))
        db.add(PasswordResetToken(user_id=3, token_hash=invitation_service.hash_invitation_token("tok-placeholder-pw"), expires_at=exp))
        db.commit()
    assert reset_env.client.post("/api/auth/password-reset/verify", json={"token": "tok-inactive-user"}).status_code == 400
    assert reset_env.client.post("/api/auth/password-reset/verify", json={"token": "tok-placeholder-pw"}).status_code == 400


def test_confirm_resets_password_bumps_token_version_and_invalidates_prior_jwt(reset_env, monkeypatch):
    sent = _enable_smtp(monkeypatch)

    # Log in before reset and confirm access
    old_login = _login(reset_env.client, "alice.active@example.test", EXISTING_PASS)
    assert old_login.status_code == 200
    old_tok = old_login.json()["access_token"]
    assert decode_access_token(old_tok)["tv"] == 1
    assert reset_env.client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_tok}"}).status_code == 200

    # Request reset
    assert reset_env.client.post("/api/auth/password-reset/request", json={"email": "alice.active@example.test"}).status_code == 200
    raw_token = _extract_reset_token(sent[-1]["text_body"])

    # Password policy rejections must NOT consume token or increment token_version
    for bad_pw in ("short", "          ", "Alice.Active@Example.test", "A" * 73):
        bad = reset_env.client.post(
            "/api/auth/password-reset/confirm",
            json={"token": raw_token, "password": bad_pw},
        )
        assert bad.status_code == 400
    with reset_env.Session() as db:
        assert db.get(User, 1).token_version == 1

    # Valid confirmation
    confirm = reset_env.client.post(
        "/api/auth/password-reset/confirm",
        json={"token": raw_token, "password": NEW_PASS},
    )
    assert confirm.status_code == 200
    assert "access_token" not in confirm.json()
    assert confirm.json()["message"].startswith("Your password has been reset")

    with reset_env.Session() as db:
        user = db.get(User, 1)
        assert user.token_version == 2
        row = db.execute(
            select(PasswordResetToken).where(
                PasswordResetToken.token_hash == invitation_service.hash_invitation_token(raw_token)
            )
        ).scalars().first()
        assert row.used_at is not None

        completed_audits = db.execute(
            select(AuditLog).where(AuditLog.action == "PASSWORD_RESET_COMPLETED")
        ).scalars().all()
        assert len(completed_audits) == 1
        assert raw_token not in str(completed_audits[0].after)
        assert NEW_PASS not in str(completed_audits[0].after)

    # Token cannot be reused and verify rejects it
    assert reset_env.client.post("/api/auth/password-reset/verify", json={"token": raw_token}).status_code == 400
    assert reset_env.client.post(
        "/api/auth/password-reset/confirm",
        json={"token": raw_token, "password": "Another-Password-2026!"},
    ).status_code == 400

    # Prior JWT is rejected immediately; old password fails; new password works and issues tv=2 JWT
    assert reset_env.client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_tok}"}).status_code == 401
    assert _login(reset_env.client, "alice.active@example.test", EXISTING_PASS).status_code == 401

    new_login = _login(reset_env.client, "alice.active@example.test", NEW_PASS)
    assert new_login.status_code == 200
    new_tok = new_login.json()["access_token"]
    assert decode_access_token(new_tok)["tv"] == 2
    assert reset_env.client.get("/api/auth/me", headers={"Authorization": f"Bearer {new_tok}"}).status_code == 200


def test_verify_and_confirm_rate_limits_and_rollback_on_failure(reset_env, monkeypatch):
    # Verify IP rate limit (20 allowed, 21st returns 429)
    for _ in range(password_reset_service.RESET_IP_MAX_ATTEMPTS):
        r = reset_env.client.post("/api/auth/password-reset/verify", json={"token": "bad"})
        assert r.status_code == 400
    assert reset_env.client.post("/api/auth/password-reset/verify", json={"token": "bad"}).status_code == 429

    # Confirm IP rate limit (separate action bucket)
    for _ in range(password_reset_service.RESET_IP_MAX_ATTEMPTS):
        r = reset_env.client.post("/api/auth/password-reset/confirm", json={"token": "bad", "password": NEW_PASS})
        assert r.status_code == 400
    assert reset_env.client.post("/api/auth/password-reset/confirm", json={"token": "bad", "password": NEW_PASS}).status_code == 429

    # Rollback test: if AuditLog fails or commit fails, password_hash, token_version, and used_at roll back
    password_reset_service.reset_rate_limits()
    sent = _enable_smtp(monkeypatch)
    assert reset_env.client.post("/api/auth/password-reset/request", json={"email": "alice.active@example.test"}).status_code == 200
    tok = _extract_reset_token(sent[-1]["text_body"])

    monkeypatch.setattr(password_reset_service, "_audit", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    with reset_env.Session() as db:
        with pytest.raises(RuntimeError, match="boom"):
            password_reset_service.confirm_password_reset(db, tok, NEW_PASS)

    with reset_env.Session() as db:
        user = db.get(User, 1)
        assert user.token_version == 1
        assert _login(reset_env.client, "alice.active@example.test", EXISTING_PASS).status_code == 200
        row = db.execute(
            select(PasswordResetToken).where(
                PasswordResetToken.token_hash == invitation_service.hash_invitation_token(tok)
            )
        ).scalars().first()
        assert row.used_at is None


def test_concurrent_confirmation_sqlite(tmp_path, monkeypatch):
    db_file = tmp_path / "concurrent_reset.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False, "timeout": 15},
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    monkeypatch.setenv("FRONTEND_BASE_URL", "https://dealdesk.example.test")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USERNAME", "u")
    monkeypatch.setenv("SMTP_PASSWORD", "p")
    monkeypatch.setenv("SMTP_FROM", "from@example.test")

    captured: list[str] = []
    monkeypatch.setattr(
        invitation_service,
        "_send_smtp_tls",
        lambda **kw: captured.append(_extract_reset_token(kw["text_body"])),
    )

    with Session() as db:
        db.add(User(id=1, email="conc.reset@example.test", full_name="Conc Reset", password_hash=hash_password(EXISTING_PASS), is_active=True))
        db.commit()

    with Session() as db:
        password_reset_service.request_password_reset(db, email="conc.reset@example.test", client_key="127.0.0.1")

    raw_token = captured[-1]

    def worker(_):
        with Session() as s:
            try:
                password_reset_service.confirm_password_reset(s, raw_token, NEW_PASS)
                return "ok"
            except password_reset_service.InvalidPasswordResetError:
                return "rejected"

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(worker, range(4)))

    assert results.count("ok") == 1
    assert results.count("rejected") == 3
    with Session() as db:
        assert db.get(User, 1).token_version == 2
    engine.dispose()
