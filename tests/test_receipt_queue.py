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
