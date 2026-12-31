"""Lead signals, ranking score and deal math. Pure functions, no I/O."""
import re
from datetime import date
from statistics import median

NON_TARGET = re.compile(
    r"\b(COUNTY OF|CURRITUCK COUNTY|CAMDEN COUNTY|PASQUOTANK COUNTY|STATE OF|NORTH CAROLINA|"
    r"UNITED STATES|U S A|USA|TOWN OF|CITY OF|BOARD OF EDUCATION|CHURCH|MINISTR\w+|CEMETERY|"
    r"H ?O ?A|HOMEOWNERS?|OWNERS ASSOC\w*|ASSOCIATION|ASSN|UTILIT\w+|ELECTRIC|CONSERVANCY|"
    r"AUDUBON|DUCKS UNLIMITED|VOLUNTEER FIRE)\b")
COMPANY = re.compile(r"\b(LLC|L L C|INC|CORP\w*|LP|LLP|LTD|COMPANY|CO|BANK|PARTNERS\w*|HOMES|BUILDERS?)\b")
ESTATE = re.compile(
    r"\b(HEIRS?|ESTATE OF|EST OF|DECEASED|DECD|DEC D|EXECUTOR|EXECUTRIX|EXEC|"
    r"ADMINISTRATOR|ADMINISTRATRIX|ADMR)\b|\b(ESTATE|EST)$")
RESIDENTIAL = re.compile(r"RESID|\bRES\b|SINGLE|DWELL|\bSFR\b|MOBILE|MANUFACTURED|DUPLEX|HOUSE|HOME")
OTHER_USE = re.compile(r"VACANT|LOT WITH|HOME PARK|OFFICE|COMMERC|INDUST|EXEMPT|GOVERN|UTILIT|CHURCH|RELIG|SCHOOL")


def clean(text):
    return " ".join(re.sub(r"[^A-Z0-9 ]", " ", (text or "").upper().replace("'", " ")).split())


def estate_indicator(*owner_names):
    """The words in the public owner name that suggest an estate, or None.

    This is a reason to go and check, never proof that anyone has died.
    A life estate (living holder) and company names are excluded.
    """
    for name in map(clean, ";".join(n or "" for n in owner_names).split(";")):
        if not name or COMPANY.search(name) or re.search(r"\bREAL ESTATE\b", name):
            continue
        found = ESTATE.search(re.sub(r"\bLIFE EST(ATE)?\b", " ", name).strip())
        if found:
            return found.group(0)
    return None


def is_target(p, cfg):
    """Improved residential property, in the price band, held by a private owner."""
    owner = clean(p["owner"])
    if not owner or NON_TARGET.search(owner):
        return False
    use = (p["use"] or "").upper()
    if OTHER_USE.search(use) or (use and not RESIDENTIAL.search(use)):
        return False
    if not (p["improvement_value"] or 0) > 0:
        return False
    value = p["total_value"]
    return value is not None and cfg["min_value"] <= value <= cfg["max_value"]


def signals(p, cfg, today=None):
    """Return {signal: plain-English reason} for one parcel."""
    today = today or date.today()
    found = {}
    words = estate_indicator(p["owner"], p["owner2"])
    if words:
        found["estate_indicator"] = f'Owner name contains "{words}" (unverified)'
    if p["sale_date"]:
        years = (today - date.fromisoformat(p["sale_date"])).days / 365.25
        if years >= cfg["long_hold_years"]:
            found["long_hold"] = f"No recorded deed transfer in {int(years)} years"
        if years >= cfg["long_hold_years"] * 1.5:
            found["very_long_hold"] = "Held well past the long-hold threshold"
    state = clean(p["mail_state"])
    if state and state not in ("NC", "NORTH CAROLINA"):
        found["out_of_state_owner"] = f"Tax bill mailed to {state}"
    mail, site = clean(p["mail_address"]), clean(p["site_address"])
    # A PO box is a normal local mailing choice, not evidence of absence.
    if mail and site and mail != site and not re.match(r"P ?O BOX", mail) \
            and mail.split()[0] != site.split()[0]:
        found["absentee_owner"] = "Mailing address differs from property address"
    if p["year_built"] and today.year - p["year_built"] >= 40:
        found["older_home"] = f"Built {p['year_built']}"
    if p["improvement_value"] and p["total_value"] and p["improvement_value"] / p["total_value"] < 0.35:
        found["low_improvement_share"] = "Building is under 35% of tax value"
    return found


def score(found, weights):
    return min(100, sum(weights.get(name, 0) for name in found))


def max_offer(arv, repairs, cfg, buyer_profit=None, closing_holding=None, assignment_fee=None):
    """Itemized maximum seller contract price. A result of 0 or less means no deal."""
    if arv <= 0 or repairs < 0:
        raise ValueError("ARV must be positive and repairs cannot be negative")
    if buyer_profit is None:
        buyer_profit = max(cfg["buyer_profit_min"], arv * cfg["buyer_profit_pct"])
    if closing_holding is None:
        closing_holding = max(cfg["closing_holding_min"], arv * cfg["closing_holding_pct"])
    if assignment_fee is None:
        assignment_fee = cfg["assignment_fee"]
    if min(buyer_profit, closing_holding, assignment_fee) < 0:
        raise ValueError("Allowances cannot be negative")
    parts = {"arv": arv, "repairs": repairs, "buyer_profit": buyer_profit,
             "closing_holding": closing_holding, "assignment_fee": assignment_fee}
    parts = {k: round(v) for k, v in parts.items()}
    parts["max_offer"] = parts["arv"] - sum(v for k, v in parts.items() if k != "arv")
    return parts


def recent_comps(parcels, months, today=None):
    """County-validated sales of existing homes, newest first."""
    today = today or date.today()
    comps = []
    for p in parcels:
        if not (p["valid_sale"] and p["sale_price"] and p["sale_date"] and p["total_value"]
                and p["year_built"] and RESIDENTIAL.search((p["use"] or "").upper())
                and not OTHER_USE.search((p["use"] or "").upper())):
            continue
        sold = date.fromisoformat(p["sale_date"])
        # A house built around or after the sale means the price may be for bare land.
        if (today - sold).days <= months * 30.44 and p["year_built"] < sold.year:
            comps.append(p)
    return sorted(comps, key=lambda p: p["sale_date"], reverse=True)


def price_ratios(comps, minimum):
    """Median sale price / tax value, for each city and (key None) the whole county."""
    groups = {None: []}
    for p in comps:
        ratio = p["sale_price"] / p["total_value"]
        groups[None].append(ratio)
        groups.setdefault(p["site_city"], []).append(ratio)
    return {k: median(v) for k, v in groups.items() if len(v) >= minimum}


def screening_estimate(p, screen, underwriting, today=None, ratios=None):
    """Rough numbers from tax value and local price levels. Never for an offer."""
    today = today or date.today()
    ratios = ratios or {}
    ratio = ratios.get(p["site_city"], ratios.get(None, screen["arv_to_tax_value"]))
    arv = p["total_value"] * ratio
    pct = screen["repair_pct_unknown_age"]
    if p["year_built"]:
        age = today.year - p["year_built"]
        pct = next(share for limit, share in screen["repair_pct_by_age"] if age <= limit)
    return max_offer(arv, arv * pct, underwriting)
