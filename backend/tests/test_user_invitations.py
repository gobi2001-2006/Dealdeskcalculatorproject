"""Comprehensive tests for email user invitation and password setup workflow (SQLite).

Covers:
- User creation & single invitation issuance
- Simulated, sent, and failed SMTP delivery (user preserved on SMTP failure)
- Strict token/URL redaction across DB, EmailLog, AuditLog, server logs, and API responses
- Token verification & acceptance (valid, invalid, expired, used, revoked, inactive user, resent)
- Server-side password validation (10+ chars, blank, email-equal, 72 UTF-8 byte cap)
- End-to-end login with new password + existing passworded user login + RBAC enforcement
- Revocation on email change and deactivation
- Resend authorization (401/403) and rate limiting (429) on resend, verify, and accept
- Concurrent acceptance and resend safety
"""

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
from app.models.invitation import UserInvitation
from app.services import invitation_service
from app.services.authentication import hash_password

ADMIN_PASS = "Admin-Pass-2026!"
EXISTING_USER_PASS = "Existing-Sales-2026!"
VALID_NEW_PASS = "Secure-Invite-Pass-2026!"


@pytest.fixture(autouse=True)
def _clear_rate_limits():
    invitation_service.reset_rate_limits()
    yield
    invitation_service.reset_rate_limits()


@pytest.fixture
def inv_env(monkeypatch):
    monkeypatch.delenv("DEALDESK_DEMO_LOGIN", raising=False)
    monkeypatch.delenv("DEALDESK_ALLOW_USER_ID_HEADER", raising=False)
    for key in ("SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "SMTP_PASSWORD", "SMTP_FROM"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("FRONTEND_BASE_URL", "https://dealdesk.example.test")
    monkeypatch.setenv("INVITE_EXPIRE_HOURS", "24")

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    with Session() as db:
        roles = {
            "admin": Role(id=1, code="admin", name="System Admin"),
            "sales_lead": Role(id=2, code="sales_lead", name="Sales"),
            "cfo": Role(id=3, code="cfo", name="CFO"),
        }
        db.add_all(roles.values())
        db.flush()

        admin_user = User(
            id=1,
            email="admin@example.test",
            full_name="Ada Admin",
            password_hash=hash_password(ADMIN_PASS),
            is_active=True,
        )
        existing_sales = User(
            id=2,
            email="existing.sales@example.test",
            full_name="Sam Existing",
            password_hash=hash_password(EXISTING_USER_PASS),
            is_active=True,
        )
        db.add_all([admin_user, existing_sales])
        db.flush()

        db.add_all([
            UserRole(user_id=1, role_id=roles["admin"].id),
            UserRole(user_id=2, role_id=roles["sales_lead"].id),
            RolePermission(role_id=roles["admin"].id, permission_code="admin.users"),
            RolePermission(role_id=roles["admin"].id, permission_code="admin.roles"),
            RolePermission(role_id=roles["sales_lead"].id, permission_code="proposal.view"),
        ])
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


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _login(client: TestClient, email: str, password: str) -> str:
    resp = client.post("/api/auth/login", json={"email": email, "password": password, "remember_me": False})
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _enable_smtp(monkeypatch) -> list[dict]:
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USERNAME", "mailer@example.test")
    monkeypatch.setenv("SMTP_PASSWORD", "super-secret-smtp-pw")
    monkeypatch.setenv("SMTP_FROM", "dealdesk@example.test")
    monkeypatch.setenv("FRONTEND_BASE_URL", "https://dealdesk.example.test")

    sent: list[dict] = []

    def fake_send(**kwargs):
        sent.append(kwargs)

    monkeypatch.setattr(invitation_service, "_send_smtp_tls", fake_send)
    return sent


def _extract_token(text_body: str) -> str:
    assert "#token=" in text_body
    return text_body.split("#token=", 1)[1].splitlines()[0].strip()


def test_create_user_triggers_single_invitation_and_full_setup_login_flow(inv_env, monkeypatch):
    sent = _enable_smtp(monkeypatch)
    admin_tok = _login(inv_env.client, "admin@example.test", ADMIN_PASS)

    res = inv_env.client.post(
        "/api/admin/users",
        json={"full_name": "Priya <Lead>", "email": "  Priya.Lead@Gmail.com ", "role": "sales_lead"},
        headers=_bearer(admin_tok),
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["email"] == "priya.lead@gmail.com"
    assert body["password_set"] is False
    assert body["invitation_status"] == "Invited"
    assert body["invitation_delivery_status"] == "sent"

    # Exactly one invitation created & one email sent
    assert len(sent) == 1
    assert sent[0]["to_email"] == "priya.lead@gmail.com"
    assert sent[0]["subject"] == "Welcome to Adrenalin Deal Desk – Set Up Your Account"
    assert "Sales" in sent[0]["text_body"]
    assert "Priya &lt;Lead&gt;" in sent[0]["html_body"]
    raw_token = _extract_token(sent[0]["text_body"])
    assert f"https://dealdesk.example.test/set-password#token={raw_token}" in sent[0]["text_body"]

    with inv_env.Session() as db:
        invs = db.execute(select(UserInvitation).where(UserInvitation.user_id == body["id"])).scalars().all()
        assert len(invs) == 1
        assert invs[0].token_hash == invitation_service.hash_invitation_token(raw_token)
        assert invs[0].token_hash != raw_token

    # User cannot log in before setting password
    assert inv_env.client.post(
        "/api/auth/login",
        json={"email": "priya.lead@gmail.com", "password": invitation_service.NO_LOGIN_PASSWORD},
    ).status_code == 401

    # Verify invitation returns only name and email
    ver = inv_env.client.post("/api/auth/invitation/verify", json={"token": raw_token})
    assert ver.status_code == 200, ver.text
    assert ver.json() == {"full_name": "Priya <Lead>", "email": "priya.lead@gmail.com"}

    # Accept invitation sets password and logs audit event
    acc = inv_env.client.post(
        "/api/auth/invitation/accept",
        json={"token": raw_token, "password": VALID_NEW_PASS},
    )
    assert acc.status_code == 200, acc.text
    assert acc.json() == {"message": "Password created. Please sign in.", "email": "priya.lead@gmail.com"}

    # Token is single-use: verify and accept fail afterwards
    assert inv_env.client.post("/api/auth/invitation/verify", json={"token": raw_token}).status_code == 400
    assert inv_env.client.post(
        "/api/auth/invitation/accept",
        json={"token": raw_token, "password": VALID_NEW_PASS},
    ).status_code == 400

    # User can now sign in via /api/auth/login and RBAC applies
    login_resp = inv_env.client.post(
        "/api/auth/login",
        json={"email": "priya.lead@gmail.com", "password": VALID_NEW_PASS},
    )
    assert login_resp.status_code == 200, login_resp.text
    user_tok = login_resp.json()["access_token"]
    assert login_resp.json()["user"]["roles"] == ["sales_lead"]
    assert inv_env.client.get("/api/admin/users", headers=_bearer(user_tok)).status_code == 403

    # User list now reports password_set=True and invitation_status=Active
    users = inv_env.client.get("/api/admin/users", headers=_bearer(admin_tok)).json()
    priya = next(u for u in users if u["id"] == body["id"])
    assert priya["password_set"] is True
    assert priya["invitation_status"] == "Active"


def test_duplicate_email_and_unauthorized_user_creation_rejected(inv_env):
    admin_tok = _login(inv_env.client, "admin@example.test", ADMIN_PASS)
    sales_tok = _login(inv_env.client, "existing.sales@example.test", EXISTING_USER_PASS)

    # Duplicate email rejected (case-insensitive)
    dup = inv_env.client.post(
        "/api/admin/users",
        json={"full_name": "Dup", "email": "EXISTING.SALES@example.test", "role": "cfo"},
        headers=_bearer(admin_tok),
    )
    assert dup.status_code == 409

    # Non-admin receives 403; unauthenticated receives 401
    assert inv_env.client.post(
        "/api/admin/users",
        json={"full_name": "NoAuth", "email": "noauth@example.test", "role": "cfo"},
    ).status_code == 401
    assert inv_env.client.post(
        "/api/admin/users",
        json={"full_name": "SalesTry", "email": "salestry@example.test", "role": "cfo"},
        headers=_bearer(sales_tok),
    ).status_code == 403


def test_simulated_delivery_when_smtp_missing(inv_env):
    admin_tok = _login(inv_env.client, "admin@example.test", ADMIN_PASS)
    res = inv_env.client.post(
        "/api/admin/users",
        json={"full_name": "Sim User", "email": "sim@example.test", "role": "cfo"},
        headers=_bearer(admin_tok),
    )
    assert res.status_code == 201, res.text
    assert res.json()["invitation_delivery_status"] == "simulated"
    assert res.json()["invitation_status"] == "Invited"

    with inv_env.Session() as db:
        log = db.execute(select(EmailLog).order_by(EmailLog.id.desc())).scalars().first()
        assert log is not None
        assert log.status == "simulated"
        assert "[REDACTED_INVITATION_LINK]" in log.body
        assert "#token=" not in log.body


def test_smtp_failure_preserves_user_logs_failed_and_never_exposes_token(inv_env, monkeypatch, caplog):
    _enable_smtp(monkeypatch)
    seen_tokens: list[str] = []

    def failing_send(**kwargs):
        token = _extract_token(kwargs["text_body"])
        seen_tokens.append(token)
        raise RuntimeError(f"SMTP error with {token} and super-secret-smtp-pw")

    monkeypatch.setattr(invitation_service, "_send_smtp_tls", failing_send)
    caplog.set_level(logging.DEBUG)

    admin_tok = _login(inv_env.client, "admin@example.test", ADMIN_PASS)
    res = inv_env.client.post(
        "/api/admin/users",
        json={"full_name": "Fail User", "email": "fail.smtp@example.test", "role": "cfo"},
        headers=_bearer(admin_tok),
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["invitation_delivery_status"] == "failed"
    assert body["invitation_status"] == "Not Invited"
    assert body["password_set"] is False
    assert len(seen_tokens) == 1
    raw_token = seen_tokens[0]

    # Raw token & password must never appear in EmailLog, AuditLog, API response, or server logs
    assert raw_token not in res.text
    assert "#token=" not in res.text
    assert raw_token not in caplog.text
    assert "super-secret-smtp-pw" not in caplog.text

    with inv_env.Session() as db:
        user = db.get(User, body["id"])
        assert user is not None and user.email == "fail.smtp@example.test"

        log = db.execute(select(EmailLog).order_by(EmailLog.id.desc())).scalars().first()
        assert log is not None and log.status == "failed"
        assert raw_token not in log.body
        assert "#token=" not in log.body
        assert raw_token not in (log.error or "")
        assert "super-secret-smtp-pw" not in (log.error or "")

        audits = db.execute(select(AuditLog)).scalars().all()
        for a in audits:
            blob = f"{a.before or ''} {a.after or ''}"
            assert raw_token not in blob
            assert "#token=" not in blob

        # Failed invitation was revoked so token cannot be used
        assert inv_env.client.post("/api/auth/invitation/verify", json={"token": raw_token}).status_code == 400


def test_inactive_user_creation_and_inactive_user_invitation_refusal(inv_env, monkeypatch):
    sent = _enable_smtp(monkeypatch)
    admin_tok = _login(inv_env.client, "admin@example.test", ADMIN_PASS)

    inactive_res = inv_env.client.post(
        "/api/admin/users",
        json={"full_name": "Inactive Init", "email": "inactive.init@example.test", "role": "cfo", "is_active": False},
        headers=_bearer(admin_tok),
    )
    assert inactive_res.status_code == 201
    assert inactive_res.json()["invitation_delivery_status"] == "not_sent"
    assert inactive_res.json()["invitation_status"] == "Not Invited"
    assert len(sent) == 0

    # Active user invited, then deactivated -> invitation refused
    active_res = inv_env.client.post(
        "/api/admin/users",
        json={"full_name": "Soon Inactive", "email": "soon.off@example.test", "role": "cfo"},
        headers=_bearer(admin_tok),
    )
    uid = active_res.json()["id"]
    raw_token = _extract_token(sent[0]["text_body"])

    deact = inv_env.client.patch(f"/api/admin/users/{uid}", json={"is_active": False}, headers=_bearer(admin_tok))
    assert deact.status_code == 200
    assert deact.json()["invitation_status"] == "Not Invited"

    ver = inv_env.client.post("/api/auth/invitation/verify", json={"token": raw_token})
    assert ver.status_code == 400
    assert ver.json()["detail"] == invitation_service.GENERIC_INVITATION_ERROR

    # Resend to inactive user refused (409)
    resend = inv_env.client.post(f"/api/admin/users/{uid}/resend-invitation", headers=_bearer(admin_tok))
    assert resend.status_code == 409


def test_expired_and_invalid_tokens_and_status_reporting(inv_env, monkeypatch):
    sent = _enable_smtp(monkeypatch)
    admin_tok = _login(inv_env.client, "admin@example.test", ADMIN_PASS)

    res = inv_env.client.post(
        "/api/admin/users",
        json={"full_name": "Exp User", "email": "exp@example.test", "role": "cfo"},
        headers=_bearer(admin_tok),
    )
    uid = res.json()["id"]
    raw_token = _extract_token(sent[0]["text_body"])

    # Invalid random token
    bad = inv_env.client.post("/api/auth/invitation/verify", json={"token": "completely-invalid-token"})
    assert bad.status_code == 400
    assert bad.json()["detail"] == invitation_service.GENERIC_INVITATION_ERROR

    # Expire the invitation in DB
    with inv_env.Session() as db:
        inv = db.execute(select(UserInvitation).where(UserInvitation.user_id == uid)).scalars().first()
        inv.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        db.commit()

    exp_ver = inv_env.client.post("/api/auth/invitation/verify", json={"token": raw_token})
    assert exp_ver.status_code == 400
    assert exp_ver.json()["detail"] == invitation_service.GENERIC_INVITATION_ERROR
    assert inv_env.client.post(
        "/api/auth/invitation/accept",
        json={"token": raw_token, "password": VALID_NEW_PASS},
    ).status_code == 400

    # User list reports Expired
    users = inv_env.client.get("/api/admin/users", headers=_bearer(admin_tok)).json()
    exp_user = next(u for u in users if u["id"] == uid)
    assert exp_user["invitation_status"] == "Expired"
    assert exp_user["password_set"] is False


def test_password_validation_rules(inv_env, monkeypatch):
    sent = _enable_smtp(monkeypatch)
    admin_tok = _login(inv_env.client, "admin@example.test", ADMIN_PASS)
    inv_env.client.post(
        "/api/admin/users",
        json={"full_name": "Policy User", "email": "policy@example.test", "role": "cfo"},
        headers=_bearer(admin_tok),
    )
    raw_token = _extract_token(sent[0]["text_body"])

    invalid_passwords = [
        "",                     # empty
        "          ",           # blank whitespace (10 spaces)
        "short123!",            # < 10 chars
        "policy@example.test",  # equals email
        "POLICY@EXAMPLE.TEST",  # equals email case-insensitive
        "A" * 73,               # > 72 ASCII bytes
        "🔐" * 19,              # 19 chars, 76 UTF-8 bytes (> 72 bytes)
    ]
    for bad_pw in invalid_passwords:
        r = inv_env.client.post("/api/auth/invitation/accept", json={"token": raw_token, "password": bad_pw})
        assert r.status_code == 400, f"Expected 400 for password {bad_pw!r}, got {r.status_code}"

    # Verify token was NOT consumed by failed validation attempts
    assert inv_env.client.post("/api/auth/invitation/verify", json={"token": raw_token}).status_code == 200
    # Valid 72-byte boundary succeeds
    ok = inv_env.client.post("/api/auth/invitation/accept", json={"token": raw_token, "password": "B" * 72})
    assert ok.status_code == 200, ok.text


def test_email_change_revokes_previous_invitation_and_allows_resend_to_new_email(inv_env, monkeypatch):
    sent = _enable_smtp(monkeypatch)
    admin_tok = _login(inv_env.client, "admin@example.test", ADMIN_PASS)

    created = inv_env.client.post(
        "/api/admin/users",
        json={"full_name": "Mail Change", "email": "old.mail@example.test", "role": "cfo"},
        headers=_bearer(admin_tok),
    ).json()
    old_token = _extract_token(sent[0]["text_body"])

    # Change email -> revokes old token, sends nothing to old or new automatically
    upd = inv_env.client.patch(
        f"/api/admin/users/{created['id']}",
        json={"email": "new.mail@example.test"},
        headers=_bearer(admin_tok),
    )
    assert upd.status_code == 200
    assert upd.json()["invitation_status"] == "Not Invited"
    assert len(sent) == 1  # no automatic email on update

    assert inv_env.client.post("/api/auth/invitation/verify", json={"token": old_token}).status_code == 400

    # Resend sends to new email
    resend = inv_env.client.post(f"/api/admin/users/{created['id']}/resend-invitation", headers=_bearer(admin_tok))
    assert resend.status_code == 200
    assert resend.json()["invitation_delivery_status"] == "sent"
    assert resend.json()["invitation_status"] == "Invited"
    assert len(sent) == 2
    assert sent[1]["to_email"] == "new.mail@example.test"


def test_resend_revokes_previous_checks_permissions_and_rate_limits(inv_env, monkeypatch):
    sent = _enable_smtp(monkeypatch)
    admin_tok = _login(inv_env.client, "admin@example.test", ADMIN_PASS)
    sales_tok = _login(inv_env.client, "existing.sales@example.test", EXISTING_USER_PASS)

    created = inv_env.client.post(
        "/api/admin/users",
        json={"full_name": "Resend Target", "email": "resend@example.test", "role": "cfo"},
        headers=_bearer(admin_tok),
    ).json()
    uid = created["id"]
    first_token = _extract_token(sent[0]["text_body"])

    # Non-admin gets 403; unauthenticated gets 401; existing user with password gets 409
    assert inv_env.client.post(f"/api/admin/users/{uid}/resend-invitation").status_code == 401
    assert inv_env.client.post(f"/api/admin/users/{uid}/resend-invitation", headers=_bearer(sales_tok)).status_code == 403
    assert inv_env.client.post("/api/admin/users/2/resend-invitation", headers=_bearer(admin_tok)).status_code == 409
    assert inv_env.client.post("/api/admin/users/9999/resend-invitation", headers=_bearer(admin_tok)).status_code == 404

    # Resend revokes first_token and creates second_token
    resend1 = inv_env.client.post(f"/api/admin/users/{uid}/resend-invitation", headers=_bearer(admin_tok))
    assert resend1.status_code == 200
    second_token = _extract_token(sent[1]["text_body"])
    assert first_token != second_token
    assert inv_env.client.post("/api/auth/invitation/verify", json={"token": first_token}).status_code == 400
    assert inv_env.client.post("/api/auth/invitation/verify", json={"token": second_token}).status_code == 200

    # Immediate second resend within 60s is rate-limited (429)
    resend2 = inv_env.client.post(f"/api/admin/users/{uid}/resend-invitation", headers=_bearer(admin_tok))
    assert resend2.status_code == 429


def test_public_endpoints_rate_limiting_and_existing_user_login_preserved(inv_env):
    # Existing user with password still logs in normally
    tok = _login(inv_env.client, "existing.sales@example.test", EXISTING_USER_PASS)
    assert tok

    # Verify rate limit
    for _ in range(invitation_service.PUBLIC_RATE_LIMIT_MAX_ATTEMPTS):
        r = inv_env.client.post("/api/auth/invitation/verify", json={"token": "bad-token"})
        assert r.status_code == 400
    limited_verify = inv_env.client.post("/api/auth/invitation/verify", json={"token": "bad-token"})
    assert limited_verify.status_code == 429

    # Accept rate limit (separate action bucket)
    for _ in range(invitation_service.PUBLIC_RATE_LIMIT_MAX_ATTEMPTS):
        r = inv_env.client.post("/api/auth/invitation/accept", json={"token": "bad-token", "password": VALID_NEW_PASS})
        assert r.status_code == 400
    limited_accept = inv_env.client.post(
        "/api/auth/invitation/accept",
        json={"token": "bad-token", "password": VALID_NEW_PASS},
    )
    assert limited_accept.status_code == 429


def test_concurrent_acceptance_and_resend_sqlite(tmp_path, monkeypatch):
    """Verify only one concurrent acceptance succeeds and concurrent resend never leaves >1 open invite."""
    db_file = tmp_path / "concurrent_inv.db"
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
        lambda **kw: captured.append(_extract_token(kw["text_body"])),
    )

    with Session() as db:
        db.add(Role(id=1, code="sales_lead", name="Sales"))
        db.add(User(id=1, email="conc@example.test", full_name="Conc User",
                    password_hash=invitation_service.NO_LOGIN_PASSWORD, is_active=True))
        db.flush()
        db.add(UserRole(user_id=1, role_id=1))
        db.commit()

    with Session() as db:
        invitation_service.create_and_send_invitation(db, user_id=1, actor_id=None, is_resend=False)

    # Concurrent resend: at most one succeeds (other gets rate-limited or serialized), and <= 1 open invite remains
    def do_resend():
        with Session() as s:
            try:
                return invitation_service.create_and_send_invitation(s, user_id=1, actor_id=None, is_resend=True)
            except invitation_service.InvitationRateLimitError:
                s.rollback()
                return "rate_limited"

    with ThreadPoolExecutor(max_workers=2) as pool:
        resend_results = list(pool.map(lambda _: do_resend(), range(2)))

    assert resend_results.count("sent") == 1
    assert resend_results.count("rate_limited") == 1

    with Session() as db:
        open_invites = db.execute(
            select(UserInvitation).where(
                UserInvitation.user_id == 1,
                UserInvitation.used_at.is_(None),
                UserInvitation.revoked_at.is_(None),
            )
        ).scalars().all()
        assert len(open_invites) == 1

    latest_token = captured[-1]

    # Concurrent acceptance: only ONE thread may succeed
    def do_accept():
        with Session() as s:
            try:
                invitation_service.accept_invitation_token(s, latest_token, VALID_NEW_PASS)
                return "accepted"
            except invitation_service.InvalidInvitationError:
                return "rejected"

    with ThreadPoolExecutor(max_workers=4) as pool:
        accept_results = list(pool.map(lambda _: do_accept(), range(4)))

    assert accept_results.count("accepted") == 1
    assert accept_results.count("rejected") == 3
    engine.dispose()


def test_invitation_acceptance_increments_token_version_and_invalidates_prior_sessions(inv_env, monkeypatch):
    from app.services.authentication import decode_access_token

    sent = _enable_smtp(monkeypatch)
    admin_tok = _login(inv_env.client, "admin@example.test", ADMIN_PASS)

    create_res = inv_env.client.post(
        "/api/admin/users",
        json={"full_name": "Cara CFO", "email": "cara.cfo@example.test", "role": "cfo"},
        headers=_bearer(admin_tok),
    )
    assert create_res.status_code == 201
    uid = create_res.json()["id"]
    raw_token = _extract_token(sent[-1]["text_body"])

    with inv_env.Session() as db:
        assert db.get(User, uid).token_version == 1

    # Simulate a pre-acceptance session (e.g. demo login) for the invited user
    monkeypatch.setenv("DEALDESK_DEMO_LOGIN", "true")
    pre_res = inv_env.client.post("/api/auth/demo-login", json={"role_code": "cfo"})
    assert pre_res.status_code == 200
    pre_tok = pre_res.json()["access_token"]
    assert decode_access_token(pre_tok)["tv"] == 1
    assert inv_env.client.get("/api/auth/me", headers=_bearer(pre_tok)).status_code == 200

    # Verification works and does not alter token_version
    assert inv_env.client.post("/api/auth/invitation/verify", json={"token": raw_token}).status_code == 200
    with inv_env.Session() as db:
        assert db.get(User, uid).token_version == 1

    # Failed password validation must NOT increment token_version
    bad_accept = inv_env.client.post(
        "/api/auth/invitation/accept",
        json={"token": raw_token, "password": "short"},
    )
    assert bad_accept.status_code == 400
    with inv_env.Session() as db:
        assert db.get(User, uid).token_version == 1

    # Valid acceptance establishes password, increments token_version exactly once, and invalidates pre_tok
    good_accept = inv_env.client.post(
        "/api/auth/invitation/accept",
        json={"token": raw_token, "password": VALID_NEW_PASS},
    )
    assert good_accept.status_code == 200
    with inv_env.Session() as db:
        assert db.get(User, uid).token_version == 2

    assert inv_env.client.get("/api/auth/me", headers=_bearer(pre_tok)).status_code == 401

    # Sign in with the newly set password and verify new tv
    new_tok = _login(inv_env.client, "cara.cfo@example.test", VALID_NEW_PASS)
    assert decode_access_token(new_tok)["tv"] == 2
    assert inv_env.client.get("/api/auth/me", headers=_bearer(new_tok)).status_code == 200
