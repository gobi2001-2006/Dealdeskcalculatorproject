"""HubSpot CRM Integration Service for Deal Desk Proposal Studio.

Provides clean provider/service architecture:
- RealHubSpotProvider: Official HubSpot CRM v3 API integration when HUBSPOT_ACCESS_TOKEN is configured.
- MockHubSpotProvider: High-fidelity development/demo mock provider when credentials are not yet configured.
- Seamless automatic fallback: When real token is present, Real provider is used. When absent, Mock provider is used.
- Idempotent proposal population from imported deals (persisting into PostgreSQL).
"""

import os
import logging
import threading
import time
from collections import deque
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request
import json

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.governance import User
from app.models.master_data import Country, Currency
from app.models.proposals import Customer, Deal, Proposal, ProposalContact, ProposalCountry, ProposalVersion
from app.models.integrations import CrmSyncLog

logger = logging.getLogger(__name__)

HUBSPOT_API_BASE = "https://api.hubapi.com"


class HubSpotIntegrationError(Exception):
    """Base exception for HubSpot CRM integration failures."""
    pass


class HubSpotAuthenticationError(HubSpotIntegrationError):
    """Raised when the HubSpot API token is missing, invalid, or expired."""
    pass


class HubSpotNotFoundError(HubSpotIntegrationError):
    """Raised when a requested HubSpot record does not exist."""
    pass


def get_hubspot_token() -> Optional[str]:
    """Retrieve HubSpot Access Token from environment. Never returns a hardcoded token."""
    return os.getenv("HUBSPOT_ACCESS_TOKEN") or os.getenv("HUBSPOT_API_KEY")


def is_hubspot_configured() -> bool:
    """Check if HubSpot API credentials are configured in the environment."""
    token = get_hubspot_token()
    return bool(token and token.strip())


# =============================================================================
# Development / Demo Mock HubSpot CRM Data
# =============================================================================

MOCK_HUBSPOT_DEALS: List[Dict[str, Any]] = [
    {
        "hubspot_deal_id": "18452209731",
        "aliases": ["HS-1001", "18452209731"],
        "deal_name": "Amazon – Global Workforce Deal",
        "company_name": "Amazon",
        "stage": "Qualified",
        "country": "India",
        "region": "India",
        "sub_region": "South",
        "currency": "USD",
        "amount": 1250000.0,
        "deal_owner": "Priya Sharma",
        "close_date": "2026-12-31",
        "deal_type": "New Business",
        "products": ["Adrenalin Core HCM", "Adrenalin Global Payroll", "Talent Acquisition Suite"],
        "company": {
            "name": "Amazon",
            "industry": "Technology / E-Commerce",
            "employees": 45000,
            "country": "India",
        },
        "contacts": [
            {
                "id": "c1",
                "name": "Rajesh Kumar",
                "email": "rajesh.kumar@amazon.com",
                "role_title": "VP - Global People Operations",
                "phone": "+91 98450 11223",
                "is_primary": True,
                "is_included": True,
            },
            {
                "id": "c2",
                "name": "Anita Desai",
                "email": "anita.desai@amazon.com",
                "role_title": "Head of HR Shared Services",
                "phone": "+91 98450 44556",
                "is_primary": False,
                "is_included": True,
            },
            {
                "id": "c3",
                "name": "Vikram Seth",
                "email": "vikram.seth@amazon.com",
                "role_title": "Global Procurement Director",
                "phone": "+91 98450 77889",
                "is_primary": False,
                "is_included": True,
            },
        ],
    },
    {
        "hubspot_deal_id": "18452213307",
        "aliases": ["HS-1002", "18452213307"],
        "deal_name": "Gulf Crest Bank – HCM Transformation",
        "company_name": "Gulf Crest Bank",
        "stage": "Decision Maker Bought-In",
        "country": "United Arab Emirates",
        "region": "Middle East",
        "sub_region": "GCC",
        "currency": "AED",
        "amount": 3400000.0,
        "deal_owner": "Arjun Menon",
        "close_date": "2027-01-31",
        "deal_type": "Enterprise Transformation",
        "products": ["Adrenalin Core HCM", "Time & Attendance", "Payroll Middle East", "Performance Management"],
        "company": {
            "name": "Gulf Crest Bank",
            "industry": "Banking & Financial Services",
            "employees": 18000,
            "country": "United Arab Emirates",
        },
        "contacts": [
            {
                "id": "c4",
                "name": "Omar Al Haddad",
                "email": "omar.alhaddad@gulfcrest.com",
                "role_title": "Chief Human Resources Officer",
                "phone": "+971 4 312 8800",
                "is_primary": True,
                "is_included": True,
            },
            {
                "id": "c5",
                "name": "Layla Mansoor",
                "email": "layla.mansoor@gulfcrest.com",
                "role_title": "VP Human Capital",
                "phone": "+971 4 312 8801",
                "is_primary": False,
                "is_included": True,
            },
            {
                "id": "c6",
                "name": "Tariq Al-Hashimi",
                "email": "tariq.hashimi@gulfcrest.com",
                "role_title": "Head of Enterprise Procurement",
                "phone": "+971 4 312 8802",
                "is_primary": False,
                "is_included": True,
            },
        ],
    },
    {
        "hubspot_deal_id": "18452218840",
        "aliases": ["HS-1003", "18452218840"],
        "deal_name": "Straits Federal Bank – Talent Suite Rollout",
        "company_name": "Straits Federal Bank",
        "stage": "Presentation Scheduled",
        "country": "Malaysia",
        "region": "APAC",
        "sub_region": "Southeast Asia",
        "currency": "MYR",
        "amount": 2100000.0,
        "deal_owner": "Priya Sharma",
        "close_date": "2027-02-15",
        "deal_type": "New Business",
        "products": ["Adrenalin Core HCM", "Talent Acquisition Suite", "Performance Management"],
        "company": {
            "name": "Straits Federal Bank",
            "industry": "Banking & Financial Services",
            "employees": 14000,
            "country": "Malaysia",
        },
        "contacts": [
            {
                "id": "c7",
                "name": "Sarah Chen",
                "email": "sarah.chen@straitsfed.com",
                "role_title": "Managing Director - HR Transformation",
                "phone": "+60 3 2188 9000",
                "is_primary": True,
                "is_included": True,
            },
            {
                "id": "c8",
                "name": "David Lim",
                "email": "david.lim@straitsfed.com",
                "role_title": "Regional Head of IT Solutions",
                "phone": "+60 3 2188 9001",
                "is_primary": False,
                "is_included": True,
            },
        ],
    },
    {
        "hubspot_deal_id": "18452220115",
        "aliases": ["HS-1004", "18452220115"],
        "deal_name": "Savanna Telecom – Payroll & WageSync",
        "company_name": "Savanna Telecom",
        "stage": "Contract Sent",
        "country": "Kenya",
        "region": "Africa",
        "sub_region": "East Africa",
        "currency": "KES",
        "amount": 98000000.0,
        "deal_owner": "Arjun Menon",
        "close_date": "2026-12-20",
        "deal_type": "Enterprise Expansion",
        "products": ["Adrenalin Global Payroll", "Time & Attendance", "Employee Self Service"],
        "company": {
            "name": "Savanna Telecom",
            "industry": "Telecommunications",
            "employees": 8500,
            "country": "Kenya",
        },
        "contacts": [
            {
                "id": "c9",
                "name": "Joseph Kamau",
                "email": "joseph.kamau@savannatel.co.ke",
                "role_title": "Chief People Officer",
                "phone": "+254 20 760 1100",
                "is_primary": True,
                "is_included": True,
            },
            {
                "id": "c10",
                "name": "Faith Mwangi",
                "email": "faith.mwangi@savannatel.co.ke",
                "role_title": "Head of Payroll & Benefits",
                "phone": "+254 20 760 1101",
                "is_primary": False,
                "is_included": True,
            },
        ],
    },
    {
        "hubspot_deal_id": "18452224902",
        "aliases": ["HS-1005", "18452224902"],
        "deal_name": "Deccan Steel – Learning Cloud",
        "company_name": "Deccan Steel",
        "stage": "Qualified",
        "country": "India",
        "region": "India",
        "sub_region": "South Asia",
        "currency": "INR",
        "amount": 42000000.0,
        "deal_owner": "Priya Sharma",
        "close_date": "2027-03-31",
        "deal_type": "Strategic Partnership",
        "products": ["Adrenalin Core HCM", "Learning Management", "Enterprise HR Analytics"],
        "company": {
            "name": "Deccan Steel",
            "industry": "Manufacturing & Mining",
            "employees": 52000,
            "country": "India",
        },
        "contacts": [
            {
                "id": "c11",
                "name": "Rajesh Verma",
                "email": "rajesh.verma@deccansteel.com",
                "role_title": "Executive Vice President - HR",
                "phone": "+91 40 2345 6789",
                "is_primary": True,
                "is_included": True,
            },
            {
                "id": "c12",
                "name": "Neha Sharma",
                "email": "neha.sharma@deccansteel.com",
                "role_title": "Lead Strategic Procurement",
                "phone": "+91 40 2345 6790",
                "is_primary": False,
                "is_included": True,
            },
        ],
    },
]


# =============================================================================
# Provider Implementations (Mock vs Real)
# =============================================================================

def normalize_search_text(text: str) -> str:
    """Normalize text for resilient matching (standardizing en-dashes, em-dashes, and case)."""
    if not text:
        return ""
    return str(text).replace("–", "-").replace("—", "-").strip().lower()


class MockHubSpotProvider:
    """High-fidelity development provider returning structured sample CRM deals."""

    def search_deals(self, query: str = "") -> List[Dict[str, Any]]:
        q_norm = normalize_search_text(query)
        if not q_norm:
            return [
                {
                    "hubspot_deal_id": d["hubspot_deal_id"],
                    "deal_name": d["deal_name"],
                    "company_name": d["company_name"],
                    "amount": d["amount"],
                    "currency": d["currency"],
                    "stage": d["stage"],
                    "stage_id": "decisionmakerboughtin" if "Bought" in d.get("stage", "") else "qualifiedtobuy",
                    "pipeline": "Net New Pipeline",
                    "pipeline_id": "default",
                    "is_p3_eligible": "Bought" in d.get("stage", "") or "Qualified" in d.get("stage", ""),
                    "country": d["country"],
                    "region": d["region"],
                    "sub_region": d.get("sub_region"),
                    "hosting_model": d.get("hosting_model", "Public Cloud"),
                    "company_headcount_segment": d.get("company_headcount_segment", "500-1000"),
                    "productsolutions": ";".join(d.get("products", [])),
                    "products": d.get("products", []),
                    "tcv": d.get("amount"),
                    "acv": d.get("amount"),
                    "arr": d.get("amount"),
                    "deal_owner": d.get("deal_owner"),
                    "close_date": d.get("close_date"),
                    "deal_type": d.get("deal_type"),
                    "is_demo_data": True,
                }
                for d in MOCK_HUBSPOT_DEALS
            ]

        results = []
        for d in MOCK_HUBSPOT_DEALS:
            deal_id_norm = normalize_search_text(d["hubspot_deal_id"])
            name_norm = normalize_search_text(d["deal_name"])
            comp_norm = normalize_search_text(d["company_name"])
            owner_norm = normalize_search_text(d.get("deal_owner", ""))
            aliases_norm = [normalize_search_text(a) for a in d.get("aliases", [])]

            if (
                q_norm in deal_id_norm
                or q_norm in name_norm
                or q_norm in comp_norm
                or q_norm in owner_norm
                or any(q_norm in a for a in aliases_norm)
            ):
                results.append({
                    "hubspot_deal_id": d["hubspot_deal_id"],
                    "deal_name": d["deal_name"],
                    "company_name": d["company_name"],
                    "amount": d["amount"],
                    "currency": d["currency"],
                    "stage": d["stage"],
                    "stage_id": "decisionmakerboughtin" if "Bought" in d.get("stage", "") else "qualifiedtobuy",
                    "pipeline": "Net New Pipeline",
                    "pipeline_id": "default",
                    "is_p3_eligible": "Bought" in d.get("stage", "") or "Qualified" in d.get("stage", ""),
                    "country": d["country"],
                    "region": d["region"],
                    "sub_region": d.get("sub_region"),
                    "hosting_model": d.get("hosting_model", "Public Cloud"),
                    "company_headcount_segment": d.get("company_headcount_segment", "500-1000"),
                    "productsolutions": ";".join(d.get("products", [])),
                    "products": d.get("products", []),
                    "tcv": d.get("amount"),
                    "acv": d.get("amount"),
                    "arr": d.get("amount"),
                    "deal_owner": d.get("deal_owner"),
                    "close_date": d.get("close_date"),
                    "deal_type": d.get("deal_type"),
                    "is_demo_data": True,
                })
        return results

    def fetch_deal(self, deal_id: str) -> Dict[str, Any]:
        deal_id_clean = deal_id.strip()
        deal_id_norm = normalize_search_text(deal_id_clean)
        for d in MOCK_HUBSPOT_DEALS:
            deal_id_match = (
                normalize_search_text(d["hubspot_deal_id"]) == deal_id_norm
                or deal_id_norm in normalize_search_text(d["hubspot_deal_id"])
                or any(deal_id_norm == normalize_search_text(a) for a in d.get("aliases", []))
            )
            if deal_id_match:
                copy_deal = dict(d)
                copy_deal["is_demo_data"] = True
                copy_deal["stage_id"] = "decisionmakerboughtin" if "Bought" in d.get("stage", "") else "qualifiedtobuy"
                copy_deal["pipeline"] = "Net New Pipeline"
                copy_deal["pipeline_id"] = "default"
                copy_deal["is_p3_eligible"] = "Bought" in d.get("stage", "") or "Qualified" in d.get("stage", "")
                copy_deal["hosting_model"] = d.get("hosting_model", "Public Cloud")
                copy_deal["company_headcount_segment"] = d.get("company_headcount_segment", "500-1000")
                copy_deal["productsolutions"] = ";".join(d.get("products", []))
                copy_deal["tcv"] = d.get("amount")
                copy_deal["acv"] = d.get("amount")
                copy_deal["arr"] = d.get("amount")
                if "HS-" in deal_id_clean.upper():
                    copy_deal["hubspot_deal_id"] = deal_id_clean.upper()
                return copy_deal

        # Fallback synthesized deal if user enters arbitrary numeric ID
        return {
            "hubspot_deal_id": str(deal_id),
            "deal_name": f"Enterprise Deal {deal_id}",
            "company_name": "Sample Enterprise Corp",
            "stage": "Qualified",
            "stage_id": "qualifiedtobuy",
            "pipeline": "Net New Pipeline",
            "pipeline_id": "default",
            "is_p3_eligible": True,
            "country": "India",
            "region": "APAC",
            "sub_region": "South Asia",
            "currency": "INR",
            "amount": 750000.0,
            "deal_owner": "Commercial Desk Analyst",
            "close_date": date.today().isoformat(),
            "deal_type": "New Business",
            "is_demo_data": True,
            "hosting_model": "Public Cloud",
            "company_headcount_segment": "500-1000",
            "productsolutions": "Adrenalin Core HCM;Payroll",
            "products": ["Adrenalin Core HCM", "Payroll"],
            "tcv": 750000.0,
            "acv": 750000.0,
            "arr": 750000.0,
            "company": {
                "name": "Sample Enterprise Corp",
                "industry": "Technology",
                "employees": 500,
                "country": "India",
            },
            "contacts": [
                {
                    "id": "c_auto_1",
                    "name": "Lead Stakeholder",
                    "email": f"contact@{deal_id}.sample.com",
                    "role_title": "CHRO",
                    "phone": "+91 98000 11222",
                    "is_primary": True,
                    "is_included": True,
                }
            ],
        }


# =============================================================================
# Live HubSpot CRM provider
# =============================================================================
#
# Follows the approach of the standalone extractor (HUBSPOT/extract_company_data.py):
#   - every call goes through a sliding-window rate limiter, with Retry-After handling for
#     HTTP 429 and backoff for 502/503/504 and network errors;
#   - associations are read with the CRM v4 associations API (paginated);
#   - companies, contacts and line items are read with the v3 batch-read API;
#   - pipeline / stage ids, owner ids and enumeration values are resolved to the labels
#     HubSpot itself returns (pipelines, owners and properties APIs). Nothing is hardcoded:
#     a value HubSpot does not hold stays empty for the user to fill in on the review screen.
#
# Configuration (backend/.env):
#   HUBSPOT_ACCESS_TOKEN               private app token (required for live mode)
#   HUBSPOT_MAX_REQUESTS_PER_SECOND    request rate limit (falls back to MAX_REQUESTS_PER_SECOND)
#   HUBSPOT_IMPORT_STAGE_IDS           comma-separated deal stage ids that may be imported into a
#                                      proposal; when unset, eligibility is not enforced
#   HUBSPOT_METADATA_CACHE_SECONDS     how long pipeline / owner / property metadata is cached

# HubSpot property names read by the integration (same properties as the extractor).
HUBSPOT_DEAL_PROPERTIES = [
    "dealname", "amount", "deal_currency_code", "dealstage", "pipeline", "closedate",
    "hubspot_owner_id", "description", "hosting_model", "company_headcount_segment",
    "country_adr", "region_adr", "sub_region_adr", "tcv", "hs_tcv", "acv", "hs_acv",
    "arr", "hs_arr", "productsolutions", "old_adrenalin_product__solutions",
    "adrenalin_product__solutions_details", "hs_primary_associated_company",
]
HUBSPOT_COMPANY_PROPERTIES = [
    "name", "domain", "industry", "numberofemployees", "country", "city", "state",
]
HUBSPOT_CONTACT_PROPERTIES = [
    "firstname", "lastname", "email", "phone", "mobilephone",
    "hs_calculated_phone_number", "hs_calculated_mobile_number", "jobtitle",
]
HUBSPOT_LINE_ITEM_PROPERTIES = ["name", "price", "quantity", "amount"]

# Deal properties whose stored value is an option key that HubSpot maps to a display label.
_DEAL_ENUM_PROPERTIES = (
    "country_adr", "region_adr", "sub_region_adr", "hosting_model",
    "company_headcount_segment", "productsolutions",
)

_SEARCH_PAGE_SIZE = 25      # deals returned per search (HubSpot allows up to 100)
_BATCH_SIZE = 100           # HubSpot batch-read limit
_MAX_RETRIES = 4


def _env_float(*names: str, default: float) -> float:
    for name in names:
        raw = (os.getenv(name) or "").strip()
        if raw:
            try:
                return float(raw)
            except ValueError:
                logger.warning("Ignoring non-numeric %s", name)
    return default


def import_eligible_stage_ids() -> Optional[set]:
    """Deal stage ids allowed into a proposal (HUBSPOT_IMPORT_STAGE_IDS); None when not configured."""
    raw = (os.getenv("HUBSPOT_IMPORT_STAGE_IDS") or "").strip()
    if not raw:
        return None
    return {s.strip() for s in raw.split(",") if s.strip()}


class _RateLimiter:
    """Sliding-window limiter: a minimum spacing between calls and a cap per 10 seconds."""

    def __init__(self, max_per_second: float):
        self.max_per_second = max(0.1, float(max_per_second))
        self.min_interval = 1.0 / self.max_per_second
        self.max_per_10s = max(1, int(self.max_per_second * 10))
        self.timestamps: deque = deque()
        self.last = 0.0
        self.lock = threading.Lock()

    def acquire(self) -> None:
        with self.lock:
            now = time.time()
            if now - self.last < self.min_interval:
                time.sleep(self.min_interval - (now - self.last))
                now = time.time()
            while self.timestamps and self.timestamps[0] <= now - 10.0:
                self.timestamps.popleft()
            if len(self.timestamps) >= self.max_per_10s:
                wait = self.timestamps[0] + 10.0 - now + 0.05
                if wait > 0:
                    time.sleep(wait)
                now = time.time()
                while self.timestamps and self.timestamps[0] <= now - 10.0:
                    self.timestamps.popleft()
            self.last = now
            self.timestamps.append(now)


_rate_limiter: Optional[_RateLimiter] = None
_rate_limiter_lock = threading.Lock()


def _get_rate_limiter() -> _RateLimiter:
    global _rate_limiter
    with _rate_limiter_lock:
        rate = _env_float("HUBSPOT_MAX_REQUESTS_PER_SECOND", "MAX_REQUESTS_PER_SECOND", default=8.0)
        if _rate_limiter is None or _rate_limiter.max_per_second != max(0.1, rate):
            _rate_limiter = _RateLimiter(rate)
        return _rate_limiter


def _to_number(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> Optional[int]:
    num = _to_number(value)
    return int(num) if num is not None else None


def _clean(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


class RealHubSpotProvider:
    """HubSpot CRM provider using the private app access token."""

    # Metadata shared by every request (pipelines, owners, property options), refreshed on a TTL.
    _cache: Dict[str, Tuple[float, Any]] = {}
    _cache_lock = threading.Lock()

    # ------------------------------------------------------------------ transport

    def _request(
        self,
        endpoint: str,
        method: str = "GET",
        payload: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        token = get_hubspot_token()
        if not token or not token.strip():
            raise HubSpotAuthenticationError(
                "HubSpot CRM integration is not configured. Set HUBSPOT_ACCESS_TOKEN in the backend environment."
            )

        url = f"{HUBSPOT_API_BASE}{endpoint}"
        if params:
            url = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode(params)}"
        headers = {
            "Authorization": f"Bearer {token.strip()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        data = json.dumps(payload).encode("utf-8") if payload is not None else None

        retries = 0
        backoff = 2.0
        while True:
            _get_rate_limiter().acquire()
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=30) as response:
                    body = response.read().decode("utf-8")
                    return json.loads(body) if body else {}
            except urllib.error.HTTPError as exc:
                code = exc.code
                if code in (429, 502, 503, 504) and retries < _MAX_RETRIES:
                    retries += 1
                    wait = backoff
                    if code == 429:
                        try:
                            wait = float(exc.headers.get("Retry-After") or backoff)
                        except (TypeError, ValueError):
                            wait = backoff
                    wait = max(wait, 1.0)
                    logger.warning("HubSpot HTTP %s on %s; retry %s/%s in %.1fs", code, endpoint.split("?")[0], retries, _MAX_RETRIES, wait)
                    time.sleep(wait)
                    backoff *= 2.0
                    continue
                detail = exc.read().decode("utf-8", errors="replace")[:300]
                logger.error("HubSpot API error %s for %s: %s", code, endpoint.split("?")[0], detail)
                if code == 401:
                    raise HubSpotAuthenticationError("HubSpot API token is invalid or expired.") from exc
                if code == 403:
                    raise HubSpotAuthenticationError(
                        "The HubSpot private app token is missing a required scope for this request."
                    ) from exc
                if code == 404:
                    raise HubSpotNotFoundError("The requested HubSpot record was not found.") from exc
                raise HubSpotIntegrationError(f"HubSpot API returned status {code}.") from exc
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                if retries < _MAX_RETRIES:
                    retries += 1
                    logger.warning("HubSpot network error on %s (%s); retry %s/%s", endpoint.split("?")[0], exc, retries, _MAX_RETRIES)
                    time.sleep(backoff)
                    backoff *= 1.5
                    continue
                raise HubSpotIntegrationError("Could not reach the HubSpot API.") from exc

    # ------------------------------------------------------------------ metadata (cached)

    @classmethod
    def _cached(cls, key: str, loader):
        ttl = _env_float("HUBSPOT_METADATA_CACHE_SECONDS", default=600.0)
        now = time.time()
        with cls._cache_lock:
            hit = cls._cache.get(key)
            if hit and now - hit[0] < ttl:
                return hit[1]
        value = loader()
        with cls._cache_lock:
            cls._cache[key] = (now, value)
        return value

    @classmethod
    def clear_cache(cls) -> None:
        with cls._cache_lock:
            cls._cache.clear()

    def pipelines(self) -> Dict[str, Dict[str, Any]]:
        """pipeline id -> {label, stages: {stage id -> {label, is_closed, probability}}}."""

        def load():
            out: Dict[str, Dict[str, Any]] = {}
            for pipe in self._request("/crm/v3/pipelines/deals").get("results", []):
                stages = {}
                for st in pipe.get("stages", []):
                    meta = st.get("metadata") or {}
                    stages[str(st.get("id"))] = {
                        "label": st.get("label") or str(st.get("id")),
                        "is_closed": str(meta.get("isClosed", "")).lower() == "true",
                        "probability": _to_number(meta.get("probability")),
                    }
                out[str(pipe.get("id"))] = {"label": pipe.get("label") or str(pipe.get("id")), "stages": stages}
            return out

        return self._cached("pipelines", load)

    def owners(self) -> Dict[str, str]:
        """owner id -> display name. Empty when the token lacks the owners scope."""

        def load():
            out: Dict[str, str] = {}
            after = None
            try:
                while True:
                    params = {"limit": 100}
                    if after:
                        params["after"] = after
                    data = self._request("/crm/v3/owners", params=params)
                    for o in data.get("results", []):
                        name = " ".join(p for p in (o.get("firstName"), o.get("lastName")) if p).strip()
                        out[str(o.get("id"))] = name or o.get("email") or str(o.get("id"))
                    after = (data.get("paging") or {}).get("next", {}).get("after")
                    if not after:
                        break
            except HubSpotIntegrationError as exc:
                logger.warning("HubSpot owners could not be loaded: %s", exc)
            return out

        return self._cached("owners", load)

    def property_options(self, object_type: str, prop: str) -> Dict[str, str]:
        """Enumeration option value -> label for one property (empty for non-enumerations)."""

        def load():
            try:
                data = self._request(f"/crm/v3/properties/{object_type}/{prop}")
            except HubSpotNotFoundError:
                return {}
            return {str(o.get("value")): o.get("label") or str(o.get("value")) for o in data.get("options", []) or []}

        return self._cached(f"options:{object_type}:{prop}", load)

    def property_option_list(self, object_type: str, prop: str) -> List[Dict[str, str]]:
        """Options of an enumeration property in HubSpot's display order."""

        def load():
            try:
                data = self._request(f"/crm/v3/properties/{object_type}/{prop}")
            except HubSpotNotFoundError:
                return []
            opts = [o for o in data.get("options", []) or [] if not o.get("hidden")]
            opts.sort(key=lambda o: o.get("displayOrder", 0))
            return [{"value": str(o.get("value")), "label": o.get("label") or str(o.get("value"))} for o in opts]

        return self._cached(f"optionlist:{object_type}:{prop}", load)

    def _label(self, object_type: str, prop: str, value: Optional[str]) -> Optional[str]:
        """Display label for an enumeration value (multi-select values are ';'-separated)."""
        value = _clean(value)
        if value is None:
            return None
        options = self.property_options(object_type, prop)
        parts = [p.strip() for p in value.split(";") if p.strip()]
        return ", ".join(options.get(p, p) for p in parts) if options else value

    def resolve_stage_info(self, pipeline_id: Optional[str], stage_id: Optional[str]) -> Tuple[Optional[str], Optional[str], Optional[bool]]:
        """(pipeline label, stage label, import eligibility). Eligibility is None when not configured."""
        pid, sid = _clean(pipeline_id), _clean(stage_id)
        pipe = self.pipelines().get(pid or "", {})
        stage = (pipe.get("stages") or {}).get(sid or "")
        pipe_label = pipe.get("label") or pid
        stage_label = (stage or {}).get("label") or sid
        allowed = import_eligible_stage_ids()
        eligible = None if allowed is None or sid is None else sid in allowed
        return pipe_label, stage_label, eligible

    def _lost_stage_ids(self) -> List[str]:
        """Stages HubSpot marks closed with zero probability (closed lost), across all pipelines."""
        return [
            sid
            for pipe in self.pipelines().values()
            for sid, st in (pipe.get("stages") or {}).items()
            if st.get("is_closed") and (st.get("probability") or 0) == 0
        ]

    # ------------------------------------------------------------------ reads

    def _association_ids(self, from_obj: str, object_id: str, to_obj: str) -> List[str]:
        ids: List[str] = []
        after = None
        while True:
            params = {"limit": 100}
            if after:
                params["after"] = after
            data = self._request(f"/crm/v4/objects/{from_obj}/{object_id}/associations/{to_obj}", params=params)
            ids.extend(str(r.get("toObjectId")) for r in data.get("results", []) if r.get("toObjectId"))
            after = (data.get("paging") or {}).get("next", {}).get("after")
            if not after:
                break
        return list(dict.fromkeys(ids))

    def _batch_association_ids(self, from_obj: str, to_obj: str, ids: List[str]) -> Dict[str, List[str]]:
        out: Dict[str, List[str]] = {}
        unique = list(dict.fromkeys(i for i in ids if i))
        for i in range(0, len(unique), _BATCH_SIZE):
            chunk = unique[i:i + _BATCH_SIZE]
            data = self._request(
                f"/crm/v4/associations/{from_obj}/{to_obj}/batch/read",
                method="POST",
                payload={"inputs": [{"id": x} for x in chunk]},
            )
            for r in data.get("results", []):
                src = str((r.get("from") or {}).get("id"))
                out[src] = [str(t.get("toObjectId")) for t in r.get("to", []) if t.get("toObjectId")]
        return out

    def _batch_read(self, object_type: str, ids: List[str], properties: List[str]) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        unique = list(dict.fromkeys(i for i in ids if i))
        for i in range(0, len(unique), _BATCH_SIZE):
            chunk = unique[i:i + _BATCH_SIZE]
            data = self._request(
                f"/crm/v3/objects/{object_type}/batch/read",
                method="POST",
                payload={"properties": properties, "inputs": [{"id": x} for x in chunk]},
            )
            for r in data.get("results", []):
                out[str(r.get("id"))] = r.get("properties") or {}
        return out

    # ------------------------------------------------------------------ mapping

    def _map_deal(self, deal_id: str, props: Dict[str, Any], company_name: Optional[str]) -> Dict[str, Any]:
        pid, sid = _clean(props.get("pipeline")), _clean(props.get("dealstage"))
        pipe_label, stage_label, eligible = self.resolve_stage_info(pid, sid)
        raw_products = _clean(props.get("productsolutions"))
        product_options = self.property_options("deals", "productsolutions") if raw_products else {}
        products = [product_options.get(p.strip(), p.strip()) for p in (raw_products or "").split(";") if p.strip()]
        owner_id = _clean(props.get("hubspot_owner_id"))
        labels = {p: self._label("deals", p, props.get(p)) for p in _DEAL_ENUM_PROPERTIES}
        return {
            "hubspot_deal_id": str(deal_id),
            "deal_name": _clean(props.get("dealname")),
            "company_name": company_name,
            "amount": _to_number(props.get("amount")),
            "currency": _clean(props.get("deal_currency_code")),
            "close_date": _clean(props.get("closedate")),
            "pipeline": pipe_label,
            "pipeline_id": pid,
            "stage": stage_label,
            "stage_id": sid,
            "is_p3_eligible": eligible,
            "country": labels["country_adr"],
            "country_adr": labels["country_adr"],
            "region": labels["region_adr"],
            "region_adr": labels["region_adr"],
            "sub_region": labels["sub_region_adr"],
            "sub_region_adr": labels["sub_region_adr"],
            "hosting_model": labels["hosting_model"],
            "company_headcount_segment": labels["company_headcount_segment"],
            "productsolutions": ", ".join(products) or None,
            "products": products,
            "product_solutions_details": _clean(props.get("adrenalin_product__solutions_details")),
            "old_adrenalin_product__solutions": _clean(props.get("old_adrenalin_product__solutions")),
            "tcv": _to_number(props.get("tcv") or props.get("hs_tcv")),
            "acv": _to_number(props.get("acv") or props.get("hs_acv")),
            "arr": _to_number(props.get("arr") or props.get("hs_arr")),
            "deal_owner": self.owners().get(owner_id, owner_id) if owner_id else None,
            "description": _clean(props.get("description")),
            "is_demo_data": False,
        }

    def _map_company(self, company_id: str, cp: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": str(company_id),
            "name": _clean(cp.get("name")),
            "domain": _clean(cp.get("domain")),
            "industry": self._label("companies", "industry", cp.get("industry")),
            "employees": _to_int(cp.get("numberofemployees")),
            "country": _clean(cp.get("country")),
            "city": _clean(cp.get("city")),
            "state": _clean(cp.get("state")),
        }

    @staticmethod
    def _map_contact(contact_id: str, ctp: Dict[str, Any]) -> Dict[str, Any]:
        name = " ".join(p for p in (_clean(ctp.get("firstname")), _clean(ctp.get("lastname"))) if p) or None
        phone = (
            _clean(ctp.get("phone"))
            or _clean(ctp.get("hs_calculated_phone_number"))
            or _clean(ctp.get("mobilephone"))
            or _clean(ctp.get("hs_calculated_mobile_number"))
        )
        return {
            "id": str(contact_id),
            "name": name,
            "email": _clean(ctp.get("email")),
            "phone": phone,
            "role_title": _clean(ctp.get("jobtitle")),
            "is_primary": False,
            "is_included": True,
        }

    # ------------------------------------------------------------------ public API

    def search_deals(self, query: str = "") -> List[Dict[str, Any]]:
        """Open deals (closed-lost stages excluded), newest first, optionally matching `query`."""
        lost = self._lost_stage_ids()
        payload: Dict[str, Any] = {
            "properties": HUBSPOT_DEAL_PROPERTIES,
            "sorts": [{"propertyName": "hs_lastmodifieddate", "direction": "DESCENDING"}],
            "limit": _SEARCH_PAGE_SIZE,
        }
        if lost:
            payload["filterGroups"] = [{"filters": [{"propertyName": "dealstage", "operator": "NOT_IN", "values": lost}]}]
        q = (query or "").strip()
        if q:
            payload["query"] = q

        rows: Dict[str, Dict[str, Any]] = {}
        for d in self._request("/crm/v3/objects/deals/search", method="POST", payload=payload).get("results", []):
            rows[str(d.get("id"))] = d.get("properties") or {}

        extra_ids: List[str] = []
        if q.isdigit() and q not in rows:
            # A numeric query may be a deal id.
            extra_ids.append(q)
        elif q:
            # Deals of companies whose name matches (as the extractor's company search does).
            companies_found = self._request(
                "/crm/v3/objects/companies/search",
                method="POST",
                payload={"query": q, "properties": ["name"], "limit": _SEARCH_PAGE_SIZE},
            ).get("results", [])
            company_ids = [str(c.get("id")) for c in companies_found if c.get("id")]
            if company_ids:
                for deal_ids in self._batch_association_ids("companies", "deals", company_ids).values():
                    extra_ids.extend(d for d in deal_ids if d not in rows)
        if extra_ids:
            found = self._batch_read("deals", extra_ids[: _SEARCH_PAGE_SIZE * 4], HUBSPOT_DEAL_PROPERTIES)
            for did, props in found.items():
                if _clean(props.get("dealstage")) not in lost:
                    rows[did] = props

        # Company names: the deal's primary company, else its first associated company.
        company_for: Dict[str, Optional[str]] = {
            did: _clean(p.get("hs_primary_associated_company")) for did, p in rows.items()
        }
        missing = [did for did, cid in company_for.items() if not cid]
        if missing:
            assoc = self._batch_association_ids("deals", "companies", missing)
            for did in missing:
                company_for[did] = (assoc.get(did) or [None])[0]
        companies = self._batch_read("companies", [c for c in company_for.values() if c], ["name"])

        return [
            self._map_deal(did, props, _clean((companies.get(company_for.get(did) or "") or {}).get("name")))
            for did, props in rows.items()
        ]

    def fetch_deal(self, deal_id: str) -> Dict[str, Any]:
        """One deal with its company, contacts and line items."""
        deal_id = str(deal_id).strip()
        deal = self._request(
            f"/crm/v3/objects/deals/{urllib.parse.quote(deal_id)}",
            params={"properties": ",".join(HUBSPOT_DEAL_PROPERTIES)},
        )
        props = deal.get("properties") or {}

        company_id = _clean(props.get("hs_primary_associated_company"))
        if not company_id:
            company_id = (self._association_ids("deals", deal_id, "companies") or [None])[0]
        company: Dict[str, Any] = {}
        if company_id:
            company_props = self._batch_read("companies", [company_id], HUBSPOT_COMPANY_PROPERTIES).get(company_id)
            if company_props is not None:
                company = self._map_company(company_id, company_props)

        contact_ids = self._association_ids("deals", deal_id, "contacts")
        contact_rows = self._batch_read("contacts", contact_ids, HUBSPOT_CONTACT_PROPERTIES)
        contacts = [self._map_contact(cid, contact_rows[cid]) for cid in contact_ids if cid in contact_rows]

        line_item_ids = self._association_ids("deals", deal_id, "line_items")
        line_rows = self._batch_read("line_items", line_item_ids, HUBSPOT_LINE_ITEM_PROPERTIES)
        line_items = [
            {
                "id": lid,
                "name": _clean(line_rows[lid].get("name")),
                "price": _to_number(line_rows[lid].get("price")),
                "quantity": _to_number(line_rows[lid].get("quantity")),
                "amount": _to_number(line_rows[lid].get("amount")),
            }
            for lid in line_item_ids
            if lid in line_rows
        ]

        result = self._map_deal(deal_id, props, company.get("name"))
        result.update({"company": company, "contacts": contacts, "line_items": line_items})
        return result

    def field_options(self) -> Dict[str, List[Dict[str, str]]]:
        """Review-screen choices taken from the HubSpot deal properties."""
        return {prop: self.property_option_list("deals", prop) for prop in ("country_adr", "region_adr", "sub_region_adr")}


def get_hubspot_provider():
    """Factory resolving RealHubSpotProvider if token is configured, else MockHubSpotProvider."""
    if is_hubspot_configured():
        return RealHubSpotProvider(), False
    return MockHubSpotProvider(), True


def search_hubspot_deals(query: str = "") -> List[Dict[str, Any]]:
    provider, _ = get_hubspot_provider()
    return provider.search_deals(query)


def fetch_hubspot_deal(deal_id: str) -> Dict[str, Any]:
    provider, _ = get_hubspot_provider()
    return provider.fetch_deal(deal_id)


# =============================================================================
# Proposal Population (Idempotent DB Persistence)
# =============================================================================

def _resolve_country(db: Session, name: str) -> Optional[Country]:
    """Exact, case-insensitive match on the country master's name or ISO code (no guessing)."""
    key = name.strip().lower()
    rows = db.execute(
        select(Country).where((func.lower(Country.name) == key) | (func.lower(Country.iso_code) == key))
    ).scalars().all()
    active = [c for c in rows if (c.status or "").lower() == "active"]
    return (active or rows or [None])[0]


def import_deal_to_proposal(
    *,
    db: Session,
    deal_payload: Dict[str, Any],
    acting_user_id: int,
) -> Dict[str, Any]:
    """Populate database models (Customer, Deal, Proposal, Contacts, Country) idempotently from HubSpot data."""
    hubspot_deal_id = str(deal_payload.get("hubspot_deal_id", ""))
    if not hubspot_deal_id:
        raise ValueError("Missing hubspot_deal_id in import payload")

    # If deal_payload is missing deal_name or company details, enrich from live provider
    if not deal_payload.get("deal_name") or not deal_payload.get("company"):
        try:
            live_deal = fetch_hubspot_deal(hubspot_deal_id)
            for k, v in live_deal.items():
                if k not in deal_payload or deal_payload[k] is None:
                    deal_payload[k] = v
        except Exception as exc:
            logger.warning(f"Could not enrich deal details for {hubspot_deal_id} during import: {exc}")

    company_data = deal_payload.get("company") or {}
    deal_name = _clean(deal_payload.get("deal_name"))
    company_name = _clean(company_data.get("name")) or _clean(deal_payload.get("company_name"))
    company_id = str(company_data.get("id")) if company_data.get("id") else None
    if not deal_name:
        raise ValueError("The deal has no name. Enter the deal name before importing.")
    if not company_name:
        raise ValueError("The deal has no associated company. Enter the company name before importing.")

    # Stage eligibility is configuration (HUBSPOT_IMPORT_STAGE_IDS); unset means not enforced.
    allowed_stages = import_eligible_stage_ids()
    stage_id = _clean(deal_payload.get("stage_id"))
    if allowed_stages is not None and stage_id is not None and stage_id not in allowed_stages:
        raise ValueError(
            f"Deal stage '{deal_payload.get('stage') or stage_id}' is not enabled for proposal import."
        )

    try:
        # 1. Acting user (must exist; never substituted)
        user = db.get(User, acting_user_id)
        if not user or not user.is_active:
            raise ValueError("The acting user is unknown or inactive.")

        # 2. Country and currency: exact match on the masters, never guessed
        country_name = (
            _clean(deal_payload.get("country"))
            or _clean(deal_payload.get("country_adr"))
            or _clean(company_data.get("country"))
        )
        if not country_name:
            raise ValueError("Select the deployment country before importing (the HubSpot deal has none).")
        country = _resolve_country(db, country_name)
        if not country:
            raise ValueError(
                f"Country '{country_name}' does not match any country master. Select a configured country."
            )

        currency_code = _clean(deal_payload.get("currency"))
        if not currency_code:
            raise ValueError("Select the deal currency before importing (the HubSpot deal has none).")
        currency = db.execute(
            select(Currency).where(func.upper(Currency.code) == currency_code.upper())
        ).scalars().first()
        if not currency:
            raise ValueError(
                f"Currency '{currency_code}' does not match any currency master. Select a configured currency."
            )

        # 3. Resolve / Create Customer (Idempotent by external company_id or hubspot_deal_id)
        cust_code = f"CUST-HS-{company_id}" if company_id else f"CUST-HS-{hubspot_deal_id}"
        customer = db.execute(
            select(Customer).where(Customer.code == cust_code)
        ).scalars().first()

        from app.services.hubspot_mapping_service import HubSpotMappingService
        mapping_svc = HubSpotMappingService(db)
        raw_headcount = _to_int(company_data.get("employees")) or _to_int(deal_payload.get("numberofemployees"))
        raw_segment = deal_payload.get("company_headcount_segment")
        resolved_tier, _ = mapping_svc.map_customer_tier(headcount=raw_headcount, segment_str=raw_segment)

        if not customer:
            customer = Customer(
                code=cust_code,
                name=company_name,
                country_id=country.id,
                customer_tier_id=resolved_tier.id if resolved_tier else None,
                industry=_clean(company_data.get("industry")),
                status="active",
            )
            db.add(customer)
            db.flush()
        else:
            customer.name = company_name
            if company_data.get("industry"):
                customer.industry = company_data.get("industry")
            if customer.customer_tier_id is None and resolved_tier:
                customer.customer_tier_id = resolved_tier.id
            db.flush()

        # 4. Resolve / Create Deal (Idempotent by deal code)
        deal_code = f"DEAL-HS-{hubspot_deal_id}"
        deal = db.execute(select(Deal).where(Deal.code == deal_code)).scalars().first()

        close_date_val = None
        raw_date = deal_payload.get("close_date")
        if raw_date:
            try:
                close_date_val = datetime.fromisoformat(str(raw_date).replace("Z", "+00:00")).date()
            except (TypeError, ValueError):
                close_date_val = None

        if not deal:
            deal = Deal(
                code=deal_code,
                name=deal_name,
                customer_id=customer.id,
                owner_user_id=user.id,
                status="open",
                target_close_date=close_date_val,
            )
            db.add(deal)
            db.flush()
        else:
            deal.name = deal_name
            deal.customer_id = customer.id
            deal.target_close_date = close_date_val or deal.target_close_date
            db.flush()

        # 5. Resolve / Create Proposal (Idempotent per Deal or linked to proposal_id)
        proposal_id_input = deal_payload.get("proposal_id")
        proposal = None
        if proposal_id_input:
            try:
                proposal = db.get(Proposal, int(proposal_id_input))
            except (TypeError, ValueError):
                proposal = None
            if proposal is None:
                raise ValueError(f"Proposal {proposal_id_input} does not exist.")

        if not proposal:
            proposal = db.execute(
                select(Proposal).where(Proposal.deal_id == deal.id).order_by(Proposal.id.desc())
            ).scalars().first()

        if not proposal:
            prop_code = f"PROP-HS-{hubspot_deal_id}"
            # Ensure code is unique if another proposal had this code
            existing_prop = db.execute(select(Proposal).where(Proposal.code == prop_code)).scalars().first()
            if existing_prop:
                prop_code = f"PROP-HS-{hubspot_deal_id}-{int(datetime.now().timestamp())}"

            proposal = Proposal(
                code=prop_code,
                deal_id=deal.id,
                customer_id=customer.id,
                currency_id=currency.id,
                status="draft",
                contract_term_months=None,  # entered on the Configurator
                created_by_user_id=user.id,
            )
            db.add(proposal)
            db.flush()

            # Create initial ProposalVersion v1
            from app.models.rate_card import RateCardVersion
            rcv = db.execute(
                select(RateCardVersion).where(RateCardVersion.status == "active").order_by(RateCardVersion.id.desc())
            ).scalars().first()
            if rcv is None:
                raise ValueError("No active rate card version exists. Activate a rate card before importing.")
            rcv_id = rcv.id

            version = ProposalVersion(
                proposal_id=proposal.id,
                version_no=1,
                rate_card_version_id=rcv_id,
                status="draft",
                created_by_user_id=user.id,
                notes=f"Initial draft imported from HubSpot deal {hubspot_deal_id}",
            )
            db.add(version)
            db.flush()

            resolved_dm, _ = mapping_svc.map_deployment_model(deal_payload.get("hosting_model"))
            resolved_pm = None
            if resolved_dm:
                resolved_pm, _ = mapping_svc.map_pricing_model(resolved_dm.id)

            # Add primary Country block
            prop_country = ProposalCountry(
                proposal_id=proposal.id,
                country_id=country.id,
                deployment_model_id=resolved_dm.id if (resolved_dm and resolved_pm) else None,
                pricing_model_id=resolved_pm.id if (resolved_dm and resolved_pm) else None,
                user_headcount=_to_int(company_data.get("employees")),
                is_primary_deployment=True,
            )
            db.add(prop_country)
            db.flush()
        else:
            # Re-importing: only an editable (draft or returned) proposal may be changed.
            if proposal.status not in ("draft", "rejected"):
                raise ValueError(
                    f"Proposal {proposal.code} is '{proposal.status}' and cannot be changed by a HubSpot import."
                )
            # Update CRM linkages without overwriting commercial data
            proposal.deal_id = deal.id
            proposal.customer_id = customer.id
            proposal.currency_id = currency.id

            resolved_dm, _ = mapping_svc.map_deployment_model(deal_payload.get("hosting_model"))
            resolved_pm = None
            if resolved_dm:
                resolved_pm, _ = mapping_svc.map_pricing_model(resolved_dm.id)

            # Ensure country exists in proposal; do not modify existing user headcounts or configured dimensions
            existing_country = next((pc for pc in proposal.countries if pc.country_id == country.id), None)
            if not existing_country:
                prop_country = ProposalCountry(
                    proposal_id=proposal.id,
                    country_id=country.id,
                    deployment_model_id=resolved_dm.id if (resolved_dm and resolved_pm) else None,
                    pricing_model_id=resolved_pm.id if (resolved_dm and resolved_pm) else None,
                    user_headcount=_to_int(company_data.get("employees")),
                    is_primary_deployment=len(proposal.countries) == 0,
                )
                db.add(prop_country)
            else:
                if existing_country.deployment_model_id is None and resolved_dm and resolved_pm:
                    existing_country.deployment_model_id = resolved_dm.id
                    existing_country.pricing_model_id = resolved_pm.id
                if existing_country.user_headcount is None and company_data.get("employees"):
                    existing_country.user_headcount = _to_int(company_data.get("employees"))
            db.flush()

        # 6. Save Contacts (Deduplicated by email)
        contacts_input = [c for c in (deal_payload.get("contacts") or []) if c.get("is_included", True)]
        if contacts_input:
            for c in contacts_input:
                if not _clean(c.get("name")):
                    raise ValueError("Every included contact needs a name.")
                if not _clean(c.get("email")):
                    raise ValueError(f"Contact '{_clean(c.get('name'))}' has no email address in HubSpot. Add one or exclude the contact.")

            db.query(ProposalContact).filter(ProposalContact.proposal_id == proposal.id).delete()
            db.flush()

            seen_emails = set()
            for c in contacts_input:
                email = _clean(c.get("email")).lower()
                if email in seen_emails:
                    continue
                seen_emails.add(email)

                contact_rec = ProposalContact(
                    proposal_id=proposal.id,
                    name=_clean(c.get("name")),
                    email=email,
                    phone=_clean(c.get("phone")),
                    role_title=_clean(c.get("role_title")) or _clean(c.get("designation")),
                    is_primary=bool(c.get("is_primary")),
                )
                db.add(contact_rec)
            db.flush()

        # 7. Resolve Product Families
        raw_family_ids = deal_payload.get("product_family_ids") or []
        raw_products = deal_payload.get("products") or []

        selected_families = []
        from app.models.catalogue import ProductFamily
        if raw_family_ids:
            db_fams = db.execute(
                select(ProductFamily).where(ProductFamily.id.in_(raw_family_ids))
            ).scalars().all()
            selected_families = list(db_fams)
        elif raw_products:
            all_fams = db.execute(select(ProductFamily)).scalars().all()
            for f in all_fams:
                if any(
                    p.strip().lower() in f.name.lower()
                    or f.name.lower() in p.strip().lower()
                    or p.strip().lower() == f.code.lower()
                    for p in raw_products
                ):
                    if f not in selected_families:
                        selected_families.append(f)

        selected_family_ids = [int(f.id) for f in selected_families]
        selected_family_names = [f.name for f in selected_families]

        region_val = _clean(deal_payload.get("region")) or _clean(deal_payload.get("region_adr"))
        sub_region_val = _clean(deal_payload.get("sub_region")) or _clean(deal_payload.get("sub_region_adr"))

        # 8. Record CrmSyncLog for audit & tracking
        sync_log = CrmSyncLog(
            crm_provider="hubspot",
            entity_type="deals",
            entity_id=str(deal.id),
            external_record_id=hubspot_deal_id,
            direction="inbound",
            status="success",
            payload_snapshot={
                "proposal_id": proposal.id,
                "deal_id": deal.id,
                "customer_id": customer.id,
                "hubspot_deal_id": hubspot_deal_id,
                "deal_name": deal_name,
                "company_id": company_id,
                "company_name": company_name,
                "country": country.name,
                "currency": currency.code,
                "region": region_val,
                "sub_region": sub_region_val,
                "hosting_model": deal_payload.get("hosting_model"),
                "company_headcount_segment": deal_payload.get("company_headcount_segment"),
                "deal_owner": deal_payload.get("deal_owner"),
                "productsolutions": deal_payload.get("productsolutions") or ", ".join(raw_products) or None,
                "products": selected_family_names or raw_products,
                "product_family_ids": selected_family_ids,
                "product_families": [
                    {"id": f.id, "code": f.code, "name": f.name, "status": f.status}
                    for f in selected_families
                ],
                "tcv": deal_payload.get("tcv"),
                "acv": deal_payload.get("acv"),
                "arr": deal_payload.get("arr"),
                "pipeline": deal_payload.get("pipeline"),
                "pipeline_id": deal_payload.get("pipeline_id"),
                "stage": deal_payload.get("stage"),
                "stage_id": deal_payload.get("stage_id"),
                "is_p3_eligible": deal_payload.get("is_p3_eligible"),
                "imported_at": datetime.now().isoformat(),
            },
        )
        db.add(sync_log)
        db.commit()

        saved_contacts = [
            {
                "id": c.id,
                "name": c.name,
                "email": c.email,
                "phone": c.phone or "",
                "role_title": c.role_title,
                "is_primary": c.is_primary,
                "is_included": True,
            }
            for c in proposal.contacts
        ]

        return {
            "success": True,
            "proposal_id": proposal.id,
            "proposal_code": proposal.code,
            "deal_id": deal.id,
            "deal_code": deal.code,
            "hubspot_deal_id": hubspot_deal_id,
            "customer_id": customer.id,
            "customer_name": customer.name,
            "deal_name": deal_name,
            "company_name": customer.name,
            "currency": currency.code,
            "currency_id": currency.id,
            "country": country.name,
            "country_id": country.id,
            "region": region_val,
            "sub_region": sub_region_val,
            "hosting_model": deal_payload.get("hosting_model"),
            "productsolutions": deal_payload.get("productsolutions"),
            "stage": deal_payload.get("stage"),
            "pipeline": deal_payload.get("pipeline"),
            "is_p3_eligible": deal_payload.get("is_p3_eligible"),
            "product_family_ids": selected_family_ids,
            "product_families": [
                {"id": f.id, "code": f.code, "name": f.name, "status": f.status}
                for f in selected_families
            ],
            "products": selected_family_names or raw_products,
            "imported_at": datetime.now().strftime("%d %b %Y, %H:%M"),
            "imported_by": user.full_name or user.email,
            "contacts": saved_contacts,
            "message": f"Successfully imported HubSpot Deal '{deal_name}' into proposal {proposal.code}.",
        }
    except Exception as exc:
        db.rollback()
        logger.error(f"Failed to import deal {hubspot_deal_id} to proposal: {exc}")
        raise


def get_proposal_hubspot_sync_status(db: Session, proposal_id: int) -> Dict[str, Any]:
    """Retrieve imported HubSpot CRM deal status for an existing proposal."""
    proposal = db.get(Proposal, proposal_id)
    if not proposal:
        return {"has_imported_deal": False}

    deal = proposal.deal
    deal_code = deal.code if deal else ""
    hubspot_deal_id = None
    if deal_code.startswith("DEAL-HS-"):
        hubspot_deal_id = deal_code.replace("DEAL-HS-", "")

    # Query latest sync log
    sync_log = db.execute(
        select(CrmSyncLog)
        .where(
            CrmSyncLog.crm_provider == "hubspot",
            CrmSyncLog.direction == "inbound",
            CrmSyncLog.status == "success",
        )
        .order_by(CrmSyncLog.id.desc())
    ).scalars().all()

    matching_log = None
    for log in sync_log:
        p = log.payload_snapshot or {}
        if p.get("proposal_id") == proposal.id:
            matching_log = log
            if not hubspot_deal_id:
                hubspot_deal_id = p.get("hubspot_deal_id")
            break

    if not hubspot_deal_id and not deal:
        return {"has_imported_deal": False}

    imported_at_str = None
    if matching_log and matching_log.payload_snapshot:
        raw_at = matching_log.payload_snapshot.get("imported_at")
        if raw_at:
            try:
                dt = datetime.fromisoformat(raw_at)
                imported_at_str = dt.strftime("%d %b %Y, %H:%M")
            except Exception:
                imported_at_str = raw_at
    if not imported_at_str and proposal.created_at:
        imported_at_str = proposal.created_at.strftime("%d %b %Y, %H:%M")

    imported_by_str = (proposal.created_by_user.full_name or proposal.created_by_user.email) if proposal.created_by_user else None

    contacts = [
        {
            "id": c.id,
            "name": c.name,
            "email": c.email,
            "phone": c.phone or "",
            "role_title": c.role_title,
            "is_primary": c.is_primary,
            "is_included": True,
        }
        for c in proposal.contacts
    ]

    country_name = proposal.countries[0].country.name if proposal.countries and proposal.countries[0].country else None
    currency_code = proposal.currency.code if proposal.currency else None

    product_family_ids = []
    product_families = []
    products = []
    region_str = None
    sub_region_str = None
    hosting_model = None
    company_headcount_segment = None
    productsolutions = None
    tcv = None
    acv = None
    arr = None
    pipeline = None
    stage = None
    is_p3_eligible = None
    deal_owner = None

    if matching_log and matching_log.payload_snapshot:
        snap = matching_log.payload_snapshot
        product_family_ids = snap.get("product_family_ids", [])
        product_families = snap.get("product_families", [])
        products = snap.get("products", [])
        region_str = snap.get("region") or region_str
        sub_region_str = snap.get("sub_region") or sub_region_str
        hosting_model = snap.get("hosting_model")
        company_headcount_segment = snap.get("company_headcount_segment")
        productsolutions = snap.get("productsolutions")
        tcv = snap.get("tcv")
        acv = snap.get("acv")
        arr = snap.get("arr")
        pipeline = snap.get("pipeline")
        stage = snap.get("stage")
        is_p3_eligible = snap.get("is_p3_eligible")
        deal_owner = snap.get("deal_owner")

    return {
        "has_imported_deal": True,
        "proposal_id": proposal.id,
        "proposal_code": proposal.code,
        "deal_id": deal.id if deal else None,
        "deal_code": deal.code if deal else None,
        "hubspot_deal_id": hubspot_deal_id,
        "deal_name": deal.name if deal else None,
        "company_name": proposal.customer.name if proposal.customer else None,
        "country": country_name,
        "currency": currency_code,
        "region": region_str,
        "sub_region": sub_region_str,
        "hosting_model": hosting_model,
        "company_headcount_segment": company_headcount_segment,
        "productsolutions": productsolutions,
        "tcv": tcv,
        "acv": acv,
        "arr": arr,
        "pipeline": pipeline,
        "stage": stage,
        "is_p3_eligible": is_p3_eligible,
        "deal_owner": deal_owner,
        "product_family_ids": product_family_ids,
        "product_families": product_families,
        "products": products,
        "imported_at": imported_at_str,
        "imported_by": imported_by_str,
        "contacts": contacts,
    }
