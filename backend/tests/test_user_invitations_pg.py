"""PostgreSQL integration tests for user invitations (row-level locking and concurrency).

Requires TEST_DATABASE_URL pointing to a LOCAL test PostgreSQL database (never Neon).
See tests/conftest.py.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.models.governance import Role, User, UserRole
from app.models.invitation import UserInvitation
from app.services import admin_setup, invitation_service
from app.services.authentication import hash_password

pytestmark = pytest.mark.pg

ADMIN_PASS = "Pg-Admin-Pass-2026!"
ACCEPT_PASS = "Pg-Accepted-Pass-2026!"


@pytest.fixture(scope="module")
def pg_inv_setup(pg_engine):
    """Ensure roles/permissions exist and clean up test records on teardown."""
    Session = sessionmaker(bind=pg_engine, autocommit=False, autoflush=False)
    with Session() as db:
        if db.execute(select(Role)).first() is None:
            admin_setup.apply(db)
            db.commit()
    yield Session
    with pg_engine.begin() as conn:
        conn.execute(text("DELETE FROM user_invitations"))
        conn.execute(text("DELETE FROM email_logs WHERE event_code = 'user_invitation'"))


def test_pg_schema_unique_token_hash_and_cascade_delete(pg_inv_setup):
    Session = pg_inv_setup
    with Session() as db:
        user = User(
            email="pg.cascade@example.test",
            full_name="PG Cascade",
            password_hash=invitation_service.NO_LOGIN_PASSWORD,
            is_active=True,
        )
        db.add(user)
        db.flush()
        from datetime import datetime, timedelta, timezone

        h = invitation_service.hash_invitation_token("same-token-for-unique-test")
        exp = datetime.now(timezone.utc) + timedelta(hours=24)
        db.add(UserInvitation(user_id=user.id, token_hash=h, expires_at=exp))
        db.commit()

        # Unique token_hash constraint enforced by PostgreSQL
        db.add(UserInvitation(user_id=user.id, token_hash=h, expires_at=exp))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # ON DELETE CASCADE removes invitations when user is deleted
        db.delete(db.get(User, user.id))
        db.commit()
        remaining = db.execute(
            select(UserInvitation).where(UserInvitation.token_hash == h)
        ).scalars().all()
        assert remaining == []


def test_pg_concurrent_resend_row_locking(pg_inv_setup, monkeypatch):
    """Two concurrent resends serialize on SELECT ... FOR UPDATE; only 1 succeeds and <=1 open invite exists."""
    Session = pg_inv_setup
    monkeypatch.setenv("FRONTEND_BASE_URL", "https://dealdesk.example.test")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USERNAME", "u")
    monkeypatch.setenv("SMTP_PASSWORD", "p")
    monkeypatch.setenv("SMTP_FROM", "from@example.test")

    tokens: list[str] = []
    monkeypatch.setattr(
        invitation_service,
        "_send_smtp_tls",
        lambda **kw: tokens.append(kw["text_body"].split("#token=", 1)[1].splitlines()[0].strip()),
    )

    with Session() as db:
        role = db.execute(select(Role).where(Role.code == "sales_lead")).scalars().first()
        user = User(
            email="pg.resend.conc@example.test",
            full_name="PG Resend Conc",
            password_hash=invitation_service.NO_LOGIN_PASSWORD,
            is_active=True,
        )
        db.add(user)
        db.flush()
        db.add(UserRole(user_id=user.id, role_id=role.id))
        db.commit()
        uid = user.id

    with Session() as db:
        assert invitation_service.create_and_send_invitation(db, user_id=uid, actor_id=None, is_resend=False) == "sent"

    def worker(_):
        with Session() as s:
            try:
                return invitation_service.create_and_send_invitation(s, user_id=uid, actor_id=None, is_resend=True)
            except invitation_service.InvitationRateLimitError:
                s.rollback()
                return "rate_limited"

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(worker, range(4)))

    assert results.count("sent") == 1
    assert results.count("rate_limited") == 3

    with Session() as db:
        open_rows = db.execute(
            select(UserInvitation).where(
                UserInvitation.user_id == uid,
                UserInvitation.used_at.is_(None),
                UserInvitation.revoked_at.is_(None),
            )
        ).scalars().all()
        assert len(open_rows) == 1


def test_pg_concurrent_acceptance_row_locking(pg_inv_setup, monkeypatch):
    """Concurrent acceptance calls on the same token serialize via FOR UPDATE; exactly one succeeds."""
    Session = pg_inv_setup
    monkeypatch.setenv("FRONTEND_BASE_URL", "https://dealdesk.example.test")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USERNAME", "u")
    monkeypatch.setenv("SMTP_PASSWORD", "p")
    monkeypatch.setenv("SMTP_FROM", "from@example.test")

    tokens: list[str] = []
    monkeypatch.setattr(
        invitation_service,
        "_send_smtp_tls",
        lambda **kw: tokens.append(kw["text_body"].split("#token=", 1)[1].splitlines()[0].strip()),
    )

    with Session() as db:
        role = db.execute(select(Role).where(Role.code == "cfo")).scalars().first()
        user = User(
            email="pg.accept.conc@example.test",
            full_name="PG Accept Conc",
            password_hash=invitation_service.NO_LOGIN_PASSWORD,
            is_active=True,
        )
        db.add(user)
        db.flush()
        db.add(UserRole(user_id=user.id, role_id=role.id))
        db.commit()
        uid = user.id

    with Session() as db:
        assert invitation_service.create_and_send_invitation(db, user_id=uid, actor_id=None, is_resend=False) == "sent"
    raw_token = tokens[-1]

    def worker(_):
        with Session() as s:
            try:
                invitation_service.accept_invitation_token(s, raw_token, ACCEPT_PASS)
                return "accepted"
            except invitation_service.InvalidInvitationError:
                return "rejected"

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(worker, range(6)))

    assert results.count("accepted") == 1
    assert results.count("rejected") == 5

    with Session() as db:
        u = db.get(User, uid)
        assert invitation_service.is_password_set(u)
        assert hash_password is not None
