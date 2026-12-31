"""Command line entry point: python3 -m gpi --help"""
import argparse
import csv
import json
import sys
from pathlib import Path

from . import output, sources
from .store import KINDS, STAGES, RuleError, Store

ROOT = Path(__file__).resolve().parent.parent


def confirm_in_person(prompt):
    """Approvals need a person at a terminal, so no script or AI can grant one by accident."""
    if not sys.stdin.isatty():
        raise RuleError("Approvals must be typed by a person in an interactive terminal")
    return input(f"{prompt}\nType APPROVE to approve: ").strip() == "APPROVE"


def build_parser():
    p = argparse.ArgumentParser(prog="gpi", description="Grizzle Property Intelligence")
    p.add_argument("--db", default=ROOT / "data" / "gpi.sqlite")
    p.add_argument("--config", default=ROOT / "config.json")
    sub = p.add_subparsers(dest="cmd", required=True)

    def cmd(name, text, lead=False):
        c = sub.add_parser(name, help=text)
        if lead:
            c.add_argument("lead", type=int)
        return c

    c = cmd("scan", "import parcels, score them, refresh the reports")
    c.add_argument("--csv", help="read this file instead of NC OneMap")
    c.add_argument("--county", help="one county (default: all in config.json)")
    c = cmd("list", "show the ranked leads")
    c.add_argument("--limit", type=int, default=25)
    c.add_argument("--stage", choices=STAGES)
    c = cmd("report", "rewrite leads.csv and dashboard.html")
    c.add_argument("--limit", type=int, default=200)
    c.add_argument("--banner")
    cmd("show", "everything known about a lead", True)
    cmd("comps", "recent valid sales most like a lead", True)
    c = cmd("underwrite", "calculate an offer-grade maximum price", True)
    c.add_argument("--arv", type=int, required=True)
    c.add_argument("--repairs", type=int, required=True)
    c.add_argument("--basis", required=True, help="comps and repair source")
    for name in ("buyer-profit", "closing-holding", "assignment-fee"):
        c.add_argument("--" + name, type=int)
    c = cmd("verify-authority", "record who can legally sign", True)
    for name in ("name", "role", "evidence"):
        c.add_argument("--" + name, required=True)
    c = cmd("record-review", "record attorney or title review", True)
    c.add_argument("--by", required=True)
    cmd("do-not-contact", "block all contact with a lead", True)
    c = cmd("request", "draft an action and queue it for approval", True)
    c.add_argument("kind", choices=KINDS)
    c.add_argument("--amount", type=int)
    cmd("approvals", "show what is waiting for you")
    for name in ("approve", "reject"):
        cmd(name, f"{name} a queued item").add_argument("id", type=int)
    cmd("stage", "record a lead's new stage", True).add_argument("stage", choices=STAGES)
    c = cmd("buyers-import", "load buyers from CSV")
    c.add_argument("file")
    cmd("match", "buyers whose criteria fit a lead", True)
    return p


def write_reports(store, folder, limit=200, banner=None):
    leads = store.leads(limit)
    output.write_csv(leads, folder / "leads.csv")
    output.write_dashboard(leads, store.approvals(), folder / "dashboard.html",
                           store.cfg["company"], banner)
    print(f"Wrote {folder / 'leads.csv'} and {folder / 'dashboard.html'}")


def run(a):
    cfg = json.loads(Path(a.config).read_text())
    store = Store(a.db, cfg)
    folder = Path(a.db).resolve().parent

    if a.cmd == "scan":
        counties = [a.county] if a.county else cfg["counties"]
        if a.csv and len(counties) != 1:
            raise RuleError("Use --county with --csv")
        for county in counties:
            rows = (sources.from_csv(a.csv, county) if a.csv
                    else sources.from_nconemap(cfg["nconemap_layer"], county))
            sales_url = None if a.csv else cfg["county_sales_files"].get(county)
            if sales_url:
                if county != "Currituck":
                    raise RuleError(f"No reader exists yet for {county}'s county file")
                sales = sources.currituck_sales(sources.download(sales_url))
            else:
                sales = None
            stats = store.ingest(sources.merge(rows, sales))
            print(f"{county}: " + ", ".join(f"{k.replace('_', ' ')} {v:,}" for k, v in stats.items()))
            if not stats["read"]:
                raise RuleError(f"No parcels came back for {county}; check the source")
            if not stats["with_sale_date"]:
                print("  Warning: this source has no sale dates, so long ownership was not scored.")
        write_reports(store, folder)
    elif a.cmd == "list":
        for x in store.leads(a.limit, a.stage):
            print(f"[{x['score']:>3}] lead {x['id']}: {x['site_address'] or x['parcel_id']} | "
                  f"{x['owner']} | {x['stage']} | {'; '.join(x['signals'].values())}")
    elif a.cmd == "report":
        write_reports(store, folder, a.limit, a.banner)
    elif a.cmd == "show":
        print(json.dumps({**store.lead(a.lead), "history": store.events(a.lead)}, indent=2))
    elif a.cmd == "comps":
        for c in store.comps(a.lead):
            print(f"{c['sale_date']}  {output.money(c['sale_price']):>9}  (tax {output.money(c['total_value'])})"
                  f"  {c['site_address']}, {c['site_city']} | built {c['year_built']} | "
                  f"{c['acres'] or 0:.2f} ac | {c['subdivision'] or '-'}")
        print("Compare size, condition and location yourself before choosing an ARV.")
    elif a.cmd == "underwrite":
        result = store.underwrite(a.lead, a.arv, a.repairs, a.basis, buyer_profit=a.buyer_profit,
                                  closing_holding=a.closing_holding, assignment_fee=a.assignment_fee)
        for key, value in result.items():
            print(f"{key.replace('_', ' '):>16}: {value if key == 'basis' else output.money(value)}")
        if result["max_offer"] <= 0:
            print("No deal at these numbers.")
    elif a.cmd == "verify-authority":
        store.verify_authority(a.lead, a.name, a.role, a.evidence)
    elif a.cmd == "record-review":
        store.record_review(a.lead, a.by)
    elif a.cmd == "do-not-contact":
        store.do_not_contact(a.lead)
    elif a.cmd == "request":
        lead = store.lead(a.lead)
        store.check(lead, a.kind, a.amount)
        body = {"outreach": lambda: output.seller_letter(lead, cfg["company"]),
                "buyer_package": lambda: output.buyer_package(lead, cfg["company"])}.get(
                    a.kind, lambda: f"{a.kind.title()} at ${a.amount:,} for {lead['site_address']}")()
        number = store.request(a.lead, a.kind, body, a.amount)
        print(f"{body}\nQueued as approval #{number}. Nothing has been sent.")
    elif a.cmd == "approvals":
        for x in store.approvals():
            print(f"--- #{x['id']} {x['kind']} for lead {x['lead_id']} ---\n{x['body']}\n")
    elif a.cmd in ("approve", "reject"):
        yes = False
        if a.cmd == "approve":
            item = next((x for x in store.approvals() if x["id"] == a.id), None)
            if not item:
                raise RuleError(f"Approval {a.id} is not pending")
            yes = confirm_in_person(f"{item['kind']} for lead {item['lead_id']}:\n\n{item['body']}")
            if not yes:
                print("Not approved; still pending.")
                return
        store.decide(a.id, yes)
        print("Approved. Send it yourself, then record the new stage." if yes else "Rejected.")
    elif a.cmd == "stage":
        store.move(a.lead, a.stage)
    elif a.cmd == "buyers-import":
        with open(a.file, newline="", encoding="utf-8-sig") as handle:
            rows = list(csv.DictReader(handle))
        for r in rows:
            price = sources.number(r["max_price"])
            if price is None:
                raise RuleError(f"Buyer {r['name']!r} has no valid max_price")
            store.add_buyer(r["name"], r["contact"], r["counties"], price,
                            sources.number(r.get("max_repairs")),
                            (r.get("proof_of_funds") or "").strip().lower() in ("yes", "y", "true", "1"))
        print(f"Loaded {len(rows)} buyers")
    elif a.cmd == "match":
        for b in store.match_buyers(a.lead):
            funds = "funds verified" if b["proof_of_funds"] else "funds NOT verified"
            print(f"{b['name']} | {b['contact']} | up to ${b['max_price']:,.0f} | {funds}")


def main(argv=None):
    try:
        run(build_parser().parse_args(argv))
        return 0
    except (RuleError, ValueError, OSError, RuntimeError) as error:
        print(f"Stopped: {error}", file=sys.stderr)
        return 1
