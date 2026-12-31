"""Draft letters, CSV for Google Sheets, and the phone-friendly dashboard."""
import csv
from datetime import datetime
from html import escape


def seller_letter(lead, company):
    """A neutral first letter. It never mentions a death, an estate or family."""
    name = lead["authority"]["name"] if lead["authority"] else lead["owner"]
    place = lead["site_address"] or f"parcel {lead['parcel_id']}"
    return f"""Dear {name},

I am writing about the property at {place} in {lead['county']} County. I am with {company}, and I would like to ask whether you would consider selling it.

I am a private buyer, not a licensed real estate agent or broker, and I do not represent you. If we agreed on a price, I would sign a purchase contract with you. I might assign my interest in that contract to another buyer for a profit, and I would tell you before you signed.

There is no obligation. You are welcome to have an attorney review anything I send, or to get your own appraisal. If you would rather not hear from me again, tell me and I will not contact you.

Sincerely,

[Your name]
{company}
[Phone] | [Mailing address]
"""


def buyer_package(lead, company):
    uw = lead["underwriting"]
    return f"""ASSIGNMENT OF CONTRACT INTEREST: {lead['site_address'] or lead['parcel_id']}, {lead['county']} County, NC

{company} holds a purchase contract on this property and is offering to assign its interest in that contract. {company} does not own the property and is not acting as a real estate broker.

Year built: {lead['year_built'] or 'unknown'}   Acres: {lead['acres'] or 'unknown'}
Estimated after-repair value: ${uw['arv']:,}
Estimated repairs: ${uw['repairs']:,}
Basis for estimates: {uw['basis']}
Assignment price: [enter after contract terms are confirmed]

These are estimates, not an appraisal. Verify value, condition, title, flood zone, septic and access yourself.
"""


def safe_cell(value):
    """Stop public-record text from running as a formula in Sheets or Excel."""
    return "'" + value if isinstance(value, str) and value[:1] in "=+-@\t\r" and value else value


def write_csv(leads, path):
    with open(path, "w", newline="", encoding="utf-8") as handle:
        out = csv.writer(handle)
        out.writerow(["Rank", "Lead ID", "Score", "Stage", "County", "Parcel", "Property address",
                      "City", "Owner (public record)", "Why flagged", "Tax value", "Year built",
                      "Last deed transfer", "Rough max offer (screening only)", "Underwritten max offer",
                      "Authority verified", "Do not contact"])
        for rank, x in enumerate(leads, 1):
            out.writerow([safe_cell(v) for v in (
                rank, x["id"], x["score"], x["stage"], x["county"], x["parcel_id"], x["site_address"],
                x["site_city"], x["owner"], "; ".join(x["signals"].values()), x["total_value"],
                x["year_built"], x["sale_date"], (x["screening"] or {}).get("max_offer"),
                (x["underwriting"] or {}).get("max_offer"), "yes" if x["authority"] else "no",
                "yes" if x["do_not_contact"] else "no")])


def money(value):
    return "–" if value is None else f"-${-value:,.0f}" if value < 0 else f"${value:,.0f}"


CSS = """
:root{--bg:#f6f5f1;--card:#fff;--ink:#1d2420;--dim:#5d675f;--line:#dcdcd3;--accent:#1f5b41;--warn:#8a4b08}
@media(prefers-color-scheme:dark){:root{--bg:#141815;--card:#1d231f;--ink:#eceee9;--dim:#a3ada5;--line:#333b35;--accent:#7cc7a1;--warn:#eab067}}
*{box-sizing:border-box}body{margin:0 auto;max-width:900px;padding:20px 16px 48px;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,sans-serif}
h1{font-size:1.45rem;margin:0}h2{font-size:1.1rem;margin:28px 0 8px}.dim{color:var(--dim);font-size:.9rem}
.note{border:1px solid var(--warn);color:var(--warn);border-radius:8px;padding:8px 12px;margin:14px 0}
.lead{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px;margin:10px 0}
.top{display:flex;gap:12px;justify-content:space-between}.top b{overflow-wrap:anywhere}.score{font-size:1.4rem;font-weight:700;color:var(--accent)}
ul{margin:8px 0;padding-left:20px}dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;margin:0}
dt{color:var(--dim);font-size:.8rem}dd{margin:0;font-variant-numeric:tabular-nums}
input{width:100%;font:inherit;padding:10px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--ink)}
"""


def write_dashboard(leads, approvals, path, company, banner=None):
    cards = []
    for x in leads:
        reasons = "".join(f"<li>{escape(r)}</li>" for r in x["signals"].values())
        uw = x["underwriting"]
        offer = ("Max offer (underwritten)", uw["max_offer"]) if uw else (
            "Rough max (screening only)", (x["screening"] or {}).get("max_offer"))
        facts = [("Tax value", money(x["total_value"])), (offer[0], money(offer[1])),
                 ("Year built", x["year_built"] or "–"), ("Last transfer", x["sale_date"] or "Not in data"),
                 ("Stage", x["stage"].replace("_", " "))]
        dl = "".join(f"<div><dt>{k}</dt><dd>{escape(str(v))}</dd></div>" for k, v in facts)
        dnc = '<div class="note">Do not contact</div>' if x["do_not_contact"] else ""
        cards.append(
            f'<article class="lead"><div class="top"><div><b>{escape(x["site_address"] or "No street address")}</b>'
            f'<div class="dim">{escape(x["county"])} · parcel {escape(x["parcel_id"])} · lead {x["id"]}<br>'
            f'{escape(x["owner"])}</div></div><div class="score">{x["score"]}</div></div>'
            f"{dnc}<ul>{reasons}</ul><dl>{dl}</dl></article>")
    queue = "".join(f'<li>#{a["id"]}: {escape(a["kind"].replace("_", " "))} for lead {a["lead_id"]}'
                    f'{" at " + money(a["amount"]) if a["amount"] else ""}</li>' for a in approvals)
    note = f'<div class="note">{escape(banner)}</div>' if banner else ""
    html = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Grizzle Property Intelligence</title>
<style>{CSS}</style></head><body><h1>Grizzle Property Intelligence</h1>
<div class="dim">{escape(company)} · {len(leads)} leads shown · updated {datetime.now():%b %d, %Y %H:%M}</div>{note}
<h2>Waiting for your approval</h2>{f"<ul>{queue}</ul>" if queue else '<p class="dim">Nothing waiting.</p>'}
<h2>Ranked leads</h2><p class="dim">Flags come from public records and are unverified. Screening numbers are rough: tax value adjusted to local sale prices, with repairs guessed from age.</p>
<input id="q" type="search" placeholder="Filter by address, owner, stage or flag" aria-label="Filter leads">
<main>{"".join(cards) or '<p class="dim">No leads yet. Run a scan.</p>'}</main>
<script>q.oninput=()=>document.querySelectorAll('.lead').forEach(c=>c.hidden=!c.textContent.toLowerCase().includes(q.value.toLowerCase()))</script>
</body></html>"""
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(html)
