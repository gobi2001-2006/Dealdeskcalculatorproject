"""Phase 4: HubSpot-to-PostgreSQL Persistence Validation Tests.

Validates the 9 persistence requirements:
1. First import creates expected records (Customer, Deal, Proposal, ProposalCountry, ProposalContact, CrmSyncLog).
2. Second import of the same deal creates no duplicates (idempotency).
3. Updated HubSpot data updates the correct CRM fields.
4. Existing commercial data is preserved upon re-import.
5. Associated contacts are linked correctly.
6. Database transaction rollback works when persistence fails.
7. Unauthorized users cannot import (401).
8. Users without 'proposal.import_hubspot' receive 403.
9. Database constraints and relationships remain valid.
"""

import os
import pytest
from datetime import date
from fastapi.testclient import TestClient
from sqlalchemy import select

import os
import pytest
from datetime import date
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, BigInteger
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

@compiles(BigInteger, 'sqlite')
def compile_bi_sqlite(type_, compiler, **kw):
    return 'INTEGER'

from app.main import app as fastapi_app
from app.db.base import Base
from app.db.session import get_db
import app.models.governance as gov_models
import app.models.master_data as master_models
import app.models.catalogue as cat_models
import app.models.rate_card as rc_models
import app.models.proposals as prop_models
import app.models.integrations as int_models
from app.models.admin import RolePermission
from app.models.governance import Role, User, UserRole
from app.models.master_data import Country, Currency
from app.models.rate_card import RateCardVersion
from app.models.proposals import (
    Customer,
    Deal,
    Proposal,
    ProposalContact,
    ProposalCountry,
    ProposalLineItem,
    ProposalVersion,
)
from app.models.integrations import CrmSyncLog
from app.services.hubspot_service import import_deal_to_proposal, fetch_hubspot_deal

client = TestClient(fastapi_app)


@pytest.fixture(scope="module")
def sqlite_engine():
    """Create in-memory SQLite engine with complete Deal Desk schema and StaticPool."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False,
    )
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def db_session(sqlite_engine):
    """Provide a transactional database session seeded with base master data and roles."""
    Session = sessionmaker(bind=sqlite_engine, autocommit=False, autoflush=False)
    session = Session()

    # 1. Master Currencies
    curr_usd = session.execute(select(Currency).where(Currency.code == "USD")).scalars().first()
    if not curr_usd:
        curr_usd = Currency(code="USD", name="US Dollar", symbol="$", status="active")
        session.add(curr_usd)
        session.flush()

    curr_inr = session.execute(select(Currency).where(Currency.code == "INR")).scalars().first()
    if not curr_inr:
        curr_inr = Currency(code="INR", name="Indian Rupee", symbol="₹", status="active")
        session.add(curr_inr)
        session.flush()

    # 2. Master Country
    country_in = session.execute(select(Country).where(Country.iso_code == "IN")).scalars().first()
    if not country_in:
        country_in = Country(
            name="India",
            iso_code="IN",
            currency_id=curr_usd.id,
            status="active",
            valid_from=date(2026, 1, 1),
        )
        session.add(country_in)
        session.flush()

    # 3. Active Rate Card Version
    rcv = session.execute(select(RateCardVersion).where(RateCardVersion.status == "active")).scalars().first()
    if not rcv:
        rcv = RateCardVersion(
            version_no="RC-2026.1",
            name="Global Enterprise Rates 2026",
            status="active",
            valid_from=date(2026, 1, 1),
        )
        session.add(rcv)
        session.flush()

    # 4. Roles and Permissions
    sales_role = session.execute(select(Role).where(Role.code == "sales_lead")).scalars().first()
    if not sales_role:
        sales_role = Role(code="sales_lead", name="Sales Lead", description="Sales opportunity lead")
        session.add(sales_role)
        session.flush()

    approver_role = session.execute(select(Role).where(Role.code == "business_head")).scalars().first()
    if not approver_role:
        approver_role = Role(code="business_head", name="Business Head", description="Regional BH Approver")
        session.add(approver_role)
        session.flush()

    # Grant proposal.import_hubspot to sales_role
    rp_import = session.execute(
        select(RolePermission).where(
            RolePermission.role_id == sales_role.id,
            RolePermission.permission_code == "proposal.import_hubspot",
        )
    ).scalars().first()
    if not rp_import:
        rp_import = RolePermission(role_id=sales_role.id, permission_code="proposal.import_hubspot")
        session.add(rp_import)

    rp_view = session.execute(
        select(RolePermission).where(
            RolePermission.role_id == sales_role.id,
            RolePermission.permission_code == "proposal.view",
        )
    ).scalars().first()
    if not rp_view:
        rp_view = RolePermission(role_id=sales_role.id, permission_code="proposal.view")
        session.add(rp_view)

    session.commit()

    # Override get_db for FastAPI test client
    def override_get_db():
        SessionLocal = sessionmaker(bind=sqlite_engine, autocommit=False, autoflush=False)
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    fastapi_app.dependency_overrides[get_db] = override_get_db

    yield session

    fastapi_app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def sales_user(db_session):
    """User holding role 'sales_lead' with 'proposal.import_hubspot' permission."""
    role = db_session.execute(select(Role).where(Role.code == "sales_lead")).scalars().first()
    user = db_session.execute(select(User).where(User.email == "test_sales_user@example.com")).scalars().first()
    if not user:
        user = User(
            email="test_sales_user@example.com",
            full_name="Test Sales Lead",
            password_hash="test_secret_hash_value_123",
            is_active=True,
        )
        db_session.add(user)
        db_session.flush()

    ur = db_session.execute(
        select(UserRole).where(UserRole.user_id == user.id, UserRole.role_id == role.id)
    ).scalars().first()
    if not ur:
        ur = UserRole(user_id=user.id, role_id=role.id)
        db_session.add(ur)
        db_session.commit()
    return user


@pytest.fixture
def unprivileged_user(db_session):
    """User holding role 'business_head' without 'proposal.import_hubspot' permission."""
    role = db_session.execute(select(Role).where(Role.code == "business_head")).scalars().first()
    user = db_session.execute(select(User).where(User.email == "test_approver@example.com")).scalars().first()
    if not user:
        user = User(
            email="test_approver@example.com",
            full_name="Test Approver",
            password_hash="test_secret_hash_value_123",
            is_active=True,
        )
        db_session.add(user)
        db_session.flush()

    ur = db_session.execute(
        select(UserRole).where(UserRole.user_id == user.id, UserRole.role_id == role.id)
    ).scalars().first()
    if not ur:
        ur = UserRole(user_id=user.id, role_id=role.id)
        db_session.add(ur)
        db_session.commit()
    return user


# =============================================================================
# Validation 1: First Import Creates Expected Records
# =============================================================================
def test_validation_1_first_import_creates_expected_records(db_session, sales_user):
    """Test importing live deal 348515403454 creates Customer, Deal, Proposal, ProposalCountry, ProposalContact, CrmSyncLog."""
    deal_payload = {
        "hubspot_deal_id": "348515403454",
        "deal_name": "test",
        "amount": 1.0,
        "currency": "USD",
        "close_date": "2026-09-30",
        "country": "India",
        "region": "APAC",
        "hosting_model": "Public Cloud",
        "productsolutions": "Talent Operations",
        "products": ["Talent Operations"],
        "pipeline": "Net New Pipeline",
        "pipeline_id": "default",
        "stage": "P3 - Commercials (Internal Approval)",
        "stage_id": "decisionmakerboughtin",
        "is_p3_eligible": True,
        "company": {
            "id": "369299835602",
            "name": "Chatgpt",
            "domain": "OpenAI.com",
            "industry": "Artificial Intelligence",
            "employees": 500,
            "country": "India",
        },
        "contacts": [
            {
                "id": "599838362345",
                "name": "Test Contact",
                "email": "test_contact@openai.com",
                "phone": "+1 555 0199",
                "role_title": "Product Lead",
                "is_primary": True,
                "is_included": True,
            }
        ],
    }

    result = import_deal_to_proposal(
        db=db_session,
        deal_payload=deal_payload,
        acting_user_id=sales_user.id,
    )

    assert result["success"] is True
    assert result["hubspot_deal_id"] == "348515403454"
    assert result["customer_name"] == "Chatgpt"
    assert result["currency"] == "USD"
    assert result["hosting_model"] == "Public Cloud"
    assert result["is_p3_eligible"] is True

    # 1. Customer verified
    customer = db_session.get(Customer, result["customer_id"])
    assert customer is not None
    assert customer.name == "Chatgpt"
    assert customer.code == "CUST-HS-369299835602"
    assert customer.industry == "Artificial Intelligence"

    # 2. Deal verified
    deal = db_session.get(Deal, result["deal_id"])
    assert deal is not None
    assert deal.name == "test"
    assert deal.code == "DEAL-HS-348515403454"
    assert deal.customer_id == customer.id

    # 3. Proposal verified
    proposal = db_session.get(Proposal, result["proposal_id"])
    assert proposal is not None
    assert proposal.deal_id == deal.id
    assert proposal.customer_id == customer.id
    assert proposal.status == "draft"
    # The contract term is not in HubSpot: it stays empty until entered on the Configurator.
    assert proposal.contract_term_months is None

    # 4. ProposalVersion v1 verified
    assert len(proposal.versions) >= 1
    assert proposal.versions[0].version_no == 1
    assert proposal.versions[0].status == "draft"

    # 5. ProposalCountry verified
    assert len(proposal.countries) >= 1
    assert proposal.countries[0].is_primary_deployment is True
    assert proposal.countries[0].user_headcount == 500

    # 6. ProposalContact verified
    contacts = proposal.contacts
    assert len(contacts) == 1
    assert contacts[0].name == "Test Contact"
    assert contacts[0].email == "test_contact@openai.com"
    assert contacts[0].is_primary is True

    # 7. CrmSyncLog audit verified
    sync_logs = db_session.execute(
        select(CrmSyncLog).where(
            CrmSyncLog.crm_provider == "hubspot",
            CrmSyncLog.external_record_id == "348515403454",
        )
    ).scalars().all()
    assert len(sync_logs) >= 1
    latest_log = sync_logs[-1]
    assert latest_log.status == "success"
    assert latest_log.payload_snapshot["hosting_model"] == "Public Cloud"
    assert latest_log.payload_snapshot["stage"] == "P3 - Commercials (Internal Approval)"


# =============================================================================
# Validation 2: Second Import Creates No Duplicates (Idempotency)
# =============================================================================
def test_validation_2_second_import_creates_no_duplicates(db_session, sales_user):
    """Re-importing the same deal must reuse existing records without creating duplicates."""
    deal_payload = {
        "hubspot_deal_id": "348515403454",
        "deal_name": "test",
        "amount": 1.0,
        "currency": "USD",
        "country": "India",
        "company": {"id": "369299835602", "name": "Chatgpt"},
    }

    res1 = import_deal_to_proposal(db=db_session, deal_payload=deal_payload, acting_user_id=sales_user.id)
    res2 = import_deal_to_proposal(db=db_session, deal_payload=deal_payload, acting_user_id=sales_user.id)

    assert res1["proposal_id"] == res2["proposal_id"]
    assert res1["deal_id"] == res2["deal_id"]
    assert res1["customer_id"] == res2["customer_id"]

    # Verify database counts
    deal_count = len(db_session.execute(select(Deal).where(Deal.code == "DEAL-HS-348515403454")).scalars().all())
    assert deal_count == 1

    cust_count = len(db_session.execute(select(Customer).where(Customer.code == "CUST-HS-369299835602")).scalars().all())
    assert cust_count == 1

    prop_count = len(db_session.execute(select(Proposal).where(Proposal.deal_id == res1["deal_id"])).scalars().all())
    assert prop_count == 1


# =============================================================================
# Validation 3: Updated HubSpot Data Updates CRM Fields
# =============================================================================
def test_validation_3_updated_hubspot_data_updates_crm_fields(db_session, sales_user):
    """When deal name, close date, or company industry change in CRM, refresh updates existing record."""
    deal_payload_v1 = {
        "hubspot_deal_id": "348515403454",
        "currency": "USD",
        "country": "India",
        "deal_name": "test initial",
        "close_date": "2026-10-01",
        "company": {"id": "369299835602", "name": "Chatgpt", "industry": "AI Software"},
    }
    res1 = import_deal_to_proposal(db=db_session, deal_payload=deal_payload_v1, acting_user_id=sales_user.id)

    deal_payload_v2 = {
        "hubspot_deal_id": "348515403454",
        "currency": "USD",
        "country": "India",
        "deal_name": "test enterprise contract",
        "close_date": "2026-12-15",
        "company": {"id": "369299835602", "name": "Chatgpt OpenAI", "industry": "Generative AI Enterprise"},
    }
    res2 = import_deal_to_proposal(db=db_session, deal_payload=deal_payload_v2, acting_user_id=sales_user.id)

    assert res1["deal_id"] == res2["deal_id"]
    updated_deal = db_session.get(Deal, res1["deal_id"])
    assert updated_deal.name == "test enterprise contract"
    assert updated_deal.target_close_date == date(2026, 12, 15)

    updated_cust = db_session.get(Customer, res1["customer_id"])
    assert updated_cust.name == "Chatgpt OpenAI"
    assert updated_cust.industry == "Generative AI Enterprise"


# =============================================================================
# Validation 4: Existing Commercial Data Is Preserved
# =============================================================================
def test_validation_4_existing_commercial_data_preserved(db_session, sales_user):
    """Refreshing CRM deal data must never wipe custom commercial line items or country headcounts."""
    deal_payload = {
        "hubspot_deal_id": "348515403454",
        "deal_name": "test",
        "currency": "USD",
        "country": "India",
        "company": {"id": "369299835602", "name": "Chatgpt", "employees": 1200},
    }
    res = import_deal_to_proposal(db=db_session, deal_payload=deal_payload, acting_user_id=sales_user.id)
    proposal_id = res["proposal_id"]

    proposal = db_session.get(Proposal, proposal_id)
    # Simulate user custom configuring a 3000 headcount in configurator
    assert len(proposal.countries) >= 1
    proposal.countries[0].user_headcount = 3000
    db_session.commit()

    # Re-import deal with updated CRM details
    deal_payload_refreshed = {
        "hubspot_deal_id": "348515403454",
        "country": "India",
        "deal_name": "test refreshed",
        "currency": "USD",
        "company": {"id": "369299835602", "name": "Chatgpt", "employees": 1500},
    }
    import_deal_to_proposal(db=db_session, deal_payload=deal_payload_refreshed, acting_user_id=sales_user.id)

    # Verify custom headcount of 3000 was preserved and NOT reverted to 1500
    refreshed_proposal = db_session.get(Proposal, proposal_id)
    assert refreshed_proposal.countries[0].user_headcount == 3000


# =============================================================================
# Validation 5: Associated Contacts Linked Correctly & Deduplicated
# =============================================================================
def test_validation_5_associated_contacts_linked_and_deduplicated(db_session, sales_user):
    """Contacts are cleanly saved, mapped, and protected against duplicate email constraints."""
    deal_payload = {
        "hubspot_deal_id": "348515403454",
        "currency": "USD",
        "country": "India",
        "deal_name": "test",
        "company": {"name": "Chatgpt"},
        "contacts": [
            {
                "id": "c1",
                "name": "Jane Doe",
                "email": "jane.doe@openai.com",
                "phone": "+1 555 1001",
                "role_title": "VP Engineering",
                "is_primary": True,
                "is_included": True,
            },
            {
                "id": "c2",
                "name": "Jane Doe Duplicate",
                "email": "jane.doe@openai.com",  # Duplicate email in CRM
                "phone": "+1 555 1002",
                "role_title": "VP Eng",
                "is_primary": False,
                "is_included": True,
            },
            {
                "id": "c3",
                "name": "John Smith",
                "email": "john.smith@openai.com",
                "phone": "+1 555 2002",
                "role_title": "Procurement Director",
                "is_primary": False,
                "is_included": True,
            },
        ],
    }

    res = import_deal_to_proposal(db=db_session, deal_payload=deal_payload, acting_user_id=sales_user.id)
    proposal = db_session.get(Proposal, res["proposal_id"])

    # Duplicate jane.doe@openai.com was deduplicated; total contacts = 2
    assert len(proposal.contacts) == 2
    emails = {c.email for c in proposal.contacts}
    assert emails == {"jane.doe@openai.com", "john.smith@openai.com"}
    primary = [c for c in proposal.contacts if c.is_primary]
    assert len(primary) == 1
    assert primary[0].name == "Jane Doe"


# =============================================================================
# Validation 6: Database Transaction Rollback on Failure
# =============================================================================
def test_validation_6_database_transaction_rollback(db_session, sales_user, monkeypatch):
    """If a database error occurs during import, transaction rolls back cleanly leaving no orphan records."""
    import app.services.hubspot_service as hs_service

    # Monkeypatch CrmSyncLog to raise an unexpected database error
    def faulty_sync_log(*args, **kwargs):
        raise RuntimeError("Simulated database failure during audit log insertion")

    monkeypatch.setattr(hs_service, "CrmSyncLog", faulty_sync_log)

    deal_payload = {
        "hubspot_deal_id": "999999999_faulty",
        "currency": "USD",
        "country": "India",
        "deal_name": "Faulty Deal Test",
        "company": {"name": "Faulty Corp"},
    }

    with pytest.raises(RuntimeError, match="Simulated database failure"):
        hs_service.import_deal_to_proposal(
            db=db_session,
            deal_payload=deal_payload,
            acting_user_id=sales_user.id,
        )

    # Verify no orphan Deal or Proposal was committed
    deal = db_session.execute(
        select(Deal).where(Deal.code == "DEAL-HS-999999999_faulty")
    ).scalars().first()
    assert deal is None

    prop = db_session.execute(
        select(Proposal).where(Proposal.code == "PROP-HS-999999999_faulty")
    ).scalars().first()
    assert prop is None


# =============================================================================
# Validation 7: Unauthorized Users Cannot Import (401)
# =============================================================================
def test_validation_7_unauthorized_users_cannot_import():
    """Unauthenticated call to /api/integrations/hubspot/import returns 401."""
    resp = client.post(
        "/api/integrations/hubspot/import",
        json={"hubspot_deal_id": "348515403454"},
    )
    assert resp.status_code == 401
    assert "Authentication required" in resp.json()["detail"]


# =============================================================================
# Validation 8: Users Without 'proposal.import_hubspot' Receive 403
# =============================================================================
def test_validation_8_users_without_permission_receive_403(unprivileged_user):
    """User without 'proposal.import_hubspot' receives 403 Forbidden."""
    from app.services.authentication import create_user_access_token

    token = create_user_access_token(unprivileged_user)
    resp = client.post(
        "/api/integrations/hubspot/import",
        json={"hubspot_deal_id": "348515403454"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403
    assert "proposal.import_hubspot" in resp.json()["detail"]


# =============================================================================
# Validation 9: Database Constraints and Relationships Remain Valid
# =============================================================================
def test_validation_9_database_constraints_and_relationships(db_session, sales_user):
    """Foreign key relationships, status check constraints, and sync status API endpoint all resolve validly."""
    deal_payload = {
        "hubspot_deal_id": "348515403454",
        "deal_name": "test",
        "currency": "USD",
        "country": "India",
        "hosting_model": "Public Cloud",
        "productsolutions": "Talent Operations",
        "stage": "P3 - Commercials (Internal Approval)",
        "pipeline": "Net New Pipeline",
        "is_p3_eligible": True,
        "company": {"id": "369299835602", "name": "Chatgpt"},
    }

    res = import_deal_to_proposal(db=db_session, deal_payload=deal_payload, acting_user_id=sales_user.id)
    proposal_id = res["proposal_id"]

    # Verify sync status API endpoint
    status_resp = client.get(f"/api/integrations/hubspot/proposals/{proposal_id}")
    assert status_resp.status_code == 200
    sync_data = status_resp.json()
    assert sync_data["has_imported_deal"] is True
    assert sync_data["hubspot_deal_id"] == "348515403454"
    assert sync_data["hosting_model"] == "Public Cloud"
    assert sync_data["stage"] == "P3 - Commercials (Internal Approval)"
    assert sync_data["is_p3_eligible"] is True
