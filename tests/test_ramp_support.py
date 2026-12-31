from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from app import archive, verification
from tests import test_archive, test_receipt_match

SUMMARY = (
    test_receipt_match.RAMP
    + """
Paid with Google Pay
Created 7 jun. 2024 11:35
Transaction ID abcdef...654321"""
)
GOOGLE = """11:36
Ramp Swaps Ltd
510,00 kr
fredag 7 jun. kl. 11:35
Transaktions-id"""
BANK = """11:37
Reserverat belopp
Ramp Swaps Ltd
Belopp Datum
-510,00 2024-06-07"""
PICK = """11:35
Buy Sell Swap
510 65 SEK
Buy Bitcoin
0.00100000
600 kr 1000 kr
Saving 4,00 kr @ 1,00 BTC = 500 000,00 kr
Continue"""
ORDER = """11:35
Order summary
Quote refreshes in 15s
Buy 0.00100000 BTC
Send to
Exodus Wallet
Google Pay
510,00 KR"""
PAID = """11:35
BUY 0,00100000 BTC
for 510,00 kr
Transaction created 11:35
Payment confirmed 11:35
Crypto delivery in progress 11:35"""
PROGRESS = """11:45
In progress
BUY 0,00100000 BTC
for 510,00 kr
Total 510,00 kr
Fees & Promo illegible 10,00 kr
Rate 1BTC = 500 000,00 kr
Amount 0,00100000 BTC
Service provider Ramp Swaps (Ireland) Ltd.
Created 7 jun. 2024 11:35
Completed -
Transaction ID abcdef...654321"""


class Support(TestCase):
    setUp = test_receipt_match.ReceiptMatch.setUp
    add = test_receipt_match.ReceiptMatch.add
    send = test_archive.Archive.send
    get = test_archive.Archive.get

    def scan(self, text, clock, source="Ramp Network", central="1"):
        name = f"Screenshot_20240607_{clock}_{source}.jpg"
        data = b"\xff\xd8\xff" + text.encode()
        key = self.send(
            "/underlag", action="upload", original=(BytesIO(data), name)
        ).json["digest"]
        with patch("app.documents.extract", side_effect=lambda b: b[3:].decode()):
            result = self.send("/arkiv/tolka", digest=key, analyze="1", central=central)
        self.assertEqual(result.status_code, 200)
        return result.json["automatic"]

    def purchase(self):
        event = self.add("0.001", "510")
        self.assertEqual(self.scan(SUMMARY, "120154"), event)
        return event

    def test_six_screens_are_support_only(self):
        event = self.purchase()
        before = list(self.db.execute("SELECT * FROM events"))
        for text, clock, app in [
            (PICK, "113501", "Ramp Network"),
            (ORDER, "113522", "Ramp Network"),
            (PAID, "113555", "Ramp Network"),
            (GOOGLE, "113613", "Google Play services"),
            (BANK, "113711", "Swedbank"),
            (PROGRESS, "114509", "Ramp Network"),
        ]:
            with self.subTest(clock=clock):
                self.assertEqual(self.scan(text, clock, app), event)
        self.assertEqual(len(archive.linked(self.db)[event]), 7)
        self.assertEqual(before, list(self.db.execute("SELECT * FROM events")))
        self.assertFalse(verification.states(self.db)[event]["verified"])
        self.assertFalse(list(self.db.execute("SELECT * FROM cash_charges")))
        self.assertIn(
            "Kompletterande bild · Swedbank · reservation", self.get("/underlag").text
        )

    def test_missing_receipt_and_exclusion(self):
        self.assertIsNone(self.scan(BANK, "113711", "Swedbank"))
        event = self.purchase()
        self.assertIsNone(self.scan(BANK, "113711", "Swedbank", "0"))
        self.assertEqual(self.scan(BANK, "113711", "Swedbank"), event)
        key = self.db.execute(
            "SELECT digest FROM originals WHERE name LIKE '%Swedbank.jpg'"
        ).fetchone()[0]
        with self.db:
            archive.manage(self.db, key, {"action": "unlink", "event": event})
        self.assertIsNone(self.scan(BANK, "113711", "Swedbank"))

    def test_ambiguous_or_reviewed(self):
        event = self.purchase()
        with self.db:
            verification.apply(
                self.db,
                event,
                {
                    "action": "verify",
                    "checked": "yes",
                    "snapshot": verification.states(self.db)[event]["key"],
                },
            )
        self.assertIsNone(self.scan(PICK, "113501"))
        with self.db:
            verification.apply(
                self.db,
                event,
                {
                    "action": "undo",
                    "snapshot": verification.states(self.db)[event]["key"],
                },
            )
        self.add("0.001", "510", stamp="2024-06-07 12:07")
        self.assertIsNone(self.scan(PICK, "113501"))
        self.assertIsNone(self.scan(GOOGLE, "113613", "Google Play services"))

    def test_reject_inconsistent_evidence(self):
        self.purchase()
        for text, clock, app in [
            (PICK.replace("510", "511"), "113501", "Ramp Network"),
            (ORDER.replace("00100000", "00101000"), "113522", "Ramp Network"),
            (PAID + "\nFailed", "113555", "Ramp Network"),
            (GOOGLE.replace("11:35", "11:33"), "113613", "Google Play services"),
            (BANK.replace("06-07", "06-06"), "113711", "Swedbank"),
            (BANK, "113511", "Swedbank"),
            (PROGRESS.replace("abcdef", "ghijkl"), "114509", "Ramp Network"),
        ]:
            self.assertIsNone(self.scan(text, clock, app))
