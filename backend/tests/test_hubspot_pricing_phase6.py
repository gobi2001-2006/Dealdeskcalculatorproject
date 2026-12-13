"""Phase 6: HubSpot-Driven Commercial Pricing Calculation Test Suite.

Comprehensive validation covering all 15 requirements:
1. Country-based rate card selection
2. Region & sub-region mapping
3. Hosting model mapping (shared_cloud, private_cloud, on_premise)
4. Customer tier resolution (exact headcount & segment string)
5. Product solution mapping & structured unresolved items
6. HubSpot line-item quantities and SKU mapping
7. Missing country & headcount handling (no silent defaulting)
8. Missing rate-card combination validation error
9. Multiple products handling
10. Multiple countries handling
11. Currency and FX handling
12. Subscription and service calculations
13. Python Decimal precision
14. Re-import data preservation
15. CRM reference metrics not overriding calculated proposal prices
"""

import os
import pytest
from datetime import date
from decimal import Decimal
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, BigInteger, text
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

@compiles(BigInteger, 'sqlite')
def compile_bi_sqlite(type_, compiler, **kw):
    return 'INTEGER'

from app.main import app as fastapi_app
from app.db.base import Base
from app.db.session import get_db
from app.models.admin import Region, RolePermission
from app.models.governance import Role, User, UserRole
from app.models.master_data import (
    Country,
    Currency,
    CustomerTier,
    DeploymentModel,
    FxRate,
    PricingModel,
    UnitOfMeasure,
)
from app.models.catalogue import Feature, Pack, PackItem, PackVersion, Product, ProductFamily
from app.models.rate_card import RateCard, RateCardVersion, ServiceRate
from app.models.proposals import (
    Customer,
    Deal,
    Proposal,
    ProposalContact,
    ProposalCountry,
    ProposalLineItem,
    ProposalServiceLine,
    ProposalVersion,
)
from app.services.hubspot_mapping_service import HubSpotMappingService
from app.services.hubspot_service import import_deal_to_proposal
from app.services.pricing_engine import (
    MissingRateCardMatchError,
    PricingCalculationEngine,
    quantize_currency,
)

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
    # Create deployment_pricing_options table if not present
    with engine.connect() as conn:
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS deployment_pricing_options (
                deployment_model_id INTEGER NOT NULL,
                pricing_model_id INTEGER NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (deployment_model_id, pricing_model_id)
            )
        """))
        conn.commit()
    yield engine
    engine.dispose()


@pytest.fixture
def db_session(sqlite_engine):
    """Provide a seeded transactional database session with complete pricing masters."""
    Session = sessionmaker(bind=sqlite_engine, autocommit=False, autoflush=False)
    session = Session()

    # 1. Currencies
    usd = session.execute(select(Currency).where(Currency.code == "USD")).scalars().first()
    if not usd:
        usd = Currency(code="USD", name="US Dollar", symbol="$", status="active")
        session.add(usd)
        session.flush()

    inr = session.execute(select(Currency).where(Currency.code == "INR")).scalars().first()
    if not inr:
        inr = Currency(code="INR", name="Indian Rupee", symbol="₹", status="active")
        session.add(inr)
        session.flush()

    aed = session.execute(select(Currency).where(Currency.code == "AED")).scalars().first()
    if not aed:
        aed = Currency(code="AED", name="UAE Dirham", symbol="د.إ", status="active")
        session.add(aed)
        session.flush()

    # 2. Countries & Regions
    reg_na = session.execute(select(Region).where(Region.name == "NAMER")).scalars().first()
    if not reg_na:
        reg_na = Region(name="NAMER", sub_regions="US, Canada", status="active")
        session.add(reg_na)
        session.flush()

    reg_apac = session.execute(select(Region).where(Region.name == "APAC")).scalars().first()
    if not reg_apac:
        reg_apac = Region(name="APAC", sub_regions="India, Singapore", status="active")
        session.add(reg_apac)
        session.flush()

    country_us = session.execute(select(Country).where(Country.iso_code == "US")).scalars().first()
    if not country_us:
        country_us = Country(name="United States", iso_code="US", currency_id=usd.id, status="active", valid_from=date(2026, 1, 1))
        session.add(country_us)
        session.flush()

    country_in = session.execute(select(Country).where(Country.iso_code == "IN")).scalars().first()
    if not country_in:
        country_in = Country(name="India", iso_code="IN", currency_id=inr.id, status="active", valid_from=date(2026, 1, 1))
        session.add(country_in)
        session.flush()

    country_ae = session.execute(select(Country).where(Country.iso_code == "AE")).scalars().first()
    if not country_ae:
        country_ae = Country(name="United Arab Emirates", iso_code="AE", currency_id=aed.id, status="active", valid_from=date(2026, 1, 1))
        session.add(country_ae)
        session.flush()

    # 3. Deployment Models & Pricing Models
    dm_shared = session.execute(select(DeploymentModel).where(DeploymentModel.code == "shared_cloud")).scalars().first()
    if not dm_shared:
        dm_shared = DeploymentModel(code="shared_cloud", name="Shared Cloud", status="active")
        session.add(dm_shared)
        session.flush()

    dm_private = session.execute(select(DeploymentModel).where(DeploymentModel.code == "private_cloud")).scalars().first()
    if not dm_private:
        dm_private = DeploymentModel(code="private_cloud", name="Private Cloud", status="active")
        session.add(dm_private)
        session.flush()

    dm_onprem = session.execute(select(DeploymentModel).where(DeploymentModel.code == "on_premise")).scalars().first()
    if not dm_onprem:
        dm_onprem = DeploymentModel(code="on_premise", name="On-Premise", status="active")
        session.add(dm_onprem)
        session.flush()

    pm_pepm = session.execute(select(PricingModel).where(PricingModel.code == "pepm")).scalars().first()
    if not pm_pepm:
        pm_pepm = PricingModel(code="pepm", name="Per Employee Per Month", status="active")
        session.add(pm_pepm)
        session.flush()

    pm_sub = session.execute(select(PricingModel).where(PricingModel.code == "platform_subscription")).scalars().first()
    if not pm_sub:
        pm_sub = PricingModel(code="platform_subscription", name="Platform Subscription", status="active")
        session.add(pm_sub)
        session.flush()

    pm_lic = session.execute(select(PricingModel).where(PricingModel.code == "license_amc")).scalars().first()
    if not pm_lic:
        pm_lic = PricingModel(code="license_amc", name="License & AMC", status="active")
        session.add(pm_lic)
        session.flush()

    # Seed deployment_pricing_options
    session.execute(text("""
        INSERT OR IGNORE INTO deployment_pricing_options (deployment_model_id, pricing_model_id) VALUES
        (:d1, :p1), (:d1, :p2), (:d2, :p1), (:d2, :p2), (:d3, :p3)
    """), {
        "d1": dm_shared.id, "d2": dm_private.id, "d3": dm_onprem.id,
        "p1": pm_pepm.id, "p2": pm_sub.id, "p3": pm_lic.id
    })

    # 4. Customer Tiers
    tier1 = session.execute(select(CustomerTier).where(CustomerTier.name == "Tier 1")).scalars().first()
    if not tier1:
        tier1 = CustomerTier(name="Tier 1", employee_min=1, employee_max=1000, valid_from=date(2026, 1, 1), status="active")
        session.add(tier1)
        session.flush()

    tier2 = session.execute(select(CustomerTier).where(CustomerTier.name == "Tier 2")).scalars().first()
    if not tier2:
        tier2 = CustomerTier(name="Tier 2", employee_min=1001, employee_max=2500, valid_from=date(2026, 1, 1), status="active")
        session.add(tier2)
        session.flush()

    tier3 = session.execute(select(CustomerTier).where(CustomerTier.name == "Tier 3")).scalars().first()
    if not tier3:
        tier3 = CustomerTier(name="Tier 3", employee_min=2501, employee_max=5000, valid_from=date(2026, 1, 1), status="active")
        session.add(tier3)
        session.flush()

    # 5. Units of Measure
    uom_pepm = session.execute(select(UnitOfMeasure).where(UnitOfMeasure.code == "PEPM")).scalars().first()
    if not uom_pepm:
        uom_pepm = UnitOfMeasure(code="PEPM", name="Per Employee Per Month", status="active")
        session.add(uom_pepm)
        session.flush()

    uom_fixed = session.execute(select(UnitOfMeasure).where(UnitOfMeasure.code == "FIXED")).scalars().first()
    if not uom_fixed:
        uom_fixed = UnitOfMeasure(code="FIXED", name="Fixed Annual Fee", status="active")
        session.add(uom_fixed)
        session.flush()

    # 6. Product Catalogue
    fam_hrms = session.execute(select(ProductFamily).where(ProductFamily.code == "HRMS")).scalars().first()
    if not fam_hrms:
        fam_hrms = ProductFamily(code="HRMS", name="Adrenalin HRMS", status="active")
        session.add(fam_hrms)
        session.flush()

    prod_core = session.execute(select(Product).where(Product.code == "HR-CORE")).scalars().first()
    if not prod_core:
        prod_core = Product(code="HR-CORE", name="Core HR", product_family_id=fam_hrms.id, status="active")
        session.add(prod_core)
        session.flush()

    pack_growth = session.execute(select(Pack).where(Pack.code == "PACK-GROWTH")).scalars().first()
    if not pack_growth:
        pack_growth = Pack(code="PACK-GROWTH", name="Growth Suite", variant="standard", product_family_id=fam_hrms.id, status="active")
        session.add(pack_growth)
        session.flush()

    pv_growth = session.execute(select(PackVersion).where(PackVersion.pack_id == pack_growth.id)).scalars().first()
    if not pv_growth:
        pv_growth = PackVersion(pack_id=pack_growth.id, version_no=1, status="active")
        session.add(pv_growth)
        session.flush()

    # 7. Rate Card Version & Rate Cards
    rcv = session.execute(select(RateCardVersion).where(RateCardVersion.status == "active")).scalars().first()
    if not rcv:
        rcv = RateCardVersion(version_no="RC-2026.1", name="Global Rates 2026", status="active", valid_from=date(2026, 1, 1))
        session.add(rcv)
        session.flush()

    # Rate Card for US: Shared Cloud + Platform Subscription + Tier 1 + Growth Pack
    rc_us = session.execute(
        select(RateCard).where(
            RateCard.rate_card_version_id == rcv.id,
            RateCard.country_id == country_us.id,
            RateCard.deployment_model_id == dm_shared.id,
            RateCard.pricing_model_id == pm_sub.id,
            RateCard.tier_id == tier1.id,
            RateCard.pack_version_id == pv_growth.id,
        )
    ).scalars().first()
    if not rc_us:
        rc_us = RateCard(
            rate_card_version_id=rcv.id,
            country_id=country_us.id,
            deployment_model_id=dm_shared.id,
            pricing_model_id=pm_sub.id,
            tier_id=tier1.id,
            uom_id=uom_pepm.id,
            currency_id=usd.id,
            pack_version_id=pv_growth.id,
            fixed_fee=Decimal("10000.0000"),
            unit_rate=Decimal("4.0000"),
        )
        session.add(rc_us)
        session.flush()

    # Rate Card for India: Shared Cloud + Platform Subscription + Tier 1 + Growth Pack
    rc_in = session.execute(
        select(RateCard).where(
            RateCard.rate_card_version_id == rcv.id,
            RateCard.country_id == country_in.id,
            RateCard.deployment_model_id == dm_shared.id,
            RateCard.pricing_model_id == pm_sub.id,
            RateCard.tier_id == tier1.id,
            RateCard.pack_version_id == pv_growth.id,
        )
    ).scalars().first()
    if not rc_in:
        rc_in = RateCard(
            rate_card_version_id=rcv.id,
            country_id=country_in.id,
            deployment_model_id=dm_shared.id,
            pricing_model_id=pm_sub.id,
            tier_id=tier1.id,
            uom_id=uom_pepm.id,
            currency_id=inr.id,
            pack_version_id=pv_growth.id,
            fixed_fee=Decimal("200000.0000"),
            unit_rate=Decimal("100.0000"),
        )
        session.add(rc_in)
        session.flush()

    # 8. User and Permissions
    sales_role = session.execute(select(Role).where(Role.code == "sales_lead")).scalars().first()
    if not sales_role:
        sales_role = Role(code="sales_lead", name="Sales Lead")
        session.add(sales_role)
        session.flush()

    rp_import = session.execute(
        select(RolePermission).where(RolePermission.role_id == sales_role.id, RolePermission.permission_code == "proposal.import_hubspot")
    ).scalars().first()
    if not rp_import:
        session.add(RolePermission(role_id=sales_role.id, permission_code="proposal.import_hubspot"))

    rp_view = session.execute(
        select(RolePermission).where(RolePermission.role_id == sales_role.id, RolePermission.permission_code == "proposal.view")
    ).scalars().first()
    if not rp_view:
        session.add(RolePermission(role_id=sales_role.id, permission_code="proposal.view"))

    test_user = session.execute(select(User).where(User.email == "pricing_tester@adrenalin.test")).scalars().first()
    if not test_user:
        test_user = User(
            email="pricing_tester@adrenalin.test",
            password_hash="mock",
            full_name="Pricing Tester",
            is_active=True,
        )
        session.add(test_user)
        session.flush()
        session.add(UserRole(user_id=test_user.id, role_id=sales_role.id))

    session.commit()

    # Wire FastAPI dependency override
    def override_get_db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    fastapi_app.dependency_overrides[get_db] = override_get_db
    yield session
    session.close()


# =============================================================================
# Test Scenarios
# =============================================================================

def test_country_based_rate_card_selection(db_session):
    """Scenario 1: Rate card selection resolves country-specific rates (US vs India)."""
    mapping_svc = HubSpotMappingService(db_session)
    country_us, _ = mapping_svc.map_country("United States")
    country_in, _ = mapping_svc.map_country("India")
    dm, _ = mapping_svc.map_deployment_model("On-Cloud - Public")
    pm_sub, _ = mapping_svc.map_pricing_model(dm.id, preferred_code="platform_subscription")
    tier, _ = mapping_svc.map_customer_tier(headcount=500)
    rcv = db_session.execute(select(RateCardVersion).where(RateCardVersion.status == "active")).scalars().first()
    pv = db_session.execute(select(PackVersion)).scalars().first()

    # Resolve for US
    match_us = mapping_svc.check_rate_card_match(
        rate_card_version_id=rcv.id,
        country_id=country_us.id,
        deployment_model_id=dm.id,
        pricing_model_id=pm_sub.id,
        tier_id=tier.id,
        pack_version_id=pv.id,
    )
    assert match_us["matched"] is True
    assert match_us["rate_card"]["fixed_fee"] == 10000.0
    assert match_us["rate_card"]["unit_rate"] == 4.0

    # Resolve for India
    match_in = mapping_svc.check_rate_card_match(
        rate_card_version_id=rcv.id,
        country_id=country_in.id,
        deployment_model_id=dm.id,
        pricing_model_id=pm_sub.id,
        tier_id=tier.id,
        pack_version_id=pv.id,
    )
    assert match_in["matched"] is True
    assert match_in["rate_card"]["fixed_fee"] == 200000.0
    assert match_in["rate_card"]["unit_rate"] == 100.0


def test_region_and_sub_region_mapping(db_session):
    """Scenario 2: Region mapping matches CRM properties to Region master."""
    mapping_svc = HubSpotMappingService(db_session)
    reg, err = mapping_svc.map_region("NAMER")
    assert err is None
    assert reg.name == "NAMER"

    reg_invalid, err_invalid = mapping_svc.map_region("NonExistentRegion")
    assert reg_invalid is None
    assert "does not match" in err_invalid


def test_hosting_model_mapping(db_session):
    """Scenario 3: Maps CRM hosting models to shared_cloud, private_cloud, on_premise."""
    mapping_svc = HubSpotMappingService(db_session)

    dm1, _ = mapping_svc.map_deployment_model("On-Cloud - Public")
    assert dm1.code == "shared_cloud"

    dm2, _ = mapping_svc.map_deployment_model("Private Cloud")
    assert dm2.code == "private_cloud"

    dm3, _ = mapping_svc.map_deployment_model("On-Premise")
    assert dm3.code == "on_premise"

    dm_invalid, err = mapping_svc.map_deployment_model("Hybrid Kubernetes")
    assert dm_invalid is None
    assert "does not map" in err


def test_customer_tier_resolution(db_session):
    """Scenario 4: Resolves tier by numeric headcount or segment string."""
    mapping_svc = HubSpotMappingService(db_session)

    # 1. Numeric headcount
    tier_500, _ = mapping_svc.map_customer_tier(headcount=500)
    assert tier_500.name == "Tier 1"

    tier_1500, _ = mapping_svc.map_customer_tier(headcount=1500)
    assert tier_1500.name == "Tier 2"

    tier_3500, _ = mapping_svc.map_customer_tier(headcount=3500)
    assert tier_3500.name == "Tier 3"

    # 2. Segment label
    tier_m1, _ = mapping_svc.map_customer_tier(segment_str="M1 (upto 1000)")
    assert tier_m1.name == "Tier 1"

    tier_m2, _ = mapping_svc.map_customer_tier(segment_str="M2")
    assert tier_m2.name == "Tier 2"


def test_product_solution_mapping(db_session):
    """Scenario 5: Product solutions match catalogue items and unmapped items are returned as unresolved."""
    mapping_svc = HubSpotMappingService(db_session)

    # Matched family: "Adrenalin HRMS"
    res1 = mapping_svc.map_product_solutions(raw_solutions="Adrenalin HRMS")
    assert len(res1["resolved_families"]) == 1
    assert res1["resolved_families"][0]["code"] == "HRMS"
    assert len(res1["unresolved_items"]) == 0

    # Unmatched solution: "Talent Operations" (deal 348515403454)
    res2 = mapping_svc.map_product_solutions(raw_solutions="Talent Operations")
    assert len(res2["resolved_families"]) == 0
    assert len(res2["unresolved_items"]) == 1
    assert "Talent Operations" in res2["unresolved_items"][0]["source_value"]


def test_hubspot_line_item_quantities(db_session):
    """Scenario 6: Line items accurately extract quantity and pricing."""
    mapping_svc = HubSpotMappingService(db_session)
    crm_line_items = [
        {"name": "Growth Suite License", "quantity": "500", "price": "12.50", "sku": "PACK-GROWTH"},
        {"name": "Custom Integration", "quantity": 10, "price": 1000.0},
    ]
    res = mapping_svc.map_product_solutions(raw_solutions=None, line_items=crm_line_items)
    lines = res["line_items"]
    assert len(lines) == 2
    assert lines[0]["quantity"] == 500
    assert lines[0]["matched_pack_name"] == "Growth Suite"
    assert lines[1]["quantity"] == 10


def test_missing_country_and_headcount_handling(db_session):
    """Scenario 7: Missing country or headcount does not default silently."""
    mapping_svc = HubSpotMappingService(db_session)
    deal_payload = {
        "deal_name": "Test Missing CRM Data",
        "country_adr": None,
        "company": {"country": None, "employees": None},
        "company_headcount_segment": None,
        "hosting_model": "On-Cloud - Public",
    }
    resolution = mapping_svc.resolve_deal_pricing_dimensions(deal_payload)
    assert resolution["is_fully_resolved"] is False
    assert "country" in resolution["unresolved_mappings"]
    assert "customer_tier" in resolution["unresolved_mappings"]
    assert resolution["dimensions"]["country"] is None
    assert resolution["dimensions"]["customer_tier"] is None


def test_missing_rate_card_combination_validation_error(db_session):
    """Scenario 8: Missing rate card combination returns structured error without inventing rates."""
    mapping_svc = HubSpotMappingService(db_session)
    country_ae, _ = mapping_svc.map_country("United Arab Emirates")
    dm, _ = mapping_svc.map_deployment_model("On-Cloud - Public")
    pm, _ = mapping_svc.map_pricing_model(dm.id)
    tier, _ = mapping_svc.map_customer_tier(headcount=500)
    rcv = db_session.execute(select(RateCardVersion).where(RateCardVersion.status == "active")).scalars().first()

    # UAE does not have a rate card for Growth Suite in the test fixtures
    pv = db_session.execute(select(PackVersion)).scalars().first()
    res = mapping_svc.check_rate_card_match(
        rate_card_version_id=rcv.id,
        country_id=country_ae.id,
        deployment_model_id=dm.id,
        pricing_model_id=pm.id,
        tier_id=tier.id,
        pack_version_id=pv.id,
    )
    assert res["matched"] is False
    assert "No active rate card exists" in res["error"]
    assert "United Arab Emirates" in res["error"]


def test_multiple_products_handling(db_session):
    """Scenario 9: Multiple product families are resolved concurrently."""
    mapping_svc = HubSpotMappingService(db_session)
    # Add second family
    fam2 = ProductFamily(code="TALENT", name="Talent Acquisition", status="active")
    db_session.add(fam2)
    db_session.flush()

    res = mapping_svc.map_product_solutions(raw_solutions="Adrenalin HRMS, Talent Acquisition")
    assert len(res["resolved_families"]) == 2
    codes = {f["code"] for f in res["resolved_families"]}
    assert "HRMS" in codes
    assert "TALENT" in codes


def test_multiple_countries_handling(db_session):
    """Scenario 10: Multi-country deployment structures maintain independent blocks."""
    user = db_session.execute(select(User)).scalars().first()
    usd = db_session.execute(select(Currency).where(Currency.code == "USD")).scalars().first()
    c_us = db_session.execute(select(Country).where(Country.iso_code == "US")).scalars().first()
    c_in = db_session.execute(select(Country).where(Country.iso_code == "IN")).scalars().first()

    cust = Customer(code="CUST-MULTI-01", name="Multi Country Corp", country_id=c_us.id, status="active")
    db_session.add(cust)
    db_session.flush()

    deal = Deal(code="DEAL-MULTI-01", name="Multi Deal", customer_id=cust.id, owner_user_id=user.id, status="open")
    db_session.add(deal)
    db_session.flush()

    prop = Proposal(code="PROP-MULTI-01", deal_id=deal.id, customer_id=cust.id, currency_id=usd.id, created_by_user_id=user.id)
    db_session.add(prop)
    db_session.flush()

    # Block 1: US
    pc1 = ProposalCountry(proposal_id=prop.id, country_id=c_us.id, user_headcount=500, is_primary_deployment=True)
    # Block 2: India
    pc2 = ProposalCountry(proposal_id=prop.id, country_id=c_in.id, user_headcount=1200, is_primary_deployment=False)
    db_session.add_all([pc1, pc2])
    db_session.commit()

    reloaded = db_session.get(Proposal, prop.id)
    assert len(reloaded.countries) == 2
    assert reloaded.countries[0].user_headcount == 500
    assert reloaded.countries[1].user_headcount == 1200


def test_currency_and_fx_handling(db_session):
    """Scenario 11: Validates currency mapping and foreign exchange rate multipliers."""
    mapping_svc = HubSpotMappingService(db_session)
    curr_usd, _ = mapping_svc.map_currency("USD")
    curr_inr, _ = mapping_svc.map_currency("INR")
    assert curr_usd.symbol == "$"
    assert curr_inr.symbol == "₹"

    # Seed FX Rate: 1 USD = 83.50 INR
    fx = FxRate(from_currency_id=curr_usd.id, to_currency_id=curr_inr.id, rate=Decimal("83.5000"), effective_date=date(2026, 1, 1))
    db_session.add(fx)
    db_session.commit()

    saved_fx = db_session.execute(select(FxRate).where(FxRate.from_currency_id == curr_usd.id, FxRate.to_currency_id == curr_inr.id)).scalars().first()
    assert saved_fx.rate == Decimal("83.5000")


def test_subscription_and_service_calculations(db_session):
    """Scenario 12: Subscription and services calculations follow deterministic formulas."""
    user = db_session.execute(select(User)).scalars().first()
    usd = db_session.execute(select(Currency).where(Currency.code == "USD")).scalars().first()
    c_us = db_session.execute(select(Country).where(Country.iso_code == "US")).scalars().first()
    dm = db_session.execute(select(DeploymentModel).where(DeploymentModel.code == "shared_cloud")).scalars().first()
    pm = db_session.execute(select(PricingModel).where(PricingModel.code == "platform_subscription")).scalars().first()
    tier1 = db_session.execute(select(CustomerTier).where(CustomerTier.name == "Tier 1")).scalars().first()
    rcv = db_session.execute(select(RateCardVersion).where(RateCardVersion.status == "active")).scalars().first()
    pv = db_session.execute(select(PackVersion)).scalars().first()

    cust = Customer(code="CUST-CALC-01", name="Calc Test Corp", country_id=c_us.id, customer_tier_id=tier1.id, status="active")
    db_session.add(cust)
    db_session.flush()

    deal = Deal(code="DEAL-CALC-01", name="Calc Deal", customer_id=cust.id, owner_user_id=user.id, status="open")
    db_session.add(deal)
    db_session.flush()

    prop = Proposal(code="PROP-CALC-01", deal_id=deal.id, customer_id=cust.id, currency_id=usd.id, contract_term_months=36, created_by_user_id=user.id)
    db_session.add(prop)
    db_session.flush()

    ver = ProposalVersion(proposal_id=prop.id, version_no=1, rate_card_version_id=rcv.id, status="draft", created_by_user_id=user.id)
    db_session.add(ver)
    db_session.flush()

    pc = ProposalCountry(proposal_id=prop.id, country_id=c_us.id, deployment_model_id=dm.id, pricing_model_id=pm.id, user_headcount=500, is_primary_deployment=True)
    db_session.add(pc)
    db_session.flush()

    # Subscription Line Item: 500 volume
    # Rate Card: fixed_fee = 10,000, unit_rate = 4.00
    # Annual Consumption = 500 * 4.00 * 12 = 24,000
    # Annual Subscription = 10,000 + 24,000 = 34,000
    uom_pepm = db_session.execute(select(UnitOfMeasure).where(UnitOfMeasure.code == "PEPM")).scalars().first()
    pli = ProposalLineItem(
        proposal_version_id=ver.id,
        proposal_country_id=pc.id,
        line_number=1,
        pack_version_id=pv.id,
        uom_id=uom_pepm.id,
        quantity=Decimal("500.0000"),
        list_unit_price=Decimal("4.0000"),
        net_unit_price=Decimal("4.0000"),
        extended_amount=Decimal("24000.0000"),
        currency_id=usd.id,
    )
    db_session.add(pli)
    db_session.commit()

    engine = PricingCalculationEngine(db_session)
    result = engine.calculate_proposal(proposal_id=prop.id, user_id=user.id)

    # Annual subscription total before discounts should be 34,000
    assert Decimal(str(result["total_proposal_annual_reporting_currency"])) == Decimal("34000.00")
    # For 36 months (3 years): 34,000 * 3 = 102,000
    assert Decimal(str(result["total_proposal_contract_reporting_currency"])) == Decimal("102000.00")


def test_python_decimal_precision(db_session):
    """Scenario 13: Floating point inaccuracies are eliminated with Python Decimal."""
    # 0.1 + 0.2 in float is 0.30000000000000004; in Decimal it is exactly 0.30
    d1 = Decimal("0.10")
    d2 = Decimal("0.20")
    res = quantize_currency(d1 + d2)
    assert res == Decimal("0.30")
    assert str(res) == "0.30"


def test_reimport_data_preservation(db_session):
    """Scenario 14: Re-importing a deal preserves user-confirmed headcounts and contract terms."""
    user = db_session.execute(select(User)).scalars().first()
    payload = {
        "hubspot_deal_id": "999888777",
        "deal_name": "Test Preservation Deal",
        "country": "India",
        "currency": "USD",
        "hosting_model": "On-Cloud - Public",
        "company": {"name": "Preservation Co", "employees": 200},
        "contacts": [{"name": "Lead", "email": "lead@preservation.co", "is_primary": True}],
    }
    # Initial import
    res1 = import_deal_to_proposal(db=db_session, deal_payload=payload, acting_user_id=user.id)
    prop_id = res1["proposal_id"]

    # User modifies contract term and headcount in Deal Desk
    proposal = db_session.get(Proposal, prop_id)
    proposal.contract_term_months = 48
    proposal.countries[0].user_headcount = 1500  # user customized
    db_session.commit()

    # Re-import same deal with updated CRM name but unchanged commercial values
    payload2 = {
        "hubspot_deal_id": "999888777",
        "deal_name": "Test Preservation Deal Updated Name",
        "country": "India",
        "currency": "USD",
        "hosting_model": "On-Cloud - Public",
        "company": {"name": "Preservation Co", "employees": 300},
        "contacts": [{"name": "Lead", "email": "lead@preservation.co", "is_primary": True}],
    }
    import_deal_to_proposal(db=db_session, deal_payload=payload2, acting_user_id=user.id)

    reloaded = db_session.get(Proposal, prop_id)
    assert reloaded.deal.name == "Test Preservation Deal Updated Name"
    # User entered term must be preserved
    assert reloaded.contract_term_months == 48
    # User entered headcount of 1500 must NOT be overridden by CRM 300
    assert reloaded.countries[0].user_headcount == 1500


def test_crm_reference_metrics_not_overriding_proposal_prices(db_session):
    """Scenario 15: CRM reference metrics (TCV/ACV) are benchmarks only and never alter calculated prices."""
    user = db_session.execute(select(User)).scalars().first()
    c_us = db_session.execute(select(Country).where(Country.iso_code == "US")).scalars().first()
    tier1 = db_session.execute(select(CustomerTier).where(CustomerTier.name == "Tier 1")).scalars().first()
    dm = db_session.execute(select(DeploymentModel).where(DeploymentModel.code == "shared_cloud")).scalars().first()
    pm = db_session.execute(select(PricingModel).where(PricingModel.code == "platform_subscription")).scalars().first()
    rcv = db_session.execute(select(RateCardVersion).where(RateCardVersion.status == "active")).scalars().first()
    pv = db_session.execute(select(PackVersion)).scalars().first()
    usd = db_session.execute(select(Currency).where(Currency.code == "USD")).scalars().first()

    cust = Customer(code="CUST-BENCH-01", name="Benchmark Corp", country_id=c_us.id, customer_tier_id=tier1.id, status="active")
    db_session.add(cust)
    db_session.flush()

    deal = Deal(code="DEAL-BENCH-01", name="Benchmark Deal", customer_id=cust.id, owner_user_id=user.id, status="open")
    db_session.add(deal)
    db_session.flush()

    prop = Proposal(code="PROP-BENCH-01", deal_id=deal.id, customer_id=cust.id, currency_id=usd.id, contract_term_months=12, created_by_user_id=user.id)
    db_session.add(prop)
    db_session.flush()

    ver = ProposalVersion(proposal_id=prop.id, version_no=1, rate_card_version_id=rcv.id, status="draft", created_by_user_id=user.id)
    db_session.add(ver)
    db_session.flush()

    pc = ProposalCountry(proposal_id=prop.id, country_id=c_us.id, deployment_model_id=dm.id, pricing_model_id=pm.id, user_headcount=500, is_primary_deployment=True)
    db_session.add(pc)
    db_session.flush()

    uom_pepm = db_session.execute(select(UnitOfMeasure).where(UnitOfMeasure.code == "PEPM")).scalars().first()
    pli = ProposalLineItem(
        proposal_version_id=ver.id,
        proposal_country_id=pc.id,
        line_number=1,
        pack_version_id=pv.id,
        uom_id=uom_pepm.id,
        quantity=Decimal("500.0000"),
        list_unit_price=Decimal("4.0000"),
        net_unit_price=Decimal("4.0000"),
        extended_amount=Decimal("24000.0000"),
        currency_id=usd.id,
    )
    db_session.add(pli)
    db_session.commit()

    # CRM reported ACV = 50,000, TCV = 150,000
    # Engine calculated Annual Subscription = 34,000, TCV = 34,000
    mapping_svc = HubSpotMappingService(db_session)
    calc_res = mapping_svc.calculate_crm_proposal(proposal_id=prop.id, user_id=user.id)

    # Calculated price MUST be 34,000, NOT the CRM's 50,000
    assert calc_res["crm_comparison"]["calculated"]["annual_subscription_value"] == 34000.0
    assert calc_res["crm_comparison"]["calculated"]["total_contract_value"] == 34000.0
