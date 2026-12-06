"""Exhaustive Production RBAC Verification Suite for Deal Desk Commercial Calculator.

Validates the full authorization model across all 7 roles:
1. Sales (`sales_lead`)
2. Presales (`presales`)
3. Business Head (`business_head`)
4. Legal (`legal`)
5. CFO (`cfo`)
6. CCXO (`ccxo`)
7. Admin (`admin`)

Verifies all 19 security scenarios:
- Unauthenticated 401 rejection
- Role-specific permissions for Sales, Presales, Legal, Business Head, CFO, CCXO, and Admin
- Regional scoping enforcement for Business Head
- Self-approval prevention (creator cannot approve)
- Cross-approval boundaries (Legal cannot approve L1/CFO; CFO cannot approve L1/Legal)
- CCXO read-only enforcement
- Admin access (every page and edit; NOT an approver)
- Insecure fallback prevention (No payload fallback to user 1)
- Token impersonation prevention (Bearer token wins over spoofed X-User-Id)
- Header switch rejection (DEALDESK_ALLOW_USER_ID_HEADER=false)
- Proposal recall authorization (creator/submitter only)
- HubSpot import permission restriction (Sales, Presales and Admin only)
"""

from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.admin import ApprovalWorkflowStage, Region, RolePermission
from app.models.governance import Role, User, UserRole
from app.models.master_data import Country, Currency, CustomerTier, DeploymentModel, PricingModel
from app.models.proposals import Approval, Customer, Deal, Proposal, ProposalCountry, ProposalVersion
from app.models.rate_card import RateCardVersion
from app.services.admin_setup import PERMISSIONS
from app.services.authentication import hash_password

PASSWORD = "Test-Password-123!"


@pytest.fixture
def rbac_env(monkeypatch):
    """Set up an isolated in-memory SQLite database populated with all 7 roles, permissions,

    users, and a complete proposal workflow structure.
    """
    monkeypatch.delenv("DEALDESK_DEMO_LOGIN", raising=False)
    monkeypatch.delenv("DEALDESK_ALLOW_USER_ID_HEADER", raising=False)

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()

    # 1. Seed Roles
    role_definitions = [
        ("sales_lead", "Sales"),
        ("presales", "Presales"),
        ("business_head", "Business Head"),
        ("legal", "Legal"),
        ("cfo", "CFO"),
        ("ccxo", "CCXO"),
        ("admin", "Admin"),
    ]
    roles = {}
    for i, (code, name) in enumerate(role_definitions, 1):
        role_obj = Role(id=i, code=code, name=name)
        roles[code] = role_obj
        db.add(role_obj)
    db.flush()

    # 2. Seed Permissions from PERMISSIONS matrix
    for role_code, perms in PERMISSIONS.items():
        if role_code in roles:
            r_id = roles[role_code].id
            for p in perms:
                db.add(RolePermission(role_id=r_id, permission_code=p))
    db.flush()

    # 3. Seed Users
    hashed = hash_password(PASSWORD)
    users = {
        "admin": User(id=1, email="admin@adrenalin.test", full_name="System Admin", password_hash=hashed, is_active=True),
        "sales": User(id=2, email="sales@adrenalin.test", full_name="Sam Sales", password_hash=hashed, is_active=True, region="India"),
        "presales": User(id=3, email="presales@adrenalin.test", full_name="Paul Presales", password_hash=hashed, is_active=True, region="India"),
        "bh_india": User(id=4, email="bh.india@adrenalin.test", full_name="Bipin Head India", password_hash=hashed, is_active=True, region="India"),
        "bh_apac": User(id=5, email="bh.apac@adrenalin.test", full_name="Ben Head APAC", password_hash=hashed, is_active=True, region="APAC"),
        "legal": User(id=6, email="legal@adrenalin.test", full_name="Laura Legal", password_hash=hashed, is_active=True),
        "cfo": User(id=7, email="cfo@adrenalin.test", full_name="Charles CFO", password_hash=hashed, is_active=True),
        "ccxo": User(id=8, email="ccxo@adrenalin.test", full_name="Carol CCXO", password_hash=hashed, is_active=True),
        "sales2": User(id=9, email="sales2@adrenalin.test", full_name="Sally Sales2", password_hash=hashed, is_active=True, region="India"),
    }
    for u in users.values():
        db.add(u)
    db.flush()

    # Assign roles
    user_role_map = [
        (1, "admin"),
        (2, "sales_lead"),
        (3, "presales"),
        (4, "business_head"),
        (5, "business_head"),
        (6, "legal"),
        (7, "cfo"),
        (8, "ccxo"),
        (9, "sales_lead"),
    ]
    for u_id, r_code in user_role_map:
        db.add(UserRole(user_id=u_id, role_id=roles[r_code].id))
    db.flush()

    # 4. Seed Reference Masters
    r_india = Region(id=1, name="India", status="active", business_head_user_id=4)
    r_apac = Region(id=2, name="APAC", status="active", business_head_user_id=5)
    db.add_all([r_india, r_apac])
    db.flush()

    currency = Currency(id=1, code="USD", name="US Dollar", symbol="$", status="active")
    tier = CustomerTier(id=1, name="Enterprise", employee_min=1000, employee_max=50000, default_multiplier=1.0, status="active", valid_from=date(2024, 1, 1))
    deployment = DeploymentModel(id=1, code="SAAS", name="SaaS Multi-Tenant", status="active")
    pricing_model = PricingModel(id=1, code="PER_USER_PER_MONTH", name="PEPM", status="active")
    c_india = Country(id=1, iso_code="IN", name="India", currency_id=1, region_id=1, status="active", valid_from=date(2024, 1, 1))
    c_sg = Country(id=2, iso_code="SG", name="Singapore", currency_id=1, region_id=2, status="active", valid_from=date(2024, 1, 1))

    db.add_all([currency, tier, deployment, pricing_model, c_india, c_sg])
    db.flush()

    # 5. Seed Approval Workflow Stages
    stage_l1 = ApprovalWorkflowStage(
        id=1,
        stage_code="final_l1",
        label="Business Head L1 Approval",
        approver_role_id=roles["business_head"].id,
        routing="regional",
        sort_order=1,
        is_active=True,
    )
    stage_l2_legal = ApprovalWorkflowStage(
        id=2,
        stage_code="final_l2_legal",
        label="Legal Sign-off",
        approver_role_id=roles["legal"].id,
        routing="global",
        sort_order=2,
        is_active=True,
    )
    stage_l2_cfo = ApprovalWorkflowStage(
        id=3,
        stage_code="final_l2_cfo",
        label="CFO Final Approval",
        approver_role_id=roles["cfo"].id,
        routing="global",
        sort_order=3,
        is_active=True,
    )
    db.add_all([stage_l1, stage_l2_legal, stage_l2_cfo])
    db.flush()

    # 6. Seed Customer & Deal
    customer = Customer(id=1, code="CUST-001", name="Acme Global", status="active", country_id=1, customer_tier_id=1)
    deal = Deal(id=1, code="DEAL-001", name="Acme India Expansion", customer_id=1, owner_user_id=2, status="open")
    db.add_all([customer, deal])
    db.flush()

    # 7. Seed India Proposal created by user 2 (Sales)
    p_india = Proposal(
        id=1,
        code="PROP-IN-001",
        deal_id=1,
        customer_id=1,
        currency_id=1,
        status="draft",
        contract_term_months=36,
        created_by_user_id=2,
    )
    db.add(p_india)
    db.flush()

    rcv = RateCardVersion(id=1, version_no=1, name="Standard Rate Card", status="active", valid_from=date(2024, 1, 1))
    db.add(rcv)
    db.flush()

    pv_india = ProposalVersion(
        id=1,
        proposal_id=1,
        version_no=1,
        rate_card_version_id=1,
        status="draft",
        created_by_user_id=2,
    )
    db.add(pv_india)
    db.flush()

    pc_india = ProposalCountry(
        id=1,
        proposal_id=1,
        country_id=1,
        deployment_model_id=1,
        pricing_model_id=1,
        user_headcount=1500,
        is_primary_deployment=True,
    )
    db.add(pc_india)
    db.flush()

    # Seed pending Approvals for Proposal 1
    appr_l1 = Approval(
        id=1,
        proposal_version_id=1,
        assigned_role_id=roles["business_head"].id,
        stage_code="final_l1",
        status="pending",
    )
    appr_l2_legal = Approval(
        id=2,
        proposal_version_id=1,
        assigned_role_id=roles["legal"].id,
        stage_code="final_l2_legal",
        status="pending",
    )
    appr_l2_cfo = Approval(
        id=3,
        proposal_version_id=1,
        assigned_role_id=roles["cfo"].id,
        stage_code="final_l2_cfo",
        status="pending",
    )
    db.add_all([appr_l1, appr_l2_legal, appr_l2_cfo])
    db.commit()

    def override():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override
    client = TestClient(app)

    # Login helper to cache tokens
    tokens = {}
    for key, user in users.items():
        resp = client.post("/api/auth/login", json={"email": user.email, "password": PASSWORD})
        if resp.status_code == 200:
            tokens[key] = resp.json()["access_token"]

    yield SimpleNamespace(
        client=client,
        Session=Session,
        tokens=tokens,
        roles=roles,
        users=users,
    )

    app.dependency_overrides.pop(get_db, None)
    db.close()


def auth_header(token):
    return {"Authorization": f"Bearer {token}"}


# -----------------------------------------------------------------------------
# Scenario 1: Unauthenticated request to /api/proposals returns 401
# -----------------------------------------------------------------------------
def test_1_unauthenticated_proposals_rejected_401(rbac_env):
    res = rbac_env.client.get("/api/proposals")
    assert res.status_code == 401


# -----------------------------------------------------------------------------
# Scenario 2: Sales user can list, view, edit configurator, and submit proposal
# -----------------------------------------------------------------------------
def test_2_sales_user_workflow_authorized(rbac_env):
    token = rbac_env.tokens["sales"]
    headers = auth_header(token)

    # List proposals
    res = rbac_env.client.get("/api/proposals", headers=headers)
    assert res.status_code == 200

    # View proposal
    res = rbac_env.client.get("/api/proposals/1", headers=headers)
    assert res.status_code == 200
    assert res.json()["id"] == 1

    # Edit configurator
    res = rbac_env.client.patch("/api/proposals/1", json={"contract_term_months": 48}, headers=headers)
    assert res.status_code == 200
    assert res.json()["contract_term_months"] == 48

    # Submit proposal
    with patch("app.services.proposal_workflow_service.evaluate_proposal_readiness") as mock_ready, \
         patch("app.services.proposal_workflow_service.evaluate_proposal_approval_route") as mock_route:
        mock_ready.return_value = {"is_ready": True, "missing_items": []}
        mock_route.return_value = {"approval_stages": [], "configuration_issues": []}
        res = rbac_env.client.post("/api/proposals/1/submit", json={"notes": "Ready for approval"}, headers=headers)
        assert res.status_code == 200
        assert res.json()["proposal_status"] == "submitted"


# -----------------------------------------------------------------------------
# Scenario 3: Presales user can edit configurator, edit content, and submit proposal
# -----------------------------------------------------------------------------
def test_3_presales_user_workflow_authorized(rbac_env):
    token = rbac_env.tokens["presales"]
    headers = auth_header(token)

    # Edit configurator
    res = rbac_env.client.patch("/api/proposals/1", json={"contract_term_months": 24}, headers=headers)
    assert res.status_code == 200

    # Edit content
    content_payload = {"executive_summary": "Scope verified by Presales"}
    res = rbac_env.client.put("/api/proposals/1/content", json=content_payload, headers=headers)
    assert res.status_code == 200

    # Submit proposal
    with patch("app.services.proposal_workflow_service.evaluate_proposal_readiness") as mock_ready, \
         patch("app.services.proposal_workflow_service.evaluate_proposal_approval_route") as mock_route:
        mock_ready.return_value = {"is_ready": True, "missing_items": []}
        mock_route.return_value = {"approval_stages": [], "configuration_issues": []}
        res = rbac_env.client.post("/api/proposals/1/submit", json={"notes": "Presales signoff"}, headers=headers)
        assert res.status_code == 200


# -----------------------------------------------------------------------------
# Scenario 4: Business Head can view proposals, approve commercial discounts, and approve L1
# -----------------------------------------------------------------------------
def test_4_business_head_approval_authorized_in_region(rbac_env):
    token = rbac_env.tokens["bh_india"]
    headers = auth_header(token)

    # View proposal
    res = rbac_env.client.get("/api/proposals/1", headers=headers)
    assert res.status_code == 200

    # Approve L1 stage for India proposal (proposal 1 is created by user 2, BH is user 4)
    res = rbac_env.client.post(
        "/api/proposals/1/approvals/1/decision",
        json={"decision": "approved", "decision_notes": "Approved by India BH"},
        headers=headers,
    )
    assert res.status_code == 200
    assert res.json()["decision"] == "approved"


# -----------------------------------------------------------------------------
# Scenario 5: Business Head regional restriction: BH assigned to APAC attempting
# to approve India proposal returns 403 Forbidden
# -----------------------------------------------------------------------------
def test_5_business_head_regional_restriction_forbidden_403(rbac_env):
    token = rbac_env.tokens["bh_apac"]
    headers = auth_header(token)

    res = rbac_env.client.post(
        "/api/proposals/1/approvals/1/decision",
        json={"decision": "approved", "decision_notes": "APAC BH trying India"},
        headers=headers,
    )
    assert res.status_code == 403
    assert "belongs to region India" in res.json()["detail"] or "your region is APAC" in res.json()["detail"]

    # A Business Head's region is set only on Admin -> Users. Naming them on the region gives no authority
    # (the field is ignored); moving the user to India on Admin -> Users does.
    admin = auth_header(rbac_env.tokens["admin"])
    regions = rbac_env.client.get("/api/admin/regions", headers=admin).json()
    apac_id = rbac_env.client.get("/api/auth/me", headers=headers).json()["id"]
    india = next((r for r in regions if r["name"] == "India"), None)
    body = {"name": "India", "business_head_user_id": apac_id, "status": "active"}
    if india is None:
        saved = rbac_env.client.post("/api/admin/regions", json=body, headers=admin)
    else:
        saved = rbac_env.client.patch(f"/api/admin/regions/{india['id']}", json=body, headers=admin)
    assert saved.status_code in (200, 201), saved.text
    decide = lambda: rbac_env.client.post(  # noqa: E731
        "/api/proposals/1/approvals/1/decision", json={"decision": "approved", "decision_notes": "ok"}, headers=headers)
    assert decide().status_code == 403
    moved = rbac_env.client.patch(f"/api/admin/users/{apac_id}", json={"region": "India"}, headers=admin)
    assert moved.status_code == 200, moved.text
    assert decide().status_code == 200


# -----------------------------------------------------------------------------
# Scenario 6: Self-approval prevention: User who created proposal cannot approve
# their own proposal (returns 403 Forbidden)
# -----------------------------------------------------------------------------
def test_6_self_approval_prevention_forbidden_403(rbac_env):
    with rbac_env.Session() as s:
        # Give user 2 (Sales, who created Proposal 1) the business_head role temporarily
        s.add(UserRole(user_id=2, role_id=rbac_env.roles["business_head"].id))
        s.commit()

    token = rbac_env.tokens["sales"]
    headers = auth_header(token)

    # User 2 attempting to approve Proposal 1 (created_by_user_id = 2)
    res = rbac_env.client.post(
        "/api/proposals/1/approvals/1/decision",
        json={"decision": "approved", "decision_notes": "Self approval attempt"},
        headers=headers,
    )
    assert res.status_code == 403
    assert "cannot approve their own" in res.json()["detail"]


# -----------------------------------------------------------------------------
# Scenario 7: Legal user can view proposals, edit content, and approve Level 2 Legal
# -----------------------------------------------------------------------------
def test_7_legal_user_authorized_workflow(rbac_env):
    token = rbac_env.tokens["legal"]
    headers = auth_header(token)

    # View proposal
    res = rbac_env.client.get("/api/proposals/1", headers=headers)
    assert res.status_code == 200

    # Edit content
    res = rbac_env.client.put(
        "/api/proposals/1/content",
        json={"terms_conditions": "Modified payment terms by Legal"},
        headers=headers,
    )
    assert res.status_code == 200, f"Error: {res.status_code} - {res.text}"

    # Mark stage 1 (L1) as approved so workflow advances to stage 2 (L2 Legal)
    with rbac_env.Session() as s:
        s.get(Approval, 1).status = "approved"
        s.commit()

    # Approve L2 Legal stage (Approval ID 2)
    res = rbac_env.client.post(
        "/api/proposals/1/approvals/2/decision",
        json={"decision": "approved", "decision_notes": "Legal clauses accepted"},
        headers=headers,
    )
    assert res.status_code == 200, f"Error: {res.status_code} - {res.text}"
    assert res.json()["decision"] == "approved"


# -----------------------------------------------------------------------------
# Scenario 8: Legal user cannot approve Level 1 or Level 2 CFO stage
# -----------------------------------------------------------------------------
def test_8_legal_user_cannot_approve_l1_or_l2_cfo_403(rbac_env):
    token = rbac_env.tokens["legal"]
    headers = auth_header(token)

    # Attempt to approve L1 (Approval ID 1) -> 403
    res_l1 = rbac_env.client.post(
        "/api/proposals/1/approvals/1/decision",
        json={"decision": "approved"},
        headers=headers,
    )
    assert res_l1.status_code == 403

    # Attempt to approve L2 CFO (Approval ID 3) -> 403
    res_cfo = rbac_env.client.post(
        "/api/proposals/1/approvals/3/decision",
        json={"decision": "approved"},
        headers=headers,
    )
    assert res_cfo.status_code == 403


# -----------------------------------------------------------------------------
# Scenario 9: CFO user can view proposals and approve Level 2 CFO stage
# -----------------------------------------------------------------------------
def test_9_cfo_user_authorized_approval(rbac_env):
    token = rbac_env.tokens["cfo"]
    headers = auth_header(token)

    # View proposal
    res = rbac_env.client.get("/api/proposals/1", headers=headers)
    assert res.status_code == 200

    # Advance earlier stages so CFO can approve stage 3 (L2 CFO)
    with rbac_env.Session() as s:
        s.get(Approval, 1).status = "approved"
        s.get(Approval, 2).status = "approved"
        s.commit()

    # Approve L2 CFO stage (Approval ID 3)
    res = rbac_env.client.post(
        "/api/proposals/1/approvals/3/decision",
        json={"decision": "approved", "decision_notes": "Commercial margin approved"},
        headers=headers,
    )
    assert res.status_code == 200
    assert res.json()["decision"] == "approved"


# -----------------------------------------------------------------------------
# Scenario 10: CFO user cannot approve Level 1 or Level 2 Legal stage
# -----------------------------------------------------------------------------
def test_10_cfo_user_cannot_approve_l1_or_l2_legal_403(rbac_env):
    token = rbac_env.tokens["cfo"]
    headers = auth_header(token)

    # Attempt to approve L1 -> 403
    res_l1 = rbac_env.client.post(
        "/api/proposals/1/approvals/1/decision",
        json={"decision": "approved"},
        headers=headers,
    )
    assert res_l1.status_code == 403

    # Attempt to approve L2 Legal -> 403
    res_legal = rbac_env.client.post(
        "/api/proposals/1/approvals/2/decision",
        json={"decision": "approved"},
        headers=headers,
    )
    assert res_legal.status_code == 403


# -----------------------------------------------------------------------------
# Scenario 11: CCXO user can view proposals and approval history, but cannot edit or approve
# -----------------------------------------------------------------------------
def test_11_ccxo_view_only_restrictions(rbac_env):
    token = rbac_env.tokens["ccxo"]
    headers = auth_header(token)

    # View proposal & activity -> 200
    assert rbac_env.client.get("/api/proposals/1", headers=headers).status_code == 200
    assert rbac_env.client.get("/api/proposals/1/activity", headers=headers).status_code == 200

    # Edit configurator -> 403
    assert rbac_env.client.patch("/api/proposals/1", json={"contract_term_months": 12}, headers=headers).status_code == 403

    # Edit content -> 403
    assert rbac_env.client.put("/api/proposals/1/content", json={"executive_summary": "Bad"}, headers=headers).status_code == 403

    # Submit proposal -> 403
    assert rbac_env.client.post("/api/proposals/1/submit", json={"notes": "Submit"}, headers=headers).status_code == 403

    # Approve stage -> 403
    assert rbac_env.client.post("/api/proposals/1/approvals/1/decision", json={"decision": "approved"}, headers=headers).status_code == 403


# -----------------------------------------------------------------------------
# Scenario 12: Admin user has every page permission, but cannot approve proposals
# -----------------------------------------------------------------------------
def test_12_admin_user_privileges_and_limits(rbac_env):
    token = rbac_env.tokens["admin"]
    headers = auth_header(token)

    # Admin screens access -> 200
    assert rbac_env.client.get("/api/admin/users", headers=headers).status_code == 200
    assert rbac_env.client.get("/api/admin/roles-permissions", headers=headers).status_code == 200
    assert rbac_env.client.get("/api/admin/workflow", headers=headers).status_code == 200

    # Masters mutation access -> 200 or 201
    res_cat = rbac_env.client.post(
        "/api/catalogue/families",
        json={"code": "ADMIN_TEST", "name": "Admin Test Family", "status": "active"},
        headers=headers,
    )
    assert res_cat.status_code in (200, 201)

    # Every permission except the approval decisions
    from app.services.permission_service import PERMISSION_CODES, STAGE_PERMISSION
    held = set(rbac_env.client.get("/api/admin/me", headers=headers).json()["permissions"])
    assert held == PERMISSION_CODES - set(STAGE_PERMISSION.values())

    # Approve stage -> 403 (Admin is NOT an approval authority)
    res_appr = rbac_env.client.post("/api/proposals/1/approvals/1/decision", json={"decision": "approved"}, headers=headers)
    assert res_appr.status_code == 403


# -----------------------------------------------------------------------------
# Scenario 13: Unauthenticated request to mutating master/catalogue/packs/rates returns 401
# -----------------------------------------------------------------------------
def test_13_unauthenticated_master_mutations_rejected_401(rbac_env):
    assert rbac_env.client.post("/api/catalogue/families", json={"code": "X", "name": "X"}).status_code == 401
    assert rbac_env.client.post("/api/packs", json={"code": "X", "name": "X"}).status_code == 401
    assert rbac_env.client.post("/api/rates/rate-cards", json={"code": "X", "name": "X"}).status_code == 401


# -----------------------------------------------------------------------------
# Scenario 14: Non-admin user attempting to create/update catalogue/packs/rates returns 403 Forbidden
# -----------------------------------------------------------------------------
def test_14_non_admin_master_mutations_forbidden_403(rbac_env):
    token = rbac_env.tokens["sales"]
    headers = auth_header(token)

    res = rbac_env.client.post(
        "/api/catalogue/families",
        json={"code": "SALES_UNAUTH", "name": "Unauthorized Family"},
        headers=headers,
    )
    assert res.status_code == 403


# -----------------------------------------------------------------------------
# Scenario 15: Insecure fallback test: Submitting without Bearer token or acting user returns 401
# (no fallback to user 1)
# -----------------------------------------------------------------------------
def test_15_insecure_fallback_rejected_401(rbac_env):
    # Attempt submit with payload attempting to inject acting_user_id
    res = rbac_env.client.post(
        "/api/proposals/1/submit",
        json={"acting_user_id": 1, "notes": "Hacked submit"},
    )
    assert res.status_code == 401


# -----------------------------------------------------------------------------
# Scenario 16: Token impersonation: Bearer token wins over spoofed X-User-Id header
# -----------------------------------------------------------------------------
def test_16_token_impersonation_prevention(rbac_env):
    sales_token = rbac_env.tokens["sales"]
    # Send Sales token with spoofed X-User-Id claiming to be Admin (User 1)
    headers = {**auth_header(sales_token), "X-User-Id": "1"}

    res = rbac_env.client.get("/api/admin/users", headers=headers)
    assert res.status_code == 403


# -----------------------------------------------------------------------------
# Scenario 17: DEALDESK_ALLOW_USER_ID_HEADER disabled by default & when false
# -----------------------------------------------------------------------------
def test_17_allow_user_id_header_switch(rbac_env, monkeypatch):
    # Disabled by default (when unset)
    assert rbac_env.client.get("/api/admin/users", headers={"X-User-Id": "1"}).status_code == 401

    monkeypatch.setenv("DEALDESK_ALLOW_USER_ID_HEADER", "false")
    # Header-only authentication rejected
    res = rbac_env.client.get("/api/admin/users", headers={"X-User-Id": "1"})
    assert res.status_code == 401


# -----------------------------------------------------------------------------
# Scenario 18: Recall authorization: Only proposal submitter/author can recall proposal
# -----------------------------------------------------------------------------
def test_18_recall_authorization_only_submitter(rbac_env):
    with rbac_env.Session() as s:
        p = s.get(Proposal, 1)
        p.status = "submitted"
        s.commit()

    # Sales2 (User 9) did NOT create Proposal 1 (created_by_user_id is 2)
    token_sales2 = rbac_env.tokens["sales2"]
    res_unauth = rbac_env.client.post(
        "/api/proposals/1/recall",
        json={"reason": "Trying to recall someone else's proposal"},
        headers=auth_header(token_sales2),
    )
    assert res_unauth.status_code == 403
    assert "Only the proposal submitter can recall" in res_unauth.json()["detail"]

    # Creator (Sales, User 2) can recall
    token_sales = rbac_env.tokens["sales"]
    res_auth = rbac_env.client.post(
        "/api/proposals/1/recall",
        json={"reason": "Author recall"},
        headers=auth_header(token_sales),
    )
    assert res_auth.status_code == 200
    assert res_auth.json()["proposal_status"] == "draft"


# -----------------------------------------------------------------------------
# Scenario 19: HubSpot import permission: Only Sales, Presales and Admin can invoke /api/integrations/hubspot/import
# -----------------------------------------------------------------------------
def test_19_hubspot_import_permissions(rbac_env):
    # Non-authorized roles: Legal, CFO, CCXO, Business Head -> 403
    for role_key in ("legal", "cfo", "ccxo", "bh_india"):
        token = rbac_env.tokens[role_key]
        res = rbac_env.client.post(
            "/api/integrations/hubspot/import",
            json={"hubspot_deal_id": "12345"},
            headers=auth_header(token),
        )
        assert res.status_code == 403, f"Role {role_key} should be forbidden from importing HubSpot deals"

    # Authorized roles: Sales, Presales and Admin have permission (mock deal import to avoid external API calls)
    with patch("app.api.routes.hubspot.import_deal_to_proposal") as mock_import:
        mock_import.return_value = {"proposal_id": 1, "status": "imported"}

        for role_key in ("sales", "presales", "admin"):
            token = rbac_env.tokens[role_key]
            res = rbac_env.client.post(
                "/api/integrations/hubspot/import",
                json={"hubspot_deal_id": "12345"},
                headers=auth_header(token),
            )
            assert res.status_code == 200, f"Role {role_key} should be allowed to import HubSpot deals"
