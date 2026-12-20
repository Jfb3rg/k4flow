from decimal import Decimal as D
from io import BytesIO
from unittest import TestCase

from openpyxl import load_workbook

from app import tax
from tests import test_journal


class Estimates(TestCase):
    def test_gain_and_loss(self):
        result = tax.estimate(D(10000), D(4000))
        self.assertEqual(result, dict(gain=10000, loss=4000, result=6000, deductible=2800,
                                      base=7200, tax=2160, reduction=0, after=3840))

    def test_tax_despite_break_even(self):
        result = tax.estimate(D(1000), D(1000))
        self.assertEqual(result["tax"], 90)
        self.assertEqual(result["after"], -90)
        self.assertEqual(tax.estimate(D(700), D(1000))["tax"], 0)

    def test_missing_currency_has_zero_result(self):
        result = tax.overview({"BTC": dict(gain=D(90), loss=D(0))})
        self.assertEqual(result["SOL"]["after"], 0)
        self.assertEqual(result["BTC + SOL"]["after"], 63)

    def test_deficit_threshold(self):
        for gain, reduction in [(50000, 27000), (40000, 30000), (30000, 32100)]:
            result = tax.estimate(D(gain), D(200000))
            self.assertEqual(result["tax"], 0)
            self.assertEqual(result["reduction"], reduction)
            self.assertEqual(result["after"], gain-200000+reduction)

    def test_threshold_once_and_round_only_at_end(self):
        result = tax.overview({c: dict(gain=D(0), loss=D(100000)) for c in ("BTC", "SOL")})
        self.assertEqual(result["BTC"]["reduction"], 21000)
        self.assertEqual(result["BTC + SOL"]["reduction"], 38400)
        result = tax.overview({c: dict(gain=D("0.0149"), loss=D(0)) for c in ("BTC", "SOL")})
        self.assertEqual(result["BTC + SOL"]["tax"], D("0.01"))
        self.assertEqual(result["BTC + SOL"]["gain"], D("0.03"))


class TaxReport(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post

    def test_yearly_web_and_excel_preserve_k4(self):
        for asset, price in (("BTC", "20000"), ("SOL", "6000")):
            self.assertEqual(self.post("Köp", "1", "10000", "2023-02-01T10:00", asset).status_code, 303)
            self.assertEqual(self.post("Sälj", "1", price, "2024-01-03T10:00", asset).status_code, 303)
        page = self.client.get("/oversikt?year=2024", auth=self.auth).text
        for label in ("Skatteöversikt · 2024", "2 160 kr", "3 840 kr", "Möjlig skattereduktion", "840 kr"):
            self.assertIn(label, page)
        previous = self.client.get("/oversikt?year=2023", auth=self.auth).text
        self.assertNotIn("2 160 kr", previous)
        single = self.client.get("/?asset=BTC&year=2024", auth=self.auth).text
        self.assertIn("3 000 kr", single)
        self.assertNotIn("2 160 kr", single)
        for suffix in ("?year=2024", ""):
            file = self.client.get("/utkast.xlsx"+suffix, auth=self.auth)
            book = load_workbook(BytesIO(file.data))
            rows = {r[1]: r for r in book["Skatteöversikt"].values if r[0] == 2024}
            self.assertEqual(rows["BTC + SOL"][2:10], (10000, -4000, 6000, -2800, 7200, 2160, 0, 3840))
            self.assertEqual(set(rows), {"BTC + SOL"})
            rows = {r[1]: r for r in book["Skatt per valuta"].values if r[0] == 2024}
            self.assertEqual(set(rows), {"BTC", "SOL"})
            self.assertEqual(rows["SOL"][7:10], (0, 840, -3160))
            full = {r[1]: r for r in book["K4-utkast"].values if r[0] == 2024}
            self.assertEqual(full["SOL"][5], 4000)
            self.assertEqual(full["BTC"][4], 10000)

    def test_pending_warning_is_visible_without_changing_totals(self):
        from app import web
        from contextlib import closing
        with closing(web.connect()) as db, db:
            db.execute("""INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind)
                          VALUES('BTC','example',1706000000,123,0,'in')""")
        for path in ("/?year=2024", "/oversikt?year=2024"):
            page = self.client.get(path, auth=self.auth).text
            self.assertIn("Det finns öppna frågor i inkorgen", page)
            self.assertIn("Beräknad skatt (30 %)</span><b>0 kr", page)
