"""PostgreSQL integration tests for Forgot Password / Reset Password (row-level locking and constraints).

Requires TEST_DATABASE_URL pointing to the local dealdesk_test PostgreSQL database (never Neon).
See tests/conftest.py.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.models.governance import User
from app.models.password_reset import PasswordResetToken
from app.services import invitation_service, password_reset_service
from app.services.authentication import hash_password

pytestmark = pytest.mark.pg

OLD_PASS = "Pg-Old-Reset-Pass-2026!"
NEW_PASS = "Pg-New-Reset-Pass-2026!"


@pytest.fixture(scope="module")
def pg_reset_setup(pg_engine):
    Session = sessionmaker(bind=pg_engine, autocommit=False, autoflush=False)
    yield Session
    with pg_engine.begin() as conn:
        conn.execute(text("DELETE FROM password_reset_tokens"))
        conn.execute(text("DELETE FROM email_logs WHERE event_code = 'password_reset'"))


def test_pg_schema_unique_token_hash_and_cascade_delete(pg_reset_setup):
    Session = pg_reset_setup
    with Session() as db:
        user = User(
            email="pg.reset.cascade@example.test",
            full_name="PG Reset Cascade",
            password_hash=hash_password(OLD_PASS),
            is_active=True,
        )
        db.add(user)
        db.commit()

        h = invitation_service.hash_invitation_token("same-reset-token-for-unique-test")
        exp = datetime.now(timezone.utc) + timedelta(minutes=30)
        db.add(PasswordResetToken(user_id=user.id, token_hash=h, expires_at=exp))
        db.commit()

        # Unique token_hash constraint enforced by PostgreSQL
        db.add(PasswordResetToken(user_id=user.id, token_hash=h, expires_at=exp))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # ON DELETE CASCADE removes reset tokens when user is deleted
        db.delete(db.get(User, user.id))
        db.commit()
        remaining = db.execute(
            select(PasswordResetToken).where(PasswordResetToken.token_hash == h)
        ).scalars().all()
        assert remaining == []


def test_pg_request_revocation_and_concurrent_confirm_row_locking(pg_reset_setup, monkeypatch):
    Session = pg_reset_setup
    password_reset_service.reset_rate_limits()
    monkeypatch.setenv("FRONTEND_BASE_URL", "https://dealdesk.example.test")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USERNAME", "u")
    monkeypatch.setenv("SMTP_PASSWORD", "p")
    monkeypatch.setenv("SMTP_FROM", "from@example.test")
    monkeypatch.setenv("PASSWORD_RESET_COOLDOWN_SECONDS", "0")

    tokens: list[str] = []
    monkeypatch.setattr(
        invitation_service,
        "_send_smtp_tls",
        lambda **kw: tokens.append(kw["text_body"].split("/reset-password#token=", 1)[1].splitlines()[0].strip()),
    )

    with Session() as db:
        user = User(
            email="pg.reset.conc@example.test",
            full_name="PG Reset Conc",
            password_hash=hash_password(OLD_PASS),
            is_active=True,
        )
        db.add(user)
        db.commit()
        uid = user.id

    with Session() as db:
        password_reset_service.request_password_reset(db, email="pg.reset.conc@example.test", client_key="127.0.0.1")
        password_reset_service.request_password_reset(db, email="pg.reset.conc@example.test", client_key="127.0.0.1")

    assert len(tokens) == 2
    first_tok, latest_tok = tokens[0], tokens[1]

    # First token was revoked when the second was issued
    with Session() as db:
        with pytest.raises(password_reset_service.InvalidPasswordResetError):
            password_reset_service.verify_password_reset_token(db, first_tok)

    # Concurrent confirmation calls on latest_tok serialize via FOR UPDATE; exactly one succeeds
    def worker(_):
        with Session() as s:
            try:
                password_reset_service.confirm_password_reset(s, latest_tok, NEW_PASS)
                return "confirmed"
            except password_reset_service.InvalidPasswordResetError:
                return "rejected"

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(worker, range(6)))

    assert results.count("confirmed") == 1
    assert results.count("rejected") == 5

    with Session() as db:
        u = db.get(User, uid)
        assert u.token_version == 2
