"""HubSpot Integration API Routes.

Exposes endpoints for:
- GET /api/integrations/hubspot/status
- GET /api/integrations/hubspot/deals (search/list deals)
- GET /api/integrations/hubspot/deals/{deal_id} (fetch deal details with company & contacts)
- GET /api/integrations/hubspot/field-options (country / region / sub-region choices from HubSpot)
- POST /api/integrations/hubspot/import (populate proposal from deal)
"""

import logging

from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models.governance import User
from app.models.proposals import Proposal
from app.services.permission_service import get_acting_user_id, require_permission, user_permissions
from app.services.admin_service import list_regions
from app.services.hubspot_service import (
    HubSpotAuthenticationError,
    HubSpotIntegrationError,
    HubSpotNotFoundError,
    RealHubSpotProvider,
    fetch_hubspot_deal,
    get_hubspot_provider,
    get_proposal_hubspot_sync_status,
    import_deal_to_proposal,
    is_hubspot_configured,
    search_hubspot_deals,
)

router = APIRouter()
logger = logging.getLogger(__name__)
view_perm = require_permission("proposal.view", allow_bootstrap=True)
edit_config_perm = require_permission("proposal.edit_configurator", allow_bootstrap=True)


def _require_active(db: Session, user_id: int) -> None:
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The acting user is unknown or inactive.",
        )


def _require_view(db: Session, acting_user_id: Optional[int]) -> None:
    """Live CRM data needs a signed-in user who may view proposals or import deals."""
    if acting_user_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required to access live HubSpot CRM data.",
        )
    _require_active(db, acting_user_id)
    perms = user_permissions(db, acting_user_id)
    if not ("proposal.view" in perms or "proposal.import_hubspot" in perms):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to view HubSpot deals.",
        )


class HubSpotStatusResponse(BaseModel):
    configured: bool
    is_mock: bool = False
    mode: str = "mock"
    message: str


class HubSpotDealImportRequest(BaseModel):
    hubspot_deal_id: str = Field(..., description="HubSpot Deal ID")
    proposal_id: Optional[int] = None
    deal_name: Optional[str] = None
    amount: Optional[float] = None
    currency: Optional[str] = None
    close_date: Optional[str] = None
    country: Optional[str] = None
    country_adr: Optional[str] = None
    region: Optional[str] = None
    region_adr: Optional[str] = None
    sub_region: Optional[str] = None
    sub_region_adr: Optional[str] = None
    hosting_model: Optional[str] = None
    company_headcount_segment: Optional[str] = None
    productsolutions: Optional[str] = None
    products: Optional[List[str]] = Field(default_factory=list)
    product_family_ids: Optional[List[int]] = Field(default_factory=list)
    tcv: Optional[Any] = None
    acv: Optional[Any] = None
    arr: Optional[Any] = None
    pipeline: Optional[str] = None
    pipeline_id: Optional[str] = None
    stage: Optional[str] = None
    stage_id: Optional[str] = None
    is_p3_eligible: Optional[bool] = None
    deal_owner: Optional[str] = None
    company: Optional[Dict[str, Any]] = Field(default_factory=dict)
    contacts: Optional[List[Dict[str, Any]]] = Field(default_factory=list)


@router.get(
    "/status",
    response_model=HubSpotStatusResponse,
    summary="Check HubSpot CRM configuration status",
)
def get_hubspot_status():
    """Returns whether HubSpot credentials (HUBSPOT_ACCESS_TOKEN) are configured or running in development mock mode."""
    configured = is_hubspot_configured()
    if configured:
        msg = "HubSpot CRM integration is active with live CRM credentials."
        mode = "real"
        is_mock = False
    else:
        msg = "Running in Development Mock CRM mode with sample data (e.g., Amazon, Standard Chartered). Set HUBSPOT_ACCESS_TOKEN in backend environment to activate live HubSpot CRM v3 API."
        mode = "mock"
        is_mock = True
    return HubSpotStatusResponse(configured=configured, is_mock=is_mock, mode=mode, message=msg)


@router.get(
    "/deals",
    summary="Search or list eligible deals from HubSpot CRM",
)
def list_deals(
    query: Optional[str] = Query(default="", description="Search query by deal name or ID"),
    acting_user_id: Optional[int] = Depends(get_acting_user_id),
    db: Session = Depends(get_db),
):
    """Search deals in HubSpot (or the sample deals when HubSpot is not configured)."""
    configured = is_hubspot_configured()
    if configured:
        _require_view(db, acting_user_id)

    try:
        if configured:
            deals = search_hubspot_deals(query or "")
        else:
            from app.services.hubspot_service import MockHubSpotProvider
            provider = MockHubSpotProvider()
            deals = provider.search_deals(query or "")
        return {
            "configured": configured,
            "is_mock": not configured,
            "mode": "real" if configured else "mock",
            "deals": deals,
            "count": len(deals),
        }
    except HubSpotAuthenticationError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))
    except HubSpotIntegrationError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))
    except HTTPException:
        raise
    except Exception:
        logger.exception("HubSpot deal search failed")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to search HubSpot deals.")


@router.get(
    "/deals/{deal_id}",
    summary="Fetch complete HubSpot deal details including company and contacts",
)
def get_deal_details(
    deal_id: str,
    acting_user_id: Optional[int] = Depends(get_acting_user_id),
    db: Session = Depends(get_db),
):
    """Retrieve deal, associated company, and associated contacts from HubSpot CRM (or Development Mock CRM)."""
    configured = is_hubspot_configured()
    if configured:
        _require_view(db, acting_user_id)

    try:
        if configured:
            deal = fetch_hubspot_deal(deal_id)
        else:
            from app.services.hubspot_service import MockHubSpotProvider
            provider = MockHubSpotProvider()
            deal = provider.fetch_deal(deal_id)
        return deal
    except HubSpotNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"HubSpot deal {deal_id} was not found.")
    except HubSpotAuthenticationError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))
    except HubSpotIntegrationError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))
    except HTTPException:
        raise
    except Exception:
        logger.exception("HubSpot deal fetch failed")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Failed to fetch HubSpot deal {deal_id}.")


@router.get(
    "/field-options",
    summary="Country, region and sub-region choices defined on the HubSpot deal properties",
)
def get_field_options(
    acting_user_id: Optional[int] = Depends(get_acting_user_id),
    db: Session = Depends(get_db),
):
    """Options of country_adr / region_adr / sub_region_adr as configured in HubSpot (none in mock mode), and
    `regions`: the active regions of Admin -> Approval Workflow, which decide the Business Head."""
    _require_view(db, acting_user_id)
    configured = is_hubspot_configured()
    options: Dict[str, Any] = {}
    if configured:
        try:
            options = RealHubSpotProvider().field_options()
        except HubSpotIntegrationError as exc:
            logger.warning("HubSpot field options could not be loaded: %s", exc)
    options["regions"] = [
        {"name": r["name"], "sub_regions": [s.strip() for s in (r["sub_regions"] or "").split(",") if s.strip()]}
        for r in list_regions(db) if r["status"] == "active"
    ]
    return {"configured": configured, "options": options}


@router.get(
    "/proposals/{proposal_id}",
    summary="Get imported HubSpot deal status for proposal",
)
def get_proposal_hubspot(
    proposal_id: int,
    user_id: Optional[int] = Depends(view_perm),
    db: Session = Depends(get_db),
):
    """Retrieve imported HubSpot deal details and contacts linked to an existing proposal."""
    try:
        return get_proposal_hubspot_sync_status(db=db, proposal_id=proposal_id)
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Failed to check proposal sync status: {exc}")


@router.post(
    "/import",
    summary="Confirm & Populate Proposal from HubSpot Deal",
)
def import_deal(
    payload: HubSpotDealImportRequest,
    acting_user_id: Optional[int] = Depends(get_acting_user_id),
    db: Session = Depends(get_db),
):
    """Idempotently import deal into Customer, Deal, Proposal, ProposalCountry, and ProposalContacts."""
    effective_user_id = acting_user_id
    if effective_user_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required to import proposal from HubSpot.",
        )
    _require_active(db, effective_user_id)
    perms = user_permissions(db, effective_user_id)
    if "proposal.import_hubspot" not in perms:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have the 'proposal.import_hubspot' permission.",
        )

    try:
        deal_dict = payload.model_dump()
        result = import_deal_to_proposal(
            db=db,
            deal_payload=deal_dict,
            acting_user_id=effective_user_id,
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception:
        logger.exception("HubSpot import failed")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="HubSpot import failed.")


# =============================================================================
# Phase 6: Commercial Pricing Mapping & CRM-Driven Calculation Endpoints
# =============================================================================

class CalculateCrmProposalRequest(BaseModel):
    customer_tier_id: Optional[int] = None
    deployment_model_id: Optional[int] = None
    pricing_model_id: Optional[int] = None
    user_headcount: Optional[int] = None


@router.get(
    "/deals/{deal_id}/mapping",
    summary="Resolve commercial pricing dimensions from HubSpot deal",
)
def get_deal_mapping(
    deal_id: str,
    acting_user_id: Optional[int] = Depends(get_acting_user_id),
    db: Session = Depends(get_db),
):
    """Retrieve deal details and evaluate all commercial pricing dimensions against PostgreSQL masters."""
    configured = is_hubspot_configured()
    if configured:
        _require_view(db, acting_user_id)

    try:
        if configured:
            deal_data = fetch_hubspot_deal(deal_id)
        else:
            from app.services.hubspot_service import MockHubSpotProvider
            provider = MockHubSpotProvider()
            deal_data = provider.fetch_deal(deal_id)

        from app.services.hubspot_mapping_service import HubSpotMappingService
        mapping_svc = HubSpotMappingService(db)
        resolution = mapping_svc.resolve_deal_pricing_dimensions(deal_data)
        return {
            "hubspot_deal_id": deal_id,
            "deal_name": deal_data.get("deal_name"),
            **resolution,
        }
    except HubSpotNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"HubSpot deal {deal_id} was not found.")
    except Exception as exc:
        logger.exception("Failed to resolve deal mapping")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Failed to resolve deal mapping: {exc}")


@router.get(
    "/proposals/{proposal_id}/crm-dimensions",
    summary="Retrieve proposal commercial dimensions, CRM sync, and rate card match status",
)
def get_proposal_crm_dimensions(
    proposal_id: int,
    acting_user_id: Optional[int] = Depends(get_acting_user_id),
    db: Session = Depends(get_db),
):
    """Retrieve linked CRM data, resolved dimensions, rate card match status, and missing mappings for proposal."""
    _require_view(db, acting_user_id)
    try:
        from app.models.proposals import Proposal
        proposal = db.get(Proposal, proposal_id)
        if not proposal:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Proposal {proposal_id} not found.")

        sync_status = get_proposal_hubspot_sync_status(db=db, proposal_id=proposal_id)
        from app.services.hubspot_mapping_service import HubSpotMappingService
        mapping_svc = HubSpotMappingService(db)

        # Prepare payload from sync status / proposal
        company_dict = {
            "name": proposal.customer.name if proposal.customer else None,
            "country": proposal.countries[0].country.name if proposal.countries and proposal.countries[0].country else None,
            "employees": proposal.countries[0].user_headcount if proposal.countries else None,
        }
        deal_payload = {
            **sync_status,
            "company": company_dict,
            "currency": proposal.currency.code if proposal.currency else sync_status.get("currency"),
            "hosting_model": sync_status.get("hosting_model"),
            "country": sync_status.get("country"),
        }

        resolution = mapping_svc.resolve_deal_pricing_dimensions(deal_payload, proposal_id=proposal_id)
        return {
            "proposal_id": proposal.id,
            "proposal_code": proposal.code,
            "sync_status": sync_status,
            **resolution,
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Failed to retrieve proposal CRM dimensions")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Failed to retrieve CRM dimensions: {exc}")


@router.post(
    "/proposals/{proposal_id}/calculate-crm",
    summary="Calculate proposal using CRM-derived dimensions and generate CRM comparison",
)
def calculate_crm_proposal(
    proposal_id: int,
    payload: Optional[CalculateCrmProposalRequest] = None,
    acting_user_id: Optional[int] = Depends(edit_config_perm),
    db: Session = Depends(get_db),
):
    """Execute commercial calculation via PricingCalculationEngine and benchmark against CRM reference metrics."""
    proposal = db.get(Proposal, proposal_id)
    if proposal is not None and proposal.status != "draft":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot recalculate a proposal in '{proposal.status}' status; must be draft",
        )
    try:
        from app.services.hubspot_mapping_service import HubSpotMappingService
        from app.services.pricing_engine import PricingCalculationError

        mapping_svc = HubSpotMappingService(db)
        overrides = payload.model_dump(exclude_unset=True) if payload else {}

        result = mapping_svc.calculate_crm_proposal(
            proposal_id=proposal_id,
            overrides=overrides,
            user_id=acting_user_id,
        )
        return result
    except PricingCalculationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("CRM-driven calculation failed")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Calculation failed: {exc}")
