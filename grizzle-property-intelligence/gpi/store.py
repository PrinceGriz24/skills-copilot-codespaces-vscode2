"""SQLite storage plus the rules that decide what may happen to a lead."""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import analysis
from .sources import FIELDS

STAGES = ("new", "researching", "qualified", "contacted", "offer_made", "under_contract",
          "closed", "dead")
# Entering these stages needs an approved item of the given kind.
STAGE_APPROVAL = {"contacted": "outreach", "offer_made": "offer", "under_contract": "contract"}
KINDS = ("outreach", "offer", "contract", "buyer_package")

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS leads (
  id INTEGER PRIMARY KEY, {", ".join(FIELDS)},
  score INTEGER, signals TEXT, screening TEXT, active INTEGER DEFAULT 1,
  stage TEXT DEFAULT 'new', underwriting TEXT, authority TEXT, review TEXT,
  do_not_contact INTEGER DEFAULT 0, first_seen TEXT, last_seen TEXT,
  UNIQUE(county, parcel_id));
CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY, lead_id INTEGER REFERENCES leads(id), kind TEXT, body TEXT,
  amount INTEGER, status TEXT DEFAULT 'pending', created TEXT, decided TEXT);
CREATE TABLE IF NOT EXISTS buyers (
  id INTEGER PRIMARY KEY, name TEXT, contact TEXT, counties TEXT, max_price INTEGER,
  max_repairs INTEGER, proof_of_funds INTEGER DEFAULT 0, UNIQUE(name, contact));
CREATE TABLE IF NOT EXISTS sales (
  county TEXT, parcel_id TEXT, site_address TEXT, site_city TEXT, subdivision TEXT,
  sale_date TEXT, sale_price INTEGER, total_value INTEGER, year_built INTEGER, acres REAL);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, lead_id INTEGER, at TEXT, what TEXT);
"""


SALE_COLUMNS = ("county", "parcel_id", "site_address", "site_city", "subdivision", "sale_date",
                "sale_price", "total_value", "year_built", "acres")


class RuleError(Exception):
    """A guardrail refused the action."""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path, cfg):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.cfg = cfg
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        # Databases made by an older version keep their data and gain any new columns.
        have = {row["name"] for row in self.db.execute("PRAGMA table_info(leads)")}
        for name in FIELDS:
            if name not in have:
                self.db.execute(f"ALTER TABLE leads ADD COLUMN {name}")

    def log(self, lead_id, what):
        self.db.execute("INSERT INTO events(lead_id, at, what) VALUES (?,?,?)", (lead_id, now(), what))

    def _set(self, lead_id, **values):
        self.db.execute(f"UPDATE leads SET {', '.join(k + '=?' for k in values)} WHERE id=?",
                        (*values.values(), lead_id))

    # --- scanning ---------------------------------------------------------
    def ingest(self, parcels, today=None):
        """Score parcels and upsert them. Rescans keep all work done on a lead."""
        stats = {"read": 0, "leads": 0, "new": 0, "owner_changed": 0, "with_sale_date": 0, "comps": 0}
        screen = self.cfg["screening"]
        parcels = list(parcels)
        ratios = {}
        with self.db:
            for county in {p["county"] for p in parcels}:
                comps = analysis.recent_comps([p for p in parcels if p["county"] == county],
                                              screen["comp_months"], today)
                ratios[county] = analysis.price_ratios(comps, screen["min_comps"])
                stats["comps"] += len(comps)
                self.db.execute("DELETE FROM sales WHERE county=?", (county,))
                self.db.executemany(f"INSERT INTO sales VALUES ({','.join('?' * len(SALE_COLUMNS))})",
                                    [tuple(p[c] for c in SALE_COLUMNS) for p in comps])
            for p in parcels:
                stats["read"] += 1
                stats["with_sale_date"] += bool(p["sale_date"])
                found = analysis.signals(p, screen, today)
                target = analysis.is_target(p, screen) and bool(found)
                old = self.db.execute("SELECT * FROM leads WHERE county=? AND parcel_id=?",
                                      (p["county"], p["parcel_id"])).fetchone()
                if not target and not old:
                    continue
                estimate = (analysis.screening_estimate(p, screen, self.cfg["underwriting"], today,
                                                        ratios[p["county"]])
                            if p["total_value"] else None)
                values = {**p, "score": analysis.score(found, self.cfg["score_weights"]),
                          "signals": json.dumps(found), "screening": json.dumps(estimate),
                          "active": int(target), "last_seen": now()}
                stats["leads"] += target
                if old:
                    self._set(old["id"], **values)
                    if analysis.clean(old["owner"]) != analysis.clean(p["owner"]):
                        stats["owner_changed"] += 1
                        self._owner_changed(old["id"])
                else:
                    stats["new"] += 1
                    values["first_seen"] = now()
                    self.db.execute(
                        f"INSERT INTO leads({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                        tuple(values.values()))
        return stats

    def _owner_changed(self, lead_id):
        self._set(lead_id, authority=None, review=None)
        self._void(lead_id)
        self.log(lead_id, "Owner name changed in public record: signing authority, legal review "
                          "and open approvals were reset")

    def _void(self, lead_id):
        self.db.execute("UPDATE approvals SET status='void', decided=? WHERE lead_id=? "
                        "AND status IN ('pending','approved')", (now(), lead_id))

    # --- reading ----------------------------------------------------------
    def lead(self, lead_id):
        row = self.db.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone()
        if not row:
            raise RuleError(f"No lead {lead_id}")
        out = dict(row)
        for key in ("signals", "screening", "underwriting", "authority"):
            out[key] = json.loads(out[key]) if out[key] else None
        return out

    def leads(self, limit=None, stage=None):
        """Active leads plus anything already being worked, best first."""
        rows = self.db.execute(
            "SELECT id FROM leads WHERE (active=1 OR stage<>'new') AND (? IS NULL OR stage=?) "
            "ORDER BY score DESC, total_value DESC, id LIMIT ?", (stage, stage, limit or -1))
        return [self.lead(r["id"]) for r in rows.fetchall()]

    def approvals(self, status="pending"):
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM approvals WHERE status=? ORDER BY id", (status,))]

    def events(self, lead_id):
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM events WHERE lead_id=? ORDER BY id", (lead_id,))]

    def comps(self, lead_id, limit=8):
        """Closest recent valid sales: same subdivision, then city, then similar tax value."""
        x = self.lead(lead_id)
        rows = self.db.execute(
            "SELECT * FROM sales WHERE county=? AND parcel_id<>? ORDER BY "
            "(subdivision IS NOT NULL AND subdivision=?) DESC, (site_city=?) DESC, "
            "ABS(total_value-?) LIMIT ?",
            (x["county"], x["parcel_id"], x["subdivision"], x["site_city"], x["total_value"], limit))
        return [dict(r) for r in rows]

    # --- research recorded by a person -------------------------------------
    def underwrite(self, lead_id, arv, repairs, basis, **overrides):
        if not basis.strip():
            raise RuleError("Say what the ARV and repairs are based on (comps, walkthrough, quotes)")
        self.lead(lead_id)
        result = analysis.max_offer(arv, repairs, self.cfg["underwriting"], **overrides)
        result["basis"] = basis
        with self.db:
            # An offer approved on the old numbers must not survive new ones.
            self.db.execute("UPDATE approvals SET status='void', decided=? WHERE lead_id=? AND "
                            "kind IN ('offer','contract') AND status IN ('pending','approved')",
                            (now(), lead_id))
            self._set(lead_id, underwriting=json.dumps(result))
            self.log(lead_id, f"Underwritten: max offer ${result['max_offer']:,}. Basis: {basis}")
        return result

    def verify_authority(self, lead_id, name, role, evidence):
        if not all(s.strip() for s in (name, role, evidence)):
            raise RuleError("Name, role and evidence are all required")
        self.lead(lead_id)
        with self.db:
            self._set(lead_id, authority=json.dumps({"name": name, "role": role, "evidence": evidence}))
            self.log(lead_id, f"Signing authority verified: {role}. Evidence: {evidence}")

    def record_review(self, lead_id, reviewer):
        if not reviewer.strip():
            raise RuleError("Name the attorney or title company that did the review")
        self.lead(lead_id)
        with self.db:
            self._set(lead_id, review=reviewer)
            self.log(lead_id, f"Attorney/title review recorded: {reviewer}")

    def do_not_contact(self, lead_id):
        self.lead(lead_id)
        with self.db:
            self._set(lead_id, do_not_contact=1)
            self._void(lead_id)
            self.log(lead_id, "Marked do-not-contact")

    # --- guardrails ---------------------------------------------------------
    def check(self, lead, kind, amount=None):
        """Raise RuleError unless this kind of action is allowed on this lead now."""
        if lead["do_not_contact"]:
            raise RuleError("This lead is marked do-not-contact")
        if "estate_indicator" in (lead["signals"] or {}) and not lead["authority"]:
            raise RuleError("Possible estate: verify who has legal authority first (verify-authority)")
        if kind in ("offer", "contract"):
            if not lead["underwriting"]:
                raise RuleError("Underwrite with real comps and repairs first; screening numbers "
                                "are not offer-grade")
            if not lead["authority"]:
                raise RuleError("Verify who can legally sign first (verify-authority)")
            if not amount or amount <= 0:
                raise RuleError("A positive price is required")
            if amount > lead["underwriting"]["max_offer"]:
                raise RuleError(f"${amount:,} is above the maximum offer of "
                                f"${lead['underwriting']['max_offer']:,}")
        if kind == "contract" and not lead["review"]:
            raise RuleError("Attorney or title-company review is required first (record-review)")
        if kind == "buyer_package" and lead["stage"] != "under_contract":
            raise RuleError("Only market a deal once you hold a signed purchase contract on it")

    def request(self, lead_id, kind, body, amount=None):
        if kind not in KINDS:
            raise RuleError(f"Unknown kind {kind}")
        self.check(self.lead(lead_id), kind, amount)
        with self.db:
            cur = self.db.execute(
                "INSERT INTO approvals(lead_id, kind, body, amount, created) VALUES (?,?,?,?,?)",
                (lead_id, kind, body, amount, now()))
            self.log(lead_id, f"Approval #{cur.lastrowid} requested: {kind}")
        return cur.lastrowid

    def decide(self, approval_id, approve):
        row = self.db.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
        if not row or row["status"] != "pending":
            raise RuleError(f"Approval {approval_id} is not pending")
        if approve:  # facts may have changed since the request
            self.check(self.lead(row["lead_id"]), row["kind"], row["amount"])
        status = "approved" if approve else "rejected"
        with self.db:
            self.db.execute("UPDATE approvals SET status=?, decided=? WHERE id=?",
                            (status, now(), approval_id))
            self.log(row["lead_id"], f"Approval #{approval_id} {status}: {row['kind']}")

    def move(self, lead_id, stage):
        """Record that something happened. Gated stages use up one approval."""
        if stage not in STAGES:
            raise RuleError(f"Stage must be one of: {', '.join(STAGES)}")
        lead = self.lead(lead_id)
        if stage == "closed" and lead["stage"] != "under_contract":
            raise RuleError("Only a deal under contract can close")
        kind = STAGE_APPROVAL.get(stage)
        with self.db:
            if kind:
                row = self.db.execute("SELECT * FROM approvals WHERE lead_id=? AND kind=? AND "
                                      "status='approved' ORDER BY id DESC", (lead_id, kind)).fetchone()
                if not row:
                    raise RuleError(f"Stage '{stage}' needs an approved {kind} first")
                self.check(lead, kind, row["amount"])
                self.db.execute("UPDATE approvals SET status='used' WHERE id=?", (row["id"],))
            self._set(lead_id, stage=stage)
            self.log(lead_id, f"Stage: {lead['stage']} -> {stage}")

    # --- buyers ---------------------------------------------------------------
    def add_buyer(self, name, contact, counties, max_price, max_repairs=None, proof_of_funds=False):
        with self.db:
            self.db.execute(
                "INSERT INTO buyers(name, contact, counties, max_price, max_repairs, proof_of_funds) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT(name, contact) DO UPDATE SET "
                "counties=excluded.counties, max_price=excluded.max_price, "
                "max_repairs=excluded.max_repairs, proof_of_funds=excluded.proof_of_funds",
                (name, contact, counties, max_price, max_repairs, int(proof_of_funds)))

    def match_buyers(self, lead_id):
        """Buyers whose criteria fit, verified funds first."""
        lead = self.lead(lead_id)
        uw = lead["underwriting"]
        if not uw:
            raise RuleError("Underwrite the lead before matching buyers")
        price = uw["max_offer"] + uw["assignment_fee"]
        rows = self.db.execute("SELECT * FROM buyers WHERE max_price>=? AND "
                               "(max_repairs IS NULL OR max_repairs>=?) "
                               "ORDER BY proof_of_funds DESC, max_price DESC", (price, uw["repairs"]))
        return [dict(r) for r in rows
                if lead["county"].lower() in [c.strip().lower() for c in r["counties"].split(",")]]
