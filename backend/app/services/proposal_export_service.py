"""Proposal Export Service for Deal Desk Commercial Calculator.

Implements high-fidelity export of approved commercial calculation values into
the official Adrenalin proposal document template (.docx) and PDF report (.pdf).

Guiding Principles:
1. Snapshot as Source of Truth: All commercial figures (FCV, platform fees,
   subscription rates, AMC, services, discounts, FX rates) are sourced directly
   from the latest successfully completed, non-stale CalculationSnapshot.
2. No Recalculation: Values are never recalculated during document generation.
3. Multi-Currency Safety: Different currencies are never summed raw. Native
   breakdowns are grouped per country/currency, and consolidated FCV totals
   always use the authoritative backend reporting-currency figures.
4. Immutability & Validation: Stale snapshots are rejected with 409 Conflict.
   Missing snapshots are rejected with 404 Not Found. Missing mandatory values
   (such as AMC % on License + AMC models) are rejected with 422 Unprocessable.
5. Professional Formatting: Populates the dedicated Commercials section in the
   official Adrenalin proposal template while preserving all subsequent legal
   and contractual terms (T&C, Payment Terms, Change Request Rates, Terms of
   Proposal).
"""

from __future__ import annotations

import io
import math
from decimal import ROUND_HALF_UP, Decimal
import os
from collections import defaultdict
from copy import deepcopy
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import docx
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor
from sqlalchemy.orm import Session

from app.models.master_data import DeploymentModel, PricingModel
from app.services.pricing_engine import PricingCalculationEngine
from app.services.proposal_service import ProposalNotFoundError, get_proposal

# Standard currency symbol lookup
CURRENCY_SYMBOLS: Dict[str, str] = {
    "INR": "₹",
    "USD": "$",
    "AED": "AED ",
    "EUR": "€",
    "GBP": "£",
    "SGD": "S$",
    "MYR": "RM ",
    "SAR": "SAR ",
    "QAR": "QAR ",
    "OMR": "OMR ",
    "KWD": "KWD ",
    "BHD": "BHD ",
}

# Adrenalin Max 2.0 style guide colours
COLOR_PRIMARY_BLUE = "2C6691"
COLOR_LIGHT_BG = "F6F9FC"
COLOR_ALT_ROW = "EFF3F8"
COLOR_BORDER = "D5D5DD"
COLOR_TEXT_DARK = "38385C"
COLOR_TEXT_MUTED = "565674"


class ProposalExportError(Exception):
    """Base error for proposal document generation."""
    pass


class NoCalculationSnapshotError(ProposalExportError):
    """Raised when no calculation snapshot exists for the proposal."""
    pass


class StaleCalculationSnapshotError(ProposalExportError):
    """Raised when the latest calculation snapshot is outdated due to proposal input changes."""
    pass


class IncompleteCommercialError(ProposalExportError):
    """Raised when mandatory commercial components (e.g. AMC % on License model) are missing."""
    pass


MONEY_DECIMALS = 0  # amounts in the proposal document's tables are shown as whole (rounded) values
RATE_DECIMALS = 2  # unit/day rates keep their real fraction (₹80, $2.75) so a price is never misstated
FX_RATE_DECIMALS = 2  # FX rates of 1 or more (83.33)


def format_money(value: Any, currency_code: str = "", decimals: int = MONEY_DECIMALS) -> str:
    """Format numeric value with standard currency symbols and commas."""
    if value is None or value == "":
        return "—"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "—"

    symbol = CURRENCY_SYMBOLS.get((currency_code or "").upper(), f"{currency_code} " if currency_code else "")
    # Money rounds half up (1,234.5 -> 1,235), not Python's round-half-to-even.
    if math.isfinite(num):
        num = Decimal(str(num)).quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP)
    formatted = f"{num:,.{decimals}f}"
    return f"{symbol}{formatted}"


def format_rate(value: Any, currency_code: str = "") -> str:
    """A unit price or day rate: up to RATE_DECIMALS decimals, trailing zeroes dropped (₹80, $2.75)."""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return format_money(value, currency_code)
    places = RATE_DECIMALS if round(num, RATE_DECIMALS) != round(num) else 0
    return format_money(num, currency_code, decimals=places)


def format_money_pdf(value: Any, currency_code: str = "", decimals: int = 2) -> str:
    """ASCII-safe monetary formatting for PyMuPDF built-in Helvetica font."""
    if value is None or value == "":
        return "-"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "-"

    code = (currency_code or "").upper().strip()
    sign = "-" if num < 0 else ""
    prefix = f"{code} " if code else ""
    formatted = f"{abs(num):,.{decimals}f}"
    return f"{sign}{prefix}{formatted}"


def format_contract_duration(months: int) -> str:
    """Format contract duration consistently with integer months and <=2-decimal years (no trailing zeroes)."""
    m = int(months)
    years_val = round(m / 12.0, 2)
    years_str = f"{years_val:.2f}".rstrip("0").rstrip(".")
    month_label = "Month" if m == 1 else "Months"
    year_label = "Year" if years_str == "1" else "Years"
    return f"{m} {month_label} ({years_str} {year_label})"


def _format_fx_rate(fx_rate: float) -> str:
    """Format the FX multiplier for display without trailing zeroes: a rate of 1 or more with
    FX_RATE_DECIMALS decimals (83.33), a smaller rate with up to 8 decimals so it does not round
    away (0.01204819)."""
    try:
        val = float(fx_rate)
    except (TypeError, ValueError):
        return "1"
    places = FX_RATE_DECIMALS if abs(val) >= 1 else 8
    s = f"{val:.{places}f}".rstrip("0").rstrip(".")
    return s or "0"


def _infer_pricing_model_label(prod: Dict[str, Any], p_items: List[Dict[str, Any]], p_services: List[Dict[str, Any]]) -> str:
    """Resolve explicit or formula-inferred pricing model name for a product block."""
    if not p_items and p_services:
        return "Professional Services"
    explicit = (prod.get("pricing_model_name") or "").strip()
    if explicit:
        return explicit
    has_one_time = any(i.get("unit_rate_basis") == "one_time" for i in p_items)
    has_platform = any(float(i.get("platform_fee") or 0.0) > 0 for i in p_items)
    has_annual_unit = any(i.get("unit_rate_basis") == "annual" for i in p_items)
    if has_one_time:
        return "License Fee + AMC"
    if has_platform:
        return "Platform + Subscription"
    if has_annual_unit:
        return "Annual Subscription"
    return "Per Employee Per Month (PEPM)"


def _signed_money(value: float, curr: str) -> str:
    if value < 0:
        return f"−{format_money(abs(value), curr)}"
    return format_money(value, curr)


def _signed_discount_docx(value: float, curr: str) -> str:
    return f"−{format_money(abs(value), curr)}" if value > 0 else format_money(0.0, curr)


def _signed_discount_pdf(value: float, curr: str) -> str:
    return f"-{format_money_pdf(abs(value), curr)}" if value > 0 else format_money_pdf(0.0, curr)


def _build_product_calculation_details(
    prod_entry: Dict[str, Any],
    raw_prod: Dict[str, Any],
    term_months: int,
    rep_curr: str,
) -> Dict[str, Any]:
    """Build step-by-step Commercial Calculation Details directly from snapshot values."""
    n_curr = prod_entry["native_currency"]
    fx = float(prod_entry["fx_multiplier"] or 1.0)
    fx_str = _format_fx_rate(fx)
    fx_applied = (n_curr.upper() != rep_curr.upper()) or (abs(fx - 1.0) > 1e-9)

    p_items = prod_entry["line_items"]
    p_services = prod_entry["service_lines"]
    pricing_model_label = _infer_pricing_model_label(prod_entry, p_items, p_services)

    steps: List[Dict[str, Any]] = []

    def add_step(label: str, formula_docx: str, formula_pdf: str, res_docx: str, res_pdf: str, is_final: bool = False):
        steps.append({
            "label": label,
            "formula_docx": formula_docx,
            "formula_pdf": formula_pdf,
            "result_docx": res_docx,
            "result_pdf": res_pdf,
            "is_final": is_final,
        })

    # 1. Line-item subscription/license calculations
    for item in p_items:
        t_name = item.get("target_name") or "Line Item"
        basis = item.get("unit_rate_basis") or "monthly"
        fixed_basis = item.get("fixed_fee_basis") or "annual"
        qty = float(item.get("average_monthly_volume") or 0.0)
        rate = float(item.get("rate_per_unit") or 0.0)
        p_fee = float(item.get("platform_fee") or 0.0)
        contract_p_fee = float(item.get("contract_platform_fee") or 0.0)
        contract_cons = float(item.get("contract_consumption_fee") or 0.0)
        gross_item = float(
            item.get("contract_subscription_before_discount")
            if item.get("contract_subscription_before_discount") is not None
            else (contract_p_fee + contract_cons)
        )
        line_disc_pct = float(item.get("item_discount_pct") or 0.0)
        line_disc_amt = float(item.get("contract_discount_amount") or 0.0)
        net_after_line = float(
            item.get("contract_subscription_after_discount")
            if item.get("contract_subscription_after_discount") is not None
            else (gross_item - line_disc_amt)
        )
        uom_lbl = item.get("uom_name") or ("Licenses" if basis == "one_time" else "Employees")
        qty_str = f"{qty:,.0f}"
        term_years_frac = f"{term_months} / 12"

        if basis == "one_time":
            # License + AMC
            lic_fee = rate * qty
            amc_pct = float(item.get("amc_percentage") or 0.0)
            annual_amc = float(
                item.get("annual_consumption_fee")
                if item.get("annual_consumption_fee") is not None
                else (lic_fee * amc_pct / 100.0)
            )
            add_step(
                f"{t_name}: License Fee (One-Time)",
                f"License Rate × License Qty = {format_rate(rate, n_curr)} × {qty_str}"
                + (f" + Fixed Fee {format_money(p_fee, n_curr)}" if p_fee > 0 else ""),
                f"License Rate x License Qty = {format_money_pdf(rate, n_curr)} x {qty_str}"
                + (f" + Fixed Fee {format_money_pdf(p_fee, n_curr)}" if p_fee > 0 else ""),
                format_money(contract_p_fee, n_curr),
                format_money_pdf(contract_p_fee, n_curr),
            )
            add_step(
                f"{t_name}: Annual AMC ({amc_pct:g}%)",
                f"Total License Fee × AMC % = {format_money(lic_fee, n_curr)} × {amc_pct:g}%",
                f"Total License Fee x AMC % = {format_money_pdf(lic_fee, n_curr)} x {amc_pct:g}%",
                f"{format_money(annual_amc, n_curr)}/yr",
                f"{format_money_pdf(annual_amc, n_curr)}/yr",
            )
            add_step(
                f"{t_name}: Contract AMC ({term_months} Mo)",
                f"Annual AMC × ({term_years_frac}) = {format_money(annual_amc, n_curr)} × ({term_years_frac})",
                f"Annual AMC x ({term_years_frac}) = {format_money_pdf(annual_amc, n_curr)} x ({term_years_frac})",
                format_money(contract_cons, n_curr),
                format_money_pdf(contract_cons, n_curr),
            )
            gross_label = "Gross License + AMC"
            add_step(
                f"{t_name}: {gross_label}",
                f"License Fee + Contract AMC = {format_money(contract_p_fee, n_curr)} + {format_money(contract_cons, n_curr)}",
                f"License Fee + Contract AMC = {format_money_pdf(contract_p_fee, n_curr)} + {format_money_pdf(contract_cons, n_curr)}",
                format_money(gross_item, n_curr),
                format_money_pdf(gross_item, n_curr),
            )
        elif p_fee > 0:
            # Platform + Subscription
            if fixed_basis == "one_time":
                plat_docx = f"One-Time Platform Fee = {format_money(p_fee, n_curr)}"
                plat_pdf = f"One-Time Platform Fee = {format_money_pdf(p_fee, n_curr)}"
            else:
                plat_docx = f"Annual Platform Fee × ({term_years_frac}) = {format_money(p_fee, n_curr)} × ({term_years_frac})"
                plat_pdf = f"Annual Platform Fee x ({term_years_frac}) = {format_money_pdf(p_fee, n_curr)} x ({term_years_frac})"
            add_step(
                f"{t_name}: Contract Platform Fee",
                plat_docx, plat_pdf,
                format_money(contract_p_fee, n_curr),
                format_money_pdf(contract_p_fee, n_curr),
            )
            if basis == "annual":
                sub_docx = f"Annual Rate × {uom_lbl} × ({term_years_frac}) = {format_rate(rate, n_curr)} × {qty_str} × ({term_years_frac})"
                sub_pdf = f"Annual Rate x {uom_lbl} x ({term_years_frac}) = {format_money_pdf(rate, n_curr)} x {qty_str} x ({term_years_frac})"
            else:
                sub_docx = f"Monthly Rate × {uom_lbl} × Contract Months = {format_rate(rate, n_curr)} × {qty_str} × {term_months} months"
                sub_pdf = f"Monthly Rate x {uom_lbl} x Contract Months = {format_money_pdf(rate, n_curr)} x {qty_str} x {term_months} mo"
            add_step(
                f"{t_name}: Contract Subscription",
                sub_docx, sub_pdf,
                format_money(contract_cons, n_curr),
                format_money_pdf(contract_cons, n_curr),
            )
            gross_label = "Gross Platform + Subscription"
            add_step(
                f"{t_name}: {gross_label}",
                f"Contract Platform + Subscription = {format_money(contract_p_fee, n_curr)} + {format_money(contract_cons, n_curr)}",
                f"Contract Platform + Subscription = {format_money_pdf(contract_p_fee, n_curr)} + {format_money_pdf(contract_cons, n_curr)}",
                format_money(gross_item, n_curr),
                format_money_pdf(gross_item, n_curr),
            )
        elif basis == "annual":
            gross_label = "Gross Annual Subscription"
            add_step(
                f"{t_name}: {gross_label}",
                f"Annual Rate × {uom_lbl} × ({term_years_frac}) = {format_rate(rate, n_curr)} × {qty_str} × ({term_years_frac})",
                f"Annual Rate x {uom_lbl} x ({term_years_frac}) = {format_money_pdf(rate, n_curr)} x {qty_str} x ({term_years_frac})",
                format_money(gross_item, n_curr),
                format_money_pdf(gross_item, n_curr),
            )
        else:
            # PEPM
            gross_label = "Gross PEPM"
            add_step(
                f"{t_name}: {gross_label}",
                f"PEPM Rate × Employee Count × Contract Months = {format_rate(rate, n_curr)} × {qty_str} × {term_months} months",
                f"PEPM Rate x Employees x Contract Months = {format_money_pdf(rate, n_curr)} x {qty_str} x {term_months} mo",
                format_money(gross_item, n_curr),
                format_money_pdf(gross_item, n_curr),
            )

        add_step(
            f"{t_name}: Line Discount ({line_disc_pct:g}%)",
            f"{gross_label} × Line Discount % = {format_money(gross_item, n_curr)} × {line_disc_pct:g}%",
            f"{gross_label} x Line Discount % = {format_money_pdf(gross_item, n_curr)} x {line_disc_pct:g}%",
            _signed_discount_docx(line_disc_amt, n_curr),
            _signed_discount_pdf(line_disc_amt, n_curr),
        )
        add_step(
            f"{t_name}: Net After Line Discount",
            f"{gross_label} − Line Discount = {format_money(gross_item, n_curr)} − {format_money(line_disc_amt, n_curr)}",
            f"{gross_label} - Line Discount = {format_money_pdf(gross_item, n_curr)} - {format_money_pdf(line_disc_amt, n_curr)}",
            format_money(net_after_line, n_curr),
            format_money_pdf(net_after_line, n_curr),
        )

    # 2. Product-level Overall Subscription Discount & Net Subscription
    contract_sub_before = float(
        raw_prod.get("contract_subscription_subtotal_before_discount")
        if raw_prod.get("contract_subscription_subtotal_before_discount") is not None
        else sum(float(i.get("contract_subscription_after_discount") or 0.0) for i in p_items)
    )
    sub_disc_pct = float(prod_entry["sub_discount_pct"] or 0.0)
    sub_disc_amt = float(prod_entry["sub_discount_amt"] or 0.0)
    contract_sub_after = float(prod_entry["contract_sub_total"] or 0.0)

    if p_items:
        if len(p_items) > 1:
            add_step(
                "Subscription Subtotal (After Line Discounts)",
                f"Sum of Net After Line Discount across {len(p_items)} line items",
                f"Sum of Net After Line Discount ({len(p_items)} line items)",
                format_money(contract_sub_before, n_curr),
                format_money_pdf(contract_sub_before, n_curr),
            )
        sub_reason = prod_entry.get("sub_discount_reason")
        sub_reason_str = f" [{sub_reason}]" if sub_reason else ""
        add_step(
            f"Overall Subscription Discount ({sub_disc_pct:g}%){sub_reason_str}",
            f"Net After Line Discount × Overall Subscription Discount % = {format_money(contract_sub_before, n_curr)} × {sub_disc_pct:g}%",
            f"Net After Line Disc. x Overall Sub Disc. % = {format_money_pdf(contract_sub_before, n_curr)} x {sub_disc_pct:g}%",
            _signed_discount_docx(sub_disc_amt, n_curr),
            _signed_discount_pdf(sub_disc_amt, n_curr),
        )
        add_step(
            f"Net Subscription ({n_curr})",
            f"Net After Line Discount − Overall Discount = {format_money(contract_sub_before, n_curr)} − {format_money(sub_disc_amt, n_curr)}",
            f"Net After Line Disc. - Overall Disc. = {format_money_pdf(contract_sub_before, n_curr)} - {format_money_pdf(sub_disc_amt, n_curr)}",
            format_money(contract_sub_after, n_curr),
            format_money_pdf(contract_sub_after, n_curr),
        )

    # 3. Professional Services steps (if any)
    serv_subtotal = float(prod_entry["serv_subtotal"] or 0.0)
    serv_disc_pct = float(prod_entry["serv_discount_pct"] or 0.0)
    serv_disc_amt = float(prod_entry["serv_discount_amt"] or 0.0)
    serv_total = float(prod_entry["serv_total"] or 0.0)

    if p_services:
        for srv in p_services:
            s_curr = srv.get("currency_code") or n_curr
            role = srv.get("role_name") or "Implementation Consultant"
            days = float(srv.get("man_days") or 0.0)
            day_r = float(srv.get("day_rate") or 0.0)
            hrs = float(srv.get("standard_hours_per_day") or 8.0)
            hr_r = float(srv.get("hourly_rate") if srv.get("hourly_rate") is not None else (day_r / hrs))
            s_tot = float(srv.get("service_line_total") or 0.0)
            add_step(
                f"Service: {role}",
                f"Man-Days × Day Rate ({format_rate(hr_r, s_curr)}/hr × {hrs:g}h) = {days:g} days × {format_rate(day_r, s_curr)}",
                f"Man-Days x Day Rate ({format_money_pdf(hr_r, s_curr)}/hr x {hrs:g}h) = {days:g}d x {format_money_pdf(day_r, s_curr)}",
                format_money(s_tot, s_curr),
                format_money_pdf(s_tot, s_curr),
            )
        if len(p_services) > 1:
            add_step(
                f"Gross Services Subtotal ({n_curr})",
                f"Sum of Service Line Totals ({len(p_services)} lines)",
                f"Sum of Service Line Totals ({len(p_services)} lines)",
                format_money(serv_subtotal, n_curr),
                format_money_pdf(serv_subtotal, n_curr),
            )
        serv_reason = prod_entry.get("serv_discount_reason")
        serv_reason_str = f" [{serv_reason}]" if serv_reason else ""
        add_step(
            f"Overall Service Discount ({serv_disc_pct:g}%){serv_reason_str}",
            f"Gross Services × Service Discount % = {format_money(serv_subtotal, n_curr)} × {serv_disc_pct:g}%",
            f"Gross Services x Service Discount % = {format_money_pdf(serv_subtotal, n_curr)} x {serv_disc_pct:g}%",
            _signed_discount_docx(serv_disc_amt, n_curr),
            _signed_discount_pdf(serv_disc_amt, n_curr),
        )
        add_step(
            f"Net Services ({n_curr})",
            f"Gross Services − Overall Service Discount = {format_money(serv_subtotal, n_curr)} − {format_money(serv_disc_amt, n_curr)}",
            f"Gross Services - Service Discount = {format_money_pdf(serv_subtotal, n_curr)} - {format_money_pdf(serv_disc_amt, n_curr)}",
            format_money(serv_total, n_curr),
            format_money_pdf(serv_total, n_curr),
        )

    # 4. Native Product Total -> FX Conversion -> Reporting Currency Amount & Year 1
    contract_native_total = float(prod_entry["contract_native_total"] or 0.0)
    contract_rep_total = float(prod_entry["contract_reporting_total"] or 0.0)
    annual_rep_raw = raw_prod.get("product_reporting_total")

    if p_items and p_services:
        add_step(
            f"Net Product Total ({n_curr})",
            f"Net Subscription + Net Services = {format_money(contract_sub_after, n_curr)} + {format_money(serv_total, n_curr)}",
            f"Net Subscription + Net Services = {format_money_pdf(contract_sub_after, n_curr)} + {format_money_pdf(serv_total, n_curr)}",
            format_money(contract_native_total, n_curr),
            format_money_pdf(contract_native_total, n_curr),
        )
        base_net_label = "Net Product Total"
    elif p_services:
        base_net_label = "Net Services"
    else:
        base_net_label = "Net Subscription"

    if fx_applied:
        add_step(
            f"Reporting Currency Amount ({rep_curr})",
            f"{base_net_label} × Applicable FX Rate ({n_curr} → {rep_curr}) = {format_money(contract_native_total, n_curr)} × {fx_str}",
            f"{base_net_label} x FX Rate ({n_curr}->{rep_curr}) = {format_money_pdf(contract_native_total, n_curr)} x {fx_str}",
            format_money(contract_rep_total, rep_curr),
            format_money_pdf(contract_rep_total, rep_curr),
            is_final=True,
        )
    else:
        add_step(
            f"Final Amount in Reporting Currency ({rep_curr})",
            f"{base_net_label} ({n_curr} = {rep_curr}, FX Rate = 1)",
            f"{base_net_label} ({n_curr} = {rep_curr}, FX Rate = 1)",
            format_money(contract_rep_total, rep_curr),
            format_money_pdf(contract_rep_total, rep_curr),
            is_final=True,
        )

    if annual_rep_raw is not None:
        annual_rep_val = float(annual_rep_raw)
        add_step(
            f"First-Year Value ({rep_curr})",
            "First 12 months net subscription (+ one-time charges, if any) from snapshot",
            "First 12 mo net subscription (+ one-time charges) from snapshot",
            format_money(annual_rep_val, rep_curr),
            format_money_pdf(annual_rep_val, rep_curr),
        )

    return {
        "product_name": prod_entry["product_name"],
        "product_code": prod_entry["product_code"],
        "country_name": prod_entry["country_name"],
        "country_iso": prod_entry["country_iso"],
        "native_currency": n_curr,
        "reporting_currency": rep_curr,
        "pricing_model": pricing_model_label,
        "contract_term_months": term_months,
        "contract_duration_display": format_contract_duration(term_months),
        "fx_rate": fx,
        "fx_rate_display": fx_str,
        "fx_applied": fx_applied,
        "contract_native_total": contract_native_total,
        "contract_reporting_total": contract_rep_total,
        "annual_reporting_total": float(annual_rep_raw) if annual_rep_raw is not None else None,
        "steps": steps,
    }


def get_template_path() -> str:
    """Locate the official Adrenalin proposal template document."""
    candidates = [
        os.path.join(os.path.dirname(__file__), "..", "templates", "Adrenalin_Draft_Proposal_Template_2026.docx"),
        os.path.abspath("backend/app/templates/Adrenalin_Draft_Proposal_Template_2026.docx"),
        os.path.abspath("D:/adraline/Adrenalin Draft Proposal Template 2026.docx"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    raise ProposalExportError(f"Proposal template document not found. Looked in: {candidates}")


# ---------------------------------------------------------------------------
# Data Extraction & Validation
# ---------------------------------------------------------------------------

def extract_proposal_export_data(proposal_id: int, db: Session) -> Dict[str, Any]:
    """Extract and validate the authoritative commercial values for proposal export.

    Validates:
    1. Proposal exists.
    2. Calculation snapshot exists.
    3. Calculation snapshot is not stale.
    4. Snapshot belongs to the requested proposal.
    5. Required commercial parameters (like AMC % for License+AMC) are present.
    """
    proposal = get_proposal(db=db, proposal_id=proposal_id)
    if not proposal:
        raise ProposalNotFoundError(f"Proposal {proposal_id} not found")

    engine = PricingCalculationEngine(db=db)
    try:
        latest_calc = engine.get_latest_calculation(proposal_id=proposal_id)
    except Exception as exc:
        raise NoCalculationSnapshotError(
            f"No calculation snapshot found for proposal {proposal_id}. "
            "Please calculate the proposal before exporting."
        ) from exc

    if latest_calc.get("is_stale") is True:
        raise StaleCalculationSnapshotError(
            "Proposal configuration has been modified since the last calculation. "
            "Please recalculate pricing before exporting."
        )

    if latest_calc.get("proposal_id") != proposal.id:
        raise ProposalExportError("Calculation snapshot belongs to a different proposal.")

    payload = latest_calc.get("snapshot_payload") or {}
    pricing_context = payload.get("pricing_context") or {}

    reporting_currency = (
        payload.get("reporting_currency_code")
        or (proposal.currency.code if proposal.currency else "USD")
    )
    contract_term_months = int(payload.get("contract_term_months", 12))
    contract_term_years = contract_term_months / 12.0

    customer_name = proposal.customer.name if proposal.customer else "Valued Client"
    customer_tier_name = (
        proposal.customer.customer_tier.name
        if proposal.customer and proposal.customer.customer_tier
        else f"Tier {pricing_context.get('customer_tier_id', 'Standard')}"
    )

    # Compile country details safely using DB lookups for deployment/pricing models
    country_names: List[str] = []
    deployment_names: List[str] = []
    pricing_model_names: List[str] = []
    total_headcount = 0
    block_lookup: Dict[int, Dict[str, Any]] = {}

    for pc in proposal.countries:
        c_name = pc.country.name if pc.country else f"Country #{pc.country_id}"
        c_iso = pc.country.iso_code if pc.country else f"C{pc.country_id}"
        if c_name not in country_names:
            country_names.append(c_name)

        dep_name = None
        if pc.deployment_model_id:
            dep_obj = db.get(DeploymentModel, pc.deployment_model_id)
            dep_name = dep_obj.name if dep_obj else None
            if dep_name and dep_name not in deployment_names:
                deployment_names.append(dep_name)

        pm_name = None
        if pc.pricing_model_id:
            pm_obj = db.get(PricingModel, pc.pricing_model_id)
            pm_name = pm_obj.name if pm_obj else None
            if pm_name and pm_name not in pricing_model_names:
                pricing_model_names.append(pm_name)

        if pc.user_headcount:
            total_headcount += int(pc.user_headcount)

        block_lookup[pc.id] = {
            "country_name": c_name,
            "country_iso": c_iso,
            "currency_code": pc.country.currency.code if (pc.country and pc.country.currency) else None,
            "deployment_name": dep_name,
            "pricing_model_name": pm_name,
            "user_headcount": pc.user_headcount,
            "subscription_discount_pct": float(pc.subscription_discount_pct) if pc.subscription_discount_pct is not None else None,
            "subscription_discount_reason": pc.subscription_discount_reason,
            "service_discount_pct": float(pc.service_discount_pct) if pc.service_discount_pct is not None else None,
            "service_discount_reason": pc.service_discount_reason,
        }

    # Commercial Breakdown from snapshot products and line items
    products_raw = payload.get("products") or []
    all_lines = payload.get("all_subscription_line_items") or []
    all_services = payload.get("all_service_lines") or []

    # Validate non-empty commercial scope (allow zero-priced valid items; block 0-item proposals)
    has_commercial_scope = bool(
        all_lines
        or all_services
        or any((p.get("line_items") or p.get("service_lines")) for p in products_raw)
    )
    if not has_commercial_scope:
        raise IncompleteCommercialError(
            f"Proposal {proposal_id} has no commercial items. "
            "At least one valid commercial item (product, pack, feature, or service line) is required to export."
        )

    if total_headcount == 0 and all_lines:
        total_headcount = max((int(float(i.get("average_monthly_volume") or 0)) for i in all_lines), default=0)

    # Detect active commercial models and validate required fields
    has_platform_subscription = False
    has_license_amc = False
    has_pepm = False

    for item in all_lines:
        basis = item.get("unit_rate_basis")
        p_fee = float(item.get("platform_fee") or 0.0)
        amc = item.get("amc_percentage")

        if basis == "one_time":
            has_license_amc = True
            if amc is None:
                raise IncompleteCommercialError(
                    f"Line '{item.get('target_name')}' is on License + AMC pricing model but has no AMC percentage configured. "
                    "Cannot export incomplete commercial values. Please configure AMC % on Rate Card."
                )
        elif p_fee > 0:
            has_platform_subscription = True
        else:
            has_pepm = True

    # Group by country block / product accurately without mixing currencies
    countries_map: Dict[str, Dict[str, Any]] = {}
    products_commercials: List[Dict[str, Any]] = []
    calculation_details: List[Dict[str, Any]] = []

    # Aggregated Reporting-Currency Totals (converted using each product's exact FX multiplier from snapshot)
    total_license_reporting = 0.0
    total_amc_reporting = 0.0
    total_platform_reporting = 0.0
    total_sub_recurring_reporting = 0.0
    total_pepm_reporting = 0.0
    total_services_gross_reporting = 0.0
    total_discounts_reporting = 0.0

    for prod in products_raw:
        blk_id = prod.get("proposal_country_id")
        blk_info = block_lookup.get(blk_id, {})
        native_curr = prod.get("native_currency_code") or reporting_currency

        p_items = prod.get("line_items", [])
        p_services = prod.get("service_lines", [])

        # Resolve country metadata safely (supporting legacy snapshots lacking product.country_iso)
        c_name = prod.get("country_name") or blk_info.get("country_name")
        c_iso = prod.get("country_iso") or blk_info.get("country_iso")
        if not c_name or not c_iso:
            # Check child line items for embedded country fields
            for item in p_items:
                c_name = c_name or item.get("country_name")
                c_iso = c_iso or item.get("country_iso")
                if c_name and c_iso:
                    break
        if (not c_name or not c_iso) and len(block_lookup) == 1:
            sole_blk = next(iter(block_lookup.values()))
            c_name = c_name or sole_blk["country_name"]
            c_iso = c_iso or sole_blk["country_iso"]
        elif (not c_name or not c_iso) and len(block_lookup) > 1:
            matching_curr_blocks = [
                b for b in block_lookup.values()
                if b.get("currency_code") and b["currency_code"].upper() == str(native_curr).upper()
            ]
            if len(matching_curr_blocks) == 1:
                c_name = c_name or matching_curr_blocks[0]["country_name"]
                c_iso = c_iso or matching_curr_blocks[0]["country_iso"]

        if not c_name:
            c_name = "All Regions"
        # Keep c_iso as None when unresolvable so we render a clear neutral label instead of "(REG)"
        c_iso = c_iso or None

        fx = float(prod.get("fx_rate_multiplier") or 1.0)

        # Product discounts (native) — read exact authoritative contract values from snapshot
        sub_disc_pct = float(prod.get("subscription_discount_pct") or 0.0)
        sub_disc_amt = float(prod.get("subscription_discount_amount") or 0.0)
        serv_disc_pct = float(prod.get("service_discount_pct") or 0.0)
        serv_disc_amt = float(prod.get("service_discount_amount") or 0.0)
        serv_gross_native = float(prod.get("service_subtotal_before_discount") or 0.0)
        total_services_gross_reporting += serv_gross_native * fx

        contract_sub_before = (
            float(prod.get("contract_subscription_subtotal_before_discount") or 0.0)
            or sum(float(i.get("contract_subscription_after_discount") or 0.0) for i in p_items)
        )
        contract_sub_after = float(prod.get("contract_subscription_total_after_discount") or 0.0)
        if "contract_subscription_discount_amount" in prod:
            contract_sub_disc_amt = float(prod.get("contract_subscription_discount_amount") or 0.0)
        else:
            contract_sub_disc_amt = max(0.0, contract_sub_before - contract_sub_after)

        # Line-item discounts over contract
        line_disc_native = sum(float(i.get("contract_discount_amount") or 0.0) for i in p_items)
        total_prod_disc_native = line_disc_native + contract_sub_disc_amt + serv_disc_amt
        total_discounts_reporting += total_prod_disc_native * fx

        # Split item components in reporting currency
        for item in p_items:
            basis = item.get("unit_rate_basis")
            p_fee = float(item.get("platform_fee") or 0.0)
            contract_p_fee = float(item.get("contract_platform_fee") or 0.0)
            contract_cons = float(item.get("contract_consumption_fee") or 0.0)

            if basis == "one_time":
                lic_fee = float(item.get("rate_per_unit") or 0.0) * float(item.get("average_monthly_volume") or 0.0)
                total_license_reporting += lic_fee * fx
                total_amc_reporting += contract_cons * fx
            elif p_fee > 0:
                total_platform_reporting += contract_p_fee * fx
                total_sub_recurring_reporting += contract_cons * fx
            else:
                total_pepm_reporting += contract_cons * fx

        blk_info = block_lookup.get(blk_id, {})
        prod_entry = {
            "country_name": c_name,
            "country_iso": c_iso,
            "deployment_name": blk_info.get("deployment_name") or ", ".join(deployment_names),
            "pricing_model_name": blk_info.get("pricing_model_name") or ", ".join(pricing_model_names),
            "product_name": prod.get("product_name") or "Product Suite",
            "product_code": prod.get("product_code") or "PROD",
            "native_currency": native_curr,
            "fx_multiplier": fx,
            "line_items": p_items,
            "service_lines": p_services,
            "sub_subtotal": float(prod.get("subscription_subtotal_before_discount") or 0.0),
            "sub_discount_pct": sub_disc_pct,
            "sub_discount_amt": contract_sub_disc_amt if contract_sub_disc_amt > 0 else sub_disc_amt,
            "sub_discount_source": prod.get("subscription_discount_source"),
            "sub_discount_reason": prod.get("subscription_discount_reason") or blk_info.get("subscription_discount_reason"),
            "contract_sub_total": contract_sub_after,
            "serv_subtotal": float(prod.get("service_subtotal_before_discount") or 0.0),
            "serv_discount_pct": serv_disc_pct,
            "serv_discount_amt": serv_disc_amt,
            "serv_discount_source": prod.get("service_discount_source"),
            "serv_discount_reason": prod.get("service_discount_reason") or blk_info.get("service_discount_reason"),
            "serv_total": float(prod.get("service_total_after_discount") or 0.0),
            "line_disc_native": line_disc_native,
            "total_prod_disc_native": total_prod_disc_native,
            "contract_native_total": float(prod.get("contract_product_native_total") or 0.0),
            "contract_reporting_total": float(prod.get("contract_product_reporting_total") or 0.0),
        }
        products_commercials.append(prod_entry)
        calculation_details.append(
            _build_product_calculation_details(
                prod_entry=prod_entry,
                raw_prod=prod,
                term_months=contract_term_months,
                rep_curr=reporting_currency,
            )
        )

        c_key = f"{c_name}_{native_curr}"
        if c_key not in countries_map:
            countries_map[c_key] = {
                "country_name": c_name,
                "country_iso": c_iso,
                "native_currency": native_curr,
                "fx_multiplier": fx,
                "contract_native_total": 0.0,
                "contract_reporting_total": 0.0,
                "total_discount_native": 0.0,
                "products": [],
            }
        countries_map[c_key]["contract_native_total"] += prod_entry["contract_native_total"]
        countries_map[c_key]["contract_reporting_total"] += prod_entry["contract_reporting_total"]
        countries_map[c_key]["total_discount_native"] += prod_entry["total_prod_disc_native"]
        countries_map[c_key]["products"].append(prod_entry)

    # Top-level FCV and subtotals from snapshot payload (exact reporting currency)
    fcv_reporting = float(payload.get("total_proposal_contract_reporting_currency") or 0.0)
    annual_reporting = float(payload.get("total_proposal_annual_reporting_currency") or 0.0)
    sub_contract_reporting = float(payload.get("total_subscription_contract_reporting_currency") or 0.0)
    services_reporting = float(payload.get("total_services_reporting_currency") or 0.0)

    # Reconcile independently 2-decimal-rounded display components vs authoritative snapshot FCV
    total_services_gross_disp = round(total_services_gross_reporting, 2)
    total_license_disp = round(total_license_reporting, 2)
    total_amc_disp = round(total_amc_reporting, 2)
    total_platform_disp = round(total_platform_reporting, 2)
    total_sub_recurring_disp = round(total_sub_recurring_reporting, 2)
    total_pepm_disp = round(total_pepm_reporting, 2)
    total_discounts_disp = round(total_discounts_reporting, 2)

    displayed_gross_sum = 0.0
    if has_license_amc:
        displayed_gross_sum += total_license_disp + total_amc_disp
    if has_platform_subscription:
        displayed_gross_sum += total_platform_disp + total_sub_recurring_disp
    if has_pepm:
        displayed_gross_sum += total_pepm_disp
    if all_services:
        displayed_gross_sum += (total_services_gross_disp if total_discounts_disp > 0 else round(services_reporting, 2))
    displayed_net_sum = round(displayed_gross_sum - total_discounts_disp, 2)
    fx_rounding_adjustment = round(fcv_reporting - displayed_net_sum, 2)

    calc_date_str = latest_calc.get("calculated_at") or datetime.now().isoformat()
    try:
        parsed_dt = datetime.fromisoformat(calc_date_str)
        formatted_date = parsed_dt.strftime("%d %B %Y")
    except Exception:
        formatted_date = datetime.now().strftime("%d %B %Y")

    return {
        "snapshot_id": latest_calc.get("snapshot_id"),
        "proposal_id": proposal.id,
        "proposal_code": proposal.code,
        "proposal_date": formatted_date,
        "customer_name": customer_name,
        "customer_tier": customer_tier_name,
        "reporting_currency": reporting_currency,
        "contract_term_months": contract_term_months,
        "contract_term_years": contract_term_years,
        "contract_duration_display": format_contract_duration(contract_term_months),
        "total_headcount": total_headcount,
        "countries": country_names,
        "deployments": deployment_names,
        "pricing_models": pricing_model_names,
        "has_platform_subscription": has_platform_subscription,
        "has_license_amc": has_license_amc,
        "has_pepm": has_pepm,
        "all_line_items": all_lines,
        "all_service_lines": all_services,
        "products_commercials": products_commercials,
        "calculation_details": calculation_details,
        "countries_grouped": list(countries_map.values()),
        "fcv": fcv_reporting,
        "annual_fcv": annual_reporting,
        "contract_subscription_total": sub_contract_reporting,
        "total_services": services_reporting,
        "total_services_gross_reporting": total_services_gross_disp,
        "total_license_reporting": total_license_disp,
        "total_amc_reporting": total_amc_disp,
        "total_platform_reporting": total_platform_disp,
        "total_sub_recurring_reporting": total_sub_recurring_disp,
        "total_pepm_reporting": total_pepm_disp,
        "total_discounts_reporting": total_discounts_disp,
        "fx_rounding_adjustment": fx_rounding_adjustment,
        "warnings": payload.get("warnings", []),
    }


# ---------------------------------------------------------------------------
# Word Document (.docx) Generation
# ---------------------------------------------------------------------------

def _set_cell_background(cell, hex_color: str):
    """Set the background fill color of a table cell."""
    tcPr = cell._tc.get_or_add_tcPr()
    for shd in tcPr.findall(qn("w:shd")):
        tcPr.remove(shd)
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{hex_color}"/>')
    tcPr.append(shd)


def _set_cell_padding(cell, top=120, bottom=120, left=150, right=150):
    """Set cell padding (in dxa: 20 dxa = 1 pt). A side given as None keeps the table's default."""
    tcPr = cell._tc.get_or_add_tcPr()
    for mar in tcPr.findall(qn("w:tcMar")):
        tcPr.remove(mar)
    sides = (("top", top), ("bottom", bottom), ("left", left), ("right", right))
    mar_xml = (
        f'<w:tcMar {nsdecls("w")}>'
        + "".join(f'<w:{side} w:w="{val}" w:type="dxa"/>' for side, val in sides if val is not None)
        + '</w:tcMar>'
    )
    tcPr.append(parse_xml(mar_xml))


def _set_table_column_widths(table, col_widths_in: List[float]) -> None:
    """Give a generated table its intended column proportions (in inches), scaled down to fit the
    document's text width. Rows added later take their cell widths from these grid columns."""
    widths = [Inches(w) for w in col_widths_in]
    try:
        doc = table.part.document
        avail = min(s.page_width - s.left_margin - s.right_margin for s in doc.sections)
    except Exception:
        avail = None
    total = sum(widths)
    scale = min(1.0, avail / total) if avail and total else 1.0
    grid_cols = table._tbl.tblGrid.findall(qn("w:gridCol"))
    for gc, w in zip(grid_cols, widths):
        gc.w = int(w * scale)
    for row in table.rows:
        for cell, w in zip(row.cells, widths):
            cell.width = int(w * scale)
    table.autofit = False


# Template paragraphs and table whose look generated content copies (found by their text, so a
# template without them keeps the previous built-in look).
TEMPLATE_BODY_EXEMPLAR = "Adrenalin eSystems (Adrenalin) is a global"
TEMPLATE_SUBHEADING_EXEMPLAR = "An AI-first HCM platform built for enterprise complexity"
TEMPLATE_SCOPE_BODY_EXEMPLAR = "Based on various discussions with"
TEMPLATE_STYLE_TABLE_HEADER = "Sub Module"  # the template's module table: navy header, white text, grid
TEMPLATE_HEADING_SIZE_EXEMPLAR = "Objectives:"  # "<Customer>’s Objectives:": size used for every added heading
TEMPLATE_COMPANY_TABLE_HEADER = "Company Name"  # the template's company/licence box
TEMPLATE_CONTACT_ROW_LABEL = "Contact Person"


def _contrast_text_hex(fill_hex: str) -> str:
    """White or black text, whichever reads on `fill_hex` (what Word does for "auto" text)."""
    try:
        r, g, b_ = (int(fill_hex[i:i + 2], 16) for i in (0, 2, 4))
    except (TypeError, ValueError):
        return "FFFFFF"
    return "FFFFFF" if (0.299 * r + 0.587 * g + 0.114 * b_) < 150 else "000000"


def _template_table_style(table_or_doc: Any) -> Dict[str, Any]:
    """The table look of the proposal template, read from the template itself: header fill, header
    text colour, cell borders and body font. Cached per document. Falls back to the built-in look
    when the document has no such template table."""
    part = getattr(table_or_doc, "part", None)
    cached = getattr(part, "_proposal_table_style", None)
    if cached is not None:
        return cached
    style: Dict[str, Any] = {
        "from_template": False,
        "header_fill": COLOR_PRIMARY_BLUE,
        "header_text": "FFFFFF",
        "font": "Calibri",
        "border_sz": "4",
        "border_color": COLOR_BORDER,
    }
    try:
        doc = part.document
        ref = _find_template_table(doc, TEMPLATE_STYLE_TABLE_HEADER)
        tc = ref._tbl.find(qn("w:tr")).find(qn("w:tc")) if ref is not None else None
        shd = tc.find(f"{qn('w:tcPr')}/{qn('w:shd')}") if tc is not None else None
        fill = shd.get(qn("w:fill")) if shd is not None else None
        if fill and fill.lower() != "auto":
            style["from_template"] = True
            style["header_fill"] = fill.upper()
            color_el = tc.find(f".//{qn('w:r')}/{qn('w:rPr')}/{qn('w:color')}")
            text_hex = color_el.get(qn("w:val")) if color_el is not None else None
            style["header_text"] = text_hex.upper() if text_hex and text_hex.lower() != "auto" else _contrast_text_hex(fill)
            top = tc.find(f"{qn('w:tcPr')}/{qn('w:tcBorders')}/{qn('w:top')}")
            if top is not None and top.get(qn("w:val")) not in (None, "nil", "none"):
                style["border_sz"] = top.get(qn("w:sz")) or style["border_sz"]
                style["border_color"] = top.get(qn("w:color")) or style["border_color"]
            font = doc.styles["Normal"].font.name
            if font:
                style["font"] = font
    except Exception as exc:  # any unexpected template shape: keep the built-in look
        logger.debug(f"Template table style not read: {exc}")
    if part is not None:
        try:
            part._proposal_table_style = style
        except AttributeError:
            pass
    return style


def _set_table_borders(table, border_color: str = COLOR_BORDER):
    """Set the borders of a generated table: the template's full cell grid when the template table
    style is available, otherwise clean horizontal borders."""
    tblPr = table._tbl.tblPr
    for b in tblPr.findall(qn("w:tblBorders")):
        tblPr.remove(b)
    st = _template_table_style(table)
    if st["from_template"]:
        line = f'w:val="single" w:sz="{st["border_sz"]}" w:space="0" w:color="{st["border_color"]}"'
        tblPr.append(parse_xml(
            f'<w:tblBorders {nsdecls("w")}>'
            + "".join(f"<w:{side} {line}/>" for side in ("top", "left", "bottom", "right", "insideH", "insideV"))
            + "</w:tblBorders>"
        ))
        return
    borders_xml = (
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="6" w:space="0" w:color="{border_color}"/>'
        f'<w:left w:val="none"/>'
        f'<w:bottom w:val="single" w:sz="8" w:space="0" w:color="{border_color}"/>'
        f'<w:right w:val="none"/>'
        f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="{border_color}"/>'
        f'<w:insideV w:val="none"/>'
        f'</w:tblBorders>'
    )
    tblPr.append(parse_xml(borders_xml))


def _add_styled_row(
    table,
    texts: List[str],
    is_header: bool = False,
    is_total: bool = False,
    is_fcv: bool = False,
    aligns: Optional[List[WD_ALIGN_PARAGRAPH]] = None,
):
    """Add a styled row to a Word table, in the template's table look when available."""
    st = _template_table_style(table)
    accent = RGBColor.from_string(st["header_fill"]) if st["from_template"] else RGBColor(44, 102, 145)
    row = table.add_row()
    if is_header:
        trPr = row._tr.get_or_add_trPr()
        trPr.append(OxmlElement("w:tblHeader"))

    for idx, text_val in enumerate(texts):
        cell = row.cells[idx]
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        side = None if st["from_template"] else 150  # template tables keep their default side margins
        _set_cell_padding(cell, top=140 if (is_header or is_fcv) else 100, bottom=140 if (is_header or is_fcv) else 100,
                          left=side, right=side)

        if is_header:
            _set_cell_background(cell, st["header_fill"])
        elif is_fcv:
            _set_cell_background(cell, "E8ECBC")  # Light green highlight for FCV row
        elif is_total:
            _set_cell_background(cell, COLOR_ALT_ROW)

        p = cell.paragraphs[0]
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(0)
        if is_header and st["from_template"]:
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER  # the template centres its table headers
        else:
            p.alignment = aligns[idx] if aligns and idx < len(aligns) else WD_ALIGN_PARAGRAPH.LEFT

        run = p.add_run(str(text_val))
        run.font.name = st["font"]
        # Template tables use one text size for header and body rows.
        emphasis_size = Pt(9) if st["from_template"] else Pt(9.5)
        if is_header:
            run.font.bold = True
            run.font.color.rgb = RGBColor.from_string(st["header_text"])
            run.font.size = emphasis_size
        elif is_fcv:
            run.font.bold = True
            run.font.color.rgb = accent
            run.font.size = Pt(10.5)
        elif is_total:
            run.font.bold = True
            run.font.color.rgb = accent
            run.font.size = emphasis_size
        else:
            run.font.size = Pt(9)
            if not st["from_template"]:  # template body text keeps the template's own text colour
                run.font.color.rgb = RGBColor(56, 56, 92)


def _replace_placeholder_in_paragraph_el(p_el, old_str: str, new_str: str):
    """Replace placeholder occurrences inside any XML <w:p>, preserving run formatting."""
    if not old_str or new_str is None or old_str == new_str:
        return
    t_elems = list(p_el.iter(qn("w:t")))
    if not t_elems:
        return
    joined = "".join(t.text or "" for t in t_elems)
    if old_str not in joined:
        return
    # Replace whole-run occurrences first to preserve run properties cleanly
    for t_el in t_elems:
        if t_el.text and old_str in t_el.text:
            t_el.text = t_el.text.replace(old_str, new_str)
    # Handle placeholders split across consecutive runs inside the same paragraph/hyperlink
    search_from = 0
    while True:
        joined = "".join(t.text or "" for t in t_elems)
        idx = joined.find(old_str, search_from)
        if idx == -1:
            break
        end_idx = idx + len(old_str)
        pos = 0
        placed = False
        for t_el in t_elems:
            txt = t_el.text or ""
            t_start, t_end = pos, pos + len(txt)
            pos = t_end
            if t_end <= idx or t_start >= end_idx:
                continue
            before = txt[: max(0, idx - t_start)]
            after = txt[max(0, end_idx - t_start) :]
            if not placed:
                t_el.text = before + new_str + after
                placed = True
            else:
                t_el.text = after
        search_from = idx + len(new_str)


def _replace_placeholder_everywhere(doc: docx.document.Document, old_str: str, new_str: str):
    """Replace placeholder across body paragraphs, tables, nested tables, TOC/SDT, textboxes, and headers/footers."""
    if not old_str or new_str is None or old_str == new_str:
        return
    roots = [doc.element.body]
    seen_roots = {doc.element.body}
    for section in doc.sections:
        for hf in (
            section.header,
            section.footer,
            section.first_page_header,
            section.first_page_footer,
            section.even_page_header,
            section.even_page_footer,
        ):
            if hf is not None and hf._element is not None and hf._element not in seen_roots:
                seen_roots.add(hf._element)
                roots.append(hf._element)
    for root in roots:
        for p_el in root.iter(qn("w:p")):
            _replace_placeholder_in_paragraph_el(p_el, old_str, new_str)


_VISUAL_TAGS = ("w:drawing", "w:pict", "w:object")


def _para_text(p_el) -> str:
    return "".join(t.text or "" for t in p_el.iter(qn("w:t"))).strip()


def _para_has_visual(p_el) -> bool:
    return any(next(p_el.iter(qn(tag)), None) is not None for tag in _VISUAL_TAGS)


def _para_is_blank(p_el) -> bool:
    """An empty spacer paragraph: no text, no picture, no page/section break, no field."""
    if p_el.tag != qn("w:p") or _para_text(p_el) or _para_has_visual(p_el):
        return False
    p_pr = p_el.find(qn("w:pPr"))
    if p_pr is not None and p_pr.find(qn("w:sectPr")) is not None:
        return False
    for br in p_el.iter(qn("w:br")):
        if br.get(qn("w:type")) in ("page", "column"):
            return False
    return next(p_el.iter(qn("w:fldChar")), None) is None and next(p_el.iter(qn("w:instrText")), None) is None


def _para_style_id(p_el) -> str:
    p_pr = p_el.find(qn("w:pPr"))
    style = p_pr.find(qn("w:pStyle")) if p_pr is not None else None
    return style.get(qn("w:val")) if style is not None else ""


def _heading_style_ids(doc: docx.document.Document) -> set:
    """Paragraph styles that are headings (they carry an outline level, directly or by inheritance)."""
    styles = {s.get(qn("w:styleId")): s for s in doc.styles.element.findall(qn("w:style"))}

    def is_heading(style_id: str, depth: int = 0) -> bool:
        style = styles.get(style_id)
        if style is None or depth > 10:
            return False
        p_pr = style.find(qn("w:pPr"))
        if p_pr is not None and p_pr.find(qn("w:outlineLvl")) is not None:
            return True
        based = style.find(qn("w:basedOn"))
        return is_heading(based.get(qn("w:val")), depth + 1) if based is not None else False

    return {sid for sid in styles if sid and is_heading(sid)}


def _set_keep_next(p_el) -> None:
    p_pr = p_el.find(qn("w:pPr"))
    if p_pr is None:
        p_pr = OxmlElement("w:pPr")
        p_el.insert(0, p_pr)
    if p_pr.find(qn("w:keepNext")) is None:
        keep = OxmlElement("w:keepNext")
        # keepNext belongs right after pStyle in the pPr sequence.
        style = p_pr.find(qn("w:pStyle"))
        if style is not None:
            style.addnext(keep)
        else:
            p_pr.insert(0, keep)


def _align_lists_with_headings(doc: docx.document.Document, body_children: list) -> None:
    """Body lists whose numbers start to the right of the margin are moved so the first-level number
    starts at the heading's left edge; deeper levels keep their relative steps."""
    numbering_part = getattr(doc.part, "numbering_part", None)
    if numbering_part is None:
        return
    numbering = numbering_part.element
    abstract_by_id = {a.get(qn("w:abstractNumId")): a for a in numbering.findall(qn("w:abstractNum"))}
    level_ind: Dict[tuple, tuple] = {}
    for num in numbering.findall(qn("w:num")):
        abstract_ref = num.find(qn("w:abstractNumId"))
        abstract = abstract_by_id.get(abstract_ref.get(qn("w:val"))) if abstract_ref is not None else None
        if abstract is None:
            continue
        for lvl in abstract.findall(qn("w:lvl")):
            ind = lvl.find(f"{qn('w:pPr')}/{qn('w:ind')}")
            if ind is None:
                continue
            left = int(ind.get(qn("w:left")) or ind.get(qn("w:start")) or 0)
            hanging = int(ind.get(qn("w:hanging")) or 0)
            level_ind[(num.get(qn("w:numId")), lvl.get(qn("w:ilvl")))] = (left, hanging)

    for el in body_children:
        if el.tag != qn("w:p"):
            continue
        num_pr = el.find(f"{qn('w:pPr')}/{qn('w:numPr')}")
        if num_pr is None:
            continue
        num_id_el, ilvl_el = num_pr.find(qn("w:numId")), num_pr.find(qn("w:ilvl"))
        num_id = num_id_el.get(qn("w:val")) if num_id_el is not None else None
        ilvl = ilvl_el.get(qn("w:val")) if ilvl_el is not None else "0"
        top = level_ind.get((num_id, "0"))
        mine = level_ind.get((num_id, ilvl))
        if top is None or mine is None:
            continue
        shift = top[0] - top[1]  # where the first-level number starts
        if shift <= 0:
            continue
        p_pr = el.find(qn("w:pPr"))
        ind = p_pr.find(qn("w:ind"))
        if ind is None:
            ind = OxmlElement("w:ind")
            p_pr.append(ind)
        ind.set(qn("w:left"), str(max(mine[0] - shift, mine[1])))
        ind.set(qn("w:hanging"), str(mine[1]))
        for attr in ("w:start", "w:firstLine"):
            if ind.get(qn(attr)) is not None:
                del ind.attrib[qn(attr)]


def _tidy_document_layout(doc: docx.document.Document) -> None:
    """Final layout pass, from the document's own structure (no section is named):

    1. Every heading, and every caption directly above a table or picture, is kept on the same page
       as what follows it (no heading left alone at the bottom of a page).
    2. Empty spacer paragraphs directly after a heading are removed (no extra blank line).
    3. Body lists start their numbers at the heading's left edge.
    Runs after all dynamic content is added, so added pages follow the same rules."""
    body = doc.element.body
    heading_ids = _heading_style_ids(doc)

    # 2. Blank spacer lines after headings.
    children = list(body.iterchildren())
    for i, el in enumerate(children):
        if el.tag == qn("w:p") and _para_style_id(el) in heading_ids and _para_text(el):
            j = i + 1
            while j < len(children) and _para_is_blank(children[j]):
                body.remove(children[j])
                j += 1
    children = list(body.iterchildren())

    # 1. Keep headings and captions with what follows.
    for i, el in enumerate(children):
        if el.tag != qn("w:p") or not _para_text(el):
            continue
        if _para_style_id(el) in heading_ids:
            _set_keep_next(el)
            continue
        j = i + 1
        spacers = []
        while j < len(children) and _para_is_blank(children[j]):
            spacers.append(children[j])
            j += 1
        if j < len(children):
            nxt = children[j]
            if nxt.tag == qn("w:tbl") or (nxt.tag == qn("w:p") and _para_has_visual(nxt) and not _para_text(nxt)):
                # a short label line (caption) directly above a table / picture
                if len(_para_text(el)) <= 80:
                    _set_keep_next(el)
                    for sp in spacers:
                        _set_keep_next(sp)

    # 3. Lists aligned with headings.
    _align_lists_with_headings(doc, children)


def _apply_template_font_substitutes(doc: docx.document.Document) -> None:
    """Use the template's own declared font substitutes.

    The template's font table lists fonts that carry no font data of their own (no panose) but name
    an alternative (w:altName), e.g. its body style asks for "Inter 18pt 18pt" with altName "Calibri".
    Word resolves such a font inconsistently (sometimes the altName, sometimes Arial), which changes
    the layout of the whole PDF. Applying the template's own altName makes the output match the
    template every time. Fonts with real font data are never changed."""
    font_part = next((p for p in doc.part.package.iter_parts() if str(p.partname) == "/word/fontTable.xml"), None)
    if font_part is None:
        return
    try:
        table = parse_xml(font_part.blob) if not hasattr(font_part, "element") else font_part.element
    except Exception:
        return
    substitutes: Dict[str, str] = {}
    for font in table.findall(qn("w:font")):
        name = font.get(qn("w:name"))
        alt = font.find(qn("w:altName"))
        alt_name = alt.get(qn("w:val")) if alt is not None else None
        if name and alt_name and alt_name != name and font.find(qn("w:panose1")) is None:
            substitutes[name] = alt_name
    if not substitutes:
        return
    attrs = [qn("w:ascii"), qn("w:hAnsi"), qn("w:eastAsia"), qn("w:cs")]
    roots = [doc.styles.element, doc.element.body]
    for section in doc.sections:
        for hf in (section.header, section.footer, section.first_page_header, section.first_page_footer,
                   section.even_page_header, section.even_page_footer):
            if hf is not None and hf._element is not None and hf._element not in roots:
                roots.append(hf._element)
    for root in roots:
        for r_fonts in root.iter(qn("w:rFonts")):
            for attr in attrs:
                value = r_fonts.get(attr)
                if value in substitutes:
                    r_fonts.set(attr, substitutes[value])


def _grow_text_box_to_fit(doc: docx.document.Document, contains_text: str) -> None:
    """Let the drawing text box holding `contains_text` grow with its text (a long customer name
    wraps to a second line instead of being cut off). Only that box is changed."""
    wps_ns = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
    a_ns = "http://schemas.openxmlformats.org/drawingml/2006/main"
    for wsp in doc.element.body.iter(f"{{{wps_ns}}}wsp"):
        text = "".join(t.text or "" for t in wsp.iter(qn("w:t")))
        if contains_text not in text:
            continue
        body_pr = wsp.find(f"{{{wps_ns}}}bodyPr")
        if body_pr is None:
            continue
        for tag in ("noAutofit", "normAutofit", "spAutoFit"):
            for el in body_pr.findall(f"{{{a_ns}}}{tag}"):
                body_pr.remove(el)
        body_pr.append(parse_xml(f'<a:spAutoFit xmlns:a="{a_ns}"/>'))
    # Older Word versions read the VML copy of the same box.
    for shape in doc.element.body.iter("{urn:schemas-microsoft-com:vml}shape"):
        text = "".join(t.text or "" for t in shape.iter(qn("w:t")))
        style = shape.get("style") or ""
        if contains_text in text and "mso-fit-shape-to-text" not in style:
            shape.set("style", style.rstrip(";") + ";mso-fit-shape-to-text:t")


def _find_exemplar_paragraph(doc: docx.document.Document, startswith_text: str) -> Optional[Any]:
    """A paragraph of the template whose formatting new text should copy (None if not present)."""
    for p in doc.paragraphs:
        if p.text.strip().startswith(startswith_text):
            return p
    return None


def _template_heading_size(doc: docx.document.Document) -> Optional[Any]:
    """Text size of the template's own section sub-heading ("<Customer>’s Objectives:"), so every
    heading the export adds is the same size as the template's headings. None if not found."""
    for p in doc.paragraphs:
        if p.text.strip().endswith(TEMPLATE_HEADING_SIZE_EXEMPLAR):
            for r in p.runs:
                if r.text.strip() and r.font.size:
                    return r.font.size
            return p.style.font.size if p.style is not None else None
    return None


def _set_paragraph_size(p_el: Any, parent: Any, size: Optional[Any]) -> None:
    if size is None:
        return
    for r in docx.text.paragraph.Paragraph(p_el, parent).runs:
        r.font.size = size


def _restyle_table_header(table) -> None:
    """Give a template table's first row the template's table-header look (fill and text colour)."""
    st = _template_table_style(table)
    if not st["from_template"]:
        return
    first = table._tbl.find(qn("w:tr"))
    if first is None:
        return
    for tc in first.findall(qn("w:tc")):
        tc_pr = tc.get_or_add_tcPr()
        for shd in tc_pr.findall(qn("w:shd")):
            tc_pr.remove(shd)
        tc_pr.append(parse_xml(f'<w:shd {nsdecls("w")} w:val="clear" w:color="auto" w:fill="{st["header_fill"]}"/>'))
        for p_el in tc.findall(qn("w:p")):
            for r in docx.text.paragraph.Paragraph(p_el, table._parent).runs:
                r.font.color.rgb = RGBColor.from_string(st["header_text"])


def _merge_label_rows(table, lines: List[str]) -> List[str]:
    """Put "Label: Value" lines into a two-column template box. A line whose label matches a row
    already in the box (or whose value the box already shows) fills/keeps that row; the others are
    added as new rows copied from the box's last row, so they look like the template's rows.
    Returns the lines that are not "Label: Value" (free text), for the caller to keep as text."""
    trs = table._tbl.findall(qn("w:tr"))
    if len(trs) < 2:
        return list(lines)
    free_text: List[str] = []

    def cell_texts(tr):
        return ["".join(t.text or "" for t in tc.iter(qn("w:t"))).strip() for tc in tr.findall(qn("w:tc"))]

    prototype = deepcopy(trs[-1])
    for tc_pr in prototype.iter(qn("w:tcPr")):
        for vm in tc_pr.findall(qn("w:vMerge")):
            tc_pr.remove(vm)
    for line in lines:
        label, sep, value = line.partition(":")
        label, value = label.strip(), value.strip()
        if not sep or not label or not value:
            free_text.append(line)
            continue
        rows = table._tbl.findall(qn("w:tr"))
        matched = None
        for tr in rows:
            texts = cell_texts(tr)
            if len(texts) < 2:
                continue
            row_label = texts[0].lower()
            if value and texts[1] == value:
                matched = tr
                break
            if row_label and (row_label in label.lower() or label.lower() in row_label):
                matched = tr
                break
        if matched is not None:
            tcs = matched.findall(qn("w:tc"))
            if value and not cell_texts(matched)[1]:
                _set_cell_text_keep_format(tcs[1], value)
            continue
        tr = deepcopy(prototype)
        tcs = tr.findall(qn("w:tc"))
        if len(tcs) < 2:
            continue
        _set_cell_text_keep_format(tcs[0], label)
        _set_cell_text_keep_format(tcs[1], value)
        table._tbl.append(tr)
    return free_text


def _fill_grouped_table(table, groups: List[Dict[str, Any]], merged_cols: Tuple[int, ...], detail_col: int) -> None:
    """Replace a template table's data rows with grouped rows, keeping the template's merged-cell
    pattern: the template's first data row starts a group, its second row continues it. Each group
    is {"cells": [...], "details": [...]}: `cells` fill the merged columns, `details` one row each."""
    trs = table._tbl.findall(qn("w:tr"))
    if len(trs) < 3 or not groups:
        return
    start_proto, cont_proto = deepcopy(trs[1]), deepcopy(trs[2])
    for tr in trs[1:]:
        table._tbl.remove(tr)
    for g in groups:
        details = g["details"] or [""]
        for i, detail in enumerate(details):
            tr = deepcopy(start_proto if i == 0 else cont_proto)
            tcs = tr.findall(qn("w:tc"))
            for col, tc in enumerate(tcs):
                tc_pr = tc.get_or_add_tcPr()
                for vm in tc_pr.findall(qn("w:vMerge")):
                    tc_pr.remove(vm)
                if col in merged_cols:
                    if len(details) > 1:
                        vm = OxmlElement("w:vMerge")
                        if i == 0:
                            vm.set(qn("w:val"), "restart")
                        tc_pr.append(vm)
                    text = g["cells"][merged_cols.index(col)] if i == 0 else ""
                elif col == detail_col:
                    text = detail
                else:
                    text = ""
                _set_cell_text_keep_format(tc, text)
            table._tbl.append(tr)


def _list_item_after(p: Any) -> Optional[Any]:
    """The numbered/bulleted template paragraph directly after `p` (None if the next one is not a
    list item). New lines under that heading copy it, so they join the template's own list."""
    nxt = p._p.getnext() if p is not None else None
    if nxt is not None and nxt.tag == qn("w:p") and nxt.find(f"{qn('w:pPr')}/{qn('w:numPr')}") is not None:
        return docx.text.paragraph.Paragraph(nxt, p._parent)
    return None


def _emphasise_paragraph(p_el: Any, parent: Any, bold: bool, color_rgb: Optional[RGBColor] = None) -> None:
    """Make every run of a cloned paragraph bold (and coloured) even if the exemplar run had no rPr."""
    para = docx.text.paragraph.Paragraph(p_el, parent)
    for r in para.runs:
        if bold:
            r.font.bold = True
        if color_rgb is not None:
            r.font.color.rgb = color_rgb


def _clone_paragraph_after(anchor_el, exemplar, text: str):
    """Insert a paragraph after `anchor_el` that looks exactly like `exemplar` (same paragraph and run
    formatting from the template), holding `text`. Returns the new <w:p> element."""
    new_p = deepcopy(exemplar._p)
    runs = new_p.findall(qn("w:r"))
    keep_rpr = None
    if runs and runs[0].find(qn("w:rPr")) is not None:
        keep_rpr = deepcopy(runs[0].find(qn("w:rPr")))
    for child in list(new_p):
        if child.tag != qn("w:pPr"):
            new_p.remove(child)
    r = OxmlElement("w:r")
    if keep_rpr is not None:
        r.append(keep_rpr)
    t = OxmlElement("w:t")
    t.set(qn("xml:space"), "preserve")
    t.text = text
    r.append(t)
    new_p.append(r)
    anchor_el.addnext(new_p)
    return new_p


def _set_cell_text_keep_format(tc, text: str) -> None:
    """Replace a table cell's text while keeping the template's first paragraph and run formatting.
    Each line becomes its own paragraph."""
    paragraphs = tc.findall(qn("w:p"))
    if not paragraphs:
        p = OxmlElement("w:p")
        tc.append(p)
        paragraphs = [p]
    first = paragraphs[0]
    for extra in paragraphs[1:]:
        tc.remove(extra)
    first_run = first.find(qn("w:r"))
    rpr = deepcopy(first_run.find(qn("w:rPr"))) if first_run is not None and first_run.find(qn("w:rPr")) is not None else None
    for child in list(first):
        if child.tag != qn("w:pPr"):
            first.remove(child)
    lines = str(text).split("\n") if text is not None else [""]
    anchor = first
    for i, line in enumerate(lines):
        p = first if i == 0 else deepcopy(first)
        if i > 0:
            for child in list(p):
                if child.tag != qn("w:pPr"):
                    p.remove(child)
            anchor.addnext(p)
        r = OxmlElement("w:r")
        if rpr is not None:
            r.append(deepcopy(rpr))
        t = OxmlElement("w:t")
        t.set(qn("xml:space"), "preserve")
        t.text = line
        r.append(t)
        p.append(r)
        anchor = p


def _fill_table_from_template_row(table, rows: List[List[str]]) -> None:
    """Replace a template table's data rows with `rows`, cloning the template's first data row so the
    real cell layout (merged columns, widths, borders, fonts) is kept. Values fill the row's actual
    cells left to right; extra values are joined into the last cell."""
    trs = table._tbl.findall(qn("w:tr"))
    if len(trs) < 2:
        for values in rows:
            r = table.add_row()
            for i, v in enumerate(values[: len(r.cells)]):
                r.cells[i].text = str(v)
        return
    prototype = deepcopy(trs[1])
    for tr in trs[1:]:
        table._tbl.remove(tr)
    # A cell merged downwards (vMerge) in the template must start fresh in every copied row.
    for tc_pr in prototype.iter(qn("w:tcPr")):
        for vm in tc_pr.findall(qn("w:vMerge")):
            tc_pr.remove(vm)
    for values in rows:
        tr = deepcopy(prototype)
        tcs = tr.findall(qn("w:tc"))
        vals = [str(v) for v in values]
        if len(vals) > len(tcs) and tcs:
            vals = vals[: len(tcs) - 1] + [" ".join(vals[len(tcs) - 1:])]
        for i, tc in enumerate(tcs):
            _set_cell_text_keep_format(tc, vals[i] if i < len(vals) else "")
        table._tbl.append(tr)


def _find_template_table(doc: docx.document.Document, header_text: str) -> Optional[Any]:
    """The template table whose first row contains `header_text` (found by its header, not by its
    position, because the commercial tables are inserted before some template tables)."""
    for table in doc.tables:
        rows = table._tbl.findall(qn("w:tr"))
        if rows and header_text.lower() in "".join(t.text or "" for t in rows[0].iter(qn("w:t"))).lower():
            return table
    return None


def _text_lines(text: Any) -> List[str]:
    """Non-empty lines of user-entered text (each becomes its own paragraph)."""
    return [line.rstrip() for line in str(text or "").replace("\r\n", "\n").split("\n") if line.strip()]


def _populate_proposal_content_sections(
    doc: docx.Document,
    data: Dict[str, Any],
    proposal_id: int,
    db: Session,
) -> None:
    """Inject user-edited proposal content sections, tables, and attachments into DOCX template."""
    from app.services.proposal_workflow_service import get_proposal_content_sections

    try:
        content_info = get_proposal_content_sections(proposal_id=proposal_id, db=db)
        sections = content_info.get("sections") or {}
        attachments = content_info.get("attachments") or []
    except Exception as exc:
        logger.warning(f"Unable to load content sections for export: {exc}")
        return

    customer_name = data.get("customer_name") or "Customer"
    rep_curr = data.get("reporting_currency") or "INR"
    total_services = float(data.get("total_services") or 0.0)

    # New text copies the template's own formatting: body text looks like the template's body
    # paragraphs, sub-headings like the template's purple sub-headings. Each line of user text is its
    # own paragraph, so justified template text is never stretched across manual line breaks.
    body_exemplar = _find_exemplar_paragraph(doc, TEMPLATE_BODY_EXEMPLAR)
    heading_exemplar = _find_exemplar_paragraph(doc, TEMPLATE_SUBHEADING_EXEMPLAR)
    # Scope of Work body text is indented in the template; new scope text copies that paragraph.
    scope_exemplar = _find_exemplar_paragraph(doc, TEMPLATE_SCOPE_BODY_EXEMPLAR) or body_exemplar
    heading_size = _template_heading_size(doc)

    def _legacy_insert(target_p: Any, text: str, bold: bool, space_before: int, space_after: int,
                       font_size: float, color_rgb: Optional[RGBColor]) -> Any:
        p = doc.add_paragraph("")
        target_p._element.addnext(p._element)
        p.paragraph_format.space_before = Pt(space_before)
        p.paragraph_format.space_after = Pt(space_after)
        if text:
            r = p.add_run(text)
            r.font.name = "Calibri"
            r.font.bold = bold
            r.font.size = Pt(font_size)
            if color_rgb:
                r.font.color.rgb = color_rgb
        return p

    def insert_after(
        target_p: Any,
        text: str = "",
        bold: bool = False,
        space_before: int = 2,
        space_after: int = 3,
        font_size: float = 9.5,
        color_rgb: Optional[RGBColor] = None,
        exemplar: Optional[Any] = None,
    ) -> Any:
        is_heading = bold and font_size >= 10.0
        exemplar = exemplar or (heading_exemplar if is_heading else body_exemplar)
        if exemplar is None:  # template without the exemplar paragraphs: previous behaviour
            return _legacy_insert(target_p, text, bold, space_before, space_after, font_size, color_rgb)
        anchor = target_p._element
        lines = _text_lines(text) or [""]
        for line in lines:
            anchor = _clone_paragraph_after(anchor, exemplar, line)
            if bold and not is_heading:
                _emphasise_paragraph(anchor, target_p._parent, bold=True)
            elif is_heading and exemplar is heading_exemplar:
                _set_paragraph_size(anchor, target_p._parent, heading_size)
        return docx.text.paragraph.Paragraph(anchor, target_p._parent)

    def find_p(startswith_text: str) -> Optional[Any]:
        for p in doc.paragraphs:
            if p.text.strip().startswith(startswith_text):
                return p
        return None

    # 1. Executive Summary
    exec_c = sections.get("executive_summary")
    if exec_c:
        p_exec = find_p("Executive Summary")
        if p_exec:
            curr_p = p_exec
            if isinstance(exec_c, dict):
                intro = exec_c.get("customer_introduction")
                if intro:
                    curr_p = insert_after(curr_p, intro, font_size=9.5, color_rgb=RGBColor(56, 56, 92))

                p_obj = find_p(f"{customer_name}’s Objectives:") or find_p(f"{customer_name}’S Objectives:") or find_p("Objectives:") or curr_p
                curr_p = p_obj
                obj = exec_c.get("customer_objectives")
                if obj:
                    curr_p = insert_after(curr_p, obj, font_size=9.5, color_rgb=RGBColor(56, 56, 92))

                val_prop = exec_c.get("value_proposition")
                if val_prop:
                    curr_p = insert_after(curr_p, "Value Proposition & Strategic Alignment", bold=True, font_size=11.0, color_rgb=RGBColor(44, 102, 145))
                    curr_p = insert_after(curr_p, val_prop, font_size=9.5, color_rgb=RGBColor(56, 56, 92))

                conc = exec_c.get("conclusion")
                if conc:
                    curr_p = insert_after(curr_p, "Executive Conclusion", bold=True, font_size=11.0, color_rgb=RGBColor(44, 102, 145))
                    curr_p = insert_after(curr_p, conc, font_size=9.5, color_rgb=RGBColor(56, 56, 92))
            elif isinstance(exec_c, str) and exec_c.strip():
                insert_after(curr_p, exec_c.strip(), font_size=9.5, color_rgb=RGBColor(56, 56, 92))

    # 2. Scope of Work
    sow_c = sections.get("scope_of_work")
    if sow_c:
        if isinstance(sow_c, dict):
            lic = sow_c.get("license")
            if lic:
                # The licence scope goes into the template's company/licence box under this heading.
                company_box = _find_template_table(doc, TEMPLATE_COMPANY_TABLE_HEADER)
                remaining = _merge_label_rows(company_box, _text_lines(lic)) if company_box is not None else [lic]
                p_lic = find_p("License Scope considered in this proposal:")
                if p_lic and remaining:
                    insert_after(p_lic, "\n".join(remaining), font_size=9.5, color_rgb=RGBColor(56, 56, 92),
                                 exemplar=scope_exemplar)

            plan = sow_c.get("implementation_plan")
            p_plan = find_p("Implementation Scope considered in this proposal")
            if p_plan:
                curr_p = p_plan
                if plan:
                    curr_p = insert_after(curr_p, plan, font_size=9.5, color_rgb=RGBColor(56, 56, 92), exemplar=scope_exemplar)
                appr = sow_c.get("implementation_approach")
                if appr:
                    curr_p = insert_after(curr_p, "Implementation Approach & Governance:", bold=True, font_size=10.0, color_rgb=RGBColor(44, 102, 145))
                    curr_p = insert_after(curr_p, appr, font_size=9.5, color_rgb=RGBColor(56, 56, 92), exemplar=scope_exemplar)

            # In Scope Table (Table 3) and Out of Scope Table (Table 4): rows cloned from the template
            # row so the ID column stays narrow and the text sits in the wide (merged) column.
            for key, header in (("in_scope", "In-Scope"), ("out_of_scope", "Out-of-Scope")):
                scope_text = sow_c.get(key)
                scope_table = _find_template_table(doc, header) if scope_text else None
                if scope_table is not None:
                    lines = [l.strip().lstrip("-*•1234567890. ") for l in scope_text.split("\n") if l.strip()]
                    if lines:
                        _fill_table_from_template_row(
                            scope_table, [[str(idx), line] for idx, line in enumerate(lines, 1)]
                        )
        elif isinstance(sow_c, str) and sow_c.strip():
            company_box = _find_template_table(doc, TEMPLATE_COMPANY_TABLE_HEADER)
            remaining = _merge_label_rows(company_box, _text_lines(sow_c)) if company_box is not None else [sow_c.strip()]
            p_lic = find_p("License Scope considered in this proposal:")
            if p_lic and remaining:
                insert_after(p_lic, "\n".join(remaining), font_size=9.5, color_rgb=RGBColor(56, 56, 92),
                             exemplar=scope_exemplar)

    # 3. Customization & Integration (Tables 5 and 6)
    ci_c = sections.get("customization_integration")
    if ci_c and isinstance(ci_c, dict):
        none_req = bool(ci_c.get("none_required"))
        items = ci_c.get("items") or []

        # Tables 5 (Customizations) and 6 (Integrations): rows cloned from the template row.
        def _ci_rows(kind: str, none_title: str, none_detail: str) -> List[List[str]]:
            chosen = [i for i in items if i.get("type") == kind]
            if none_req or not chosen:
                return [["—", "All Modules", "Standard", none_title, none_detail]]
            rows = []
            for idx, item in enumerate(chosen, 1):
                charge_str = "Chargeable" if item.get("chargeable") else "Non-Chargeable"
                effort = item.get("effort_days") or 0
                desc = item.get("description") or ""
                rows.append([str(idx), item.get("system") or "—", item.get("module") or "—", item.get("title") or "—",
                             f"{desc} ({effort} days, {charge_str})".strip()])
            return rows

        cust_table = _find_template_table(doc, "Customization Items")
        if cust_table is not None:
            _fill_table_from_template_row(cust_table, _ci_rows(
                "Customization", "No customizations required", "Standard product features address all defined requirements."))
        integ_table = _find_template_table(doc, "Integration Items")
        if integ_table is not None:
            _fill_table_from_template_row(integ_table, _ci_rows(
                "Integration", "No system integrations required", "Standard platform connectors and APIs available."))

    # 4. Terms & Conditions
    tc_c = sections.get("terms_conditions")
    if tc_c and isinstance(tc_c, dict):
        comm_tc = tc_c.get("commercial_tc")
        if comm_tc:
            p_comm_tc = find_p("T&C for above Commercials:")
            if p_comm_tc:
                insert_after(p_comm_tc, comm_tc, font_size=9.5, color_rgb=RGBColor(56, 56, 92),
                             exemplar=_list_item_after(p_comm_tc))

        # Change Request Rates (Table 7): one entered rate per role, shown in the Onsite column. The
        # template's Offsite column has no entered value, so it shows "—" (no rate is derived).
        cr_rates = tc_c.get("change_request_rates") or []
        t7 = _find_template_table(doc, "Onsite Per man day") if cr_rates else None
        if t7 is not None:
            cr_curr = next((cr.get("currency") for cr in cr_rates if cr.get("currency")), None) or rep_curr
            header_tr = t7._tbl.find(qn("w:tr"))
            if header_tr is not None:
                for t_el in header_tr.iter(qn("w:t")):
                    if t_el.text and "(MYR)" in t_el.text:
                        t_el.text = t_el.text.replace("(MYR)", f"({cr_curr})")
            _fill_table_from_template_row(t7, [
                [cr.get("role") or "Consultant",
                 f"{format_rate(float(cr.get('rate_per_day') or 0.0), cr.get('currency') or rep_curr)} / Day",
                 "—"]
                for cr in cr_rates
            ])

        # Payment Milestones Table under 'Payment Terms'
        milestones = tc_c.get("payment_milestones") or []
        p_pay = find_p("Payment Terms")
        if p_pay:
            curr_p = p_pay
            if milestones:
                tbl = doc.add_table(rows=0, cols=3)
                tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
                _set_table_borders(tbl)
                curr_p._element.addnext(tbl._element)
                _set_table_column_widths(tbl, [3.5, 1.5, 2.0])
                _add_styled_row(
                    tbl,
                    ["Implementation Milestone / Deliverable", "Fee %", f"Amount ({rep_curr})"],
                    is_header=True,
                    aligns=[WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT],
                )
                for m in milestones:
                    pct = float(m.get("percentage") or 0.0)
                    amt = total_services * (pct / 100.0)
                    _add_styled_row(
                        tbl,
                        [m.get("milestone") or "Milestone", f"{pct:g}%", format_money(amt, rep_curr)],
                        aligns=[WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT],
                    )
            pay_text = tc_c.get("payment_terms_text")
            if pay_text:
                insert_after(p_pay, pay_text, font_size=9.5, color_rgb=RGBColor(56, 56, 92))

        # Proposal Validity & Terms of Proposal
        p_prop = find_p("Terms of Proposal")
        if p_prop:
            curr_p = p_prop
            try:
                val_days = int(tc_c.get("proposal_validity_days") or 0)
            except (TypeError, ValueError):
                val_days = 0
            if val_days > 0:  # a validity that was never entered is left out rather than printed as 0 days
                curr_p = insert_after(
                    curr_p,
                    f"Proposal Validity: This commercial proposal and associated software licensing terms are valid for {val_days} calendar days from the date of issuance.",
                    bold=True,
                    font_size=9.5,
                    color_rgb=RGBColor(143, 58, 18),
                )
            terms_txt = tc_c.get("terms_of_proposal")
            if terms_txt:
                insert_after(curr_p, terms_txt, font_size=9.5, color_rgb=RGBColor(56, 56, 92))

    # 5. Fitment Document (Annexure 1)
    fit_c = sections.get("fitment_document")
    p_fit = find_p("Annexure 1 – Product Fitment Document")
    if p_fit:
        curr_p = p_fit
        if fit_c and isinstance(fit_c, dict):
            fit_text = fit_c.get("fitment_text")
            if fit_text:
                curr_p = insert_after(curr_p, fit_text, font_size=9.5, color_rgb=RGBColor(56, 56, 92))

            reqs = fit_c.get("customer_requirements")
            if reqs:
                curr_p = insert_after(curr_p, "Customer Specific Requirements Evaluation:", bold=True, font_size=10.0, color_rgb=RGBColor(44, 102, 145))
                curr_p = insert_after(curr_p, reqs, font_size=9.5, color_rgb=RGBColor(56, 56, 92))

            sol = fit_c.get("solution_fitment")
            if sol:
                curr_p = insert_after(curr_p, "Adrenalin Solution Fitment & Gap Analysis:", bold=True, font_size=10.0, color_rgb=RGBColor(44, 102, 145))
                curr_p = insert_after(curr_p, sol, font_size=9.5, color_rgb=RGBColor(56, 56, 92))

            rem = fit_c.get("remarks")
            if rem:
                curr_p = insert_after(curr_p, "Fitment Remarks & Technical Assumptions:", bold=True, font_size=10.0, color_rgb=RGBColor(44, 102, 145))
                curr_p = insert_after(curr_p, rem, font_size=9.5, color_rgb=RGBColor(56, 56, 92))
        elif isinstance(fit_c, str) and fit_c.strip():
            curr_p = insert_after(curr_p, fit_c.strip(), font_size=9.5, color_rgb=RGBColor(56, 56, 92))

        # Insert Attachments table if attachments exist
        if attachments:
            curr_p = insert_after(curr_p, "Attached RFP Compliance & Technical Fitment Documentation:", bold=True, font_size=10.0, color_rgb=RGBColor(44, 102, 145))
            att_tbl = doc.add_table(rows=0, cols=4)
            att_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            _set_table_borders(att_tbl)
            curr_p._element.addnext(att_tbl._element)
            _add_styled_row(
                att_tbl,
                ["#", "Attachment Document Name", "File Size (KB)", "Format / Status"],
                is_header=True,
                aligns=[WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.CENTER],
            )
            for idx, att in enumerate(attachments, 1):
                size_kb = (att.get("file_size_bytes") or 0) / 1024.0
                _add_styled_row(
                    att_tbl,
                    [str(idx), att.get("file_name") or "Attachment", f"{size_kb:,.1f} KB", att.get("status") or "uploaded"],
                    aligns=[WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.CENTER],
                )


def _proposal_contact_lines(proposal_id: int, db: Session) -> List[str]:
    """The proposal's primary contact (else its first contact) as "Name – Role" / "email | phone"."""
    from app.models.proposals import ProposalContact

    contacts = (
        db.query(ProposalContact)
        .filter(ProposalContact.proposal_id == proposal_id)
        .order_by(ProposalContact.is_primary.desc(), ProposalContact.id)
        .limit(1)
        .all()
    )
    lines: List[str] = []
    for ct in contacts:
        lines.append(" – ".join(x for x in (ct.name, ct.role_title) if x))
        reach = " | ".join(x for x in (ct.email, ct.phone) if x)
        if reach:
            lines.append(reach)
    return lines


def _proposal_module_groups(data: Dict[str, Any], db: Session) -> List[Dict[str, Any]]:
    """Proposed modules from the priced line items: product family (Talent Bundle), product (Module)
    and the features each pack or feature line covers (Sub Module), with the line's licensed volume."""
    from app.models.catalogue import Feature, PackItem

    groups: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for cg in data.get("countries_grouped") or []:
        for prod in cg.get("products") or []:
            for item in prod.get("line_items") or []:
                if item.get("pack_version_id"):
                    features = (
                        db.query(Feature)
                        .join(PackItem, PackItem.feature_id == Feature.id)
                        .filter(PackItem.pack_version_id == item["pack_version_id"])
                        .order_by(Feature.id)
                        .all()
                    )
                elif item.get("feature_id"):
                    f = db.get(Feature, item["feature_id"])
                    features = [f] if f else []
                else:
                    features = []
                for f in features:
                    product = f.product
                    family = product.product_family if product else None
                    key = (family.name if family else "", product.name if product else "")
                    g = groups.setdefault(key, {"cells": [key[0], key[1], ""], "details": [], "volumes": []})
                    if f.name not in g["details"]:
                        g["details"].append(f.name)
                qty = float(item.get("average_monthly_volume") or 0)
                if features and qty > 0:
                    product = features[0].product
                    family = product.product_family if product else None
                    g = groups[(family.name if family else "", product.name if product else "")]
                    vol = f"{qty:,.0f} {item.get('uom_name') or ''}".strip()
                    if vol not in g["volumes"]:
                        g["volumes"].append(vol)
    result = []
    for g in groups.values():
        g["cells"][2] = "\n".join(g.pop("volumes"))
        result.append(g)
    return result


def generate_proposal_docx(
    proposal_id: int,
    db: Session,
    _preloaded_data: Optional[Dict[str, Any]] = None,
) -> io.BytesIO:
    """Generate the complete customized Adrenalin proposal document (.docx)."""
    data = _preloaded_data or extract_proposal_export_data(proposal_id=proposal_id, db=db)
    template_path = get_template_path()
    doc = docx.Document(template_path)

    customer_name = data["customer_name"]

    # 0. Fonts exactly as the template declares them (stable layout in Word and in the PDF).
    _apply_template_font_substitutes(doc)

    # 1. Personalize customer placeholder throughout paragraphs, tables, nested tables, and headers/footers
    if customer_name and customer_name.strip():
        # "XXX’S Objectives" in the template is a possessive: "<Customer>’s", not "<Customer>’S".
        _replace_placeholder_everywhere(doc, "XXX’S", f"{customer_name.strip()}’s")
        _replace_placeholder_everywhere(doc, "XXX", customer_name.strip())
        # Cover page: "Submitted to <Company_Name>" (in a text box; the placeholder is split over runs).
        _replace_placeholder_everywhere(doc, "<Company_Name>", customer_name.strip())
        _grow_text_box_to_fit(doc, "Submitted to ")

    # The footer's "Document Title" placeholder is left empty (no reference line in the page footer);
    # the proposal reference stays in the document's Title property.
    doc_title = f"Proposal {data['proposal_code']}"
    _replace_placeholder_everywhere(doc, "Document Title", "")
    doc.core_properties.title = f"{doc_title} – {customer_name}" if customer_name else doc_title

    # 2. Populate Proposal Summary Table (Table 1) if present
    if len(doc.tables) > 1:
        scope_table = doc.tables[1]
        for row in scope_table.rows:
            label = row.cells[0].text.strip()
            if "Company Name" in label:
                row.cells[1].text = customer_name
            elif "Deployment Model" in label:
                row.cells[1].text = ", ".join(data["deployments"]) or "—"
            elif "Territory" in label:
                row.cells[1].text = ", ".join(data["countries"]) or "—"
            elif "Number of Active Employee Record Licenses" in label:
                row.cells[1].text = f"{data['total_headcount']:,}" if data["total_headcount"] > 0 else "Per Schedule"

    # 2b. Company/licence box: template header colour, and the proposal's contacts in its contact row.
    company_box = _find_template_table(doc, TEMPLATE_COMPANY_TABLE_HEADER)
    if company_box is not None:
        _restyle_table_header(company_box)
        contact_lines = _proposal_contact_lines(proposal_id, db)
        if contact_lines:
            for tr in company_box._tbl.findall(qn("w:tr")):
                tcs = tr.findall(qn("w:tc"))
                label = "".join(t.text or "" for t in tcs[0].iter(qn("w:t"))) if tcs else ""
                if len(tcs) > 1 and TEMPLATE_CONTACT_ROW_LABEL.lower() in label.lower():
                    _set_cell_text_keep_format(tcs[1], "\n".join(contact_lines))
                    break

    # 2c. Proposed Modules table: the proposal's product families, products and their features.
    module_table = _find_template_table(doc, TEMPLATE_STYLE_TABLE_HEADER)
    if module_table is not None:
        module_groups = _proposal_module_groups(data, db)
        if module_groups:
            # Columns: Talent Bundle | Module | Sub Module | Professional Users | Self Service Users
            _fill_grouped_table(module_table, module_groups, merged_cols=(0, 1, 3), detail_col=2)

    # 3. Locate Commercials insertion point (just before 'T&C for above Commercials')
    target_p = None
    for p in doc.paragraphs:
        if p.text.strip().startswith("T&C for above Commercials"):
            target_p = p
            break
    if not target_p:
        target_p = doc.paragraphs[-1]

    # Commercial headings and text copy the template's own sub-heading and body paragraphs.
    body_exemplar = _find_exemplar_paragraph(doc, TEMPLATE_BODY_EXEMPLAR)
    heading_exemplar = _find_exemplar_paragraph(doc, TEMPLATE_SUBHEADING_EXEMPLAR)
    heading_size = _template_heading_size(doc)

    def insert_p(
        text: str = "",
        bold: bool = False,
        space_before: int = 3,
        space_after: int = 4,
        font_size: float = 9.5,
        color_rgb: Optional[RGBColor] = None,
    ) -> Any:
        is_heading = bold and font_size >= 10.0
        exemplar = heading_exemplar if is_heading else body_exemplar
        anchor = target_p._element.getprevious()
        if text and exemplar is not None and anchor is not None:
            new_el = _clone_paragraph_after(anchor, exemplar, text)
            if not is_heading and bold:  # an emphasised note keeps its emphasis
                _emphasise_paragraph(new_el, target_p._parent, bold=True, color_rgb=color_rgb)
            elif is_heading:
                _set_paragraph_size(new_el, target_p._parent, heading_size)
            return docx.text.paragraph.Paragraph(new_el, target_p._parent)
        p = target_p.insert_paragraph_before("")
        p.paragraph_format.space_before = Pt(space_before)
        p.paragraph_format.space_after = Pt(space_after)
        if text:
            r = p.add_run(text)
            r.font.name = "Calibri"
            r.font.bold = bold
            r.font.size = Pt(font_size)
            if color_rgb:
                r.font.color.rgb = color_rgb
        return p

    def insert_table(cols: int, col_widths: List[float]) -> Any:
        tbl = doc.add_table(rows=0, cols=cols)
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        _set_table_borders(tbl)
        target_p._element.addprevious(tbl._element)
        _set_table_column_widths(tbl, col_widths)
        return tbl

    rep_curr = data["reporting_currency"]
    term_m = data["contract_term_months"]
    term_y = data["contract_term_years"]

    # -------------------------------------------------------------------------
    # A. Proposal Commercial Overview Table
    # -------------------------------------------------------------------------
    insert_p(
        "Commercial Proposal Overview & Contract Parameters",
        bold=True, space_before=6, space_after=4, font_size=12.5, color_rgb=RGBColor(44, 102, 145),
    )

    info_tbl = insert_table(cols=4, col_widths=[1.6, 2.0, 1.6, 2.0])
    _add_styled_row(info_tbl, ["Parameter", "Value", "Parameter", "Value"], is_header=True)
    _add_styled_row(info_tbl, ["Customer Name", customer_name, "Proposal Reference", data["proposal_code"]])
    _add_styled_row(info_tbl, ["Proposal Date", data["proposal_date"], "Reporting Currency", rep_curr])
    _add_styled_row(info_tbl, ["Countries Covered", ", ".join(data["countries"]), "Customer Tier", data["customer_tier"]])
    _add_styled_row(info_tbl, ["Deployment Model", ", ".join(data["deployments"]), "Contract Duration", data["contract_duration_display"]])
    _add_styled_row(info_tbl, ["Pricing Model(s)", ", ".join(data["pricing_models"]), "Licensed Employees", f"{data['total_headcount']:,}"])

    insert_p(space_after=6)

    # -------------------------------------------------------------------------
    # B. Per-Country & Per-Model Commercial Breakdown
    # -------------------------------------------------------------------------
    is_multi_country = len(data["countries_grouped"]) > 1

    for country_grp in data["countries_grouped"]:
        c_name = country_grp["country_name"]
        n_curr = country_grp["native_currency"]

        if is_multi_country:
            insert_p(
                f"Country Scope: {c_name} ({n_curr})",
                bold=True, space_before=6, space_after=3, font_size=11.5, color_rgb=RGBColor(44, 102, 145),
            )

        for prod in country_grp["products"]:
            p_items = prod["line_items"]
            if not p_items:
                continue

            # Split items by model type for clean rendering
            model_a_items = [i for i in p_items if i.get("unit_rate_basis") != "one_time" and float(i.get("platform_fee") or 0) > 0]
            model_b_items = [i for i in p_items if i.get("unit_rate_basis") == "one_time"]
            model_c_items = [i for i in p_items if i.get("unit_rate_basis") != "one_time" and float(i.get("platform_fee") or 0) == 0]

            # Model A: Platform + Subscription
            if model_a_items:
                insert_p(
                    f"Platform + Subscription — {prod['product_name']} ({n_curr})",
                    bold=True, space_before=4, space_after=3, font_size=10.5, color_rgb=RGBColor(56, 56, 92),
                )
                aligns_a = [
                    WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.RIGHT,
                    WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT
                ]
                tbl_a = insert_table(cols=7, col_widths=[1.02, 0.77, 0.82, 0.86, 0.66, 0.97, 1.18])
                _add_styled_row(
                    tbl_a,
                    ["Package / Feature", "UOM", "Employees", "Annual Platform", "Sub Rate/Mo", "Platform (Term)", "Subscription (Term)"],
                    is_header=True, aligns=aligns_a,
                )
                for item in model_a_items:
                    _add_styled_row(
                        tbl_a,
                        [
                            item.get("target_name") or "Module",
                            item.get("uom_name") or "Users",
                            f"{float(item.get('average_monthly_volume') or 0):,.0f}",
                            format_money(item.get("platform_fee"), n_curr),
                            format_rate(item.get("rate_per_unit"), n_curr),
                            format_money(item.get("contract_platform_fee"), n_curr),
                            format_money(item.get("contract_consumption_fee"), n_curr),
                        ],
                        aligns=aligns_a,
                    )
                _add_styled_row(
                    tbl_a,
                    [
                        f"Net Subscription Total ({n_curr})", "—", "—", "—", "—", "—",
                        format_money(prod["contract_sub_total"], n_curr),
                    ],
                    is_total=True, aligns=aligns_a,
                )
                insert_p(space_after=5)

            # Model B: License + AMC
            if model_b_items:
                insert_p(
                    f"License Fee + AMC — {prod['product_name']} ({n_curr})",
                    bold=True, space_before=4, space_after=3, font_size=10.5, color_rgb=RGBColor(56, 56, 92),
                )
                aligns_b = [
                    WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT,
                    WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT
                ]
                tbl_b = insert_table(cols=7, col_widths=[1.1, 0.5, 0.9, 1.0, 0.7, 0.95, 1.1])
                _add_styled_row(
                    tbl_b,
                    ["License Module", "Qty", "License Rate", "Total License Fee", "AMC %", "Annual AMC", f"Total AMC ({term_m} Mo)"],
                    is_header=True, aligns=aligns_b,
                )
                for item in model_b_items:
                    qty = float(item.get("average_monthly_volume") or 0.0)
                    rate = float(item.get("rate_per_unit") or 0.0)
                    lic_fee = qty * rate
                    amc_pct = float(item.get("amc_percentage") or 0.0)
                    ann_amc = float(item.get("annual_consumption_fee") or (lic_fee * amc_pct / 100.0))
                    con_amc = float(item.get("contract_consumption_fee") or 0.0)
                    _add_styled_row(
                        tbl_b,
                        [
                            item.get("target_name") or "License",
                            f"{qty:,.0f}",
                            format_rate(rate, n_curr),
                            format_money(lic_fee, n_curr),
                            f"{amc_pct:g}%",
                            format_money(ann_amc, n_curr),
                            format_money(con_amc, n_curr),
                        ],
                        aligns=aligns_b,
                    )
                _add_styled_row(
                    tbl_b,
                    [f"Net License + AMC Total ({n_curr})", "—", "—", "—", "—", "—", format_money(prod["contract_sub_total"], n_curr)],
                    is_total=True, aligns=aligns_b,
                )
                insert_p(space_after=5)

            # Model C: PEPM
            if model_c_items:
                insert_p(
                    f"Per Employee Per Month (PEPM) — {prod['product_name']} ({n_curr})",
                    bold=True, space_before=4, space_after=3, font_size=10.5, color_rgb=RGBColor(56, 56, 92),
                )
                aligns_c = [
                    WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.RIGHT,
                    WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.RIGHT
                ]
                tbl_c = insert_table(cols=6, col_widths=[1.6, 0.9, 0.8, 0.95, 0.8, 1.3])
                _add_styled_row(
                    tbl_c,
                    ["Subscription Scope", "UOM", "Employees", "PEPM Rate", "Duration", f"Total PEPM ({term_m} Mo)"],
                    is_header=True, aligns=aligns_c,
                )
                for item in model_c_items:
                    _add_styled_row(
                        tbl_c,
                        [
                            item.get("target_name") or "PEPM Module",
                            item.get("uom_name") or "Employees",
                            f"{float(item.get('average_monthly_volume') or 0):,.0f}",
                            format_rate(item.get("rate_per_unit"), n_curr),
                            f"{term_m} Months",
                            format_money(item.get("contract_consumption_fee"), n_curr),
                        ],
                        aligns=aligns_c,
                    )
                _add_styled_row(
                    tbl_c,
                    [f"Net PEPM Subscription ({n_curr})", "—", "—", "—", "—", format_money(prod["contract_sub_total"], n_curr)],
                    is_total=True, aligns=aligns_c,
                )
                insert_p(space_after=5)

    # -------------------------------------------------------------------------
    # C. Professional Services Table
    # -------------------------------------------------------------------------
    if data["all_service_lines"]:
        insert_p(
            "Professional Services & Implementation Breakdown",
            bold=True, space_before=6, space_after=3, font_size=11.0, color_rgb=RGBColor(44, 102, 145),
        )
        srv_aligns = [WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT]
        srv_tbl = insert_table(cols=4, col_widths=[3.2, 1.1, 1.5, 1.6])
        _add_styled_row(srv_tbl, ["Service Description / Role", "Man-Days", "Hourly / Daily Rate", "Total Service Amount"], is_header=True, aligns=srv_aligns)

        for srv in data["all_service_lines"]:
            curr = srv.get("currency_code") or rep_curr
            day_rate = float(srv.get("day_rate") or 0.0)
            hourly_rate = day_rate / 8.0
            _add_styled_row(
                srv_tbl,
                [
                    srv.get("role_name") or "Implementation Consultant",
                    f"{float(srv.get('man_days') or 0):g} Days",
                    f"{format_rate(hourly_rate, curr)}/hr ({format_rate(day_rate, curr)}/day)",
                    format_money(srv.get("service_line_total"), curr),
                ],
                aligns=srv_aligns,
            )

        _add_styled_row(
            srv_tbl,
            [f"Total Net Professional Services ({rep_curr})", "—", "—", format_money(data["total_services"], rep_curr)],
            is_total=True, aligns=srv_aligns,
        )
        insert_p(space_after=6)

    # -------------------------------------------------------------------------
    # D. Discounts Schedule (Line-Item, Overall Subscription, Overall Service)
    # -------------------------------------------------------------------------
    has_any_discount = any(
        p["total_prod_disc_native"] > 0 for p in data["products_commercials"]
    )
    if has_any_discount:
        insert_p(
            "Approved Commercial Discounts Schedule",
            bold=True, space_before=6, space_after=3, font_size=11.0, color_rgb=RGBColor(44, 102, 145),
        )
        disc_aligns = [WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.RIGHT]
        disc_tbl = insert_table(cols=4, col_widths=[2.8, 1.6, 1.2, 1.8])
        _add_styled_row(disc_tbl, ["Discount Component", "Country / Product", "Discount %", "Discount Amount"], is_header=True, aligns=disc_aligns)

        for p in data["products_commercials"]:
            n_curr = p["native_currency"]
            country_product_lbl = (
                f"{p['product_name']} ({p['country_iso']})"
                if p.get("country_iso")
                else f"{p['product_name']} ({n_curr})"
            )
            line_country_lbl = (
                f"{p['country_name']} ({n_curr})"
                if p.get("country_name") and p["country_name"] != "All Regions"
                else country_product_lbl
            )
            for item in p["line_items"]:
                if float(item.get("item_discount_pct") or 0) > 0:
                    _add_styled_row(
                        disc_tbl,
                        [
                            f"Line Discount: {item.get('target_name')}",
                            line_country_lbl,
                            f"{float(item.get('item_discount_pct')):g}%",
                            format_money(item.get("contract_discount_amount"), n_curr),
                        ],
                        aligns=disc_aligns,
                    )
            if p["sub_discount_pct"] > 0:
                _add_styled_row(
                    disc_tbl,
                    [
                        "Overall Subscription Discount",
                        country_product_lbl,
                        f"{p['sub_discount_pct']:g}%",
                        format_money(p["sub_discount_amt"], n_curr),
                    ],
                    aligns=disc_aligns,
                )
            if p["serv_discount_pct"] > 0:
                _add_styled_row(
                    disc_tbl,
                    [
                        "Overall Professional Services Discount",
                        country_product_lbl,
                        f"{p['serv_discount_pct']:g}%",
                        format_money(p["serv_discount_amt"], n_curr),
                    ],
                    aligns=disc_aligns,
                )

        insert_p(space_after=6)

    # -------------------------------------------------------------------------
    # D2. Commercial Calculation Details (Formula-by-Formula Snapshot Trace)
    # -------------------------------------------------------------------------
    calc_details = data.get("calculation_details") or []
    if calc_details:
        insert_p(
            "Commercial Calculation Details",
            bold=True, space_before=6, space_after=3, font_size=12.5, color_rgb=RGBColor(44, 102, 145),
        )
        insert_p(
            "Step-by-step calculation breakdown from the approved pricing snapshot, showing unit rates, "
            "contract duration, applicable discounts, and currency conversions prior to final rounding.",
            space_after=5, font_size=9.0, color_rgb=RGBColor(86, 86, 116),
        )

        calc_aligns = [WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.RIGHT]
        for detail in calc_details:
            n_curr = detail["native_currency"]
            c_label = (
                f"{detail['country_name']} ({n_curr})"
                if detail.get("country_name") and detail["country_name"] != "All Regions"
                else f"Region / Currency: {n_curr}"
            )
            insert_p(
                f"{detail['product_name']} — {detail['pricing_model']} ({c_label})",
                bold=True, space_before=4, space_after=2, font_size=10.5, color_rgb=RGBColor(56, 56, 92),
            )
            meta_parts = [
                f"Pricing Model: {detail['pricing_model']}",
                f"Country & Currency: {c_label}",
                f"Contract Duration: {detail['contract_duration_display']}",
            ]
            if detail.get("fx_applied"):
                meta_parts.append(
                    f"FX Rate ({n_curr} → {detail['reporting_currency']}): {detail['fx_rate_display']}"
                )
            else:
                meta_parts.append(f"Reporting Currency: {detail['reporting_currency']} (No FX Conversion)")

            insert_p(
                "  |  ".join(meta_parts),
                space_after=3, font_size=8.5, color_rgb=RGBColor(86, 86, 116),
            )

            calc_tbl = insert_table(cols=3, col_widths=[2.0, 3.8, 1.6])
            _add_styled_row(
                calc_tbl,
                ["Calculation Step", "Formula & Snapshot Inputs", "Calculated Amount"],
                is_header=True,
                aligns=calc_aligns,
            )
            for step in detail["steps"]:
                _add_styled_row(
                    calc_tbl,
                    [step["label"], step["formula_docx"], step["result_docx"]],
                    is_fcv=bool(step.get("is_final")),
                    aligns=calc_aligns,
                )
            insert_p(space_after=5)

    # -------------------------------------------------------------------------
    # E. Final Commercial Summary Table
    # -------------------------------------------------------------------------
    insert_p(
        "Final Commercial Summary",
        bold=True, space_before=6, space_after=3, font_size=12.5, color_rgb=RGBColor(44, 102, 145),
    )
    insert_p(
        f"Consolidated Contract Summary in Proposal Reporting Currency ({rep_curr}). Exclusive of applicable statutory taxes.",
        space_after=5, font_size=9.0, color_rgb=RGBColor(86, 86, 116),
    )

    sum_aligns = [WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT]
    sum_tbl = insert_table(cols=4, col_widths=[3.1, 1.3, 1.4, 1.6])
    _add_styled_row(sum_tbl, ["Summary Component", "Charge Nature", "First Year", f"Contract Total ({term_m} Mo)"], is_header=True, aligns=sum_aligns)

    term_y_safe = max(term_y, 1.0)
    if data["has_license_amc"]:
        _add_styled_row(sum_tbl, ["Total License Charges", "One-Time", format_money(data["total_license_reporting"], rep_curr), format_money(data["total_license_reporting"], rep_curr)], aligns=sum_aligns)
        _add_styled_row(sum_tbl, ["Total AMC Charges", "Recurring Annual", format_money(data["total_amc_reporting"] / term_y_safe, rep_curr), format_money(data["total_amc_reporting"], rep_curr)], aligns=sum_aligns)
    if data["has_platform_subscription"]:
        _add_styled_row(sum_tbl, ["Total Platform Charges", "Annual / Term", format_money(data["total_platform_reporting"] / term_y_safe, rep_curr), format_money(data["total_platform_reporting"], rep_curr)], aligns=sum_aligns)
        _add_styled_row(sum_tbl, ["Total Subscription Charges", "Recurring Monthly", format_money(data["total_sub_recurring_reporting"] / term_y_safe, rep_curr), format_money(data["total_sub_recurring_reporting"], rep_curr)], aligns=sum_aligns)
    if data["has_pepm"]:
        _add_styled_row(sum_tbl, ["Total PEPM Subscription Charges", "Recurring Monthly", format_money(data["total_pepm_reporting"] / term_y_safe, rep_curr), format_money(data["total_pepm_reporting"], rep_curr)], aligns=sum_aligns)
    if data["all_service_lines"]:
        srv_summary_amt = data["total_services_gross_reporting"] if data["total_discounts_reporting"] > 0 else data["total_services"]
        _add_styled_row(sum_tbl, ["Total Professional Services Charges", "One-Time Delivery", format_money(srv_summary_amt, rep_curr), format_money(srv_summary_amt, rep_curr)], aligns=sum_aligns)
    if data["total_discounts_reporting"] > 0:
        _add_styled_row(sum_tbl, ["Less: Applicable Commercial Discounts", "Authorized Discount", "Shown Separately", f"−{format_money(data['total_discounts_reporting'], rep_curr)}"], aligns=sum_aligns)
    fx_adj = data.get("fx_rounding_adjustment") or 0.0
    if round(abs(fx_adj), MONEY_DECIMALS) > 0:
        adj_str = f"−{format_money(abs(fx_adj), rep_curr)}" if fx_adj < 0 else f"+{format_money(fx_adj, rep_curr)}"
        _add_styled_row(sum_tbl, ["FX Conversion Rounding Adjustment*", "Component FX Rounding", "—", adj_str], aligns=sum_aligns)

    _add_styled_row(
        sum_tbl,
        [f"FINAL CALCULATED CONTRACT VALUE (FCV) — {rep_curr}", f"{term_m} Months", format_money(data["annual_fcv"], rep_curr), format_money(data["fcv"], rep_curr)],
        is_fcv=True, aligns=sum_aligns,
    )

    if round(abs(fx_adj), MONEY_DECIMALS) > 0:
        insert_p(
            "* FX Rounding Adjustment reconciles independently rounded gross/discount display lines with the authoritative Contract FCV calculated from consolidated net FX conversion.",
            space_before=3, space_after=3, font_size=8.5, color_rgb=RGBColor(86, 86, 116),
        )
    else:
        insert_p(space_after=4)

    if is_multi_country:
        insert_p("Consolidated Currency Conversion Note:", bold=True, space_before=3, space_after=2, font_size=9.5, color_rgb=RGBColor(44, 102, 145))
        for cg in data["countries_grouped"]:
            n_curr = cg["native_currency"]
            fx_note = f" → {format_money(cg['contract_reporting_total'], rep_curr)} {rep_curr} (@ FX {_format_fx_rate(cg['fx_multiplier'])})" if n_curr != rep_curr else ""
            insert_p(
                f"• {cg['country_name']}: {format_money(cg['contract_native_total'], n_curr)} {n_curr}{fx_note}",
                space_before=1, space_after=1, font_size=9.0, color_rgb=RGBColor(86, 86, 116),
            )
        insert_p(space_after=4)

    insert_p(
        "Note: All commercials indicated above are strictly exclusive of Government Taxes / VAT / GST.",
        bold=True, space_before=4, space_after=10, font_size=9.5, color_rgb=RGBColor(143, 58, 18),
    )

    # Populate Proposal Content narrative, structured tables, and attachments
    _populate_proposal_content_sections(doc=doc, data=data, proposal_id=proposal_id, db=db)

    # Last: page-flow rules for the finished document (template and dynamic content alike).
    _tidy_document_layout(doc)

    output_stream = io.BytesIO()
    doc.save(output_stream)
    output_stream.seek(0)
    return output_stream


# ---------------------------------------------------------------------------
# PDF Document (.pdf) Generation
# ---------------------------------------------------------------------------

def _wrap_pdf_lines(fitz_mod, text: str, max_width: float, fontsize: float = 8.0) -> List[str]:
    """Wrap text into lines that fit within max_width using PyMuPDF Helvetica metrics."""
    raw = str(text or "")
    words = raw.split()
    if not words:
        return [""]
    lines: List[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if fitz_mod.get_text_length(candidate, fontname="helv", fontsize=fontsize) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def generate_proposal_pdf(
    proposal_id: int,
    db: Session,
    _preloaded_data: Optional[Dict[str, Any]] = None,
) -> io.BytesIO:
    """Generate a high-resolution multi-page PDF report matching the exact snapshot commercial figures."""
    import pymupdf as fitz  # PyMuPDF

    data = _preloaded_data or extract_proposal_export_data(proposal_id=proposal_id, db=db)

    # Header bars use the proposal template's table header colour (built-in blue without a template).
    try:
        accent_hex = _template_table_style(docx.Document(get_template_path()))["header_fill"]
    except Exception:
        accent_hex = COLOR_PRIMARY_BLUE
    accent = tuple(int(accent_hex[i:i + 2], 16) / 255.0 for i in (0, 2, 4))

    pdf_doc = fitz.open()
    page_w = 595.276
    page_h = 841.890
    left = 40.0
    top = 36.0
    width = 515.0
    bottom_limit = 788.0

    page = pdf_doc.new_page(width=page_w, height=page_h)  # A4

    # Page 1 Header Bar
    header_rect = fitz.Rect(left, top, left + width, top + 60.0)
    page.draw_rect(header_rect, color=accent, fill=accent)
    page.insert_text(fitz.Point(left + 15, top + 25), "ADRENALIN COMMERCIAL PROPOSAL", fontsize=15, color=(1, 1, 1))
    page.insert_text(
        fitz.Point(left + 15, top + 45),
        f"Proposal Ref: {data['proposal_code']}  |  Snapshot #{data['snapshot_id']}  |  Date: {data['proposal_date']}",
        fontsize=9.0, color=(0.776, 0.812, 0.345),
    )

    y = top + 76.0

    # Overview Box
    overview_rect = fitz.Rect(left, y, left + width, y + 76.0)
    page.draw_rect(overview_rect, color=(0.835, 0.835, 0.867), fill=(0.965, 0.976, 0.988))
    page.insert_text(fitz.Point(left + 12, y + 19), f"Customer: {data['customer_name']}", fontsize=10, color=accent)
    page.insert_text(fitz.Point(left + 290, y + 19), f"Currency: {data['reporting_currency']}", fontsize=10, color=accent)
    page.insert_text(fitz.Point(left + 12, y + 39), f"Countries: {', '.join(data['countries'])}", fontsize=9, color=(0.337, 0.337, 0.455))
    page.insert_text(fitz.Point(left + 290, y + 39), f"Duration: {data['contract_duration_display']}", fontsize=9, color=(0.337, 0.337, 0.455))
    page.insert_text(fitz.Point(left + 12, y + 59), f"Tier: {data['customer_tier']}  |  Headcount: {data['total_headcount']:,}", fontsize=9, color=(0.337, 0.337, 0.455))
    page.insert_text(fitz.Point(left + 290, y + 59), f"Deployment: {', '.join(data['deployments'])}", fontsize=9, color=(0.337, 0.337, 0.455))

    y += 94.0

    def start_new_page():
        nonlocal page, y
        page = pdf_doc.new_page(width=page_w, height=page_h)
        cont_rect = fitz.Rect(left, top, left + width, top + 24.0)
        page.draw_rect(cont_rect, color=accent, fill=accent)
        page.insert_text(
            fitz.Point(left + 10, top + 16),
            f"ADRENALIN COMMERCIAL PROPOSAL (CONTINUED)  |  Ref: {data['proposal_code']}  |  Snapshot #{data['snapshot_id']}",
            fontsize=8.5, color=(1, 1, 1),
        )
        y = top + 38.0

    def ensure_space(needed_h: float) -> bool:
        if y + needed_h > bottom_limit:
            start_new_page()
            return True
        return False

    def insert_right(right_x: float, baseline_y: float, text: str, fontsize: float, color: tuple):
        txt = str(text)
        txt_w = fitz.get_text_length(txt, fontname="helv", fontsize=fontsize)
        page.insert_text(fitz.Point(right_x - txt_w, baseline_y), txt, fontsize=fontsize, color=color)

    rep_curr = data["reporting_currency"]
    term_y = max(data["contract_term_years"], 1.0)

    # -------------------------------------------------------------------------
    # Commercial Calculation Details (Appears BEFORE Final Commercial Summary)
    # -------------------------------------------------------------------------
    calc_details = data.get("calculation_details") or []
    if calc_details:
        ensure_space(80.0)
        page.insert_text(fitz.Point(left, y), "COMMERCIAL CALCULATION DETAILS", fontsize=11.5, color=accent)
        y += 13.0
        page.insert_text(
            fitz.Point(left, y),
            "Formula-by-formula commercial calculation breakdown from approved snapshot values.",
            fontsize=8.0, color=(0.337, 0.337, 0.455),
        )
        y += 12.0

        c_step_x = left + 6.0
        c_form_x = left + 150.0
        c_amt_rx = left + width - 8.0
        step_max_w = 136.0
        form_max_w = 248.0

        def draw_calc_table_header():
            nonlocal y
            hdr_rect = fitz.Rect(left, y, left + width, y + 20.0)
            page.draw_rect(hdr_rect, color=accent, fill=accent)
            page.insert_text(fitz.Point(c_step_x, y + 13.5), "Calculation Step", fontsize=8.5, color=(1, 1, 1))
            page.insert_text(fitz.Point(c_form_x, y + 13.5), "Formula & Snapshot Inputs", fontsize=8.5, color=(1, 1, 1))
            insert_right(c_amt_rx, y + 13.5, "Calculated Amount", fontsize=8.5, color=(1, 1, 1))
            y += 20.0

        for detail in calc_details:
            n_curr = detail["native_currency"]
            c_label = (
                f"{detail['country_name']} ({n_curr})"
                if detail.get("country_name") and detail["country_name"] != "All Regions"
                else f"Region ({n_curr})"
            )
            fx_note = (
                f" | FX ({n_curr}->{rep_curr}): {detail['fx_rate_display']}"
                if detail.get("fx_applied")
                else f" | Reporting: {rep_curr}"
            )
            meta_line = (
                f"Model: {detail['pricing_model']} | {c_label} | Duration: {detail['contract_duration_display']}{fx_note}"
            )

            ensure_space(72.0)
            banner_rect = fitz.Rect(left, y, left + width, y + 28.0)
            page.draw_rect(banner_rect, color=(0.835, 0.835, 0.867), fill=(0.937, 0.953, 0.973))
            page.insert_text(
                fitz.Point(left + 6, y + 12),
                f"{detail['product_name']} - {detail['pricing_model']} ({c_label})",
                fontsize=9.0, color=accent,
            )
            page.insert_text(fitz.Point(left + 6, y + 23), meta_line, fontsize=7.5, color=(0.337, 0.337, 0.455))
            y += 28.0

            draw_calc_table_header()

            for s_idx, step in enumerate(detail["steps"]):
                lbl_lines = _wrap_pdf_lines(fitz, step["label"], step_max_w, fontsize=8.0)
                form_lines = _wrap_pdf_lines(fitz, step["formula_pdf"], form_max_w, fontsize=8.0)
                line_count = max(len(lbl_lines), len(form_lines))
                row_h = max(18.0, 8.0 + line_count * 10.5)

                if ensure_space(row_h):
                    page.insert_text(
                        fitz.Point(left, y - 2),
                        f"{detail['product_name']} ({c_label}) - continued",
                        fontsize=8.5, color=accent,
                    )
                    y += 4.0
                    draw_calc_table_header()

                is_final = bool(step.get("is_final"))
                row_fill = (0.910, 0.925, 0.737) if is_final else ((0.965, 0.976, 0.988) if s_idx % 2 == 1 else (1, 1, 1))
                row_border = (0.776, 0.812, 0.345) if is_final else (0.835, 0.835, 0.867)
                row_rect = fitz.Rect(left, y, left + width, y + row_h)
                page.draw_rect(row_rect, color=row_border, fill=row_fill)

                lbl_color = accent if is_final else (0.220, 0.220, 0.361)
                amt_color = accent if is_final else (0.220, 0.220, 0.361)

                for li, l_txt in enumerate(lbl_lines):
                    page.insert_text(fitz.Point(c_step_x, y + 12.0 + li * 10.5), l_txt, fontsize=8.0, color=lbl_color)
                for fi, f_txt in enumerate(form_lines):
                    page.insert_text(fitz.Point(c_form_x, y + 12.0 + fi * 10.5), f_txt, fontsize=7.8, color=(0.337, 0.337, 0.455))
                insert_right(c_amt_rx, y + 12.0, step["result_pdf"], fontsize=8.2 if is_final else 8.0, color=amt_color)
                y += row_h

            y += 12.0

    # -------------------------------------------------------------------------
    # Final Commercial Summary Table
    # -------------------------------------------------------------------------
    x_comp = left + 8.0
    x_basis = left + 205.0
    r_yr1 = left + 392.0
    r_fcv = left + width - 10.0

    rows_data = []
    if data["has_license_amc"]:
        rows_data.append(("Total License Charges", "One-Time", format_money_pdf(data["total_license_reporting"], rep_curr), format_money_pdf(data["total_license_reporting"], rep_curr)))
        rows_data.append(("Total AMC Charges", "Annual", format_money_pdf(data["total_amc_reporting"] / term_y, rep_curr), format_money_pdf(data["total_amc_reporting"], rep_curr)))
    if data["has_platform_subscription"]:
        rows_data.append(("Total Platform Charges", "Annual / Term", format_money_pdf(data["total_platform_reporting"] / term_y, rep_curr), format_money_pdf(data["total_platform_reporting"], rep_curr)))
        rows_data.append(("Total Subscription Charges", "Monthly", format_money_pdf(data["total_sub_recurring_reporting"] / term_y, rep_curr), format_money_pdf(data["total_sub_recurring_reporting"], rep_curr)))
    if data["has_pepm"]:
        rows_data.append(("Total PEPM Charges", "Monthly Usage", format_money_pdf(data["total_pepm_reporting"] / term_y, rep_curr), format_money_pdf(data["total_pepm_reporting"], rep_curr)))
    if data["all_service_lines"]:
        srv_summary_amt = data["total_services_gross_reporting"] if data["total_discounts_reporting"] > 0 else data["total_services"]
        rows_data.append(("Total Professional Services", "One-Time", format_money_pdf(srv_summary_amt, rep_curr), format_money_pdf(srv_summary_amt, rep_curr)))
    if data["total_discounts_reporting"] > 0:
        rows_data.append(("Less: Applicable Discounts", "Authorized", "See Schedule", f"-{format_money_pdf(data['total_discounts_reporting'], rep_curr)}"))
    fx_adj = data.get("fx_rounding_adjustment") or 0.0
    if abs(fx_adj) >= 0.01:
        rows_data.append(("FX Rounding Adjustment*", "FX Rounding", "-", format_money_pdf(fx_adj, rep_curr)))

    def draw_summary_header():
        nonlocal y
        tbl_header = fitz.Rect(left, y, left + width, y + 22.0)
        page.draw_rect(tbl_header, color=accent, fill=accent)
        page.insert_text(fitz.Point(x_comp, y + 15), "Commercial Component", fontsize=9, color=(1, 1, 1))
        page.insert_text(fitz.Point(x_basis, y + 15), "Billing Basis", fontsize=9, color=(1, 1, 1))
        insert_right(r_yr1, y + 15, "First Year", fontsize=9, color=(1, 1, 1))
        insert_right(r_fcv, y + 15, "Contract Total (FCV)", fontsize=9, color=(1, 1, 1))
        y += 22.0

    ensure_space(64.0)
    page.insert_text(fitz.Point(left, y), "FINAL COMMERCIAL SUMMARY", fontsize=11.5, color=accent)
    y += 12.0
    draw_summary_header()

    for idx, (comp, basis, yr1, fcv) in enumerate(rows_data):
        if ensure_space(20.0):
            draw_summary_header()
        fill_color = (0.937, 0.953, 0.973) if idx % 2 == 1 else (1, 1, 1)
        row_rect = fitz.Rect(left, y, left + width, y + 20.0)
        page.draw_rect(row_rect, color=(0.835, 0.835, 0.867), fill=fill_color)
        page.insert_text(fitz.Point(x_comp, y + 14), comp[:40], fontsize=8.5, color=(0.220, 0.220, 0.361))
        page.insert_text(fitz.Point(x_basis, y + 14), basis, fontsize=8.5, color=(0.337, 0.337, 0.455))
        insert_right(r_yr1, y + 14, yr1, fontsize=8.5, color=(0.220, 0.220, 0.361))
        insert_right(r_fcv, y + 14, fcv, fontsize=8.5, color=(0.220, 0.220, 0.361))
        y += 20.0

    # FCV Row
    if ensure_space(28.0):
        draw_summary_header()
    total_rect = fitz.Rect(left, y, left + width, y + 26.0)
    page.draw_rect(total_rect, color=(0.776, 0.812, 0.345), fill=(0.910, 0.925, 0.737))
    page.insert_text(fitz.Point(x_comp, y + 17), f"FINAL CONTRACT VALUE (FCV) - {rep_curr}", fontsize=9.5, color=accent)
    page.insert_text(fitz.Point(x_basis, y + 17), f"{data['contract_term_months']} Months", fontsize=9, color=(0.337, 0.337, 0.455))
    insert_right(r_yr1, y + 17, format_money_pdf(data["annual_fcv"], rep_curr), fontsize=9.5, color=accent)
    insert_right(r_fcv, y + 17, format_money_pdf(data["fcv"], rep_curr), fontsize=10, color=accent)
    y += 26.0

    if abs(fx_adj) >= 0.01:
        ensure_space(34.0)
        y += 14.0
        page.insert_text(
            fitz.Point(left, y),
            "* FX Rounding Adjustment reconciles independently rounded display lines with authoritative Contract FCV.",
            fontsize=7.5, color=(0.337, 0.337, 0.455),
        )
        y += 20.0
    else:
        y += 22.0

    # Multi-Country Breakdown
    if len(data["countries_grouped"]) > 1:
        ensure_space(28.0)
        page.insert_text(fitz.Point(left, y), "MULTI-COUNTRY REGIONAL BREAKDOWN", fontsize=10, color=accent)
        y += 14.0
        for cg in data["countries_grouped"]:
            ensure_space(15.0)
            n_curr = cg["native_currency"]
            fx_str = f"  |  Converted: {format_money_pdf(cg['contract_reporting_total'], rep_curr)} (@ FX {_format_fx_rate(cg['fx_multiplier'])})" if n_curr != rep_curr else ""
            page.insert_text(
                fitz.Point(left + 10, y),
                f"- {cg['country_name']} ({n_curr}): {format_money_pdf(cg['contract_native_total'], n_curr)}{fx_str}",
                fontsize=8.5, color=(0.337, 0.337, 0.455),
            )
            y += 13.0
        y += 8.0

    # Line items breakdown summary on PDF
    if data["all_line_items"] or data["all_service_lines"]:
        ensure_space(28.0)
        page.insert_text(fitz.Point(left, y), "ITEMIZED COMMERCIAL SCHEDULE", fontsize=10.5, color=accent)
        y += 14.0
        for p in data["products_commercials"]:
            n_curr = p["native_currency"]
            for item in p["line_items"]:
                desc = f"- {item.get('target_name')} ({p['country_name']}): Qty {float(item.get('average_monthly_volume') or 0):,.0f} | Contract Gross: {format_money_pdf(item.get('contract_subscription_before_discount') or item.get('contract_subscription_after_discount'), n_curr)}"
                for d_line in _wrap_pdf_lines(fitz, desc, width - 16.0, fontsize=8.5):
                    ensure_space(13.0)
                    page.insert_text(fitz.Point(left + 10, y), d_line, fontsize=8.5, color=(0.220, 0.220, 0.361))
                    y += 13.0
        for srv in data["all_service_lines"]:
            curr = srv.get("currency_code") or rep_curr
            desc = f"- Service - {srv.get('role_name')}: {float(srv.get('man_days') or 0):g} Days @ {format_money_pdf(srv.get('day_rate'), curr)}/day = {format_money_pdf(srv.get('service_line_total'), curr)}"
            for d_line in _wrap_pdf_lines(fitz, desc, width - 16.0, fontsize=8.5):
                ensure_space(13.0)
                page.insert_text(fitz.Point(left + 10, y), d_line, fontsize=8.5, color=(0.220, 0.220, 0.361))
                y += 13.0
        y += 10.0

    # Contractual Footer Sections Notice
    ensure_space(54.0)
    page.insert_text(fitz.Point(left, y), "T&C for above Commercials, Payment Terms & Terms of Proposal", fontsize=9.5, color=accent)
    y += 13.0
    notes = [
        "1. The above commercials are strictly exclusive of Government Taxes / VAT / GST.",
        f"2. Commercials assume a committed minimum subscription lock-in matching the {data['contract_term_months']}-month duration.",
        "3. Standard Payment Terms, Change Request Rates, and Terms of Proposal apply as detailed in the full Word Proposal.",
    ]
    for n in notes:
        ensure_space(13.0)
        page.insert_text(fitz.Point(left + 8, y), n, fontsize=8, color=(0.337, 0.337, 0.455))
        y += 12.0

    total_pages = len(pdf_doc)
    for page_idx in range(total_pages):
        p_obj = pdf_doc[page_idx]
        p_obj.insert_text(
            fitz.Point(left, 814.0),
            f"Adrenalin Deal Desk Commercial Calculator  |  Authoritative Snapshot #{data['snapshot_id']}  |  Page {page_idx + 1} of {total_pages}",
            fontsize=7.5, color=(0.455, 0.455, 0.553),
        )

    output_stream = io.BytesIO()
    pdf_doc.save(output_stream)
    pdf_doc.close()
    output_stream.seek(0)
    return output_stream
