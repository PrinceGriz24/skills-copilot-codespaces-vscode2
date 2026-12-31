import json
import unittest
from datetime import date
from pathlib import Path

from gpi import analysis, output, sources
from gpi.cli import main
from gpi.store import RuleError, Store

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "config.json").read_text())
SAMPLE = ROOT / "samples" / "parcels_fictional.csv"
TODAY = date(2026, 12, 31)


def rows():
    return list(sources.from_csv(SAMPLE, "Currituck"))


class Analysis(unittest.TestCase):
    def test_offer_matches_business_plan_example(self):
        self.assertEqual(analysis.max_offer(220000, 35000, CFG["underwriting"])["max_offer"], 125000)

    def test_explicit_zero_fee_is_respected(self):
        r = analysis.max_offer(220000, 35000, CFG["underwriting"], assignment_fee=0)
        self.assertEqual(r["max_offer"], 135000)

    def test_estate_words(self):
        for name in ("SMITH JOHN HEIRS", "ESTATE OF JOHN SMITH", "SMITH JOHN EST", "SMITH JOHN (DEC'D)"):
            self.assertTrue(analysis.estate_indicator(name), name)
        for name in ("SMITH MARY LIFE ESTATE", "ACME REAL ESTATE LLC", "WESTER JOHN", "ESTES ANN", None):
            self.assertIsNone(analysis.estate_indicator(name), name)

    def test_only_houses_qualify(self):
        house = rows()[0]
        self.assertTrue(analysis.is_target(house, CFG["screening"]))
        for use in ("Condominum Office Units", "Residential Vacant", "Residential Lot with OBY Only"):
            self.assertFalse(analysis.is_target({**house, "use": use}, CFG["screening"]), use)

    def test_po_box_is_not_absentee(self):
        self.assertNotIn("absentee_owner", analysis.signals(rows()[4], CFG["screening"], TODAY))


class Sources(unittest.TestCase):
    def test_dates(self):
        self.assertEqual(sources.parse_date(452304000000), "1984-05-02")
        self.assertEqual(sources.parse_date("-86400000000"), "1967-04-07")
        self.assertEqual(sources.parse_date("5/2/1984"), "1984-05-02")
        for bad in ("1/1/1900", "", None, "0", "junk"):
            self.assertIsNone(sources.parse_date(bad))

    def fake_service(self, drop=0):
        ids = [3, 4, 9, 10, 11]

        def get(url, params):
            if not url.endswith("/query"):
                return {"objectIdField": "objectid", "fields": [
                    {"name": n, "type": "x"} for n in ("objectid", "parno", "ownname", "cntyname")]}
            if params.get("returnIdsOnly"):
                return {"objectIds": ids[::-1]}
            low, high = (int(part.split("=")[1]) for part in params["where"].split(" AND ")[:2])
            hits = [i for i in ids if low <= i <= high]
            return {"features": [{"attributes": {"parno": str(i), "cntyname": "Currituck"}}
                                 for i in hits[drop:]]}
        return get

    def test_nconemap_reads_every_record_once(self):
        got = list(sources.from_nconemap("http://x", "Currituck", self.fake_service(), page_size=2))
        self.assertEqual([p["parcel_id"] for p in got], ["3", "4", "9", "10", "11"])

    def test_nconemap_refuses_partial_results(self):
        with self.assertRaises(RuntimeError):
            list(sources.from_nconemap("http://x", "Currituck", self.fake_service(drop=1), page_size=2))


    def test_county_file_and_merge(self):
        import io
        import zipfile
        head = ["C_PARID", "SALE_DATE", "SALE_PRICE", "QUALIFIED1", "SUBDIVIS1", "ADDITION"]
        body = ["SAMPLE-006", "06/01/2026", "372000", "VALID SALE", "TEST ACRES", "DOE, JANE (ESTATE)"]
        xml = "".join("<row>" + "".join(
            f'<c r="{chr(65 + i)}{n}" t="inlineStr"><is><t>{v}</t></is></c>'
            for i, v in enumerate(r)) + "</row>" for n, r in enumerate((head, body), 1))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/'
                       f'spreadsheetml/2006/main"><sheetData>{xml}</sheetData></worksheet>')
        blank = {**rows()[5], "owner": None, "total_value": None}
        got = sources.merge([blank, *rows()], sources.currituck_sales(buf.getvalue()))
        self.assertEqual(len(got), 6)
        p = next(x for x in got if x["parcel_id"] == "SAMPLE-006")
        self.assertEqual((p["owner"], p["sale_date"], p["sale_price"]), ("TESTER PAT", "2026-06-01", 372000))
        self.assertEqual(analysis.estate_indicator(p["owner"], p["owner2"]), "ESTATE")
        comps = analysis.recent_comps(got, 18, TODAY)
        self.assertEqual(len(comps), 1)
        ratios = analysis.price_ratios(comps, 1)
        self.assertEqual(ratios, {None: 1.2, "MOYOCK": 1.2})
        est = analysis.screening_estimate(rows()[0], CFG["screening"], CFG["underwriting"], TODAY, ratios)
        self.assertEqual(est["arv"], 228000)


class Workflow(unittest.TestCase):
    def setUp(self):
        self.s = Store(":memory:", CFG)
        self.addCleanup(self.s.db.close)
        self.s.ingest(rows(), TODAY)
        self.top = self.s.leads()[0]

    def test_ranking_and_exclusions(self):
        ids = [x["parcel_id"] for x in self.s.leads()]
        self.assertEqual(ids[0], "SAMPLE-001")
        self.assertNotIn("SAMPLE-004", ids)  # government
        self.assertNotIn("SAMPLE-006", ids)  # no signals

    def test_estate_lead_blocked_until_authority_verified(self):
        with self.assertRaises(RuleError):
            self.s.request(self.top["id"], "outreach", "x")
        self.s.verify_authority(self.top["id"], "A. Rep", "Executor", "Letters testamentary")
        self.s.request(self.top["id"], "outreach", "x")

    def test_full_deal_needs_every_gate(self):
        i, s = self.top["id"], self.s
        s.verify_authority(i, "A. Rep", "Executor", "Letters testamentary")
        with self.assertRaises(RuleError):
            s.request(i, "offer", "x", 100000)  # not underwritten
        s.underwrite(i, 220000, 35000, "3 comps, contractor quote")
        with self.assertRaises(RuleError):
            s.request(i, "offer", "x", 125001)
        n = s.request(i, "offer", "x", 125000)
        with self.assertRaises(RuleError):
            s.move(i, "offer_made")  # requested but not approved
        s.decide(n, True)
        s.move(i, "offer_made")
        with self.assertRaises(RuleError):
            s.move(i, "offer_made")  # one approval, one use
        with self.assertRaises(RuleError):
            s.request(i, "contract", "x", 125000)  # no legal review
        with self.assertRaises(RuleError):
            s.request(i, "buyer_package", "x")  # nothing to assign yet
        s.record_review(i, "Example Title Co")
        s.decide(s.request(i, "contract", "x", 125000), True)
        s.move(i, "under_contract")
        s.request(i, "buyer_package", output.buyer_package(s.lead(i), "Co"))

    def test_new_numbers_void_an_approved_offer(self):
        i, s = self.top["id"], self.s
        s.verify_authority(i, "A", "Owner", "Deed")
        s.underwrite(i, 220000, 35000, "comps")
        s.decide(s.request(i, "offer", "x", 125000), True)
        s.underwrite(i, 200000, 35000, "better comps")
        with self.assertRaises(RuleError):
            s.move(i, "offer_made")

    def test_rescan_keeps_work_and_resets_on_owner_change(self):
        i = self.top["id"]
        self.s.verify_authority(i, "A", "Owner", "Deed")
        self.s.move(i, "researching")
        self.s.ingest(rows(), TODAY)
        self.assertEqual(self.s.lead(i)["stage"], "researching")
        self.assertTrue(self.s.lead(i)["authority"])
        changed = rows()
        changed[0]["owner"] = "NEWOWNER SAM"
        self.s.ingest(changed, TODAY)
        self.assertIsNone(self.s.lead(i)["authority"])

    def test_do_not_contact(self):
        i = self.top["id"]
        self.s.verify_authority(i, "A", "Owner", "Deed")
        self.s.do_not_contact(i)
        with self.assertRaises(RuleError):
            self.s.request(i, "outreach", "x")

    def test_letter_reveals_nothing_sensitive(self):
        self.s.verify_authority(self.top["id"], "A. Rep", "Executor", "Letters")
        text = output.seller_letter(self.s.lead(self.top["id"]), "Co").lower()
        for word in ("heir", "estate of", "deceased", "executor", "passed", "death", "example john"):
            self.assertNotIn(word, text)

    def test_buyer_matching(self):
        i = self.top["id"]
        self.s.underwrite(i, 220000, 35000, "comps")
        self.s.add_buyer("fits", "a", "Camden, Currituck", 135000)
        self.s.add_buyer("too low", "b", "Currituck", 134999)
        self.s.add_buyer("wrong county", "c", "Dare", 900000)
        self.assertEqual([b["name"] for b in self.s.match_buyers(i)], ["fits"])

    def test_formula_text_is_neutralized(self):
        self.assertEqual(output.safe_cell("=HYPERLINK(1)"), "'=HYPERLINK(1)")


class Cli(unittest.TestCase):
    def test_script_cannot_approve(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as d, mock.patch("sys.stdin") as stdin:
            stdin.isatty.return_value = False
            db = ["--db", d + "/t.sqlite"]
            self.assertEqual(main(db + ["scan", "--csv", str(SAMPLE)]), 0)
            self.assertEqual(main(db + ["verify-authority", "1", "--name", "A", "--role", "R",
                                        "--evidence", "E"]), 0)
            self.assertEqual(main(db + ["request", "1", "outreach"]), 0)
            self.assertEqual(main(db + ["approve", "1"]), 1)


if __name__ == "__main__":
    unittest.main()
