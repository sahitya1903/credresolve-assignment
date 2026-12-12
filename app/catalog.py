"""Product catalog + deterministic pricing engine.

Design principle: the LLM never does arithmetic on prices. Every number a customer sees
(system price, subsidy, EMI, savings, payback) is computed here and passed to the model
as a tool result. This is the main defence against pricing hallucinations, and it means a
product/price change is a JSON edit (hot-reloaded on file change) - no prompt changes.
"""
from __future__ import annotations

import json
import math
from datetime import timedelta
from typing import Any

from . import clock
from .config import settings

_cache: dict[str, Any] = {"mtime": None, "data": None}


def catalog() -> dict:
    """Return the catalog, reloading automatically if data/catalog.json changed on disk."""
    mtime = settings.catalog_path.stat().st_mtime
    if _cache["mtime"] != mtime:
        _cache["data"] = json.loads(settings.catalog_path.read_text(encoding="utf-8"))
        _cache["mtime"] = mtime
    return _cache["data"]


def product(sku: str) -> dict | None:
    sku = (sku or "").upper().strip()
    return next((p for p in catalog()["products"] if p["sku"] == sku), None)


def tariff_for(city: str | None) -> float:
    a = catalog()["assumptions"]
    if city:
        for name, t in a["tariff_by_city"].items():
            if name.lower() == city.strip().lower():
                return t
    return a["default_tariff_inr_per_kwh"]


def inr(x: float) -> str:
    """Indian digit grouping: 195000 -> Rs 1,95,000."""
    neg = x < 0
    n = str(int(round(abs(x))))
    if len(n) > 3:
        head, tail = n[:-3], n[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        n = ",".join(parts + [tail])
    return ("-" if neg else "") + "Rs " + n


def subsidy_for(kw: float, eligible: bool = True) -> int:
    if not eligible or kw <= 0:
        return 0
    s = catalog()["subsidy"]
    amount = s["first_2kw_per_kw"] * min(kw, 2)
    if kw > 2:
        amount += s["third_kw"] * min(kw - 2, 1)
    return int(min(amount, s["cap"]))


def nearest_size(sku: str, kw: float) -> float:
    p = product(sku)
    sizes = p["sizes_kw"] if p else [3]
    return min(sizes, key=lambda s: (abs(s - kw), -s))


def recommend_size(monthly_bill_inr: float | None = None, monthly_units: float | None = None,
                   city: str | None = None, roof_sqft: float | None = None,
                   sanctioned_load_kw: float | None = None, sku: str = "ARKA-PRO") -> dict:
    a = catalog()["assumptions"]
    p = product(sku) or product("ARKA-PRO")
    tariff = tariff_for(city)
    notes: list[str] = []
    if monthly_units is None and monthly_bill_inr:
        monthly_units = monthly_bill_inr / tariff
    if not monthly_units:
        return {"error": "Need the monthly electricity bill (Rs) or monthly units to size the system."}
    per_kw = a["generation_kwh_per_kw_per_month"] * (1 + p.get("generation_boost_pct", 0) / 100)
    ideal_kw = monthly_units / per_kw
    # round to nearest kW with a slight upward bias; oversizing is penalised (surplus earns only the export rate)
    kw = max(min(p["sizes_kw"]), round(ideal_kw + 0.2))
    if roof_sqft:
        roof_max = math.floor(roof_sqft / a["shadow_free_sqft_per_kw"])
        if roof_max < kw:
            notes.append(f"Roof area {int(roof_sqft)} sq ft limits the system to about {roof_max} kW "
                         f"(needs ~{a['shadow_free_sqft_per_kw']} sq ft per kW).")
            kw = max(roof_max, 0)
    if sanctioned_load_kw and kw > sanctioned_load_kw:
        notes.append(f"Sanctioned load is {sanctioned_load_kw} kW; a {kw} kW system needs a load-enhancement "
                     "application to the DISCOM (Arka files it; small fee charged by DISCOM).")
    if kw < min(p["sizes_kw"]):
        return {"recommended_kw": 0, "notes": notes + ["Roof area too small for a viable system."],
                "monthly_units_estimated": round(monthly_units)}
    kw = nearest_size(p["sku"], kw)
    return {"recommended_kw": kw, "ideal_kw_unrounded": round(ideal_kw, 2),
            "monthly_units_estimated": round(monthly_units), "tariff_used_inr_per_kwh": tariff,
            "generation_per_kw_per_month": round(per_kw), "notes": notes}


def quote(sku: str, kw: float, battery_kwh: float | None = None, addons: list[str] | None = None,
          residential: bool = True, discount_codes: list[str] | None = None,
          referrer_phone: str | None = None, city: str | None = None,
          monthly_units: float | None = None) -> dict:
    """Full price build-up for one configuration. Returns an error dict for invalid configs."""
    p = product(sku)
    if not p:
        return {"error": f"Unknown product '{sku}'. Valid: {[x['sku'] for x in catalog()['products']]}"}
    if kw not in p["sizes_kw"]:
        return {"error": f"{p['name']} is available in {p['sizes_kw']} kW. Nearest size: {nearest_size(sku, kw)} kW."}
    lines = [{"item": f"{p['name']} {kw:g} kW ({p['panel']})", "amount": p["price_per_kw"] * kw}]
    system_price = p["price_per_kw"] * kw
    if p["type"] == "hybrid":
        options = {b["kwh"]: b for b in p["battery_options"]}
        battery_kwh = battery_kwh or min(options)
        if battery_kwh not in options:
            return {"error": f"Battery options are {sorted(options)} kWh."}
        lines.append({"item": "Hybrid inverter premium", "amount": p["hybrid_inverter_premium"]})
        lines.append({"item": f"{battery_kwh:g} kWh LFP battery", "amount": options[battery_kwh]["price"]})
        system_price += p["hybrid_inverter_premium"] + options[battery_kwh]["price"]
    elif battery_kwh:
        return {"error": "Batteries are only available with ARKA-HYBRID."}
    addon_total = 0
    for code in addons or []:
        a = next((x for x in catalog()["addons"] if x["sku"] == code.upper()), None)
        if not a:
            return {"error": f"Unknown add-on '{code}'."}
        if code.upper() == "MONITOR" and p.get("includes_monitoring"):
            continue
        amt = a["price"] * (kw if a.get("per_kw") else 1)
        addon_total += amt
        lines.append({"item": a["name"], "amount": amt})
    gross = system_price + addon_total

    # Discounts - only catalog-authorised codes, capped by policy.
    policy = catalog()["discount_policy"]
    applied, rejected, freebies, discount = [], [], [], 0.0
    for code in discount_codes or []:
        d = next((x for x in policy["agent_authorized"] if x["code"] == code.upper()), None)
        if not d:
            rejected.append({"code": code, "reason": "Not an authorised offer code."})
            continue
        if d["code"] == "REFERRAL5K" and not referrer_phone:
            rejected.append({"code": code, "reason": "Referrer's phone number required."})
            continue
        if d["type"] == "percent":
            discount += system_price * d["value"] / 100
        elif d["type"] == "flat":
            discount += d["value"]
        else:
            freebies.append(d["description"])
        applied.append(d["code"])
    cap = system_price * policy["max_total_agent_discount_pct"] / 100
    capped = discount > cap
    discount = min(discount, cap)
    subsidy = subsidy_for(kw, residential and p["subsidy_eligible"])
    net = gross - discount - subsidy

    # Savings
    a = catalog()["assumptions"]
    tariff = tariff_for(city)
    monthly_gen = kw * a["generation_kwh_per_kw_per_month"] * (1 + p.get("generation_boost_pct", 0) / 100)
    # Self-consumed units save the full tariff; surplus exported under net metering earns a low settlement rate.
    if monthly_units:
        self_used = min(monthly_gen, monthly_units)
        monthly_saving = self_used * tariff + (monthly_gen - self_used) * a.get("net_metering_export_rate_inr_per_kwh", 3.0)
    else:
        monthly_saving = monthly_gen * tariff
    payback_years = net / (monthly_saving * 12) if monthly_saving else None
    lifetime = sum(monthly_saving * 12 * (1 + a["tariff_escalation_pct_per_year"] / 100) ** y
                   for y in range(a["system_life_years"]))
    return {
        "catalog_version": catalog()["version"],
        "sku": p["sku"], "product_name": p["name"], "kw": kw, "battery_kwh": battery_kwh,
        "line_items": lines,
        "gross_price": round(gross), "discount": round(discount), "discount_codes_applied": applied,
        "discount_codes_rejected": rejected, "discount_capped_at_policy_max": capped,
        "freebies": freebies,
        "subsidy": subsidy, "subsidy_note": p.get("subsidy_note") or (
            "PM Surya Ghar subsidy, credited to your bank account 30-60 days after commissioning."
            if subsidy else "Not subsidy-eligible (non-residential)."),
        "net_price_after_subsidy": round(net),
        "upfront_before_subsidy_credit": round(gross - discount),
        "estimated_monthly_generation_units": round(monthly_gen),
        "tariff_used_inr_per_kwh": tariff,
        "customer_monthly_units_used_for_saving": round(monthly_units) if monthly_units else None,
        "estimated_monthly_saving": round(monthly_saving),
        "simple_payback_years": round(payback_years, 1) if payback_years else None,
        "estimated_25yr_savings": round(lifetime),
        "warranty": p["warranty"],
        "prices_include": a["prices_include"],
        "display": {
            "gross": inr(gross), "discount": inr(discount), "subsidy": inr(subsidy),
            "net_after_subsidy": inr(net), "monthly_saving": inr(monthly_saving),
        },
    }


def emi(principal: float, months: int, annual_rate_pct: float | None = None) -> dict:
    f = catalog()["financing"]
    rate = f["annual_interest_pct"] if annual_rate_pct is None else annual_rate_pct
    if months not in f["tenures_months"]:
        return {"error": f"Tenures available: {f['tenures_months']} months."}
    r = rate / 12 / 100
    e = principal * r * (1 + r) ** months / ((1 + r) ** months - 1) if r else principal / months
    return {"loan_amount": round(principal), "tenure_months": months, "annual_interest_pct": rate,
            "emi": round(e), "total_interest": round(e * months - principal),
            "processing_fee": round(principal * f["processing_fee_pct"] / 100),
            "display": {"emi": inr(e), "loan_amount": inr(principal)}}


def financing_options(upfront_price: float, monthly_saving: float | None = None) -> dict:
    f = catalog()["financing"]
    down = upfront_price * f["min_down_payment_pct"] / 100
    loan = upfront_price - down
    options = [emi(loan, m) for m in f["tenures_months"]]
    for o in options:
        if monthly_saving:
            o["emi_minus_monthly_saving"] = round(o["emi"] - monthly_saving)
    return {"partner": f["partner"], "down_payment": round(down), "loan_amount": round(loan),
            "options": options, "eligibility": f["eligibility"], "note": f["note"]}


def survey_slots(days: int = 5) -> list[dict]:
    """Available survey slots (local time). Deterministic pseudo-availability for the demo."""
    s = catalog()["site_survey"]
    out = []
    day = clock.local_now().date()
    for i in range(s["days_ahead_min"], s["days_ahead_max"] + 1):
        d = day + timedelta(days=i)
        if d.strftime("%a") not in s["working_days"]:
            continue
        for slot in s["slots_local"]:
            if (d.toordinal() + int(slot[:2])) % 4 == 0:   # every 4th slot "already taken"
                continue
            out.append({"date": d.isoformat(), "day": d.strftime("%a %d %b"), "time": slot})
        if len({o["date"] for o in out}) >= days:
            break
    return out


def numbers_in_catalog() -> set[float]:
    """All numeric facts in the catalog - used by the hallucination guard."""
    nums: set[float] = set()

    def walk(x: Any) -> None:
        if isinstance(x, bool):
            return
        if isinstance(x, (int, float)):
            nums.add(float(x))
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
        elif isinstance(x, str):
            from .guardrails import extract_numbers
            nums.update(extract_numbers(x))
    walk(catalog())
    return nums
