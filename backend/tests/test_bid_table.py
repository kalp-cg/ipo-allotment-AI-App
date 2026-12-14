"""Shares offered / bid per category, and IPO facts from the source page (no network)."""

import json
import unittest

from collectors.ipo_collector import _apply_profile_facts
from collectors.ipo_profile import parse_ipo_detail
from collectors.subscription_collector import parse_bid_table

TABLE = """<table><tr><th>Category</th><th>Shares Offered</th><th>Shares Bid</th><th>Bid Amount (₹ Cr)</th></tr>
<tr><td>QIB</td><td>85,90,565</td><td>1,36,89,940</td><td>899.43</td></tr>
<tr><td>-- Big NII</td><td>42,95,281</td><td>12,42,86,558</td><td>8,165.63</td></tr>
<tr><td>Unknown</td><td>0</td><td>-</td><td></td></tr>
<tr><td>Total</td><td>3,02,00,751</td><td>22,00,57,596</td><td>14,457.78</td></tr></table>"""


def ipo(**kw):
    return {"adapter_id": "generic_manual", "price_min": 657.0, "price_max": 657.0, **kw}


class BidTableTest(unittest.TestCase):
    def test_rows(self):
        rows = parse_bid_table(TABLE)
        self.assertEqual([(r["category"], r["times"]) for r in rows], [("QIB", 1.59), ("HNI 10 lakh+", 28.94), ("Total", 7.29)])
        self.assertEqual(rows[0]["offered_shares"], 8590565)
        self.assertEqual(rows[-1]["demand_cr"], 14457.78)
        self.assertEqual(parse_bid_table("<table><tr><td>x</td></tr></table>"), [])


class ProfileFactsTest(unittest.TestCase):
    def test_read_from_page(self):
        data = '"face_value":1,"issue_price_lower":"625.00","registrarInfo":[{"id":1,"registrar_name":"MUFG Intime India Pvt.Ltd."}]'
        p = parse_ipo_detail(f"<script>self.__next_f.push([1,{json.dumps(data)}])</script>")
        self.assertEqual((p["face_value"], p["price_low"], p["registrar_name"]), (1, 625, "MUFG Intime India Pvt.Ltd."))

    def test_applied(self):
        i = ipo()
        res_rows = [
            {"category": "Anchor Investor", "shares": 1000, "pct": 30.0, "is_sub": True},
            {"category": "Retail", "shares": 1166, "pct": 35.0},
        ]
        _apply_profile_facts(
            i,
            {
                "registrar_name": "MUFG Intime India Pvt.Ltd.",
                "price_low": 625.0,
                "face_value": 1.0,
                "listing_at": "BSE SME",
                "reservation": res_rows,
            },
        )
        self.assertEqual((i["adapter_id"], i["price_min"], i["face_value"], i["listing_exchanges"]), ("mufg_intime", 625.0, 1.0, "BSE SME"))
        self.assertEqual(i["reservation"], res_rows)

    def test_unknown_registrar_keeps_manual_and_odd_price_is_ignored(self):
        i = ipo()
        _apply_profile_facts(i, {"registrar_name": "Unknown Share Registry Pvt Ltd", "price_low": 6.0})
        self.assertEqual((i["adapter_id"], i["registrar"], i["price_min"]), ("generic_manual", "Unknown Share Registry Pvt Ltd", 657.0))
        m = ipo()
        _apply_profile_facts(m, {"registrar_name": "Maashitla Securities", "price_low": 6.0})
        self.assertEqual((m["adapter_id"], m["registrar"], m["price_min"]), ("maashitla", "Maashitla Securities", 657.0))
        p = ipo()
        _apply_profile_facts(p, {"registrar_name": "Purva Sharegistry (India) Pvt. Ltd."})
        self.assertEqual(p["adapter_id"], "purva")
        integ = ipo()
        _apply_profile_facts(integ, {"registrar_name": "Integrated Registry Management Services"})
        self.assertEqual(integ["adapter_id"], "integrated")
        # The old RegistrarsToSTA page stopped listing new IPOs (Aditya Creative Ornaments, 14 Dec 2026).
        self.assertEqual(integ["registrar_url"], "https://www.integratedregistry.in/irms_v2/IPOListing.aspx")
        j = ipo(adapter_id="kfintech")
        _apply_profile_facts(j, {"registrar_name": "Bigshare"})
        self.assertEqual(j["adapter_id"], "kfintech")


if __name__ == "__main__":
    unittest.main()
