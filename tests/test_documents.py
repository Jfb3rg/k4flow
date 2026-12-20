from contextlib import closing
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from app import backups, charges, documents, web
from tests import test_journal

TEXT = """Revolut
BTC Buy 0.02 10,000.00 SEK 200.00 SEK 10.00 SEK Mar 2, 2024, 8:01:00 AM
BTC Send 0.01 10,000.00 SEK 100.00 SEK 3.40 SEK Mar 2, 2024, 8:05:00 AM"""


class Documents(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post
    report = test_journal.Journal.report

    def test_confirm_document(self):
        self.client.get("/",auth=self.auth)
        with self.client.session_transaction() as s:
            token = s["token"]
        with patch.object(documents, "extract", return_value=TEXT):
            page = self.client.post("/dokument",auth=self.auth,data=dict(token=token,file=(BytesIO(b"demo"),"demo.pdf")))
        self.assertIn("2 förslag",page.text)
        with closing(web.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM previews").fetchone()[0],0)
        rows = documents.suggestions(TEXT)
        self.assertEqual(rows[1]["value"], "")
        self.assertEqual(rows[1]["fee"], "3.4")
        form = dict(token=token, count="2", provider="Revolut", document_review="1")
        for i,row in enumerate(rows):
            form.update({f"{k}_{i}":v for k,v in row.items()})
        self.assertIn("Jämför med originalet", self.client.post("/import",auth=self.auth,data=form).text)
        form["reviewed"]="yes"
        result = self.client.post("/import",auth=self.auth,data=form)
        self.assertIn("Utgående",result.text)
        with self.client.session_transaction() as s:
            key=s["preview"]
        self.assertEqual(self.client.post("/import",auth=self.auth,data=dict(token=token,apply=key,batch="1")).status_code,303)
        with closing(web.connect()) as db:
            self.assertEqual(len(web.rows(db,"BTC")),0)
            self.assertEqual(db.execute("SELECT count(*) FROM inbox").fetchone()[0],2)

    def test_bad_document(self):
        for raw in (b"text",b"%PDF-ignored", b"%PDF-"+b"A"*documents.MAX_SIZE):
            with self.assertRaises(ValueError):
                documents.extract(raw)

    def test_fee_memo_not_added_twice(self):
        self.post("Köp","1","500",cash_charge="10",charge_category="Växlingsavgift")
        report = self.report()
        self.assertEqual(report["cost"],500)
        with closing(web.connect()) as db:
            copy = backups.create(db, web.DB)
            backups.reset(db,web.DB,False)
            backups.restore(db,web.DB,copy)
            self.assertEqual(charges.annual(db,{"BTC":report})["totals"],[("Växlingsavgift","SEK",10)])
        self.assertIn("Växlingsavgift",self.client.get("/oversikt?year=2024",auth=self.auth).text)
        self.assertIn("överstiger",self.post("Köp","1","1",cash_charge="10",charge_category="Handelsavgift").text)
        self.assertEqual(self.report()["cost"],500)

    def test_ambiguous_prices_and_units(self):
        row, = documents.suggestions("Buy\n1 BTC = 20000 SEK\n0.1 BTC\nTotal fee 5 SEK\nTotal 1 234,56 kr")
        self.assertEqual((row["units"],row["value"]),("0.1","1234.56"))
        row, = documents.suggestions("BTC Buy 0.1 20000 SEK Mar 2, 2024, 8:01:00 AM")
        self.assertEqual(row["value"],"")
        row, = documents.suggestions("Buy Sell 2 SOL\nTotal 300 SEK")
        self.assertFalse(row["kind"])
        row, = documents.suggestions("BTC Receive -0.02 200 SEK Mar 2, 2024, 8:01:00 AM")
        self.assertFalse(row["kind"])
        with self.assertRaises(ValueError):
            documents.suggestions("Crypto Account Statement")

    def test_manual_fee_duplicate(self):
        self.post("Köp","1","1000")
        for _ in range(2):
            response = self.post("Egen flytt","","",fee="0.001",fee_value="4")
        self.assertIn("tidigare avgift",response.text)
        self.assertEqual(len(self.report()["entries"]),2)

    def test_duplicate_guard_against_year_adjustment(self):
        from app import legacy
        from tests.test_reconcile import history, BUY
        with closing(web.connect()) as db, db:
            legacy.apply(legacy.plan(db, history(BUY, dict(A="2024-12-31",C="Justering",H=0.001))),db,True)
        result = self.post("Egen flytt","","",stamp="2024-08-03T10:00",fee="0.0001",fee_value="4")
        self.assertIn("årets justering", result.text)
        self.assertEqual(len(self.report()["entries"]),2)

    def test_fee_export(self):
        from openpyxl import load_workbook
        self.post("Köp","1","500",cash_charge="12",charge_category="Handelsavgift")
        data = self.client.get("/utkast.xlsx?year=2024", auth=self.auth).data
        sheet = load_workbook(BytesIO(data))["Avgifter"]
        self.assertEqual(list(sheet.values)[1][3:6],("Köpavgift",12,"SEK"))
