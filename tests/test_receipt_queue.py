from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from app import archive, verification, web
from tests import test_archive, test_receipt_match

RAMP = test_receipt_match.RAMP
ORDER = """MoonPay
Buy 0,00123 BTC
Order complete.
Order created 2024-06-07 14:10
Order completed 2024-06-07 14:15
Total kr1 000,00"""


class ReceiptQueue(TestCase):
    setUp = test_receipt_match.ReceiptMatch.setUp
    add = test_receipt_match.ReceiptMatch.add
    link = test_receipt_match.ReceiptMatch.link
    send = test_archive.Archive.send
    get = test_archive.Archive.get

    def scan(self, text, data=b"%PDF-1.6"):
        res = self.send("/underlag", action="upload", original=(BytesIO(data), "test.pdf"))
        self.assertEqual(res.status_code, 200)
        digest = res.json["digest"]
        with patch("app.documents.extract", return_value=text):
            result = self.send("/arkiv/tolka", digest=digest, analyze="1", central="1")
        self.assertEqual(result.status_code, 200, result.text)
        return digest, result.json

    def test_foreign_purchase_without_clock(self):
        event = self.add("0.00123", "100", currency="EUR", sek="1110", rate="11.1", observed="2024-06-07")
        text = "MoonPay\nYou bought 0.00123 BTC\nTotal paid €100\n2024-06-07\nStatus Completed"
        key, result = self.scan(text)
        self.assertEqual(result["analysis"]["purchase_day"], "2024-06-07")
        self.assertEqual(result["analysis"]["stamp"], "")
        self.assertEqual(result["automatic"], event)
        html = self.get("/granskning?year=2024").text
        self.assertIn('data-fx="EUR"', html)
        self.assertIn('Sparad kurs · Riksbanken 2024-06-07', html)

    def test_distinct_currencies_and_equal_purchases(self):
        for currency in ("EUR","EUR","USD","SEK"):
            self.add("0.00123", "100", currency=currency, sek="1110")
        _, result = self.scan(ORDER.replace("kr1 000,00","100 EUR"))
        self.assertIsNone(result["automatic"])
        from app.receipt_queue import Queue
        queue = Queue(self.db)
        self.assertEqual(queue.evaluate(next(iter(queue.files)))[0], [1,2])

    def test_card_charge_requires_review(self):
        event = self.add("0.00123", "100", currency="EUR", sek="1110", rate="11.1", observed="2024-06-07")
        key, result = self.scan(ORDER.replace("kr1 000,00","100 EUR") + "\nAmount charged 1150 SEK")
        self.assertIsNone(result["automatic"])
        with self.db:
            archive.link(self.db, key, "event", event)
        self.assertIn("Debiterat SEK skiljer sig", self.get("/granskning?year=2024").text)
        self.assertIn("Debiterat SEK skiljer sig", self.get("/granskning?year=2025").text)
        self.assertEqual(self.db.execute("SELECT sek FROM events").fetchone()[0], "1110")

    def test_reread_foreign_without_changing_links(self):
        import json
        event = self.add("0.00123", "100", currency="EUR", sek="1110", rate="11.1", observed="2024-06-07")
        key, _ = self.scan(ORDER.replace("kr1 000,00","100 EUR"))
        with self.db:
            fact = json.loads(self.db.execute("SELECT payload FROM doc_facts").fetchone()[0])
            for k in ("fx_read","foreign","purchase_day","currency"):
                fact.pop(k, None)
            self.db.execute("UPDATE doc_facts SET payload=?", (json.dumps(fact),))
        before = archive.linked(self.db)
        self.assertIn('id="fx-scan"',self.get("/underlag").text)
        with patch("app.documents.extract", return_value=ORDER.replace("kr1 000,00","100 EUR")):
            result = self.send("/arkiv/tolka",digest=key,analyze="1",fx_refresh="1")
        self.assertEqual(result.json["analysis"]["currency"], "EUR")
        self.assertNotIn('id="fx-scan"',self.get("/underlag").text)
        self.assertEqual(before, archive.linked(self.db))
        self.assertEqual(self.db.execute("SELECT sek FROM events WHERE id=?", (event,)).fetchone()[0],"1110")

    def test_bank_proposes_only_same_currency(self):
        self.add("0.00123","100",currency="USD",sek="940")
        event = self.add("0.00123","100",currency="EUR",sek="1110")
        key,result = self.scan("Revolut\nCard payment\n2024-06-07\nCompleted\nOriginal amount 100 EUR\nCharged 1110 SEK")
        from app.receipt_queue import Queue
        self.assertEqual(Queue(self.db).evaluate(key)[0], [event])
        self.assertIsNone(result["automatic"])

    def test_auto_and_undo(self):
        event = self.add("0.001","510")
        key, result = self.scan(RAMP)
        self.assertEqual(result["automatic"], event)
        self.assertIn("Automatiskt kopplade · 1", self.get("/underlag").text)
        self.assertEqual(self.scan(RAMP)[1]["existing"], [event])
        snapshot = verification.states(self.db)[event]["key"]
        result = self.send("/underlag",action="unlink",digest=key,event=event,snapshot=snapshot)
        self.assertEqual(result.status_code,303)
        self.assertIsNone(self.scan(RAMP)[1]["automatic"])
        self.assertFalse(archive.linked(self.db))

    def test_moonpay_two_equal_purchases(self):
        self.add("0.00123","1000",stamp="2024-06-07 14:10")
        self.add("0.00123","1000",stamp="2024-06-07 16:40")
        key, result = self.scan(ORDER)
        self.assertEqual(result["analysis"]["sek"],"1000")
        self.assertIsNone(result["automatic"])
        self.assertIn("Flera möjliga transaktioner",self.get("/underlag").text)
        self.assertFalse(archive.linked(self.db))

    def test_verified_unchanged(self):
        event = self.add("0.001","510")
        with self.db:
            verification.apply(self.db,event,dict(action="verify",checked="yes",
                               snapshot=verification.states(self.db)[event]["key"]))
        self.assertIsNone(self.scan(RAMP)[1]["automatic"])
        self.assertTrue(verification.states(self.db)[event]["verified"])
        self.assertIn("kräver ditt godkännande",self.get("/underlag").text)

    def test_payment_by_txid(self):
        self.add("1","1000",stamp="2024-06-05 10:00")
        event = self.add("0.0034567","2345.60",kind="Sälj")
        self.link(event,atoms=-345670)
        text = "Exodus\nSent 0.0034567 BTC\nStatus Complete\n2024-06-07 09:17\nTransaction ID "
        self.assertIsNone(self.scan(text+test_receipt_match.OTHER)[1]["automatic"])
        self.assertEqual(self.scan(text+test_receipt_match.TXID,b"%PDF-1.6 new")[1]["automatic"],event)

    def test_no_guessing(self):
        self.add("0.001","510")
        for text in [RAMP.replace("completed","pending"),RAMP.replace("510","512"),
                     RAMP.replace("7 jun","8 jun"), "Google Pay\n510 kr"]:
            self.assertIsNone(self.scan(text)[1]["automatic"])
        self.assertFalse(archive.linked(self.db))

    def test_delivery_needs_matching_summary(self):
        event = self.add("0.00123456", "627.28")
        updates = """¢ Transaction completed JF
BOUGHT 0,00123456 BTC
for 627,28 kr
Updates Summary
iv) Transaction created 11:52
iv) Payment confirmed 11:52
iv) Crypto delivered 12:01
Your BTC is now available in your wallet.
Rate 1BTC = 500 000,00 kr"""
        name = "Screenshot_20240607_120111_Ramp Network.jpg"
        digest = self.send("/underlag", action="upload", original=(BytesIO(b"\xff\xd8\xfftest"), name)).json["digest"]

        def read(text):
            with patch("app.documents.extract", return_value=text):
                return self.send("/arkiv/tolka", digest=digest, analyze="1", central="1").json

        first = read(updates)
        self.assertIsNone(first["automatic"])
        self.assertTrue(first["retry_delivery"], first)
        self.assertIn("Okopplad · Visa förslag", self.get("/underlag").text)
        self.assertEqual(self.scan(RAMP.replace("00100000","00123456").replace("510,00","627,28"))[1]["automatic"], event)
        for bad in (updates.replace("500 000","600 000"), updates.replace("12:01","12:03"),
                    updates + "\nRefunded", updates.replace("627","628")):
            self.assertIsNone(read(bad)["automatic"])
        self.assertEqual(read(updates)["automatic"], event)
        self.assertEqual(len(archive.linked(self.db)[event]), 2)
        self.assertIn("Senast uppladdat", self.get("/underlag").text)
        self.assertNotIn("Okopplad · Visa förslag", self.get("/underlag").text)
