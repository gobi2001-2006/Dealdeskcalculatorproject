"""
HubSpot Unified Company & Activities Data Extraction Script
===========================================================
Extracts comprehensive company data, customer interactions, and HubSpot Breeze AI "Catch-up" tab fields:
- Primary Mode: All Data in ONE Sheet (1 row / line per Company ID)
  * Company Profile (with Key Information sidebar fields)
  * Company Insights
  * Catch-up Tab:
    - Overview: Company Insights (AI Summary / Fallback)
    - Overview: Recent Interactions
    - Health: Sentiment
    - Health: Challenges
    - Health: Positive Feedback
    - Data Quality: Missing Data
  * Record Summary
  * Recent Interaction
  * Contacts (Primary & All)
  * Deals Data (and Deal Activities: Notes, Email, Meeting, Task)
  * Activities -> Meetings (Notes & Participants), Emails, Notes, Tasks, Calls
- Mode 2: Master Directory (High-level company profile directory)

Automatically resolves Owner IDs, Deal Pipeline Stages, Lifecycle Stages,
and Meeting Participants into real human names and emails.
Handles pagination (`after` tokens) automatically.
"""

import os
import sys
import json
import re
import time
import shutil
import argparse
import threading
from collections import OrderedDict, deque
from datetime import datetime, timedelta, timezone
import requests
import pandas as pd
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

# Ensure utf-8 output encoding on Windows consoles
if sys.platform.startswith("win"):
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except Exception:
        pass

# Base URL for HubSpot API
BASE_URL = "https://api.hubapi.com"


def get_app_dir() -> str:
    """Returns the executable directory if running as .exe, or script directory."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()


# Path to milestone & error log file (stays outside of .exe in same directory)
LOG_FILE_PATH = os.path.join(get_app_dir(), "hubspot_extractor.log")
LOG_LOCK = threading.Lock()


def log_event(level: str, message: str):
    """
    Writes a timestamped entry to hubspot_extractor.log.
    Only records session boundaries (START, STOP), WARNINGs, and ERRORs.
    """
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    entry = f"{ts} [{level}] {message}\n"
    with LOG_LOCK:
        try:
            with open(LOG_FILE_PATH, "a", encoding="utf-8") as f:
                f.write(entry)
        except Exception:
            pass


def log_start(mode_desc: str, details: str = ""):
    divider = "=" * 65
    msg = f"{divider}\n{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} [START] Session Started: {mode_desc}"
    if details:
        msg += f" | {details}"
    log_event("START", msg)


def log_stop(mode_desc: str, duration_sec: float, total: int = 0, succeeded: int = 0, failed_ids: list = None):
    failed_ids = failed_ids or []
    failed_cnt = len(failed_ids)
    m, s = divmod(int(duration_sec), 60)
    h, m = divmod(m, 60)
    dur_str = f"{h}h {m}m {s}s" if h > 0 else (f"{m}m {s}s" if m > 0 else f"{s}s")
    summary = f"Session Finished: {mode_desc} in {dur_str}. Total: {total} | Succeeded: {succeeded} | Failed: {failed_cnt}"
    if failed_ids:
        summary += f" | Failed IDs: {failed_ids}"
    divider = "=" * 65
    log_event("STOP", f"{summary}\n{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} [STOP] {divider}\n")


def log_error(target: str, message: str):
    log_event("ERROR", f"[{target}] {message}")


def log_warning(message: str):
    log_event("WARNING", message)


def load_rate_limit_from_env() -> float:
    """Reads MAX_REQUESTS_PER_SECOND from environment or .env file (default: 8.0)."""
    val = os.environ.get("MAX_REQUESTS_PER_SECOND", "").strip()
    if not val:
        env_file = os.path.join(get_app_dir(), ".env")
        if os.path.exists(env_file):
            with open(env_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("MAX_REQUESTS_PER_SECOND="):
                        val = line.split("=", 1)[1].strip().strip('"').strip("'")
                        break
    if val:
        try:
            parsed = float(val)
            if 0.1 <= parsed <= 20.0:
                return parsed
            elif parsed > 20.0:
                print(f"[Warning] MAX_REQUESTS_PER_SECOND ({parsed}) exceeds safe limit (10). Capping at 10.0.")
                return 10.0
        except ValueError:
            pass
    return 8.0


class RateLimiter:
    """
    Enforces a strict sliding-window request rate limit to stay well within
    HubSpot's API rate limits (100 req/10s per Private App) and prevent HTTP 429 throttling.
    """
    def __init__(self, max_per_second: float = 8.0):
        self.max_per_second = max(0.1, float(max_per_second))
        self.min_interval = 1.0 / self.max_per_second
        self.max_per_10s = int(self.max_per_second * 10)
        self.timestamps = deque()
        self.last_request_time = 0.0
        self.lock = threading.Lock()

    def acquire(self):
        """Block until a request is permitted under both minimum spacing and sliding 10s limits."""
        with self.lock:
            now = time.time()

            # 1. Enforce minimum inter-request interval (smooth distribution, no burst spikes)
            elapsed_since_last = now - self.last_request_time
            if elapsed_since_last < self.min_interval:
                time.sleep(self.min_interval - elapsed_since_last)
                now = time.time()

            # 2. Enforce sliding 10-second window capacity
            window_start = now - 10.0
            while self.timestamps and self.timestamps[0] <= window_start:
                self.timestamps.popleft()

            if len(self.timestamps) >= self.max_per_10s:
                sleep_time = (self.timestamps[0] + 10.0) - now + 0.05
                if sleep_time > 0:
                    time.sleep(sleep_time)
                now = time.time()
                while self.timestamps and self.timestamps[0] <= (now - 10.0):
                    self.timestamps.popleft()

            self.last_request_time = now
            self.timestamps.append(now)


class HubSpotExtractor:
    def __init__(self, token: str, openai_key: str = None, openai_model: str = "gpt-4o-mini", rate_limit: float = None):
        self.token = token.strip()
        self.openai_key = (openai_key or os.getenv("OPENAI_API_KEY", "")).strip()
        self.openai_model = (openai_model or os.getenv("OPENAI_MODEL", "gpt-4o-mini")).strip()
        self.headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json"
        }
        if rate_limit is not None and rate_limit > 0:
            self.rate_limit = float(rate_limit)
            source_desc = "manual / CLI override"
        else:
            self.rate_limit = load_rate_limit_from_env()
            source_desc = "from .env"
        self.rate_limiter = RateLimiter(max_per_second=self.rate_limit)
        print(f"[RATE LIMIT] Configured API speed limit: {self.rate_limit:.1f} requests/second ({source_desc})")
        self.owners_cache = {}
        self.pipeline_stages_cache = {}
        self.lifecycle_stages_cache = {}
        self.lead_status_cache = {}
        self.contacts_cache = {}

    def _request(self, method: str, url: str, max_retries: int = 4, **kwargs) -> requests.Response:
        """
        Executes an HTTP request through the rate limiter with automatic
        HTTP 429 Retry-After handling and exponential backoff for transient errors.
        """
        retries = 0
        backoff = 2.0
        while True:
            self.rate_limiter.acquire()
            try:
                res = requests.request(method, url, **kwargs)
                if res.status_code == 429:
                    retries += 1
                    if retries > max_retries:
                        print(f"\n  [RATE LIMIT] HTTP 429: Maximum retries ({max_retries}) exceeded.")
                        log_error("RATE_LIMIT", f"HTTP 429: Maximum retries ({max_retries}) exceeded for {url}")
                        return res
                    retry_after = res.headers.get("Retry-After")
                    try:
                        wait_sec = float(retry_after) if retry_after else backoff
                    except (ValueError, TypeError):
                        wait_sec = backoff
                    wait_sec = max(wait_sec, 1.0)
                    msg = f"HTTP 429 Rate limit hit. Pausing for {wait_sec:.1f}s before retry ({retries}/{max_retries})..."
                    print(f"\n  [RATE LIMIT] {msg}")
                    log_warning(msg)
                    time.sleep(wait_sec)
                    backoff *= 2.0
                    continue
                elif res.status_code in (502, 503, 504):
                    retries += 1
                    if retries > max_retries:
                        log_error("API", f"HTTP {res.status_code} server error: Max retries ({max_retries}) exceeded for {url}")
                        return res
                    msg = f"HTTP {res.status_code} Temporary server error. Retrying in {backoff:.1f}s ({retries}/{max_retries})..."
                    print(f"\n  [HTTP {res.status_code}] {msg}")
                    log_warning(msg)
                    time.sleep(backoff)
                    backoff *= 1.5
                    continue
                return res
            except (requests.ConnectionError, requests.Timeout) as e:
                retries += 1
                if retries > max_retries:
                    log_error("NETWORK", f"Network error after {max_retries} retries ({e}) for {url}")
                    raise
                msg = f"Network error ({e}). Retrying in {backoff:.1f}s ({retries}/{max_retries})..."
                print(f"\n  [NETWORK ERROR] {msg}")
                log_warning(msg)
                time.sleep(backoff)
                backoff *= 1.5

    def _get(self, url: str, **kwargs) -> requests.Response:
        kwargs.setdefault("headers", self.headers)
        return self._request("GET", url, **kwargs)

    def _post(self, url: str, **kwargs) -> requests.Response:
        kwargs.setdefault("headers", self.headers)
        return self._request("POST", url, **kwargs)

    def test_connection(self) -> bool:
        """Verify if the token is valid."""
        url = f"{BASE_URL}/crm/v3/objects/companies"
        try:
            res = self._get(url, params={"limit": 1, "properties": "name"}, timeout=15)
            if res.status_code == 200:
                return True
            elif res.status_code == 401:
                msg = "401 Unauthorized: Invalid or missing HubSpot Private App token."
                print(f"[Error] {msg}")
                log_error("AUTH", msg)
                return False
            elif res.status_code == 403:
                msg = f"403 Forbidden: Missing scopes/permissions. Details: {res.text[:150]}"
                print(f"[Error] {msg}")
                log_error("AUTH", msg)
                return False
            else:
                msg = f"HubSpot API returned status {res.status_code}: {res.text[:150]}"
                print(f"[Error] {msg}")
                log_error("AUTH", msg)
                return False
        except Exception as e:
            msg = f"Failed to connect to HubSpot API: {e}"
            print(f"[Error] {msg}")
            log_error("AUTH", msg)
            return False

    def load_owners(self):
        """Build an id -> name lookup dictionary for HubSpot owners with automatic fallback mapping."""
        if self.owners_cache:
            return self.owners_cache

        # 1. Built-in portal owner mapping (active when crm.objects.owners.read scope is not yet granted)
        owners = {
            "163949565": "Kumar Vikas",
            "161868422": "Nishanthini Kumar",
            "161868418": "Aamir Gazi",
            "161868420": "Payal Kumari",
            "160348672": "Sagar Bahri",
            "163949554": "Nikhil J Kothari",
            "163949558": "Derrick Alan A",
            "163949564": "Jude Sax",
            "163983960": "Gaurav Kar",
            "163949557": "Ramesh Garchar",
            "163949562": "Kamruzzama Khan",
            "163949560": "Feroz Ahmed Ansari",
            "45632748": "David Madhan",
            "163949567": "Meganathan Kalainathan",
            "163949553": "Deepika Khanna",
            "164433241": "Anand Murthy",
            "163949561": "Anantharaman Patambi",
            "163294804": "Hares Ananth",
            "163949568": "Tejas Nandkishor Joshi",
            "163949555": "Junaid Ansari",
            "163949566": "Monika Bhagwandas Khemnani",
            "161868425": "Jackqueline Ezilaracy",
            "161868424": "Kiruthika R",
            "163949570": "Anand Murthy K S",
            "161868421": "Harshita Rai",
            "163949556": "Srinath N",
            "161838041": "Prakash Ramnath",
        }

        # 2. Local owners.json override if present
        local_owners_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "owners.json")
        if os.path.exists(local_owners_file):
            try:
                with open(local_owners_file, "r", encoding="utf-8") as f:
                    local_owners = json.load(f)
                    if isinstance(local_owners, dict):
                        owners.update(local_owners)
            except Exception:
                pass

        # 3. Attempt to fetch live owners from HubSpot API
        url = f"{BASE_URL}/crm/v3/owners"
        after = None
        api_fetched = 0
        while True:
            params = {"limit": 100}
            if after:
                params["after"] = after
            try:
                res = self._get(url, params=params, timeout=15)
                if res.status_code != 200:
                    break
                data = res.json()
                for o in data.get("results", []):
                    oid = str(o.get("id"))
                    name_parts = [o.get("firstName", ""), o.get("lastName", "")]
                    full_name = " ".join(p for p in name_parts if p).strip()
                    email = o.get("email", "")
                    label = full_name if full_name else email
                    if email and full_name:
                        label = f"{full_name} ({email})"
                    owners[oid] = label
                    api_fetched += 1
                
                after = data.get("paging", {}).get("next", {}).get("after")
                if not after:
                    break
            except Exception:
                break

        if api_fetched > 0:
            print(f"[INFO] Successfully loaded {api_fetched} owners live from HubSpot API.")
        else:
            print(f"[INFO] Owner resolution active: loaded {len(owners)} owners via mapping.")

        self.owners_cache = owners
        return owners

    def resolve_owner(self, owner_id) -> str:
        """Convert numeric owner ID to human-readable name."""
        if not owner_id:
            return ""
        sid = str(owner_id)
        return self.owners_cache.get(sid, sid)

    def load_pipeline_stages(self):
        """Build mapping of deal pipeline and stage IDs to human labels."""
        if self.pipeline_stages_cache:
            return self.pipeline_stages_cache
        url = f"{BASE_URL}/crm/v3/pipelines/deals"
        stages_map = {}
        try:
            res = self._get(url, timeout=15)
            if res.status_code == 200:
                for pipe in res.json().get("results", []):
                    pipe_label = pipe.get("label", "")
                    pipe_id = pipe.get("id", "")
                    stages_map[f"pipe_{pipe_id}"] = pipe_label
                    for s in pipe.get("stages", []):
                        sid = str(s.get("id"))
                        s_label = s.get("label", "")
                        stages_map[sid] = f"{s_label} ({pipe_label})" if pipe_label else s_label
        except Exception:
            pass
        self.pipeline_stages_cache = stages_map
        return stages_map

    def resolve_deal_stage(self, stage_id: str) -> str:
        if not stage_id:
            return ""
        sid = str(stage_id)
        return self.pipeline_stages_cache.get(sid, sid)

    def resolve_deal_pipeline(self, pipeline_id: str) -> str:
        if not pipeline_id:
            return ""
        return self.pipeline_stages_cache.get(f"pipe_{pipeline_id}", pipeline_id)

    def load_lifecycle_stages(self):
        """Build mapping of company lifecycle stage internal values to labels."""
        if self.lifecycle_stages_cache:
            return self.lifecycle_stages_cache
        url = f"{BASE_URL}/crm/v3/properties/companies/lifecyclestage"
        lc_map = {}
        try:
            res = self._get(url, timeout=15)
            if res.status_code == 200:
                for opt in res.json().get("options", []):
                    val = opt.get("value")
                    lbl = opt.get("label")
                    if val and lbl:
                        lc_map[str(val)] = lbl
        except Exception:
            pass
        self.lifecycle_stages_cache = lc_map
        return lc_map

    def resolve_lifecycle_stage(self, stage_val: str) -> str:
        if not stage_val:
            return ""
        sval = str(stage_val)
        return self.lifecycle_stages_cache.get(sval, sval)

    def load_lead_statuses(self):
        """Build mapping of company lead status internal values to labels."""
        if self.lead_status_cache:
            return self.lead_status_cache
        url = f"{BASE_URL}/crm/v3/properties/companies/hs_lead_status"
        ls_map = {}
        try:
            res = self._get(url, timeout=15)
            if res.status_code == 200:
                for opt in res.json().get("options", []):
                    val = opt.get("value")
                    lbl = opt.get("label")
                    if val and lbl:
                        ls_map[str(val)] = lbl
        except Exception:
            pass
        self.lead_status_cache = ls_map
        return ls_map

    def resolve_lead_status(self, status_val: str) -> str:
        if not status_val:
            return ""
        sval = str(status_val)
        return self.lead_status_cache.get(sval, sval)

    @staticmethod
    def clean_html(text: str) -> str:
        """Strip HTML tags and scripts, preserving clean paragraph spacing."""
        if not text:
            return ""
        text = re.sub(r"<(script|style).*?</\1>", " ", text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r"<(p|br|div|tr|li)[^>]*>", "\n", text, flags=re.IGNORECASE)
        text = re.sub(r"<[^>]+>", " ", text)
        text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", "\"")
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
        clean_lines = [l for l in lines if l]
        return "\n".join(clean_lines)

    @staticmethod
    def format_friendly_date(dt_str: str) -> str:
        """Format an ISO date string to readable format e.g. October 6, 2026."""
        if not dt_str:
            return ""
        try:
            dt = datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
            return dt.strftime("%B %d, %Y").replace(" 0", " ")
        except Exception:
            return dt_str[:10]

    @staticmethod
    def format_dm_date(dt_str: str) -> str:
        """Format an ISO date string to DD/MM/YYYY format e.g. 13/02/2027."""
        if not dt_str:
            return ""
        try:
            dt = datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
            return dt.strftime("%d/%m/%Y")
        except Exception:
            return dt_str[:10]

    @staticmethod
    def format_currency_amount(amount, currency_code: str = "INR") -> str:
        """Format numbers into Indian format like ₹20,00,000 or currency format."""
        if not amount:
            return ""
        try:
            val = float(amount)
            if currency_code == "INR" or not currency_code:
                s = str(int(val))
                if len(s) > 3:
                    last_three = s[-3:]
                    remaining = s[:-3]
                    chunks = []
                    while len(remaining) > 2:
                        chunks.insert(0, remaining[-2:])
                        remaining = remaining[:-2]
                    if remaining:
                        chunks.insert(0, remaining)
                    formatted_num = ",".join(chunks) + "," + last_three
                else:
                    formatted_num = s
                return f"₹{formatted_num}"
            else:
                return f"{currency_code} {val:,.2f}"
        except Exception:
            return str(amount)

    @staticmethod
    def format_ai_field(val) -> str:
        """Safely formats an AI response field into clean readable text whether it is str, list, or dict."""
        if not val:
            return ""
        if isinstance(val, str):
            return val.strip()
        if isinstance(val, list):
            formatted_items = []
            for item in val:
                if isinstance(item, str):
                    formatted_items.append(item.strip())
                elif isinstance(item, dict):
                    title = item.get("title") or item.get("topic") or item.get("category") or item.get("insight") or item.get("name") or ""
                    desc = item.get("details") or item.get("description") or item.get("summary") or item.get("content") or item.get("explanation") or ""
                    action = item.get("suggested_action") or item.get("action") or item.get("next_step") or ""
                    parts = []
                    if title and desc:
                        parts.append(f"• {title}: {desc}")
                    elif title or desc:
                        parts.append(f"• {title or desc}")
                    if action:
                        parts.append(f"  o suggested action: {action}")
                    formatted_items.append("\n".join(parts) if parts else str(item))
                else:
                    formatted_items.append(str(item).strip())
            return "\n\n".join(item for item in formatted_items if item)
        if isinstance(val, dict):
            parts = []
            for k, v in val.items():
                if v:
                    parts.append(f"{k}: {v}")
            return "\n".join(parts)
        return str(val).strip()

    def search_company(self, query: str) -> list:
        """Search companies by name or website domain."""
        url = f"{BASE_URL}/crm/v3/objects/companies/search"
        payload = {
            "query": query,
            "limit": 5,
            "properties": [
                "name", "domain", "website", "industry", "annualrevenue",
                "numberofemployees", "lifecyclestage", "hubspot_owner_id",
                "city", "country"
            ]
        }
        try:
            res = self._post(url, json=payload, timeout=15)
            if res.status_code == 200:
                return res.json().get("results", [])
        except Exception:
            pass
        return []

    def list_all_companies(self, max_count: int = None) -> list:
        """Paginates through ALL companies in HubSpot using the 'after' cursor automatically."""
        url = f"{BASE_URL}/crm/v3/objects/companies"
        props = [
            "name", "domain", "website", "description", "industry", "type",
            "phone", "address", "city", "state", "zip", "country",
            "annualrevenue", "numberofemployees", "lifecyclestage",
            "hubspot_owner_id", "createdate", "hs_lastmodifieddate"
        ]
        all_companies = []
        after = None
        page = 1
        print("\n[INFO] Fetching company list from HubSpot (auto-paginating)...")
        while True:
            params = {"limit": 100, "properties": ",".join(props)}
            if after:
                params["after"] = after
            try:
                res = self._get(url, params=params, timeout=20)
                if res.status_code != 200:
                    print(f"[Error] Failed to fetch page {page} ({res.status_code}): {res.text}")
                    break
                data = res.json()
                results = data.get("results", [])
                all_companies.extend(results)
                print(f"  * Page {page}: retrieved {len(results)} companies (Total so far: {len(all_companies)})")

                if max_count and len(all_companies) >= max_count:
                    all_companies = all_companies[:max_count]
                    break

                after = data.get("paging", {}).get("next", {}).get("after")
                if not after:
                    print("  [OK] Reached end of company database.")
                    break
                page += 1
                time.sleep(0.1)
            except Exception as e:
                print(f"[Error] Exception while paginating companies: {e}")
                break
        return all_companies

    def get_modified_company_ids_since(self, since_epoch_ms: int, max_count: int = None) -> list:
        """
        Finds all company IDs that were modified (or whose associated deals were modified)
        since the given timestamp (in milliseconds).
        """
        since_dt = datetime.fromtimestamp(since_epoch_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        print(f"\n[INFO] Querying HubSpot for records modified since: {since_dt}...")
        changed_cids = OrderedDict()

        # 1. Search directly modified companies
        c_url = f"{BASE_URL}/crm/v3/objects/companies/search"
        after = None
        while True:
            payload = {
                "filterGroups": [{
                    "filters": [{
                        "propertyName": "hs_lastmodifieddate",
                        "operator": "GTE",
                        "value": str(since_epoch_ms)
                    }]
                }],
                "properties": ["name", "hs_lastmodifieddate"],
                "limit": 100
            }
            if after:
                payload["after"] = after

            try:
                res = self._post(c_url, json=payload, timeout=25)
                if res.status_code != 200:
                    print(f"  [Warning] Company search failed ({res.status_code}): {res.text}")
                    break
                data = res.json()
                results = data.get("results", [])
                for r in results:
                    cid = str(r.get("id"))
                    if cid and cid not in changed_cids:
                        changed_cids[cid] = r.get("properties", {}).get("name", f"Company_{cid}")

                total_match = data.get("total", len(results))
                print(f"  * Retrieved {len(changed_cids)} / {total_match} modified companies...")

                after = data.get("paging", {}).get("next", {}).get("after")
                if not after or (max_count and len(changed_cids) >= max_count):
                    break
                # HubSpot Search API limits 'after' cursor to 10000
                if int(after) >= 10000:
                    break
                time.sleep(0.1)
            except Exception as e:
                print(f"  [Warning] Error in company search pagination: {e}")
                break

        # 2. Search modified deals only if max_count not already reached
        if not (max_count and len(changed_cids) >= max_count):
            d_url = f"{BASE_URL}/crm/v3/objects/deals/search"
            after_d = None
            deal_cids_count = 0
            print("  * Checking for modified deals...")
            while True:
                payload = {
                    "filterGroups": [{
                        "filters": [{
                            "propertyName": "hs_lastmodifieddate",
                            "operator": "GTE",
                            "value": str(since_epoch_ms)
                        }]
                    }],
                    "properties": ["dealname", "hs_lastmodifieddate"],
                    "limit": 100
                }
                if after_d:
                    payload["after"] = after_d
                try:
                    res = self._post(d_url, json=payload, timeout=25)
                    if res.status_code != 200:
                        break
                    d_data = res.json()
                    d_results = d_data.get("results", [])
                    if not d_results:
                        break
                    for d in d_results:
                        did = d.get("id")
                        c_assocs = self.get_association_ids("deals", str(did), "companies")
                        for ca in c_assocs:
                            ca_str = str(ca)
                            if ca_str not in changed_cids:
                                changed_cids[ca_str] = "Deal_Associated"
                                deal_cids_count += 1
                    after_d = d_data.get("paging", {}).get("next", {}).get("after")
                    if not after_d or (max_count and len(changed_cids) >= max_count):
                        break
                    if int(after_d) >= 10000:
                        break
                    time.sleep(0.1)
                except Exception:
                    break

            if deal_cids_count > 0:
                print(f"  * Discovered {deal_cids_count} additional companies from modified deals.")

        res_list = list(changed_cids.keys())
        if max_count and len(res_list) > max_count:
            res_list = res_list[:max_count]
        print(f"  [OK] Total unique companies flagged for incremental update: {len(res_list)}")
        return res_list

    def get_companies_with_multiple_deals(self, count: int = 10) -> list:
        """Finds companies in HubSpot that have more than 1 deal (num_associated_deals > 1)."""
        print(f"\n[INFO] Searching HubSpot for companies with more than 1 deal (target: {count})...")
        payload = {
            "filterGroups": [{
                "filters": [{
                    "propertyName": "num_associated_deals",
                    "operator": "GT",
                    "value": "1"
                }]
            }],
            "properties": ["name", "num_associated_deals", "domain"],
            "limit": min(max(count, 1), 100)
        }
        url = f"{BASE_URL}/crm/v3/objects/companies/search"
        try:
            res = self._post(url, json=payload, timeout=25)
            if res.status_code == 200:
                results = res.json().get("results", [])
                return results[:count]
            else:
                print(f"[Error] Failed to search multi-deal companies ({res.status_code}): {res.text}")
        except Exception as e:
            print(f"[Error] Exception searching multi-deal companies: {e}")
        return []

    def get_association_ids(self, from_obj: str, object_id: str, to_obj: str) -> list:
        """Retrieve all associated object IDs."""
        url = f"{BASE_URL}/crm/v4/objects/{from_obj}/{object_id}/associations/{to_obj}"
        ids = []
        after = None
        while True:
            params = {"limit": 100}
            if after:
                params["after"] = after
            try:
                res = self._get(url, params=params, timeout=15)
                if res.status_code != 200:
                    break
                data = res.json()
                for item in data.get("results", []):
                    oid = item.get("toObjectId")
                    if oid:
                        ids.append(str(oid))
                after = data.get("paging", {}).get("next", {}).get("after")
                if not after:
                    break
            except Exception:
                break
        return ids

    def batch_read_objects(self, object_type: str, ids: list, properties: list) -> list:
        """Batch fetch object details up to 100 items at a time."""
        if not ids:
            return []
        url = f"{BASE_URL}/crm/v3/objects/{object_type}/batch/read"
        results = []
        unique_ids = list(dict.fromkeys(ids))
        for i in range(0, len(unique_ids), 100):
            chunk = unique_ids[i:i + 100]
            payload = {
                "properties": properties,
                "inputs": [{"id": cid} for cid in chunk]
            }
            try:
                res = self._post(url, json=payload, timeout=20)
                if res.status_code == 200:
                    results.extend(res.json().get("results", []))
            except Exception as e:
                print(f"[Warning] Error batch reading {object_type}: {e}")
        return results

    def get_meeting_participants(self, meeting_id: str, meeting_props: dict) -> list:
        """Resolve attendees, guest emails, and contact associations for a meeting."""
        participants = []
        guest_emails = meeting_props.get("hs_guest_emails")
        if guest_emails:
            for em in str(guest_emails).split(";"):
                em_clean = em.strip()
                if em_clean and em_clean not in participants:
                    participants.append(em_clean)

        attendee_emails = meeting_props.get("hs_all_attendee_emails")
        if attendee_emails:
            for em in str(attendee_emails).split(";"):
                em_clean = em.strip()
                if em_clean and em_clean not in participants:
                    participants.append(em_clean)

        contact_ids = self.get_association_ids("meetings", meeting_id, "contacts")
        if contact_ids:
            for cid in contact_ids:
                if cid not in self.contacts_cache:
                    try:
                        c_res = self._get(f"{BASE_URL}/crm/v3/objects/contacts/{cid}?properties=firstname,lastname,email", timeout=10)
                        if c_res.status_code == 200:
                            cp = c_res.json().get("properties", {})
                            fn = cp.get("firstname", "")
                            ln = cp.get("lastname", "")
                            em = cp.get("email", "")
                            full_name = f"{fn} {ln}".strip()
                            self.contacts_cache[cid] = f"{full_name} <{em}>" if em else full_name
                        else:
                            self.contacts_cache[cid] = f"Contact_{cid}"
                    except Exception:
                        self.contacts_cache[cid] = f"Contact_{cid}"
                c_label = self.contacts_cache[cid]
                if c_label and c_label not in participants:
                    participants.append(c_label)

        return participants

    def call_openai_breeze_ai(self, company_name: str, desc: str, all_interactions: list, deals_list: list) -> dict:
        """
        Calls OpenAI API to generate Breeze AI style Catch-up tab sections
        (Company Insights, Sentiment Narrative & Gauge, Challenges, Positive Feedback).
        Falls back to None on any error so built-in synthesis can take over.
        """
        if not self.openai_key:
            return None

        if not all_interactions:
            return {
                "company_insights": "No recent activities or communications are recorded. Add activities or associations to see an updated summary.",
                "sentiment_narrative": "No sentiment data available.",
                "sentiment_gauge": "",
                "challenges": "No challenges found.",
                "positive_feedback": "No customer feedback found."
            }

        # Build clean chronological transcript of recent interactions
        transcript_lines = []
        for act in all_interactions[:25]:
            dt = self.format_friendly_date(act.get("date", ""))
            atype = act.get("type", "")
            title = act.get("title", "")
            content = act.get("content", "").replace("\n", " ").strip()[:250]
            owner = act.get("owner", "")
            transcript_lines.append(f"• [{dt}] {atype}: \"{title}\" (By: {owner or 'N/A'})\n  Content: \"{content}\"")
        transcript = "\n\n".join(transcript_lines)

        deals_lines = []
        for d in deals_list[:5]:
            deals_lines.append(f"• Deal: \"{d.get('name')}\" | Stage: {d.get('stage')} | Amount: {d.get('amount') or 0}")
        deals_str = "\n".join(deals_lines) if deals_lines else "No active deals."

        system_prompt = (
            "You are HubSpot Breeze AI, the intelligent CRM assistant embedded inside HubSpot. "
            "Your task is to analyze the recent CRM activities (notes, calls, voicemails, emails, meetings, tasks, deals) for a company "
            "and generate the exact cards displayed under the HubSpot CRM 'Catch-up' tab.\n\n"
            "You MUST output a valid JSON object matching this exact schema:\n"
            "{\n"
            "  \"company_insights\": \"string\",\n"
            "  \"sentiment_narrative\": \"string\",\n"
            "  \"sentiment_gauge\": \"Neutral Sentiment | Positive Sentiment | At Risk Sentiment\",\n"
            "  \"challenges\": \"string\",\n"
            "  \"positive_feedback\": \"string\"\n"
            "}\n\n"
            "Format Guidelines:\n"
            "1. 'company_insights': Produce 2 to 4 bullet points in the exact style of HubSpot Breeze AI:\n"
            "   • [Category/Topic]: [Factual summary citing date and specific note/call event].\n"
            "     o suggested action: [Actionable CRM next step].\n"
            "2. 'sentiment_narrative': A concise 2-3 sentence assessment. Analyze customer responsiveness, requirements disclosed, and follow-up requests. E.g.:\n"
            "   'Sentiment is neutral: the customer is responding to calls, but recent outreach also recorded no current requirement and limited engagement. A request to reconnect next week suggests openness without confirmed business urgency. Consider sending a concise follow-up email next week to clarify priorities and uncover a relevant need.'\n"
            "3. 'sentiment_gauge': Set to 'Neutral Sentiment', 'Positive Sentiment', or 'At Risk Sentiment'.\n"
            "4. 'challenges': Highlight hurdles using bold headings followed by explanations:\n"
            "   Limited Customer Responsiveness:\n"
            "   Several contacts were unreachable, failed to respond, or deferred communication, making it difficult for the representative to establish engagement and assess customer needs.\n\n"
            "   No Identified Customer Requirement:\n"
            "   One interaction indicated that no requirement had been revealed, suggesting insufficient visibility into the customer’s current needs or priorities.\n"
            "   (If no hurdles exist, return 'No challenges found.')\n"
            "5. 'positive_feedback': Extract direct customer praise or quotes if present. If only internal sales notes or basic phone responsiveness exist, return 'No customer feedback found.'"
        )

        user_content = (
            f"Company Name: {company_name}\n"
            f"Company Background: {desc[:300] if desc else 'N/A'}\n\n"
            f"Recent CRM Activity Timeline (Chronological):\n{transcript}\n\n"
            f"Deals Summary:\n{deals_str}"
        )

        payload = {
            "model": self.openai_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content}
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.2
        }

        try:
            print(f"  [AI] Querying OpenAI ({self.openai_model}) for Breeze AI Catch-up analysis...")
            headers = {
                "Authorization": f"Bearer {self.openai_key}",
                "Content-Type": "application/json"
            }
            res = requests.post("https://api.openai.com/v1/chat/completions", headers=headers, json=payload, timeout=35)
            if res.status_code == 200:
                result_json = res.json()
                content = result_json["choices"][0]["message"]["content"]
                parsed = json.loads(content)
                print(f"  [OK] Breeze AI Catch-up cards generated successfully with OpenAI {self.openai_model}!")
                return parsed
            elif res.status_code == 401:
                print("  [Warning] OpenAI 401 Unauthorized: Invalid API key. Falling back to built-in synthesis.")
                return None
            elif res.status_code == 429:
                print("  [Warning] OpenAI 429: Rate limit or quota exceeded. Falling back to built-in synthesis.")
                return None
            else:
                print(f"  [Warning] OpenAI returned {res.status_code}: {res.text}. Falling back to built-in synthesis.")
                return None
        except Exception as e:
            print(f"  [Warning] Exception during OpenAI request: {e}. Falling back to built-in synthesis.")
            return None

    def resolve_company_id_if_needed(self, target_id: str) -> str:
        """
        If target_id is not a Company ID (e.g. user passed a Deal ID from /record/0-3/<id>
        or a Contact ID from /record/0-1/<id>), automatically detects the object type
        and finds the associated Company ID.
        """
        if not target_id:
            return ""
        # 1. Quick check if it's already a valid company
        url = f"{BASE_URL}/crm/v3/objects/companies/{target_id}?properties=name"
        try:
            res = self._get(url, timeout=10)
            if res.status_code == 200:
                return target_id
        except Exception:
            pass

        # 2. Check if it's a Deal ID
        deal_url = f"{BASE_URL}/crm/v3/objects/deals/{target_id}?properties=dealname"
        try:
            d_res = self._get(deal_url, timeout=10)
            if d_res.status_code == 200:
                d_name = d_res.json().get("properties", {}).get("dealname", target_id)
                assoc_url = f"{BASE_URL}/crm/v4/objects/deals/{target_id}/associations/companies"
                a_res = self._get(assoc_url, timeout=10)
                if a_res.status_code == 200:
                    results = a_res.json().get("results", [])
                    if results:
                        cid = str(results[0].get("toObjectId"))
                        print(f"\n[INFO] Detected that ID '{target_id}' is a DEAL ('{d_name}').")
                        print(f"[INFO] Automatically resolving to Associated Company ID: {cid}...")
                        return cid
                    else:
                        print(f"\n[Warning] ID '{target_id}' is a Deal ('{d_name}'), but has no associated company in HubSpot.")
                        return ""
        except Exception:
            pass

        # 3. Check if it's a Contact ID
        contact_url = f"{BASE_URL}/crm/v3/objects/contacts/{target_id}?properties=firstname,lastname,email"
        try:
            c_res = self._get(contact_url, timeout=10)
            if c_res.status_code == 200:
                cp = c_res.json().get("properties", {})
                c_name = f"{cp.get('firstname', '')} {cp.get('lastname', '')}".strip() or cp.get("email") or target_id
                assoc_url = f"{BASE_URL}/crm/v4/objects/contacts/{target_id}/associations/companies"
                a_res = self._get(assoc_url, timeout=10)
                if a_res.status_code == 200:
                    results = a_res.json().get("results", [])
                    if results:
                        cid = str(results[0].get("toObjectId"))
                        print(f"\n[INFO] Detected that ID '{target_id}' is a CONTACT ('{c_name}').")
                        print(f"[INFO] Automatically resolving to Associated Company ID: {cid}...")
                        return cid
                    else:
                        print(f"\n[Warning] ID '{target_id}' is a Contact ('{c_name}'), but has no associated company in HubSpot.")
                        return ""
        except Exception:
            pass

        return target_id

    # =========================================================================
    # PRIMARY METHOD: Extract One Row (Line) for Company ID in One Sheet
    # =========================================================================
    def extract_company_single_line(self, company_id: str, verbose: bool = True) -> dict:
        """
        Extracts all columns for a company into a single dictionary row:
        - Company Profile (with Key Information sidebar fields)
        - Company Insights
        - Catch-up Tab (Overview, Health, Data Quality)
        - Record Summary
        - Recent Interaction
        - Contacts (Primary + All list)
        - Deals Data (Recent + All list)
        - Deal-Associated Activities (Notes, Email, Meeting, Task)
        - Activities: Meetings (Notes & participants), Emails, Notes, Tasks, Calls
        """
        self.load_owners()
        self.load_pipeline_stages()
        self.load_lifecycle_stages()
        self.load_lead_statuses()

        if verbose:
            print(f"  --> Fetching profile and insights for Company ID: {company_id}...")

        # 1. Fetch Company Profile, Key Information, & Insights properties
        company_props_to_fetch = [
            "name", "domain", "website", "description", "about_us", "industry", "type",
            "phone", "address", "address2", "city", "state", "zip", "country", "hs_country_code",
            "annualrevenue", "numberofemployees", "hs_employee_range", "lifecyclestage",
            "hs_lead_status", "hubspot_owner_id", "createdate", "hs_lastmodifieddate",
            "founded_year", "timezone", "is_public", "linkedin_company_page", "twitterhandle",
            "facebook_company_page", "num_associated_contacts", "num_associated_deals",
            "hs_num_open_deals", "total_revenue", "num_notes", "num_contacted_notes",
            "notes_last_contacted", "notes_last_updated", "notes_next_activity_date",
            "hs_csm_sentiment", "hs_customer_success_ticket_sentiment", "hs_signals_summary",
            "hs_quick_context", "hs_num_blockers"
        ]
        url = f"{BASE_URL}/crm/v3/objects/companies/{company_id}"
        try:
            c_res = self._get(url, params={"properties": ",".join(company_props_to_fetch)}, timeout=15)
            if c_res.status_code == 404:
                # If 404, check if user provided a Deal ID or Contact ID instead of a Company ID
                resolved = self.resolve_company_id_if_needed(company_id)
                if resolved and resolved != company_id:
                    return self.extract_company_single_line(resolved, verbose=verbose)
                msg = f"Failed to fetch company {company_id}: 404 (Not Found in HubSpot)"
                print(f"[Error] {msg}")
                log_error(f"Company_{company_id}", msg)
                return {}
            elif c_res.status_code != 200:
                msg = f"Failed to fetch company {company_id}: HTTP {c_res.status_code} - {c_res.text[:150]}"
                print(f"[Error] Failed to fetch company {company_id}: {c_res.status_code}")
                log_error(f"Company_{company_id}", msg)
                return {}
            c_data = c_res.json()
        except Exception as e:
            msg = f"Exception fetching company {company_id}: {e}"
            print(f"[Error] {msg}")
            log_error(f"Company_{company_id}", msg)
            return {}

        props = c_data.get("properties", {})
        company_name = props.get("name", f"Company_{company_id}")

        if verbose:
            print(f"  --> Fetching associations and activities for '{company_name}'...")

        # 2. Company Associations
        contact_ids = self.get_association_ids("companies", company_id, "contacts")
        deal_ids = self.get_association_ids("companies", company_id, "deals")

        # Company-level Activity IDs
        comp_meeting_ids = self.get_association_ids("companies", company_id, "meetings")
        comp_email_ids = self.get_association_ids("companies", company_id, "emails")
        comp_note_ids = self.get_association_ids("companies", company_id, "notes")
        comp_task_ids = self.get_association_ids("companies", company_id, "tasks")
        comp_call_ids = self.get_association_ids("companies", company_id, "calls")

        # 3. Deals-level Activity IDs ("deals data -> Notes, Email, Meeting, Task")
        deal_meeting_ids = []
        deal_email_ids = []
        deal_note_ids = []
        deal_task_ids = []
        deal_call_ids = []

        for did in deal_ids:
            deal_meeting_ids.extend(self.get_association_ids("deals", did, "meetings"))
            deal_email_ids.extend(self.get_association_ids("deals", did, "emails"))
            deal_note_ids.extend(self.get_association_ids("deals", did, "notes"))
            deal_task_ids.extend(self.get_association_ids("deals", did, "tasks"))
            deal_call_ids.extend(self.get_association_ids("deals", did, "calls"))

        # Deduplicate activity IDs
        all_meeting_ids = list(dict.fromkeys(comp_meeting_ids + deal_meeting_ids))
        all_email_ids = list(dict.fromkeys(comp_email_ids + deal_email_ids))
        all_note_ids = list(dict.fromkeys(comp_note_ids + deal_note_ids))
        all_task_ids = list(dict.fromkeys(comp_task_ids + deal_task_ids))
        all_call_ids = list(dict.fromkeys(comp_call_ids + deal_call_ids))

        # 4. Batch Read Contacts
        contact_props_to_fetch = [
            "firstname", "lastname", "email", "phone", "mobilephone",
            "hs_calculated_phone_number", "hs_calculated_mobile_number",
            "hs_searchable_calculated_mobile_number", "hs_searchable_calculated_international_phone_number",
            "jobtitle", "lifecyclestage", "hs_lead_status", "hubspot_owner_id", "createdate"
        ]
        raw_contacts = self.batch_read_objects("contacts", contact_ids, contact_props_to_fetch)
        contacts_list = []
        for rc in raw_contacts:
            cp = rc.get("properties", {})
            fn = cp.get("firstname", "")
            ln = cp.get("lastname", "")
            full_name = f"{fn} {ln}".strip()
            em = cp.get("email", "")
            ph = cp.get("phone") or cp.get("hs_calculated_phone_number") or ""
            mob = (
                cp.get("mobilephone") or
                cp.get("hs_calculated_mobile_number") or
                cp.get("hs_searchable_calculated_mobile_number") or
                ""
            )
            title = cp.get("jobtitle", "")
            lead_status = cp.get("hs_lead_status", "")
            owner = self.resolve_owner(cp.get("hubspot_owner_id"))

            num_parts = []
            if ph:
                num_parts.append(f"Phone: {ph}")
            if mob and mob != ph:
                num_parts.append(f"Mobile: {mob}")
            num_str = " | ".join(num_parts) if num_parts else "Phone/Mobile: N/A"

            contacts_list.append({
                "id": rc.get("id"),
                "name": full_name or "N/A",
                "email": em,
                "phone": ph,
                "mobile": mob,
                "title": title,
                "lead_status": lead_status,
                "owner": owner,
                "summary": f"{full_name} | Title: {title or 'N/A'} | Email: {em or 'N/A'} | {num_str} | Owner: {owner or 'N/A'}"
            })

        # Sort contacts: active leads and leadership roles first, disqualified last
        def contact_sort_key(c):
            status = str(c.get("lead_status") or "").lower()
            is_disqualified = "disqualified" in status or "unqualified" in status
            t = str(c.get("title") or "").lower()
            seniority = 0
            if any(w in t for w in ["chief", "head of", "director", "vp", "vice president", "president", "founder", "owner"]):
                seniority = 3
            elif any(w in t for w in ["manager", "lead", "officer"]):
                seniority = 2
            elif t:
                seniority = 1
            return (1 if is_disqualified else 0, -seniority)

        contacts_list.sort(key=contact_sort_key)

        # 5. Batch Read Deals (Including all 25 Key Deal Information fields)
        deal_props_to_fetch = [
            "dealname", "amount", "amount_in_home_currency", "amount_inr_lakhs", "deal_currency_code",
            "dealstage", "pipeline", "closedate", "hubspot_owner_id", "sdr_owner", "createdate",
            "current_hr__payroll_solution", "hs_all_collaborator_owner_ids", "deal_competing_vendors",
            "description", "hosting_model", "company_headcount_segment", "country_adr", "region_adr", "sub_region_adr",
            "tcv", "hs_tcv", "acv", "hs_acv", "arr", "hs_arr",
            "productsolutions", "old_adrenalin_product__solutions", "adrenalin_product__solutions_details",
            "partner_productsolutions_details", "gtm_source", "gtm_source_detail_1", "gtm_source_detail_2",
            "hs_next_step", "p0__notes", "p1__notes", "p2__notes", "hs_primary_associated_company"
        ]
        raw_deals = self.batch_read_objects("deals", deal_ids, deal_props_to_fetch)
        deals_list = []
        total_deal_amount = 0.0
        open_deals_count = 0
        for rd in raw_deals:
            dp = rd.get("properties", {})
            amt = dp.get("amount")
            amt_home = dp.get("amount_in_home_currency")
            curr_code = dp.get("deal_currency_code") or "INR"
            try:
                amt_float = float(amt) if amt else 0.0
            except ValueError:
                amt_float = 0.0
            total_deal_amount += amt_float

            stage_raw = dp.get("dealstage", "")
            stage_label = self.resolve_deal_stage(stage_raw)
            if "won" not in stage_raw.lower() and "lost" not in stage_raw.lower():
                open_deals_count += 1

            pipe_label = self.resolve_deal_pipeline(dp.get("pipeline", ""))
            owner = self.resolve_owner(dp.get("hubspot_owner_id"))
            sdr_owner = self.resolve_owner(dp.get("sdr_owner"))

            # Resolve Collaborators
            collab_ids = dp.get("hs_all_collaborator_owner_ids")
            if collab_ids:
                collab_names = [self.resolve_owner(cid.strip()) for cid in str(collab_ids).split(";") if cid.strip()]
                collab_str = ", ".join(collab_names)
            else:
                collab_str = ""

            close_date = dp.get("closedate", "")
            close_date_fmt = self.format_dm_date(close_date)
            dname = dp.get("dealname", "")
            amt_fmt = self.format_currency_amount(amt, curr_code)
            amt_home_fmt = self.format_currency_amount(amt_home, curr_code) if amt_home else (amt_fmt or "")

            # Key Deal Information fields
            current_hr = dp.get("current_hr__payroll_solution") or ""
            competing = dp.get("deal_competing_vendors") or ""
            deal_desc = self.clean_html(dp.get("description") or "")
            hosting = dp.get("hosting_model") or ""
            headcount_seg = dp.get("company_headcount_segment") or ""
            country_adr = dp.get("country_adr") or ""
            region_adr = dp.get("region_adr") or ""
            sub_region_adr = dp.get("sub_region_adr") or ""
            tcv_val = dp.get("tcv") or dp.get("hs_tcv") or ""
            acv_val = dp.get("acv") or dp.get("hs_acv") or ""
            arr_val = dp.get("arr") or dp.get("hs_arr") or ""
            tcv_fmt = self.format_currency_amount(tcv_val, curr_code) if tcv_val else ""
            acv_fmt = self.format_currency_amount(acv_val, curr_code) if acv_val else ""
            arr_fmt = self.format_currency_amount(arr_val, curr_code) if arr_val else ""

            prod_sol = (dp.get("productsolutions") or "").replace(";", ", ")
            prod_sol_zoho = dp.get("old_adrenalin_product__solutions") or ""
            prod_sol_det = self.clean_html(dp.get("adrenalin_product__solutions_details") or "")
            partner_prod = self.clean_html(dp.get("partner_productsolutions_details") or "")
            gtm_src = dp.get("gtm_source") or ""
            gtm_d1 = dp.get("gtm_source_detail_1") or ""
            gtm_d2 = dp.get("gtm_source_detail_2") or ""
            next_step = self.clean_html(dp.get("hs_next_step") or "")
            p0_notes = self.clean_html(dp.get("p0__notes") or "")
            p1_notes = self.clean_html(dp.get("p1__notes") or "")
            p2_notes = self.clean_html(dp.get("p2__notes") or "")

            deals_list.append({
                "id": rd.get("id"),
                "name": dname,
                "associated_company": company_name,
                "amount": amt,
                "amount_formatted": amt_fmt or (f"₹{amt}" if amt else ""),
                "amount_in_home_currency": amt_home_fmt or amt_fmt or "",
                "currency": curr_code,
                "stage": stage_label,
                "pipeline": pipe_label,
                "close_date": close_date,
                "close_date_formatted": close_date_fmt,
                "owner": owner,
                "sdr_owner": sdr_owner,
                "collaborators": collab_str,
                "competing_vendors": competing,
                "description": deal_desc,
                "hosting_model": hosting,
                "headcount_segment": headcount_seg,
                "country_adr": country_adr,
                "region_adr": region_adr,
                "sub_region_adr": sub_region_adr,
                "tcv": tcv_fmt or tcv_val,
                "acv": acv_fmt or acv_val,
                "arr": arr_fmt or arr_val,
                "current_hr_payroll_solution": current_hr,
                "product_solutions": prod_sol,
                "product_solutions_zoho": prod_sol_zoho,
                "product_solutions_details": prod_sol_det,
                "partner_product_solutions": partner_prod,
                "gtm_source": gtm_src,
                "gtm_source_detail_1": gtm_d1,
                "gtm_source_detail_2": gtm_d2,
                "next_step": next_step,
                "p0_notes": p0_notes,
                "p1_notes": p1_notes,
                "p2_notes": p2_notes,
                "summary": (
                    f"{dname} | Stage: {stage_label} | Amount: {amt_fmt or amt or 0} | "
                    f"Pipeline: {pipe_label} | Close Date: {close_date_fmt or 'N/A'} | "
                    f"Owner: {owner or 'N/A'}" +
                    (f" | Products: {prod_sol}" if prod_sol else "") +
                    (f" | Next Step: {next_step}" if next_step else "")
                )
            })

        # 6. Batch Read Meetings & Participants
        raw_meetings = self.batch_read_objects("meetings", all_meeting_ids, [
            "hs_timestamp", "hs_meeting_title", "hs_meeting_body", "hs_internal_meeting_notes",
            "hs_meeting_start_time", "hs_meeting_end_time", "hubspot_owner_id", "hs_all_attendee_emails", "hs_guest_emails"
        ])
        meetings_list = []
        for rm in raw_meetings:
            mp = rm.get("properties", {})
            mid = rm.get("id")
            m_date = mp.get("hs_meeting_start_time") or mp.get("hs_timestamp", "")
            m_title = mp.get("hs_meeting_title", "Meeting")
            m_body = self.clean_html(mp.get("hs_meeting_body", ""))
            m_internal = self.clean_html(mp.get("hs_internal_meeting_notes", ""))
            m_owner = self.resolve_owner(mp.get("hubspot_owner_id"))
            m_participants = self.get_meeting_participants(mid, mp)
            parts_str = ", ".join(m_participants) if m_participants else "N/A"

            meetings_list.append({
                "id": mid,
                "date": m_date,
                "title": m_title,
                "host": m_owner,
                "participants": parts_str,
                "notes": m_body,
                "internal_notes": m_internal,
                "is_deal": mid in deal_meeting_ids,
                "summary": f"[{m_date[:10] if m_date else 'N/A'}] {m_title} | Host: {m_owner or 'N/A'} | Participants: {parts_str}\nNotes: {m_body or 'None'}"
            })
        meetings_list.sort(key=lambda x: x["date"] or "", reverse=True)

        # 7. Batch Read Emails
        raw_emails = self.batch_read_objects("emails", all_email_ids, [
            "hs_timestamp", "hs_email_subject", "hs_email_text", "hs_email_direction",
            "hs_email_status", "hs_email_from_email", "hs_email_to_email", "hubspot_owner_id"
        ])
        emails_list = []
        for re_obj in raw_emails:
            ep = re_obj.get("properties", {})
            eid = re_obj.get("id")
            e_date = ep.get("hs_timestamp", "")
            e_subj = ep.get("hs_email_subject", "Email")
            e_dir = ep.get("hs_email_direction", "")
            e_from = ep.get("hs_email_from_email", "")
            e_to = ep.get("hs_email_to_email", "")
            e_owner = self.resolve_owner(ep.get("hubspot_owner_id"))
            e_text = (ep.get("hs_email_text", "") or "").strip()
            e_preview = e_text[:300] + ("..." if len(e_text) > 300 else "")

            emails_list.append({
                "id": eid,
                "date": e_date,
                "subject": e_subj,
                "direction": e_dir,
                "from": e_from,
                "to": e_to,
                "preview": e_preview,
                "owner": e_owner,
                "is_deal": eid in deal_email_ids,
                "summary": f"[{e_date[:10] if e_date else 'N/A'}] {e_dir}: {e_subj} (From: {e_from} -> To: {e_to})\nPreview: {e_preview or 'None'}"
            })
        emails_list.sort(key=lambda x: x["date"] or "", reverse=True)

        # 8. Batch Read Notes
        raw_notes = self.batch_read_objects("notes", all_note_ids, [
            "hs_timestamp", "hs_note_body", "hubspot_owner_id", "hs_createdate"
        ])
        notes_list = []
        for rn in raw_notes:
            np = rn.get("properties", {})
            nid = rn.get("id")
            n_date = np.get("hs_timestamp") or np.get("hs_createdate", "")
            n_body = self.clean_html(np.get("hs_note_body", ""))
            n_author = self.resolve_owner(np.get("hubspot_owner_id"))
            notes_list.append({
                "id": nid,
                "date": n_date,
                "author": n_author,
                "content": n_body,
                "is_deal": nid in deal_note_ids,
                "summary": f"[{n_date[:10] if n_date else 'N/A'}] Author: {n_author or 'N/A'}\nNote: {n_body or 'None'}"
            })
        notes_list.sort(key=lambda x: x["date"] or "", reverse=True)

        # 9. Batch Read Tasks
        raw_tasks = self.batch_read_objects("tasks", all_task_ids, [
            "hs_timestamp", "hs_task_subject", "hs_task_body", "hs_task_status",
            "hs_task_priority", "hs_task_type", "hubspot_owner_id"
        ])
        tasks_list = []
        for rt in raw_tasks:
            tp = rt.get("properties", {})
            tid = rt.get("id")
            t_date = tp.get("hs_timestamp", "")
            t_subj = tp.get("hs_task_subject", "Task")
            t_status = tp.get("hs_task_status", "")
            t_prio = tp.get("hs_task_priority", "")
            t_type = tp.get("hs_task_type", "")
            t_body = self.clean_html(tp.get("hs_task_body", ""))
            t_owner = self.resolve_owner(tp.get("hubspot_owner_id"))
            tasks_list.append({
                "id": tid,
                "date": t_date,
                "subject": t_subj,
                "status": t_status,
                "priority": t_prio,
                "type": t_type,
                "details": t_body,
                "assigned_to": t_owner,
                "is_deal": tid in deal_task_ids,
                "summary": f"[{t_date[:10] if t_date else 'No Due Date'}] {t_subj} | Status: {t_status} | Priority: {t_prio} | Assigned: {t_owner or 'N/A'}"
            })
        tasks_list.sort(key=lambda x: x["date"] or "", reverse=True)

        # 10. Batch Read Calls
        raw_calls = self.batch_read_objects("calls", all_call_ids, [
            "hs_timestamp", "hs_call_title", "hs_call_body", "hs_call_direction",
            "hs_call_duration", "hs_call_status", "hs_call_disposition", "hubspot_owner_id"
        ])
        calls_list = []
        for rc in raw_calls:
            clp = rc.get("properties", {})
            clid = rc.get("id")
            cl_date = clp.get("hs_timestamp", "")
            cl_title = clp.get("hs_call_title", "Call")
            cl_dir = clp.get("hs_call_direction", "")
            cl_dur = clp.get("hs_call_duration", "")
            cl_disp = clp.get("hs_call_disposition", "")
            cl_body = self.clean_html(clp.get("hs_call_body", ""))
            cl_owner = self.resolve_owner(clp.get("hubspot_owner_id"))
            calls_list.append({
                "id": clid,
                "date": cl_date,
                "title": cl_title,
                "direction": cl_dir,
                "duration": cl_dur,
                "outcome": cl_disp,
                "notes": cl_body,
                "owner": cl_owner,
                "summary": f"[{cl_date[:10] if cl_date else 'N/A'}] {cl_title} | Direction: {cl_dir} | Outcome: {cl_disp or 'N/A'} | Caller: {cl_owner or 'N/A'}\nNotes: {cl_body or 'None'}"
            })
        calls_list.sort(key=lambda x: x["date"] or "", reverse=True)

        # 11. Calculate Recent Interaction
        all_interactions = []
        for m in meetings_list:
            if m["date"]:
                all_interactions.append({"date": m["date"], "type": "Meeting", "title": m["title"], "content": m["notes"] or m["title"], "owner": m["host"]})
        for e in emails_list:
            if e["date"]:
                all_interactions.append({"date": e["date"], "type": "Email", "title": e["subject"], "content": e["preview"] or e["subject"], "owner": e["owner"]})
        for n in notes_list:
            if n["date"]:
                all_interactions.append({"date": n["date"], "type": "Note", "title": "Note Logged", "content": n["content"], "owner": n["author"]})
        for t in tasks_list:
            if t["date"]:
                all_interactions.append({"date": t["date"], "type": "Task", "title": t["subject"], "content": t["details"] or t["subject"], "owner": t["assigned_to"]})
        for cl in calls_list:
            if cl["date"]:
                all_interactions.append({"date": cl["date"], "type": "Call", "title": cl["title"], "content": cl["notes"] or cl["title"], "owner": cl["owner"]})

        all_interactions.sort(key=lambda x: x["date"], reverse=True)
        recent_interaction = all_interactions[0] if all_interactions else {}

        # =====================================================================
        # 12. COMPUTE HUBSPOT "CATCH-UP" TAB FIELDS (Matching UI Screenshots)
        # =====================================================================
        # (A) Catch-up: Recent Interactions
        if all_interactions:
            recent_inter_lines = []
            seen_entries = set()
            count = 0
            for act in all_interactions:
                if count >= 6:
                    break
                dt_fmt = self.format_friendly_date(act["date"])
                act_type = act["type"]
                act_title = act.get("title", "")
                snippet = act.get("content", "").split("\n")[0][:140].strip()

                # Deduplicate repeated identical subjects/titles on same date (e.g. cadence tasks or blast emails)
                dedup_key = (act_type, dt_fmt, act_title if act_type != "Note" else snippet)
                if dedup_key in seen_entries:
                    continue
                seen_entries.add(dedup_key)

                if act_type == "Note":
                    recent_inter_lines.append(f"• Note ({dt_fmt}): \"{snippet}\"")
                    count += 1
                elif act_type == "Email":
                    recent_inter_lines.append(f"• Email ({dt_fmt}): \"{act_title}\"")
                    if snippet and snippet != act_title:
                        recent_inter_lines.append(f"  Snippet: {snippet}")
                    count += 1
                elif act_type == "Meeting":
                    recent_inter_lines.append(f"• Meeting ({dt_fmt}): \"{act_title}\"")
                    if snippet and snippet != act_title:
                        recent_inter_lines.append(f"  Notes: {snippet}")
                    count += 1
                elif act_type == "Call":
                    recent_inter_lines.append(f"• Call ({dt_fmt}): \"{act_title}\"")
                    count += 1
                elif act_type == "Task":
                    recent_inter_lines.append(f"• Task ({dt_fmt}): \"{act_title}\"")
                    count += 1

            catchup_recent_interactions = "\n".join(recent_inter_lines) if recent_inter_lines else "No activity on this record."
        else:
            catchup_recent_interactions = "No activity on this record."

        # (B) Catch-up: Company Insights (Breeze AI Synthesis with suggested actions)
        all_notes_cleaned = []
        for n in notes_list:
            c_text = self.clean_html(n.get("content", ""))
            if c_text:
                all_notes_cleaned.append({"date": n.get("date", ""), "content": c_text})
        all_notes_cleaned.sort(key=lambda x: x["date"] or "", reverse=True)

        insight_bullets = []
        dates_grouped = {}
        for n in all_notes_cleaned:
            dt_key = n["date"][:10] if n["date"] else "nodate"
            dates_grouped.setdefault(dt_key, []).append(n)

        # 1. Responsiveness
        for n in all_notes_cleaned:
            c_low = n["content"].lower()
            if any(w in c_low for w in ["responding", "answering", "picked up", "connected", "interested"]):
                dt_fmt = self.format_friendly_date(n["date"])
                insight_bullets.append(
                    f"• Recent responsiveness: A note added {dt_fmt} indicates the company is responding to calls.\n"
                    f"  o suggested action: consider continuing phone outreach while engagement remains active."
                )
                break

        # 2. Outreach Outcomes (Voicemail / No response)
        for dt_key, n_list in dates_grouped.items():
            all_text = " ".join(item["content"].lower() for item in n_list)
            if any(w in all_text for w in ["vm", "voicemail", "rnr", "ring no response", "no response"]):
                dt_fmt = self.format_friendly_date(n_list[0]["date"])
                has_vm = "vm" in all_text or "voicemail" in all_text
                has_rnr = "rnr" in all_text or "no response" in all_text
                if has_vm and has_rnr:
                    desc = "one call was forwarded to voicemail and another outreach attempt was marked as no response."
                elif has_vm:
                    desc = "a call attempt was forwarded to voicemail."
                else:
                    desc = "an outreach attempt was marked as no response."
                insight_bullets.append(
                    f"• Latest outreach outcome: On {dt_fmt}, {desc}\n"
                    f"  o suggested action: consider varying contact times or channels."
                )
                break

        # 3. Requirements Not Disclosed / Discovery
        for n in all_notes_cleaned:
            c_low = n["content"].lower()
            if any(w in c_low for w in ["no requirement", "not revealed", "current automation", "curret automation"]):
                dt_fmt = self.format_friendly_date(n["date"])
                insight_bullets.append(
                    f"• Requirements not disclosed: A {dt_fmt} note states that no requirement was shared and current automation was not revealed.\n"
                    f"  o suggested action: consider clarifying current processes, priorities, and potential requirements."
                )
                break

        # 4. Requested Follow-Up
        for n in all_notes_cleaned:
            c_low = n["content"].lower()
            if any(w in c_low for w in ["connect next week", "connect next", "follow up", "call back"]):
                dt_fmt = self.format_friendly_date(n["date"])
                insight_bullets.append(
                    f"• Requested follow-up: The company asked to connect during the week of {dt_fmt}.\n"
                    f"  o suggested action: consider confirming a mutually convenient follow-up time."
                )
                break

        # 5. Meetings (if any)
        for m in meetings_list:
            dt_fmt = self.format_friendly_date(m.get("date"))
            m_title = m.get("title", "Meeting")
            m_parts = m.get("participants", "")
            m_notes = self.clean_html(m.get("notes", ""))
            first_line = m_notes.split(". ")[0][:120] if m_notes else "Product discussion and evaluation."
            insight_bullets.append(
                f"• Meeting held on {dt_fmt}: '{m_title}'" + (f" with {m_parts}" if m_parts and m_parts != "N/A" else "") + f". Notes: {first_line}\n"
                f"  o suggested action: follow up with attendees on agreed action items and next steps."
            )
            break

        # 6. Deals (if any on hold / won)
        for d in deals_list:
            d_stage = d.get("stage", "").lower()
            d_name = d.get("name", "")
            if "hold" in d_stage:
                insight_bullets.append(
                    f"• Deal on Hold: Deal '{d_name}' is currently marked as on hold ({d.get('stage')}).\n"
                    f"  o suggested action: re-engage key decision-makers to resolve timeline or commercial blockers."
                )
                break
            elif "won" in d_stage:
                insight_bullets.append(
                    f"• Deal Won: Opportunity '{d_name}' was successfully closed (Amount: {d.get('amount') or 0}).\n"
                    f"  o suggested action: ensure seamless onboarding and schedule executive check-in."
                )
                break

        # Fallback to general note updates if specific signals were not found
        if not insight_bullets and all_notes_cleaned:
            for n in all_notes_cleaned[:3]:
                dt_fmt = self.format_friendly_date(n["date"])
                insight_bullets.append(
                    f"• Activity Update: A note logged on {dt_fmt} states: \"{n['content'][:140]}\".\n"
                    f"  o suggested action: review logged notes and determine appropriate outreach."
                )

        desc_text = self.clean_html(props.get("description") or props.get("about_us") or "")
        if insight_bullets:
            catchup_company_insights = "\n\n".join(insight_bullets)
        elif desc_text:
            catchup_company_insights = (
                "No recent activities or communications are recorded. Add activities or associations to see an updated summary.\n\n"
                f"Company Background: {desc_text}"
            )
        else:
            catchup_company_insights = "No recent activities or communications are recorded. Add activities or associations to see an updated summary."

        # (C) Catch-up: Health - Sentiment
        csm_sentiment = props.get("hs_csm_sentiment") or props.get("hs_customer_success_ticket_sentiment")
        if csm_sentiment:
            catchup_sentiment = str(csm_sentiment)
        elif not all_interactions:
            catchup_sentiment = "No sentiment data available."
        else:
            # Breeze AI style sentiment synthesis
            has_responding = any("responding" in n["content"].lower() or "answering" in n["content"].lower() for n in all_notes_cleaned)
            has_no_req = any("no requirement" in n["content"].lower() or "not revealed" in n["content"].lower() for n in all_notes_cleaned)
            has_unreachable = any(any(w in n["content"].lower() for w in ["vm", "voicemail", "rnr", "ring no response", "no response"]) for n in all_notes_cleaned)
            has_deferral = any("connect next" in n["content"].lower() or "next week" in n["content"].lower() or "call back" in n["content"].lower() for n in all_notes_cleaned)

            if has_responding and (has_no_req or has_unreachable):
                sentiment_text = (
                    "Sentiment is neutral: the customer is responding to calls, but recent outreach also recorded "
                    "no current requirement and limited engagement. "
                )
                if has_deferral:
                    sentiment_text += (
                        "A request to reconnect next week suggests openness without confirmed business urgency. "
                        "Consider sending a concise follow-up email next week to clarify priorities and uncover a relevant need."
                    )
                else:
                    sentiment_text += "Consider sending a concise follow-up email to clarify priorities and uncover a relevant need."
                catchup_sentiment = f"{sentiment_text}\n\n[Sentiment Gauge: Neutral Sentiment]"
            elif has_responding:
                catchup_sentiment = (
                    "Sentiment is positive: the customer is actively engaging and responding to phone outreach. "
                    "Consider continuing proactive communication to qualify immediate initiatives.\n\n"
                    "[Sentiment Gauge: Positive Sentiment]"
                )
            else:
                text_corpus = " ".join([a.get("title", "") + " " + a.get("content", "") for a in all_interactions[:10]]).lower()
                if any(w in text_corpus for w in ["unhappy", "frustrated", "escalat", "issue", "delay", "angry", "complaint", "risk"]):
                    catchup_sentiment = (
                        "Sentiment is at risk: unresolved issues or delays were noted in recent communications. "
                        "Immediate alignment with account leadership is recommended.\n\n"
                        "[Sentiment Gauge: Negative / At Risk]"
                    )
                elif any(w in text_corpus for w in ["thank", "great", "glad", "appreciate", "look forward", "excellent", "good"]):
                    catchup_sentiment = (
                        "Sentiment is positive: constructive engagement and positive reception observed in recent interactions.\n\n"
                        "[Sentiment Gauge: Positive Sentiment]"
                    )
                else:
                    catchup_sentiment = (
                        "Sentiment is neutral: active business dialogue ongoing without marked urgency or blockers.\n\n"
                        "[Sentiment Gauge: Neutral Sentiment]"
                    )

        # (D) Catch-up: Health - Challenges
        if not all_interactions:
            catchup_challenges = "No challenges found."
        else:
            challenge_blocks = []
            # Check 1: Limited Customer Responsiveness
            has_unreach = any(any(w in n["content"].lower() for w in ["vm", "voicemail", "rnr", "ring no response", "no response", "connect next", "next week"]) for n in all_notes_cleaned)
            if has_unreach:
                challenge_blocks.append(
                    "Limited Customer Responsiveness:\n"
                    "Several contacts were unreachable, failed to respond, or deferred communication, "
                    "making it difficult for the representative to establish engagement and assess customer needs."
                )

            # Check 2: No Identified Customer Requirement
            has_req_gap = any("no requirement" in n["content"].lower() or "not revealed" in n["content"].lower() or "curret automation" in n["content"].lower() for n in all_notes_cleaned)
            if has_req_gap:
                challenge_blocks.append(
                    "No Identified Customer Requirement:\n"
                    "One interaction indicated that no requirement had been revealed, "
                    "suggesting insufficient visibility into the customer’s current needs or priorities."
                )

            # Check 3: Deal on Hold / Lost
            for d in deals_list:
                stage_l = d.get("stage", "").lower()
                if "hold" in stage_l:
                    challenge_blocks.append(
                        f"Commercial or Timeline Blocker:\n"
                        f"Deal '{d.get('name')}' is currently marked on Hold ({d.get('stage')}), indicating stalled evaluation or deferred timeline."
                    )
                    break
                elif "lost" in stage_l:
                    challenge_blocks.append(
                        f"Closed Lost Deal:\n"
                        f"Deal '{d.get('name')}' was marked as Closed Lost."
                    )
                    break

            # Check 4: Keyword blockers
            for a in all_interactions[:10]:
                t_lower = (a.get("title", "") + " " + a.get("content", "")).lower()
                for kw in ["blocker", "obstacle", "budget freeze", "timeline delayed", "competitor selected"]:
                    if kw in t_lower:
                        snippet = a.get("content", "").split("\n")[0][:120]
                        challenge_blocks.append(f"Reported {kw.capitalize()}:\n{snippet}")
                        break

            if challenge_blocks:
                catchup_challenges = "\n\n".join(challenge_blocks)
            else:
                catchup_challenges = "No challenges found."

        # (E) Catch-up: Health - Positive Feedback
        feedback_quotes = []
        for a in all_interactions[:10]:
            t_lower = (a.get("title", "") + " " + a.get("content", "")).lower()
            for kw in ["happy with", "pleased with", "loved the demo", "partner of choice", "great product", "impressed with", "satisfied"]:
                if kw in t_lower:
                    snippet = a.get("content", "").split("\n")[0][:140]
                    feedback_quotes.append(f"• Direct Feedback ({a['type']}, {a['date'][:10]}): \"{snippet}\"")
                    break

        if feedback_quotes:
            catchup_positive_feedback = "\n".join(feedback_quotes)
        else:
            catchup_positive_feedback = "No customer feedback found."

        # (F) Catch-up: Data Quality - Missing Data
        monitored_props = [
            ("Company Domain Name", props.get("domain")),
            ("Phone Number", props.get("phone")),
            ("Industry Group", props.get("industry")),
            ("Annual Revenue", props.get("annualrevenue")),
            ("Company Owner", props.get("hubspot_owner_id")),
            ("City", props.get("city")),
            ("Country/Region", props.get("country")),
            ("Description", props.get("description")),
            ("Year Founded", props.get("founded_year")),
            ("Employee Count", props.get("numberofemployees")),
            ("About Us", props.get("about_us"))
        ]
        missing = [m_name for m_name, val in monitored_props if not val or str(val).strip() in ("", "--", "None")]
        if missing:
            catchup_missing_data = f"Missing {len(missing)} monitored properties: " + ", ".join(missing)
        else:
            catchup_missing_data = "All monitored properties have data."

        # (G) OpenAI LLM Catch-up Tab Generation (if OPENAI_API_KEY is provided)
        if self.openai_key:
            ai_data = self.call_openai_breeze_ai(
                company_name=company_name,
                desc=desc_text,
                all_interactions=all_interactions,
                deals_list=deals_list
            )
            if ai_data:
                ai_insights = self.format_ai_field(ai_data.get("company_insights"))
                if ai_insights:
                    catchup_company_insights = ai_insights

                ai_narrative = self.format_ai_field(ai_data.get("sentiment_narrative"))
                ai_gauge = self.format_ai_field(ai_data.get("sentiment_gauge"))
                if ai_narrative:
                    if ai_gauge and ai_gauge.lower() not in ai_narrative.lower():
                        catchup_sentiment = f"{ai_narrative}\n\n[Sentiment Gauge: {ai_gauge}]"
                    else:
                        catchup_sentiment = ai_narrative

                ai_challenges = self.format_ai_field(ai_data.get("challenges"))
                if ai_challenges:
                    catchup_challenges = ai_challenges

                ai_feedback = self.format_ai_field(ai_data.get("positive_feedback"))
                if ai_feedback:
                    catchup_positive_feedback = ai_feedback

        # 13. Format Deal-Associated Activities specifically
        deal_notes_str = "\n\n---\n\n".join(n["summary"] for n in notes_list if n["is_deal"])
        deal_emails_str = "\n\n---\n\n".join(e["summary"] for e in emails_list if e["is_deal"])
        deal_meetings_str = "\n\n---\n\n".join(m["summary"] for m in meetings_list if m["is_deal"])
        deal_tasks_str = "\n\n---\n\n".join(t["summary"] for t in tasks_list if t["is_deal"])

        # Latest items
        latest_meeting = meetings_list[0] if meetings_list else {}
        latest_email = emails_list[0] if emails_list else {}
        latest_note = notes_list[0] if notes_list else {}
        latest_task = tasks_list[0] if tasks_list else {}
        latest_call = calls_list[0] if calls_list else {}
        primary_contact = contacts_list[0] if contacts_list else {}
        contact_2 = contacts_list[1] if len(contacts_list) > 1 else {}
        contact_3 = contacts_list[2] if len(contacts_list) > 2 else {}
        recent_deal = deals_list[0] if deals_list else {}

        # 14. Construct Complete 1-Line Row (All Data in One Sheet)
        row = {
            # === Company Profile (including Key Information sidebar) ===
            "Company ID": company_id,
            "Company Name": company_name,
            "Domain": props.get("domain", ""),
            "Website": props.get("website", ""),
            "Phone Number": props.get("phone", ""),
            "Street Address": props.get("address", ""),
            "City": props.get("city", ""),
            "State / Region": props.get("state", ""),
            "Postal Code": props.get("zip", ""),
            "Country / Region": props.get("country", ""),
            "Country / Region Code": props.get("hs_country_code", ""),
            "Lifecycle Stage": self.resolve_lifecycle_stage(props.get("lifecyclestage", "")),
            "Lead Status": self.resolve_lead_status(props.get("hs_lead_status", "")),
            "Company Type": props.get("type", ""),
            "Company Owner": self.resolve_owner(props.get("hubspot_owner_id")),
            "Created Date": props.get("createdate", ""),
            "Last Modified Date": props.get("hs_lastmodifieddate", ""),

            # === Company Insights ===
            "Industry Group": props.get("industry", ""),
            "Company Description": desc_text,
            "About Us": self.clean_html(props.get("about_us", "")),
            "Annual Revenue": props.get("annualrevenue", ""),
            "Number of Employees": props.get("numberofemployees", ""),
            "Employee Range": props.get("hs_employee_range", ""),
            "Year Founded": props.get("founded_year", ""),
            "Time Zone": props.get("timezone", ""),
            "Is Public": props.get("is_public", ""),
            "LinkedIn Company Page": props.get("linkedin_company_page", ""),
            "Twitter Handle": props.get("twitterhandle", ""),
            "Facebook Company Page": props.get("facebook_company_page", ""),

            # === HUBSPOT CATCH-UP TAB (Exact UI Sections from Screenshots) ===
            "Catch-up: Company Insights": catchup_company_insights,
            "Catch-up: Recent Interactions": catchup_recent_interactions,
            "Catch-up: Health - Sentiment": catchup_sentiment,
            "Catch-up: Health - Challenges": catchup_challenges,
            "Catch-up: Health - Positive Feedback": catchup_positive_feedback,
            "Catch-up: Data Quality - Missing Data": catchup_missing_data,

            # === Record Summary ===
            "Total Associated Contacts": len(contacts_list),
            "Total Associated Deals": len(deals_list),
            "Open Deals Count": open_deals_count,
            "Total Deal Value": total_deal_amount if total_deal_amount > 0 else (props.get("total_revenue") or ""),
            "Total Meetings Count": len(meetings_list),
            "Total Emails Count": len(emails_list),
            "Total Notes Count": len(notes_list),
            "Total Tasks Count": len(tasks_list),
            "Total Calls Count": len(calls_list),
            "Number of Times Contacted": props.get("num_contacted_notes") or len(all_interactions),
            "Last Contacted Date": props.get("notes_last_contacted") or (recent_interaction.get("date") if recent_interaction else ""),
            "Last Activity Date": props.get("notes_last_updated") or (recent_interaction.get("date") if recent_interaction else ""),
            "Next Activity Date": props.get("notes_next_activity_date", ""),

            # === Recent Interaction ===
            "Recent Interaction Date": recent_interaction.get("date", ""),
            "Recent Interaction Type": recent_interaction.get("type", ""),
            "Recent Interaction Subject / Title": recent_interaction.get("title", ""),
            "Recent Interaction Details / Preview": recent_interaction.get("content", ""),
            "Recent Interaction Owner / Logged By": recent_interaction.get("owner", ""),

            # === Contacts ===
            "Primary Contact Name": primary_contact.get("name", ""),
            "Primary Contact Job Title": primary_contact.get("title", ""),
            "Primary Contact Email": primary_contact.get("email", ""),
            "Primary Contact Phone": primary_contact.get("phone", ""),
            "Primary Contact Mobile": primary_contact.get("mobile", ""),
            "Primary Contact Owner": primary_contact.get("owner", ""),
            "Contact 2 Name": contact_2.get("name", ""),
            "Contact 2 Job Title": contact_2.get("title", ""),
            "Contact 2 Email": contact_2.get("email", ""),
            "Contact 2 Phone": contact_2.get("phone", ""),
            "Contact 2 Mobile": contact_2.get("mobile", ""),
            "Contact 2 Owner": contact_2.get("owner", ""),
            "Contact 3 Name": contact_3.get("name", ""),
            "Contact 3 Job Title": contact_3.get("title", ""),
            "Contact 3 Email": contact_3.get("email", ""),
            "Contact 3 Phone": contact_3.get("phone", ""),
            "Contact 3 Mobile": contact_3.get("mobile", ""),
            "Contact 3 Owner": contact_3.get("owner", ""),
            "All Contacts List": "\n\n---\n\n".join(f"[{i+1}] {c['summary']}" for i, c in enumerate(contacts_list)),

            # === Key Deal Information (Exact Left Sidebar & Middle Cards from HubSpot UI) ===
            "Current HR & Payroll Solution": recent_deal.get("current_hr_payroll_solution", ""),
            "Deal Collaborator": recent_deal.get("collaborators", ""),
            "Deal Competing vendors": recent_deal.get("competing_vendors", ""),
            "Deal description": recent_deal.get("description", ""),
            "Hosting Model": recent_deal.get("hosting_model", ""),
            "Deal Name": recent_deal.get("name", ""),
            "Associated Company": recent_deal.get("associated_company", "") if recent_deal else "",
            "Deal Stage": recent_deal.get("stage", ""),
            "Deal owner": recent_deal.get("owner", ""),
            "Amount": recent_deal.get("amount_formatted", "") or (f"₹{recent_deal.get('amount')}" if recent_deal.get("amount") else ""),
            "Amount in company currency": recent_deal.get("amount_in_home_currency", "") or recent_deal.get("amount_formatted", ""),
            "Close Date": recent_deal.get("close_date_formatted", "") or recent_deal.get("close_date", ""),
            "GTM Source": recent_deal.get("gtm_source", ""),
            "GTM Source Detail 1": recent_deal.get("gtm_source_detail_1", ""),
            "GTM Source Detail 2": recent_deal.get("gtm_source_detail_2", ""),
            "Company Headcount Segment": recent_deal.get("headcount_segment", ""),
            "Country (ADR)": recent_deal.get("country_adr", ""),
            "TCV": recent_deal.get("tcv", ""),
            "ACV": recent_deal.get("acv", ""),
            "ARR": recent_deal.get("arr", ""),
            "Adrenalin Product / Solutions": recent_deal.get("product_solutions", ""),
            "Adrenalin Product / Solutions (Zoho)": recent_deal.get("product_solutions_zoho", ""),
            "Adrenalin Product / Solutions Details": recent_deal.get("product_solutions_details", ""),
            "Partner Product / Solutions": recent_deal.get("partner_product_solutions", ""),
            "Region (ADR )": recent_deal.get("region_adr", ""),
            "Sub Region (ADR)": recent_deal.get("sub_region_adr", ""),
            "Deal Pipeline": recent_deal.get("pipeline", ""),
            "Deal SDR Owner": recent_deal.get("sdr_owner", ""),
            "Deal Next Step": recent_deal.get("next_step", ""),
            "Deal P0 - Notes": recent_deal.get("p0_notes", ""),
            "Deal P1 - Notes": recent_deal.get("p1_notes", ""),
            "Deal P2 - Notes": recent_deal.get("p2_notes", ""),
            "All Deals List": "\n\n---\n\n".join(f"[{i+1}] {d['summary']}" for i, d in enumerate(deals_list)),

            # === Deal Associated Activities (Notes, Email, Meeting, Task) ===
            "Deal Associated Notes": deal_notes_str,
            "Deal Associated Emails": deal_emails_str,
            "Deal Associated Meetings": deal_meetings_str,
            "Deal Associated Tasks": deal_tasks_str,

            # === Activities: Meeting (Notes & Participants) ===
            "Latest Meeting Date": latest_meeting.get("date", ""),
            "Latest Meeting Title": latest_meeting.get("title", ""),
            "Latest Meeting Host / Owner": latest_meeting.get("host", ""),
            "Latest Meeting Participants": latest_meeting.get("participants", ""),
            "Latest Meeting Notes / Body": latest_meeting.get("notes", ""),
            "Latest Meeting Internal Notes": latest_meeting.get("internal_notes", ""),
            "All Meetings Details (Notes & Participants)": "\n\n---\n\n".join(f"[{i+1}] {m['summary']}" for i, m in enumerate(meetings_list)),

            # === Activities: Emails ===
            "Latest Email Date": latest_email.get("date", ""),
            "Latest Email Subject": latest_email.get("subject", ""),
            "Latest Email Direction": latest_email.get("direction", ""),
            "Latest Email From": latest_email.get("from", ""),
            "Latest Email To": latest_email.get("to", ""),
            "Latest Email Preview": latest_email.get("preview", ""),
            "All Emails Summary": "\n\n---\n\n".join(f"[{i+1}] {e['summary']}" for i, e in enumerate(emails_list)),

            # === Activities: Notes ===
            "Latest Note Date": latest_note.get("date", ""),
            "Latest Note Author": latest_note.get("author", ""),
            "Latest Note Content": latest_note.get("content", ""),
            "All Notes Content": "\n\n---\n\n".join(f"[{i+1}] {n['summary']}" for i, n in enumerate(notes_list)),

            # === Activities: Tasks ===
            "Latest Task Subject": latest_task.get("subject", ""),
            "Latest Task Status": latest_task.get("status", ""),
            "Latest Task Priority": latest_task.get("priority", ""),
            "Latest Task Due Date": latest_task.get("date", ""),
            "Latest Task Assigned To": latest_task.get("assigned_to", ""),
            "Latest Task Details": latest_task.get("details", ""),
            "All Tasks Summary": "\n\n---\n\n".join(f"[{i+1}] {t['summary']}" for i, t in enumerate(tasks_list)),

            # === Activities: Calls ===
            "Latest Call Date": latest_call.get("date", ""),
            "Latest Call Title": latest_call.get("title", ""),
            "Latest Call Direction": latest_call.get("direction", ""),
            "Latest Call Duration (sec)": latest_call.get("duration", ""),
            "Latest Call Outcome / Disposition": latest_call.get("outcome", ""),
            "Latest Call Notes": latest_call.get("notes", ""),
            "All Calls Summary": "\n\n---\n\n".join(f"[{i+1}] {cl['summary']}" for i, cl in enumerate(calls_list))
        }

        return row


# =============================================================================
# EXPORT FUNCTIONS
# =============================================================================

def export_single_sheet_excel_and_json(rows: list, base_filename: str, output_dir: str = ".", export_json: bool = False):
    """
    Exports rows into a beautifully formatted single-sheet Excel workbook (.xlsx).
    JSON export is disabled by default (export_json=False).
    """
    os.makedirs(output_dir, exist_ok=True)
    excel_path = os.path.join(output_dir, f"{base_filename}.xlsx")
    json_path = os.path.join(output_dir, f"{base_filename}.json")

    # 1. Export JSON only if explicitly enabled
    if export_json:
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=2, ensure_ascii=False)
        print(f"\n[OK] JSON file saved: {os.path.abspath(json_path)}")

    # 2. Export Excel with OpenPyXL formatting
    df = pd.DataFrame(rows)
    for attempt in range(2):
        try:
            with pd.ExcelWriter(excel_path, engine="openpyxl") as writer:
                sheet_name = "HubSpot_Company_Data"
                df.to_excel(writer, sheet_name=sheet_name, index=False)
                worksheet = writer.sheets[sheet_name]

                # Freeze top header row and Company ID / Name columns
                worksheet.freeze_panes = "C2"

                # Design Styles
                header_fill = PatternFill(start_color="1F4E79", end_color="1F4E79", fill_type="solid")
                # Distinct amber/orange highlight for Catch-up tab columns
                catchup_fill = PatternFill(start_color="804000", end_color="804000", fill_type="solid")
                # Distinct teal highlight for Key Deal Information columns
                deal_fill = PatternFill(start_color="134F5C", end_color="134F5C", fill_type="solid")

                header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
                regular_font = Font(name="Calibri", size=10)
                border_thin = Border(
                    left=Side(style="thin", color="E0E0E0"),
                    right=Side(style="thin", color="E0E0E0"),
                    top=Side(style="thin", color="E0E0E0"),
                    bottom=Side(style="thin", color="E0E0E0")
                )

                deal_columns_set = {
                    "Current HR & Payroll Solution", "Deal Collaborator", "Deal Competing vendors",
                    "Deal description", "Hosting Model", "Deal Name", "Associated Company",
                    "Deal Stage", "Deal owner", "Amount", "Amount in company currency",
                    "Close Date", "GTM Source", "GTM Source Detail 1", "GTM Source Detail 2",
                    "Company Headcount Segment", "Country (ADR)", "TCV", "ACV", "ARR",
                    "Adrenalin Product / Solutions", "Adrenalin Product / Solutions (Zoho)",
                    "Adrenalin Product / Solutions Details", "Partner Product / Solutions",
                    "Region (ADR )", "Sub Region (ADR)", "Deal Pipeline", "Deal SDR Owner",
                    "Deal Next Step", "Deal P0 - Notes", "Deal P1 - Notes", "Deal P2 - Notes",
                    "All Deals List", "Deal Associated Notes", "Deal Associated Emails",
                    "Deal Associated Meetings", "Deal Associated Tasks"
                }

                # Apply header styling
                for col_idx in range(1, len(df.columns) + 1):
                    cell = worksheet.cell(row=1, column=col_idx)
                    col_name = str(cell.value or "")
                    if col_name.startswith("Catch-up:"):
                        cell.fill = catchup_fill
                    elif col_name in deal_columns_set or any(col_name.startswith(p) for p in ["Deal ", "Adrenalin Product", "Partner Product"]):
                        cell.fill = deal_fill
                    else:
                        cell.fill = header_fill
                    cell.font = header_font
                    cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

                # Apply data row styling
                for row_idx in range(2, len(df) + 2):
                    for col_idx in range(1, len(df.columns) + 1):
                        cell = worksheet.cell(row=row_idx, column=col_idx)
                        cell.font = regular_font
                        cell.border = border_thin
                        val_str = str(cell.value or "")
                        if "\n" in val_str or len(val_str) > 50:
                            cell.alignment = Alignment(vertical="top", wrap_text=True)
                        else:
                            cell.alignment = Alignment(vertical="top")

                # Auto-adjust column widths
                for col_idx, col_name in enumerate(df.columns, 1):
                    col_letter = get_column_letter(col_idx)
                    max_len = len(str(col_name))
                    for row in range(2, min(len(df) + 2, 20)):
                        val = worksheet.cell(row=row, column=col_idx).value
                        if val:
                            first_line = str(val).split("\n")[0]
                            max_len = max(max_len, min(len(first_line), 50))
                    worksheet.column_dimensions[col_letter].width = max(max_len + 4, 15)
            break
        except PermissionError:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            print(f"\n[Warning] '{excel_path}' is open in another program (e.g. Excel).")
            excel_path = os.path.join(output_dir, f"{base_filename}_{timestamp}.xlsx")
            print(f"[INFO] Saving to timestamped copy instead: {excel_path}")

    print(f"[OK] Single-Sheet Excel saved: {os.path.abspath(excel_path)}")
    return excel_path, json_path


def export_master_companies(companies: list, owners_cache: dict, output_dir: str = ".", export_json: bool = False):
    """Export all companies in portal into a high-level Master Directory Excel file."""
    formatted_rows = []
    for c in companies:
        p = c.get("properties", {})
        owner_id = str(p.get("hubspot_owner_id") or "")
        owner_label = owners_cache.get(owner_id, owner_id) if owner_id else ""
        formatted_rows.append({
            "Company ID": c.get("id"),
            "Company Name": p.get("name", ""),
            "Domain": p.get("domain", ""),
            "Website": p.get("website", ""),
            "Industry": p.get("industry", ""),
            "Company Type": p.get("type", ""),
            "Phone": p.get("phone", ""),
            "Description": p.get("description", ""),
            "Annual Revenue": p.get("annualrevenue", ""),
            "Employees": p.get("numberofemployees", ""),
            "Lifecycle Stage": p.get("lifecyclestage", ""),
            "Street Address": p.get("address", ""),
            "City": p.get("city", ""),
            "State": p.get("state", ""),
            "Postal Code": p.get("zip", ""),
            "Country": p.get("country", ""),
            "Company Owner": owner_label,
            "Created Date": p.get("createdate", ""),
            "Last Modified Date": p.get("hs_lastmodifieddate", "")
        })

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    excel_path = os.path.join(output_dir, f"hubspot_all_companies_master_{timestamp}.xlsx")
    json_path = os.path.join(output_dir, f"hubspot_all_companies_master_{timestamp}.json")

    df = pd.DataFrame(formatted_rows)
    df.to_excel(excel_path, sheet_name="All Companies", index=False)
    print(f"\n[OK] Master Excel saved ({len(formatted_rows)} companies): {os.path.abspath(excel_path)}")

    if export_json:
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(formatted_rows, f, indent=2, ensure_ascii=False)
        print(f"[OK] Master JSON saved: {os.path.abspath(json_path)}")
    return excel_path, json_path


# =============================================================================
# INCREMENTAL / DELTA SYNC STATE & LOGIC
# =============================================================================

SYNC_STATE_FILE = os.path.join(get_app_dir(), "hubspot_sync_state.json")
DEFAULT_MASTER_EXCEL = "HubSpot_Master_Company_Data.xlsx"


def load_sync_state(state_file: str = None) -> dict:
    """Loads the last sync timestamp and execution metadata."""
    target_file = state_file or SYNC_STATE_FILE
    if os.path.exists(target_file):
        try:
            with open(target_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_sync_state(state: dict, state_file: str = None):
    """Saves sync state and bookmark timestamp."""
    target_file = state_file or SYNC_STATE_FILE
    try:
        with open(target_file, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
    except Exception as e:
        msg = f"Failed to save sync state: {e}"
        print(f"[Warning] {msg}")
        log_warning(msg)


def clean_company_id(val) -> str:
    """Safely cleans company ID from Excel/pandas float format."""
    if val is None or pd.isna(val):
        return ""
    s = str(val).strip()
    if s.endswith(".0"):
        s = s[:-2]
    return s


def run_incremental_sync(
    extractor: HubSpotExtractor,
    days: int = None,
    since_date: str = None,
    limit: int = None,
    master_file: str = DEFAULT_MASTER_EXCEL,
    output_dir: str = ".",
    export_json: bool = False
):
    """
    Executes Incremental / Delta Sync:
    1. Checks last sync bookmark (or calculates past N days).
    2. Queries HubSpot for companies and deals modified since that timestamp.
    3. Loads existing master Excel file.
    4. Extracts fresh 141-column data for modified companies only.
    5. Updates existing rows in-place or appends new companies (Upsert).
    6. Saves updated Master Excel and advances bookmark timestamp.
    """
    perf_start = time.time()
    sync_start_time = datetime.now(timezone.utc)
    sync_start_epoch = int(sync_start_time.timestamp() * 1000)
    log_start("Weekly Incremental Sync", f"Speed: {extractor.rate_limit:.1f} req/s | Master File: {master_file}")

    # 1. Determine whether this is a First-Time Run or an Incremental Run
    state = load_sync_state()
    master_path = os.path.join(output_dir, master_file)
    is_first_run = (not os.path.exists(master_path)) or (not state.get("last_sync_epoch_ms"))

    # If first run and user did not specify explicit lookback options (--since or --days):
    if is_first_run and not since_date and not days:
        print("\n" + "=" * 75)
        print("[FIRST-TIME RUN DETECTED]")
        print("No previous sync bookmark or Master Excel file found.")
        print("Automatically performing initial FULL baseline extraction for ALL companies...")
        print("=" * 75)
        log_event("START", "First-time run detected: Initializing full baseline extraction for all companies.")

        companies = extractor.list_all_companies(max_count=limit)
        if not companies:
            print("[!] No companies found.")
            log_stop("Full Baseline Extraction (No companies found)", time.time() - perf_start, total=0, succeeded=0)
            return

        print(f"\n[INFO] Extracting comprehensive single-sheet data for {len(companies)} companies...")
        rows = []
        failed_cids = []
        for idx, c in enumerate(companies, 1):
            cid = c.get("id")
            cname = c.get("properties", {}).get("name", f"Company_{cid}")
            print(f"\n[{idx}/{len(companies)}] Processing '{cname}' (ID: {cid})...")
            row = extractor.extract_company_single_line(cid, verbose=True)
            if row:
                rows.append(row)
            else:
                failed_cids.append(cid)
            time.sleep(0.1)

        # 1. Export Master Excel Workbook
        base_name = os.path.splitext(master_file)[0]
        export_single_sheet_excel_and_json(rows, base_name, output_dir=output_dir, export_json=export_json)

        # 2. Also save timestamped baseline backup copy
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        export_single_sheet_excel_and_json(rows, f"{base_name}_baseline_{timestamp}", output_dir=output_dir, export_json=export_json)

        # 3. Automatically record the sync bookmark so future runs know the exact starting point
        now_utc = datetime.now(timezone.utc)
        new_state = {
            "last_sync_timestamp": now_utc.isoformat(),
            "last_sync_epoch_ms": int(now_utc.timestamp() * 1000),
            "last_run_date": now_utc.strftime("%d/%m/%Y %H:%M:%S UTC"),
            "companies_updated": 0,
            "companies_new": len(rows),
            "total_companies_in_master": len(rows),
            "master_file": master_file
        }
        save_sync_state(new_state)

        duration_sec = time.time() - perf_start
        log_stop(
            "Full Baseline Extraction (Initial Run)",
            duration_sec=duration_sec,
            total=len(companies),
            succeeded=len(rows),
            failed_ids=failed_cids
        )

        print("\n" + "=" * 75)
        print(f"[SUCCESS] Initial Full Baseline Complete! Extracted {len(rows)} companies into: {master_file}")
        print(f"[INFO] Initial sync bookmark saved to {SYNC_STATE_FILE}.")
        print("[INFO] Future runs will now automatically run as weekly incremental updates (~15-35 mins).")
        print("=" * 75)
        return

    # 2. Existing bookmark found: Incremental Sync
    if since_date:
        try:
            dt = datetime.fromisoformat(since_date).replace(tzinfo=timezone.utc)
            since_epoch_ms = int(dt.timestamp() * 1000)
            print(f"\n[SYNC] Looking back from explicit date: {since_date}")
        except Exception as e:
            msg = f"Invalid date format for --since: {e}. Expected YYYY-MM-DD."
            print(f"[Error] {msg}")
            log_error("SYNC", msg)
            log_stop("Weekly Incremental Sync (Aborted - Invalid Date)", time.time() - perf_start, total=0, succeeded=0)
            return
    elif days is not None and days > 0:
        since_epoch_ms = int((sync_start_time - timedelta(days=days)).timestamp() * 1000)
        print(f"\n[SYNC] Running incremental sync for the past {days} days.")
    elif state.get("last_sync_epoch_ms"):
        since_epoch_ms = state["last_sync_epoch_ms"]
        last_str = state.get("last_run_date") or state.get("last_sync_timestamp", "previous run")
        print(f"\n[SYNC] Found previous sync bookmark from: {last_str}")
        print("[SYNC] Querying HubSpot for newly modified and added companies...")
    else:
        # Default: past 7 days
        default_days = 7
        since_epoch_ms = int((sync_start_time - timedelta(days=default_days)).timestamp() * 1000)
        print(f"\n[SYNC] Defaulting to past {default_days} days of modifications.")

    # 2. Query HubSpot for modified company IDs
    modified_cids = extractor.get_modified_company_ids_since(since_epoch_ms, max_count=limit)
    if not modified_cids:
        print("\n" + "=" * 70)
        print("[OK] No modifications detected in HubSpot since last sync!")
        print("Your Master Excel workbook is already completely up to date.")
        print("=" * 70)
        save_sync_state({
            **state,
            "last_sync_timestamp": sync_start_time.isoformat(),
            "last_sync_epoch_ms": sync_start_epoch,
            "last_run_date": sync_start_time.strftime("%d/%m/%Y %H:%M:%S UTC"),
            "companies_updated": 0,
            "companies_new": 0,
            "master_file": master_file
        })
        log_stop("Weekly Incremental Sync (No modifications)", time.time() - perf_start, total=0, succeeded=0)
        return

    # 3. Load existing Master Excel workbook
    master_path = os.path.join(output_dir, master_file)
    existing_records_map = OrderedDict()

    if os.path.exists(master_path):
        print(f"\n[INFO] Loading existing Master Excel: {os.path.abspath(master_path)}...")
        try:
            # Create a safety backup
            backup_path = os.path.join(output_dir, f"{os.path.splitext(master_file)[0]}_backup.xlsx")
            shutil.copy2(master_path, backup_path)
            print(f"  [Backup] Created safety backup: {backup_path}")

            df_existing = pd.read_excel(master_path, sheet_name="HubSpot_Company_Data")
            df_existing = df_existing.fillna("")
            for r in df_existing.to_dict(orient="records"):
                cid = clean_company_id(r.get("Company ID"))
                if cid:
                    existing_records_map[cid] = r
            print(f"  [OK] Loaded {len(existing_records_map)} existing companies from Master Excel.")
        except Exception as e:
            msg = f"Could not read existing master Excel ({e}). A fresh workbook will be created."
            print(f"  [Warning] {msg}")
            log_warning(msg)
    else:
        print(f"\n[INFO] Master Excel does not exist yet. It will be created at: {os.path.abspath(master_path)}")

    # 4. Extract and Upsert modified companies
    updated_count = 0
    new_count = 0
    failed_cids = []
    total_to_process = len(modified_cids)
    print(f"\n[INFO] Extracting fresh details for {total_to_process} modified companies...")

    for idx, cid in enumerate(modified_cids, 1):
        print(f"\n[{idx}/{total_to_process}] Refreshing Company ID: {cid}...")
        row = extractor.extract_company_single_line(cid, verbose=True)
        if row:
            cid_str = clean_company_id(row.get("Company ID", cid))
            if cid_str in existing_records_map:
                updated_count += 1
                status_tag = "UPDATED"
            else:
                new_count += 1
                status_tag = "ADDED (NEW)"
            existing_records_map[cid_str] = row
            print(f"  --> [{status_tag}] '{row.get('Company Name')}' in Master Excel.")
        else:
            failed_cids.append(cid)
        time.sleep(0.1)

    # 5. Export Updated Master Excel Workbook
    all_rows = list(existing_records_map.values())
    base_name = os.path.splitext(master_file)[0]
    export_single_sheet_excel_and_json(all_rows, base_name, output_dir=output_dir, export_json=export_json)

    # 6. Save Sync State Bookmark
    new_state = {
        "last_sync_timestamp": sync_start_time.isoformat(),
        "last_sync_epoch_ms": sync_start_epoch,
        "last_run_date": sync_start_time.strftime("%d/%m/%Y %H:%M:%S UTC"),
        "companies_updated": updated_count,
        "companies_new": new_count,
        "total_companies_in_master": len(all_rows),
        "master_file": master_file
    }
    save_sync_state(new_state)

    duration_sec = time.time() - perf_start
    log_stop(
        "Weekly Incremental Sync",
        duration_sec=duration_sec,
        total=total_to_process,
        succeeded=updated_count + new_count,
        failed_ids=failed_cids
    )

    print("\n" + "=" * 70)
    print("[SUCCESS] Incremental Sync Complete!")
    print("=" * 70)
    print(f"  * Master Excel File    : {os.path.abspath(master_path)}")
    print(f"  * Companies Updated    : {updated_count}")
    print(f"  * New Companies Added  : {new_count}")
    print(f"  * Total Rows in Master : {len(all_rows)}")
    print(f"  * Next Sync Starts At  : {new_state['last_run_date']}")
    print("=" * 70)
    print(f"  * Master Excel File    : {os.path.abspath(master_path)}")
    print(f"  * Companies Updated    : {updated_count}")
    print(f"  * New Companies Added  : {new_count}")
    print(f"  * Total Rows in Master : {len(all_rows)}")
    print(f"  * Next Sync Starts At  : {new_state['last_run_date']}")
    print("=" * 70)


def load_token_from_env_or_prompt() -> str:
    """Attempts to read token from .env file, environment variables, or asks user."""
    token = os.environ.get("HUBSPOT_ACCESS_TOKEN", "").strip()
    if token:
        return token

    env_file = os.path.join(get_app_dir(), ".env")
    if os.path.exists(env_file):
        with open(env_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("HUBSPOT_ACCESS_TOKEN="):
                    token = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if token:
                        return token

    print("\n" + "=" * 60)
    print("[AUTH] HubSpot Private App Token required")
    print("=" * 60)
    token = input("Please paste your HubSpot token (starts with pat-...): ").strip()

    if token:
        save = input("Would you like to save this token locally in .env for future runs? (y/n): ").strip().lower()
        if save in ("y", "yes"):
            with open(env_file, "w", encoding="utf-8") as f:
                f.write(f"HUBSPOT_ACCESS_TOKEN={token}\n")
            print(f"Token saved to: {env_file}")

    return token


def load_openai_key_from_env() -> str:
    """Reads OPENAI_API_KEY from environment or .env file."""
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if key:
        return key

    env_file = os.path.join(get_app_dir(), ".env")
    if os.path.exists(env_file):
        with open(env_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("OPENAI_API_KEY="):
                    key = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if key:
                        return key
    return ""


# =============================================================================
# MAIN CLI & INTERACTIVE ENTRYPOINT
# =============================================================================

def main():
    parser = argparse.ArgumentParser(description="Extract HubSpot company details, activities, and associations.")
    parser.add_argument("--id", help="HubSpot Company ID to extract (e.g., 357199889118)")
    parser.add_argument("--search", help="Search company by name or domain (e.g., 'Protiviti' or 'rvrprojects.in')")
    parser.add_argument("--all", action="store_true", help="Extract ALL companies from HubSpot")
    parser.add_argument("--mode", choices=["single_sheet", "master"], default="single_sheet",
                        help="'single_sheet' (all columns including Catch-up tab in 1 line per company) or 'master'")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of companies to extract")
    parser.add_argument("--token", help="HubSpot Private App Access Token")
    parser.add_argument("--sync", "--incremental", dest="sync", action="store_true",
                        help="Incremental sync: update only modified companies into master Excel (~15-35 mins)")
    parser.add_argument("--multi-deal", type=int, const=10, nargs="?", default=None,
                        help="Extract sample companies with more than 1 deal (e.g. --multi-deal 10)")
    parser.add_argument("--days", type=int, default=None,
                        help="Number of past days to look back for sync (e.g. --days 7)")
    parser.add_argument("--since", help="Look-back date for sync in YYYY-MM-DD format (e.g. --since 2026-11-05)")
    parser.add_argument("--master-file", default=DEFAULT_MASTER_EXCEL,
                        help=f"Master Excel file to update (default: {DEFAULT_MASTER_EXCEL})")
    parser.add_argument("--openai-key", help="OpenAI API Key for Breeze AI Catch-up analysis")
    parser.add_argument("--openai-model", default=None, help="OpenAI model to use (default: gpt-4o-mini)")
    parser.add_argument("--rate-limit", type=float, default=None,
                        help="Maximum HubSpot API requests per second (default: from MAX_REQUESTS_PER_SECOND in .env, or 8.0)")
    parser.add_argument("--json", action="store_true", help="Also generate JSON file (default: Excel only)")
    args = parser.parse_args()

    token = args.token or load_token_from_env_or_prompt()
    if not token:
        print("[Error] No token provided. Exiting.")
        sys.exit(1)

    openai_key = args.openai_key or load_openai_key_from_env()
    openai_model = args.openai_model or os.getenv("OPENAI_MODEL", "gpt-4o-mini")

    extractor = HubSpotExtractor(token, openai_key=openai_key, openai_model=openai_model, rate_limit=args.rate_limit)
    print("\n[INFO] Validating connection to HubSpot...")
    if not extractor.test_connection():
        sys.exit(1)
    print("[OK] Connection successful!")

    if extractor.openai_key:
        print(f"[AI] OpenAI Breeze AI mode: ENABLED (Model: {extractor.openai_model})")
    else:
        print("[AI] OpenAI Breeze AI mode: Built-in synthesis engine active (no API key provided)")

    # Check CLI arguments vs Interactive Menu
    if args.multi_deal:
        mode = "multi_deal"
        limit = args.multi_deal
        target_id = None
    elif args.sync:
        mode = "sync"
        limit = args.limit
        target_id = None
    elif args.all:
        mode = args.mode
        limit = args.limit
        target_id = None
    elif args.id or args.search:
        mode = "single_sheet"
        limit = None
        target_id = args.id
    else:
        # Interactive Menu
        state = load_sync_state()
        master_file = getattr(args, "master_file", DEFAULT_MASTER_EXCEL)
        master_path = os.path.join(".", master_file)
        has_history = os.path.exists(master_path) and bool(state.get("last_sync_epoch_ms"))

        if has_history:
            sync_desc = f"Smart Sync (Incremental: Update modified records since {state.get('last_run_date', 'last sync')})"
        else:
            sync_desc = "Smart Sync (INITIAL RUN: Extract ALL companies into Master Excel & set bookmark)"

        print("\n" + "=" * 78)
        print("HubSpot Extraction Menu (All data in ONE sheet for each company):")
        print(f"  [1] {sync_desc} [RECOMMENDED]")
        print("  [2] Single Company -> Single Sheet (Search by Name, Website Domain, or ID)")
        print("  [3] Sample Multi-Deal Clients (Extract 10 companies with > 1 deals)")
        print("  [4] Force ALL Companies -> Single Sheet (Force full re-extraction of all 63k)")
        print("  [5] Master Directory (High-level company profile directory — ~2 mins)")
        print("=" * 78)
        choice = input("Enter choice [1, 2, 3, 4, or 5] (default 1): ").strip() or "1"

        if choice == "1":
            mode = "sync"
            limit = None
            target_id = None
        elif choice == "2":
            mode = "single_company_sheet"
            limit = None
            target_id = None
        elif choice == "3":
            mode = "multi_deal"
            cnt_in = input("How many multi-deal companies to extract? (default: 10): ").strip()
            limit = int(cnt_in) if cnt_in.isdigit() else 10
            target_id = None
        elif choice == "4":
            mode = "all_single_sheet"
            limit_in = input("Optional: Limit total companies (press Enter for ALL, or enter a number): ").strip()
            limit = int(limit_in) if limit_in.isdigit() else None
            target_id = None
        elif choice == "5":
            mode = "master"
            limit_in = input("Optional: Limit total companies (press Enter for ALL, or enter a number): ").strip()
            limit = int(limit_in) if limit_in.isdigit() else None
            target_id = None
        else:
            mode = "sync"
            limit = None
            target_id = None

    # EXECUTION MODES
    if mode == "multi_deal":
        count = limit or 10
        perf_start = time.time()
        log_start(f"Sample Multi-Deal Clients (target: {count})", f"Speed: {extractor.rate_limit:.1f} req/s")
        multi_companies = extractor.get_companies_with_multiple_deals(count=count)
        if not multi_companies:
            print("[!] No multi-deal companies found.")
            log_stop("Sample Multi-Deal Clients (No companies found)", time.time() - perf_start, total=0, succeeded=0)
            sys.exit(1)

        print(f"\n[INFO] Found {len(multi_companies)} companies with >1 deals:")
        for idx, mc in enumerate(multi_companies, 1):
            p = mc.get("properties", {})
            print(f"  [{idx:2d}] {p.get('name', 'N/A')} (Deals: {p.get('num_associated_deals')}) -> ID: {mc.get('id')}")

        print(f"\n[INFO] Extracting comprehensive data for these {len(multi_companies)} multi-deal clients...")
        rows = []
        failed_cids = []
        for idx, mc in enumerate(multi_companies, 1):
            cid = mc.get("id")
            cname = mc.get("properties", {}).get("name", f"Company_{cid}")
            print(f"\n[{idx}/{len(multi_companies)}] Extracting '{cname}' (ID: {cid})...")
            row = extractor.extract_company_single_line(cid, verbose=True)
            if row:
                rows.append(row)
            else:
                failed_cids.append(cid)
            time.sleep(0.15)

        filename = f"HubSpot_{len(rows)}_Multi_Deal_Clients_Sample"
        export_single_sheet_excel_and_json(rows, filename, export_json=getattr(args, "json", False))
        log_stop(
            f"Sample Multi-Deal Clients",
            duration_sec=time.time() - perf_start,
            total=len(multi_companies),
            succeeded=len(rows),
            failed_ids=failed_cids
        )
        print("\n" + "=" * 70)
        print(f"[SUCCESS] Sample Excel created with {len(rows)} multi-deal companies!")
        print(f"File saved: {os.path.abspath(filename + '.xlsx')}")
        print("=" * 70)
        return

    elif mode == "sync":
        run_incremental_sync(
            extractor=extractor,
            days=args.days,
            since_date=args.since,
            limit=limit or args.limit,
            master_file=args.master_file,
            export_json=args.json
        )
        return

    elif mode in ("all_single_sheet", "all") or (args.all and args.mode == "single_sheet"):
        # Extract ALL Companies into ONE Sheet (1 line per Company ID)
        perf_start = time.time()
        master_file = getattr(args, "master_file", DEFAULT_MASTER_EXCEL)
        log_start(f"ALL Companies Extraction (limit={limit})", f"Speed: {extractor.rate_limit:.1f} req/s | Master File: {master_file}")
        companies = extractor.list_all_companies(max_count=limit)
        if not companies:
            print("[!] No companies found.")
            log_stop("ALL Companies (No companies found)", time.time() - perf_start, total=0, succeeded=0)
            sys.exit(1)

        print(f"\n[INFO] Extracting comprehensive single-sheet data for {len(companies)} companies...")
        rows = []
        failed_cids = []
        for idx, c in enumerate(companies, 1):
            cid = c.get("id")
            cname = c.get("properties", {}).get("name", f"Company_{cid}")
            print(f"\n[{idx}/{len(companies)}] Processing '{cname}' (ID: {cid})...")
            row = extractor.extract_company_single_line(cid, verbose=True)
            if row:
                rows.append(row)
            else:
                failed_cids.append(cid)
            time.sleep(0.15)

        # 1. Export as the Master Excel workbook (for future weekly incremental syncs)
        base_name = os.path.splitext(master_file)[0]
        export_single_sheet_excel_and_json(rows, base_name, export_json=getattr(args, "json", False))

        # 2. Also save timestamped baseline backup copy
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        export_single_sheet_excel_and_json(rows, f"{base_name}_baseline_{timestamp}", export_json=getattr(args, "json", False))

        # 3. Automatically record the sync bookmark so next week's --sync knows the exact starting point
        now_utc = datetime.now(timezone.utc)
        save_sync_state({
            "last_sync_timestamp": now_utc.isoformat(),
            "last_sync_epoch_ms": int(now_utc.timestamp() * 1000),
            "last_run_date": now_utc.strftime("%d/%m/%Y %H:%M:%S UTC"),
            "companies_updated": 0,
            "companies_new": len(rows),
            "total_companies_in_master": len(rows),
            "master_file": master_file
        })

        log_stop(
            "ALL Companies Extraction",
            duration_sec=time.time() - perf_start,
            total=len(companies),
            succeeded=len(rows),
            failed_ids=failed_cids
        )

        print("\n" + "=" * 70)
        print(f"[SUCCESS] Extracted {len(rows)} companies into Master Excel: {master_file}!")
        print(f"[INFO] Initial sync bookmark saved to {SYNC_STATE_FILE}.")
        print("[INFO] Future weekly runs can now use: python extract_company_data.py --sync")
        print("=" * 70)

    elif mode == "master":
        extractor.load_owners()
        companies = extractor.list_all_companies(max_count=limit)
        if not companies:
            print("[!] No companies found.")
            sys.exit(1)
        export_master_companies(companies, extractor.owners_cache, export_json=getattr(args, "json", False))
        print(f"\n[SUCCESS] Extracted {len(companies)} companies into Master Directory!")

    else:
        # Single Company Mode (1 line in 1 sheet)
        if not target_id:
            search_query = args.search or input("\nEnter Company Name, Website Domain, or direct Company ID: ").strip()
            if search_query.isdigit():
                target_id = search_query
            else:
                print(f"Searching for companies matching: '{search_query}'...")
                matches = extractor.search_company(search_query)
                if not matches:
                    print("[!] No matching companies found.")
                    sys.exit(1)

                print(f"\nFound {len(matches)} matching company/companies:")
                for idx, c in enumerate(matches, 1):
                    props = c.get("properties", {})
                    name = props.get("name", "Unnamed")
                    domain = props.get("domain", "No domain")
                    cid = c.get("id")
                    print(f"  [{idx}] {name} (Domain: {domain}) -> ID: {cid}")

                if len(matches) == 1:
                    target_id = matches[0]["id"]
                else:
                    cidx = int(input(f"\nSelect company number [1 to {len(matches)}]: ").strip()) - 1
                    target_id = matches[cidx]["id"]

        if target_id and "," in target_id:
            perf_start = time.time()
            ids = [i.strip() for i in target_id.split(",") if i.strip()]
            log_start(f"Selected Companies Batch ({len(ids)} IDs)", f"Speed: {extractor.rate_limit:.1f} req/s")
            print(f"\n[INFO] Extracting {len(ids)} specific companies...")
            rows = []
            failed_cids = []
            for idx, cid in enumerate(ids, 1):
                print(f"\n[{idx}/{len(ids)}] Processing Company ID: {cid}...")
                row = extractor.extract_company_single_line(cid, verbose=True)
                if row:
                    rows.append(row)
                else:
                    failed_cids.append(cid)
                time.sleep(0.15)
            filename = f"HubSpot_{len(rows)}_Selected_Companies"
            export_single_sheet_excel_and_json(rows, filename, export_json=getattr(args, "json", False))
            log_stop("Selected Companies Batch", time.time() - perf_start, total=len(ids), succeeded=len(rows), failed_ids=failed_cids)
            print("\n" + "=" * 70)
            print(f"[SUCCESS] Extracted {len(rows)} companies into: {filename}.xlsx")
            print("=" * 70)
            return

        perf_start = time.time()
        log_start(f"Single Company (Target ID: {target_id})", f"Speed: {extractor.rate_limit:.1f} req/s")
        print(f"\n[INFO] Starting Single Sheet Extraction for Company ID: {target_id}...")
        row = extractor.extract_company_single_line(target_id, verbose=True)
        if not row:
            print("[Error] Extraction failed.")
            log_stop(f"Single Company (Target ID: {target_id})", time.time() - perf_start, total=1, succeeded=0, failed_ids=[target_id])
            sys.exit(1)

        safe_name = re.sub(r'[^\w\-_]', '_', row.get("Company Name", "Company"))
        final_id = row.get("Company ID", target_id)
        filename = f"{safe_name}_{final_id}_single_sheet"
        export_single_sheet_excel_and_json([row], filename, export_json=getattr(args, "json", False))
        log_stop(f"Single Company '{row.get('Company Name')}' (ID: {final_id})", time.time() - perf_start, total=1, succeeded=1)

        print("\n" + "=" * 70)
        print("[SUCCESS] All data extracted into ONE sheet in 1 line!")
        print("=" * 70)
        print(f"  * Company: {row.get('Company Name')} (ID: {final_id})")
        print(f"  * Catch-up Company Insights: {row.get('Catch-up: Company Insights')[:90]}...")
        print(f"  * Catch-up Recent Interactions: {row.get('Catch-up: Recent Interactions')[:90]}...")
        print(f"  * Catch-up Sentiment: {row.get('Catch-up: Health - Sentiment')}")
        print(f"  * Catch-up Challenges: {row.get('Catch-up: Health - Challenges')}")
        print(f"  * Catch-up Positive Feedback: {row.get('Catch-up: Health - Positive Feedback')}")
        print(f"  * Catch-up Missing Data: {row.get('Catch-up: Data Quality - Missing Data')}")


if __name__ == "__main__":
    main()
