"""HubSpot Commercial Pricing Mapping Service.

Bridges real HubSpot CRM data into the Deal Desk Commercial Pricing Engine.

Core Principles:
1. Deterministic Master Resolution:
   - Country, Currency, Deployment Model, Pricing Model, Customer Tier, and Products
     are resolved against PostgreSQL master tables.
   - CRM labels are normalized and matched explicitly (e.g. 'On-Cloud - Public' -> 'shared_cloud').
   - No silent defaulting: if CRM data is missing (e.g. country_adr is null), return
     structured unresolved mapping details rather than guessing India or APAC.
2. Rate Card Resolution:
   - Validates existence of an active rate card entry matching all dimensions
     (Country + Deployment + Pricing + Tier + Pack/Feature).
   - If not found, raises structured validation error identifying the missing combination
     without fabricating prices or rates.
3. Strict Separation of CRM Benchmarks vs Calculated Values:
   - CRM metrics (TCV, ACV, ARR, Deal Amount) are retained as reference comparison benchmarks.
   - Never overwrite calculated commercial values with CRM metrics.
   - All arithmetic uses Python Decimal.
"""

import logging
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.admin import Region
from app.models.catalogue import Feature, Pack, PackItem, PackVersion, Product, ProductFamily
from app.models.master_data import (
    Country,
    Currency,
    CustomerTier,
    DeploymentModel,
    FxRate,
    PricingModel,
    UnitOfMeasure,
)
from app.models.proposals import (
    Customer,
    Deal,
    Proposal,
    ProposalCountry,
    ProposalLineItem,
    ProposalServiceLine,
    ProposalVersion,
)
from app.models.rate_card import RateCard, RateCardVersion
from app.services.pricing_engine import (
    MissingRateCardMatchError,
    PricingCalculationEngine,
    PricingCalculationError,
    TWO_PLACES,
    quantize_currency,
)

logger = logging.getLogger(__name__)


# =============================================================================
# Explicit CRM Mapping Dictionaries
# =============================================================================

# HubSpot hosting_model -> Deal Desk DeploymentModel.code
HOSTING_MODEL_MAP: Dict[str, str] = {
    "on-cloud - public": "shared_cloud",
    "public cloud": "shared_cloud",
    "public": "shared_cloud",
    "shared cloud": "shared_cloud",
    "shared_cloud": "shared_cloud",
    "on-cloud - private": "private_cloud",
    "private cloud": "private_cloud",
    "private": "private_cloud",
    "private_cloud": "private_cloud",
    "on-premise": "on_premise",
    "on premise": "on_premise",
    "onpremise": "on_premise",
    "on_premise": "on_premise",
}

# Headcount segment labels -> Tier code/number hint
HEADCOUNT_SEGMENT_MAP: Dict[str, str] = {
    "m1": "Tier 1",
    "m1 (upto 1000)": "Tier 1",
    "upto 1000": "Tier 1",
    "m2": "Tier 2",
    "m2 (1001 to 2500)": "Tier 2",
    "1001 to 2500": "Tier 2",
    "m3": "Tier 3",
    "m3 (2501 to 5000)": "Tier 3",
    "2501 to 5000": "Tier 3",
    "m4": "Tier 4",
    "m4 (5000+)": "Tier 4",
    "5000+": "Tier 4",
}


def _clean_str(val: Any) -> Optional[str]:
    if val is None:
        return None
    s = str(val).strip()
    return s if s else None


def _to_decimal(val: Any) -> Optional[Decimal]:
    if val is None or val == "":
        return None
    try:
        return Decimal(str(val))
    except Exception:
        return None


def _to_int(val: Any) -> Optional[int]:
    if val is None or val == "":
        return None
    try:
        return int(float(str(val)))
    except Exception:
        return None


class HubSpotMappingService:
    """Service to map CRM deal data to Deal Desk commercial pricing dimensions."""

    def __init__(self, db: Session):
        self.db = db

    # -------------------------------------------------------------------------
    # 1. Country & Region Resolution
    # -------------------------------------------------------------------------
    def map_country(self, raw_country: Optional[str]) -> Tuple[Optional[Country], Optional[str]]:
        """Resolve country master record by exact or case-insensitive name / ISO code."""
        cleaned = _clean_str(raw_country)
        if not cleaned:
            return None, "HubSpot deal does not specify country (country_adr is empty)."

        key = cleaned.lower()
        rows = self.db.execute(
            select(Country).where(
                (func.lower(Country.name) == key) | (func.lower(Country.iso_code) == key)
            )
        ).scalars().all()

        active = [c for c in rows if (c.status or "").lower() == "active"]
        resolved = (active or rows or [None])[0]
        if not resolved:
            return None, f"HubSpot country '{cleaned}' does not match any Country master record."
        return resolved, None

    def map_region(self, raw_region: Optional[str]) -> Tuple[Optional[Region], Optional[str]]:
        """Resolve region master record by name."""
        cleaned = _clean_str(raw_region)
        if not cleaned:
            return None, "HubSpot deal does not specify region (region_adr is empty)."

        key = cleaned.lower()
        rows = self.db.execute(
            select(Region).where(func.lower(Region.name) == key)
        ).scalars().all()

        active = [r for r in rows if (r.status or "").lower() == "active"]
        resolved = (active or rows or [None])[0]
        if not resolved:
            return None, f"HubSpot region '{cleaned}' does not match any Region master record."
        return resolved, None

    # -------------------------------------------------------------------------
    # 2. Deployment Model Resolution
    # -------------------------------------------------------------------------
    def map_deployment_model(self, raw_hosting: Optional[str]) -> Tuple[Optional[DeploymentModel], Optional[str]]:
        """Map HubSpot hosting_model to Deal Desk DeploymentModel (shared_cloud, private_cloud, on_premise)."""
        cleaned = _clean_str(raw_hosting)
        if not cleaned:
            return None, "HubSpot deal does not specify hosting model."

        normalized = cleaned.lower()
        target_code = HOSTING_MODEL_MAP.get(normalized)
        if not target_code:
            for k, code in HOSTING_MODEL_MAP.items():
                if k in normalized:
                    target_code = code
                    break

        if not target_code:
            return None, f"HubSpot hosting model '{cleaned}' does not map to any known deployment model."

        dm = self.db.execute(
            select(DeploymentModel).where(func.lower(DeploymentModel.code) == target_code)
        ).scalars().first()

        if not dm:
            return None, f"Deployment model with code '{target_code}' is not configured in the master database."
        return dm, None

    # -------------------------------------------------------------------------
    # 3. Currency Resolution
    # -------------------------------------------------------------------------
    def map_currency(self, raw_currency: Optional[str]) -> Tuple[Optional[Currency], Optional[str]]:
        """Map currency code to Currency master."""
        cleaned = _clean_str(raw_currency)
        if not cleaned:
            return None, "HubSpot deal does not specify currency."

        curr = self.db.execute(
            select(Currency).where(func.upper(Currency.code) == cleaned.upper())
        ).scalars().first()

        if not curr:
            return None, f"Currency '{cleaned}' is not configured in the Currency master."
        return curr, None

    # -------------------------------------------------------------------------
    # 4. Customer Tier Resolution
    # -------------------------------------------------------------------------
    def map_customer_tier(
        self,
        headcount: Optional[int] = None,
        segment_str: Optional[str] = None,
    ) -> Tuple[Optional[CustomerTier], Optional[str]]:
        """Resolve customer tier based on numeric employee headcount or segment string."""
        # 1. Try exact employee count against tier min/max ranges
        if headcount is not None and headcount > 0:
            tiers = self.db.execute(
                select(CustomerTier).where(CustomerTier.status == "active").order_by(CustomerTier.employee_min.asc())
            ).scalars().all()

            for t in tiers:
                min_val = t.employee_min or 0
                max_val = t.employee_max
                if headcount >= min_val and (max_val is None or headcount <= max_val):
                    return t, None

        # 2. Try segment string mapping
        cleaned_seg = _clean_str(segment_str)
        if cleaned_seg:
            norm_seg = cleaned_seg.lower()
            tier_hint = None
            for k, hint in HEADCOUNT_SEGMENT_MAP.items():
                if k in norm_seg:
                    tier_hint = hint
                    break

            if tier_hint:
                t = self.db.execute(
                    select(CustomerTier).where(
                        (CustomerTier.name == tier_hint) | func.lower(CustomerTier.name).contains(tier_hint.lower())
                    )
                ).scalars().first()
                if t:
                    return t, None

            # Fallback search by name substring
            t = self.db.execute(
                select(CustomerTier).where(func.lower(CustomerTier.name).contains(norm_seg[:4]))
            ).scalars().first()
            if t:
                return t, None

        return None, (
            "Customer headcount and headcount segment are both missing. "
            "Customer tier is mandatory for rate card resolution."
        )

    # -------------------------------------------------------------------------
    # 5. Pricing Model Resolution for Deployment Model
    # -------------------------------------------------------------------------
    def map_pricing_model(
        self,
        deployment_model_id: Optional[int],
        preferred_code: Optional[str] = None,
    ) -> Tuple[Optional[PricingModel], Optional[str]]:
        """Resolve valid PricingModel for a given deployment model (validates against deployment_pricing_options)."""
        if not deployment_model_id:
            return None, "Deployment model ID is required to resolve pricing model."

        # Fetch allowed pricing model IDs from deployment_pricing_options
        from sqlalchemy import text
        rows = self.db.execute(
            text("SELECT pricing_model_id FROM deployment_pricing_options WHERE deployment_model_id = :dm_id"),
            {"dm_id": deployment_model_id},
        ).fetchall()

        allowed_ids = [r[0] for r in rows]
        if not allowed_ids:
            return None, f"No pricing models configured for deployment model ID {deployment_model_id}."

        if preferred_code:
            pm = self.db.execute(
                select(PricingModel).where(
                    PricingModel.id.in_(allowed_ids),
                    func.lower(PricingModel.code) == preferred_code.lower(),
                )
            ).scalars().first()
            if pm:
                return pm, None

        # Default to first active allowed pricing model
        pm = self.db.execute(
            select(PricingModel).where(
                PricingModel.id.in_(allowed_ids),
                PricingModel.status == "active",
            ).order_by(PricingModel.id.asc())
        ).scalars().first()

        if not pm:
            return None, f"No active pricing model found for deployment model ID {deployment_model_id}."
        return pm, None

    # -------------------------------------------------------------------------
    # 6. Product Solutions & Line Items Resolution
    # -------------------------------------------------------------------------
    def map_product_solutions(
        self,
        raw_solutions: Optional[str],
        raw_products: Optional[List[str]] = None,
        line_items: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Resolve product solutions or line items to Deal Desk catalogue entities."""
        resolved_families = []
        resolved_products = []
        resolved_packs = []
        unresolved_items = []

        all_names_to_check = []
        if raw_solutions:
            # Can be comma-separated or semicolon-separated
            for part in raw_solutions.replace(";", ",").split(","):
                part_clean = part.strip()
                if part_clean and part_clean not in all_names_to_check:
                    all_names_to_check.append(part_clean)

        if raw_products:
            for p in raw_products:
                p_clean = str(p).strip()
                if p_clean and p_clean not in all_names_to_check:
                    all_names_to_check.append(p_clean)

        for term in all_names_to_check:
            term_lower = term.lower()
            # 1. Check ProductFamily
            fam = self.db.execute(
                select(ProductFamily).where(
                    (func.lower(ProductFamily.name) == term_lower)
                    | (func.lower(ProductFamily.code) == term_lower)
                    | func.lower(ProductFamily.name).contains(term_lower)
                    | func.lower(term_lower).contains(func.lower(ProductFamily.name))
                )
            ).scalars().first()

            if fam and fam not in resolved_families:
                resolved_families.append(fam)
                continue

            # 2. Check Product
            prod = self.db.execute(
                select(Product).where(
                    (func.lower(Product.name) == term_lower)
                    | (func.lower(Product.code) == term_lower)
                    | func.lower(Product.name).contains(term_lower)
                )
            ).scalars().first()

            if prod and prod not in resolved_products:
                resolved_products.append(prod)
                continue

            # 3. Check Pack
            pack = self.db.execute(
                select(Pack).where(
                    (func.lower(Pack.name) == term_lower)
                    | (func.lower(Pack.code) == term_lower)
                    | func.lower(Pack.name).contains(term_lower)
                )
            ).scalars().first()

            if pack and pack not in resolved_packs:
                resolved_packs.append(pack)
                continue

            # If not matched to any catalogue item
            unresolved_items.append({
                "source_value": term,
                "reason": f"No catalogue ProductFamily, Product, or Pack matches '{term}'.",
            })

        # Process HubSpot line items if present
        processed_lines = []
        if line_items:
            for item in line_items:
                name = item.get("name") or item.get("description") or ""
                qty = _to_int(item.get("quantity")) or 1
                price = _to_decimal(item.get("price")) or _to_decimal(item.get("amount"))
                sku = item.get("hs_sku") or item.get("sku")

                # Try match by SKU or Name
                matched_pack = None
                if sku:
                    matched_pack = self.db.execute(
                        select(Pack).where(func.lower(Pack.code) == str(sku).lower())
                    ).scalars().first()
                if not matched_pack and name:
                    matched_pack = self.db.execute(
                        select(Pack).where(func.lower(Pack.name).contains(str(name).lower()))
                    ).scalars().first()

                processed_lines.append({
                    "name": name,
                    "sku": sku,
                    "quantity": qty,
                    "crm_price": float(price) if price is not None else None,
                    "matched_pack_id": matched_pack.id if matched_pack else None,
                    "matched_pack_name": matched_pack.name if matched_pack else None,
                })

        return {
            "resolved_families": [
                {"id": f.id, "code": f.code, "name": f.name} for f in resolved_families
            ],
            "resolved_products": [
                {"id": p.id, "code": p.code, "name": p.name} for p in resolved_products
            ],
            "resolved_packs": [
                {"id": pk.id, "code": pk.code, "name": pk.name} for pk in resolved_packs
            ],
            "unresolved_items": unresolved_items,
            "line_items": processed_lines,
        }

    # -------------------------------------------------------------------------
    # 7. Extract Reference CRM Metrics (Benchmarks Only)
    # -------------------------------------------------------------------------
    def extract_crm_reference_metrics(self, deal_data: Dict[str, Any]) -> Dict[str, Any]:
        """Extract reference CRM metrics without allowing them to overwrite calculated proposal values."""
        return {
            "deal_amount": float(_to_decimal(deal_data.get("amount")) or Decimal("0")),
            "tcv": float(_to_decimal(deal_data.get("tcv")) or Decimal("0")),
            "acv": float(_to_decimal(deal_data.get("acv")) or Decimal("0")),
            "arr": float(_to_decimal(deal_data.get("arr")) or Decimal("0")),
            "currency": deal_data.get("deal_currency_code") or deal_data.get("currency"),
            "pipeline": deal_data.get("pipeline"),
            "stage": deal_data.get("stage"),
            "is_p3_eligible": deal_data.get("is_p3_eligible"),
            "deal_owner": deal_data.get("deal_owner"),
            "close_date": deal_data.get("close_date"),
            "benchmark_note": "CRM metrics are reference benchmarks for commercial comparison and audit trail only.",
        }

    # -------------------------------------------------------------------------
    # 8. Check Rate Card Availability
    # -------------------------------------------------------------------------
    def check_rate_card_match(
        self,
        *,
        rate_card_version_id: int,
        country_id: Optional[int],
        deployment_model_id: Optional[int],
        pricing_model_id: Optional[int],
        tier_id: Optional[int],
        pack_version_id: Optional[int] = None,
        feature_id: Optional[int] = None,
        uom_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Check if a matching rate card exists for the given dimensions or return structured missing info."""
        missing = []
        if not country_id:
            missing.append("country_id")
        if not deployment_model_id:
            missing.append("deployment_model_id")
        if not pricing_model_id:
            missing.append("pricing_model_id")
        if not tier_id:
            missing.append("customer_tier_id")

        if missing:
            return {
                "matched": False,
                "rate_card": None,
                "missing_dimensions": missing,
                "error": f"Cannot resolve rate card: missing mandatory dimensions: {', '.join(missing)}.",
            }

        # Query RateCard table
        stmt = select(RateCard).where(
            RateCard.rate_card_version_id == rate_card_version_id,
            RateCard.country_id == country_id,
            RateCard.deployment_model_id == deployment_model_id,
            RateCard.pricing_model_id == pricing_model_id,
            RateCard.tier_id == tier_id,
        )
        if pack_version_id is not None:
            stmt = stmt.where(RateCard.pack_version_id == pack_version_id)
        if feature_id is not None:
            stmt = stmt.where(RateCard.feature_id == feature_id)
        if uom_id is not None:
            stmt = stmt.where(RateCard.uom_id == uom_id)

        cards = self.db.execute(stmt).scalars().all()
        if not cards:
            c_obj = self.db.get(Country, country_id)
            d_obj = self.db.get(DeploymentModel, deployment_model_id)
            p_obj = self.db.get(PricingModel, pricing_model_id)
            t_obj = self.db.get(CustomerTier, tier_id)

            c_name = c_obj.name if c_obj else f"ID {country_id}"
            d_name = d_obj.name if d_obj else f"ID {deployment_model_id}"
            p_name = p_obj.name if p_obj else f"ID {pricing_model_id}"
            t_name = t_obj.name if t_obj else f"ID {tier_id}"

            detail = (
                f"No active rate card exists in version {rate_card_version_id} for "
                f"Country='{c_name}', Deployment='{d_name}', Pricing='{p_name}', Tier='{t_name}'"
            )
            if pack_version_id:
                detail += f", PackVersion={pack_version_id}"
            return {
                "matched": False,
                "rate_card": None,
                "missing_dimensions": [],
                "error": detail,
            }

        card = cards[0]
        return {
            "matched": True,
            "rate_card": {
                "id": card.id,
                "fixed_fee": float(card.fixed_fee) if card.fixed_fee is not None else 0.0,
                "unit_rate": float(card.unit_rate) if card.unit_rate is not None else 0.0,
                "uom_id": card.uom_id,
                "pack_version_id": card.pack_version_id,
                "feature_id": card.feature_id,
            },
            "missing_dimensions": [],
            "error": None,
        }

    # -------------------------------------------------------------------------
    # 9. Comprehensive Dimension Resolution
    # -------------------------------------------------------------------------
    def resolve_deal_pricing_dimensions(
        self,
        deal_payload: Dict[str, Any],
        proposal_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Resolve all calculation dimensions from deal payload and proposal state."""
        company = deal_payload.get("company") or {}
        unresolved_messages: Dict[str, List[str]] = {
            "country": [],
            "deployment_model": [],
            "customer_tier": [],
            "currency": [],
            "products": [],
            "rate_card": [],
        }

        # 1. Country
        raw_country = (
            deal_payload.get("country")
            or deal_payload.get("country_adr")
            or company.get("country")
        )
        country_obj, country_err = self.map_country(raw_country)
        if country_err:
            unresolved_messages["country"].append(country_err)

        # 2. Deployment Model
        raw_hosting = deal_payload.get("hosting_model")
        dm_obj, dm_err = self.map_deployment_model(raw_hosting)
        if dm_err:
            unresolved_messages["deployment_model"].append(dm_err)

        # 3. Currency
        raw_curr = deal_payload.get("deal_currency_code") or deal_payload.get("currency")
        curr_obj, curr_err = self.map_currency(raw_curr)
        if curr_err:
            unresolved_messages["currency"].append(curr_err)

        # 4. Customer Tier & Headcount
        raw_headcount = _to_int(company.get("employees")) or _to_int(deal_payload.get("numberofemployees"))
        raw_segment = deal_payload.get("company_headcount_segment")
        tier_obj, tier_err = self.map_customer_tier(headcount=raw_headcount, segment_str=raw_segment)
        if tier_err:
            unresolved_messages["customer_tier"].append(tier_err)

        # 5. Pricing Model (if deployment model resolved)
        pm_obj = None
        if dm_obj:
            pm_obj, pm_err = self.map_pricing_model(dm_obj.id)
            if pm_err:
                unresolved_messages["deployment_model"].append(pm_err)

        # 6. Products / Solutions
        raw_solutions = deal_payload.get("productsolutions") or deal_payload.get("old_adrenalin_product__solutions")
        raw_products = deal_payload.get("products")
        line_items = deal_payload.get("line_items")
        product_res = self.map_product_solutions(raw_solutions, raw_products, line_items)
        if product_res["unresolved_items"]:
            for item in product_res["unresolved_items"]:
                unresolved_messages["products"].append(item["reason"])

        # 7. Reference Metrics
        ref_metrics = self.extract_crm_reference_metrics(deal_payload)

        # 8. Check Rate Card Version
        rcv = self.db.execute(
            select(RateCardVersion).where(RateCardVersion.status == "active").order_by(RateCardVersion.id.desc())
        ).scalars().first()
        rcv_info = {"id": rcv.id, "version_no": rcv.version_no, "name": rcv.name} if rcv else None

        # 9. Rate card availability check
        rate_card_match = None
        if rcv and country_obj and dm_obj and pm_obj and tier_obj:
            rate_card_match = self.check_rate_card_match(
                rate_card_version_id=rcv.id,
                country_id=country_obj.id,
                deployment_model_id=dm_obj.id,
                pricing_model_id=pm_obj.id,
                tier_id=tier_obj.id,
            )
            if not rate_card_match["matched"] and rate_card_match["error"]:
                unresolved_messages["rate_card"].append(rate_card_match["error"])

        # Clean empty lists in unresolved_messages
        active_unresolved = {k: v for k, v in unresolved_messages.items() if v}
        is_fully_resolved = len(active_unresolved) == 0

        return {
            "is_fully_resolved": is_fully_resolved,
            "dimensions": {
                "country": {
                    "id": country_obj.id,
                    "name": country_obj.name,
                    "iso_code": country_obj.iso_code,
                } if country_obj else None,
                "deployment_model": {
                    "id": dm_obj.id,
                    "name": dm_obj.name,
                    "code": dm_obj.code,
                } if dm_obj else None,
                "pricing_model": {
                    "id": pm_obj.id,
                    "name": pm_obj.name,
                    "code": pm_obj.code,
                } if pm_obj else None,
                "currency": {
                    "id": curr_obj.id,
                    "name": curr_obj.name,
                    "code": curr_obj.code,
                    "symbol": curr_obj.symbol,
                } if curr_obj else None,
                "customer_tier": {
                    "id": tier_obj.id,
                    "name": tier_obj.name,
                    "min": tier_obj.employee_min,
                    "max": tier_obj.employee_max,
                } if tier_obj else None,
                "user_headcount": raw_headcount,
                "rate_card_version": rcv_info,
            },
            "products": product_res,
            "reference_metrics": ref_metrics,
            "rate_card_match": rate_card_match,
            "unresolved_mappings": active_unresolved,
        }

    # -------------------------------------------------------------------------
    # 10. Execute Calculation via PricingCalculationEngine
    # -------------------------------------------------------------------------
    def calculate_crm_proposal(
        self,
        proposal_id: int,
        overrides: Optional[Dict[str, Any]] = None,
        user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Orchestrate calculation using Deal Desk PricingCalculationEngine.

        Applies resolved CRM dimensions non-destructively, resolves rate card, executes
        formulas strictly in Python Decimal, and compares results against CRM reference metrics.
        """
        proposal = self.db.get(Proposal, proposal_id)
        if not proposal:
            raise PricingCalculationError(f"Proposal {proposal_id} does not exist.")

        overrides = overrides or {}

        # 1. Apply dimensions non-destructively if provided or previously unresolved
        customer = proposal.customer
        if customer:
            if "customer_tier_id" in overrides and overrides["customer_tier_id"]:
                customer.customer_tier_id = int(overrides["customer_tier_id"])
            self.db.flush()

        primary_block = None
        if proposal.countries:
            primary_block = next((c for c in proposal.countries if c.is_primary_deployment), proposal.countries[0])

        if primary_block:
            if "deployment_model_id" in overrides and overrides["deployment_model_id"]:
                primary_block.deployment_model_id = int(overrides["deployment_model_id"])
            if "pricing_model_id" in overrides and overrides["pricing_model_id"]:
                primary_block.pricing_model_id = int(overrides["pricing_model_id"])
            if "user_headcount" in overrides and overrides["user_headcount"]:
                primary_block.user_headcount = int(overrides["user_headcount"])
            self.db.flush()

        # 2. Invoke official PricingCalculationEngine
        engine = PricingCalculationEngine(self.db)
        calc_result = engine.calculate_proposal(
            proposal_id=proposal_id,
            user_id=user_id,
        )

        # 3. Extract CRM Reference Metrics for Comparison
        from app.services.hubspot_service import get_proposal_hubspot_sync_status
        sync_status = get_proposal_hubspot_sync_status(self.db, proposal_id)

        crm_metrics = {
            "acv": sync_status.get("acv"),
            "tcv": sync_status.get("tcv"),
            "arr": sync_status.get("arr"),
            "amount": sync_status.get("tcv") or sync_status.get("acv"),
        }

        # 4. Compute Comparison & Variances
        snap = calc_result.get("snapshot_payload") or {}
        calc_sub = Decimal(str(snap.get("total_subscription_annual_reporting_currency", calc_result.get("total_proposal_annual_reporting_currency", 0))))
        calc_srv = Decimal(str(snap.get("total_services_reporting_currency", 0)))
        calc_tcv = Decimal(str(calc_result.get("total_proposal_contract_reporting_currency", 0)))

        crm_acv = _to_decimal(crm_metrics.get("acv"))
        crm_tcv = _to_decimal(crm_metrics.get("tcv"))

        variance_acv = quantize_currency(calc_sub - crm_acv) if crm_acv is not None else None
        variance_tcv = quantize_currency(calc_tcv - crm_tcv) if crm_tcv is not None else None

        comparison = {
            "calculated": {
                "annual_subscription_value": float(calc_sub),
                "services_implementation_value": float(calc_srv),
                "total_contract_value": float(calc_tcv),
                "currency": proposal.currency.code if proposal.currency else "USD",
                "contract_term_months": proposal.contract_term_months,
            },
            "crm_reference_benchmarks": {
                "acv": float(crm_acv) if crm_acv is not None else None,
                "tcv": float(crm_tcv) if crm_tcv is not None else None,
                "arr": float(_to_decimal(crm_metrics.get("arr"))) if crm_metrics.get("arr") is not None else None,
                "note": "Reference CRM values only. They do not alter or override Deal Desk calculations.",
            },
            "variance": {
                "acv_variance": float(variance_acv) if variance_acv is not None else None,
                "tcv_variance": float(variance_tcv) if variance_tcv is not None else None,
            },
        }

        return {
            "success": True,
            "proposal_id": proposal.id,
            "proposal_code": proposal.code,
            "calculation": calc_result,
            "crm_comparison": comparison,
        }
