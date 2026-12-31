from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from app import archive, verification
from tests import test_archive, test_receipt_match

PENDING = """11:53
Sending
to
Example
Status Pending
Amount 0.00123456 BTC
Date A few seconds ago
Transaction ID 0123...cdef
Network Bitcoin | BTC
Fee 5.10 kr
Now 500.22 kr"""
COMPLETE = (
    PENDING.replace("11:53", "12:04")
    .replace("Status Pending", "Status Complete")
    .replace("A few seconds ago", "Jun 7, 2024, 12:01 PM")
    .replace("0123...cdef", "")
)
QUOTE = "You're sending 0.00123456 BTC (kr500.00)\nBitcoin Network Fee"
CONFIRM = "Sending\nkr500.00\n0.00123456 BIC\nTo address\nExample\nNetwork Fee\n0.000004 BTC / kr2.00"
SENT = "Sent!\nYou sent 0.00123456 BTC."
BOOST = "Accelerate Transaction?\nYou'll pay an additional kr3.10 to increase the network fee and speed up the transaction"
PHONE = "Screenshot_20240607_115322_Exodus.jpg"
FINAL = "Screenshot_20240607_120422_Exodus.jpg"
PHOTO = "20240607_114500.jpg"
SPEED = "20240607_115219.jpg"


class ExodusSupport(TestCase):
    add = test_receipt_match.ReceiptMatch.add
    link = test_receipt_match.ReceiptMatch.link
    send = test_archive.Archive.send
    get = test_archive.Archive.get

    def setUp(self):
        test_receipt_match.ReceiptMatch.setUp(self)
        self.add("0.01", "2000", stamp="2024-06-05 11:00")
        self.event = self.add(
            price="505.17", kind="Sälj", fee_atoms=1000, fee_value="5.17"
        )
        self.link(self.event, atoms=-124456, fee=1000)

    def scan(self, name, text, central="1"):
        data = b"\xff\xd8\xff" + name.encode() + text.encode()
        k = self.send(
            "/underlag", action="upload", original=(BytesIO(data), name)
        ).json["digest"]
        with (
            patch(
                "app.documents.extract",
                return_value=text if "Exodus" in name else "noise",
            ),
            patch("app.documents.screen_text", return_value=text),
        ):
            result = self.send("/arkiv/tolka", digest=k, analyze="1", central=central)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json["automatic"]

    def test_batch(self):
        before = list(self.db.execute("SELECT * FROM events"))
        self.assertIsNone(self.scan(PHOTO, QUOTE))
        self.assertIsNone(self.scan(SPEED, BOOST))
        for name, text in [
            (PHONE, PENDING),
            (FINAL, COMPLETE),
            (PHOTO, QUOTE),
            ("20240607_114531.jpg", QUOTE),
            ("20240607_114544.jpg", CONFIRM),
            ("20240607_114609.jpg", SENT),
            (SPEED, BOOST),
        ]:
            with self.subTest(name=name):
                self.assertEqual(self.scan(name, text), self.event)
        self.assertEqual(len(archive.linked(self.db)[self.event]), 7)
        self.assertEqual(before, list(self.db.execute("SELECT * FROM events")))
        self.assertFalse(verification.states(self.db)[self.event]["verified"])

    def test_no_guessing(self):
        self.assertIsNone(self.scan("EJ " + PHONE, PENDING))
        self.assertIn("Märkt EJ", self.get("/underlag").text)
        self.assertIsNone(self.scan(PHONE, PENDING.replace("0123", "5678")))
        self.assertIsNone(self.scan(FINAL, COMPLETE.replace("12:01", "12:02")))
        self.assertIsNone(self.scan(PHONE, PENDING, "0"))
        self.assertEqual(self.scan(PHONE, PENDING), self.event)
        self.assertIsNone(self.scan(PHOTO, QUOTE.replace("500.00", "600.00")))
        self.assertIsNone(self.scan(PHOTO, SENT.replace("123456", "123455")))
        self.assertIsNone(self.scan(SPEED, BOOST))
        self.assertEqual(self.scan(PHOTO, CONFIRM), self.event)
        self.assertIsNone(self.scan(SPEED, BOOST.replace("3.10", "6.10")))
        self.assertIsNone(self.scan("20240607_113322.jpg", BOOST))

    def test_ambiguity_and_verified(self):
        other = self.add(price="505.17", kind="Sälj", fee_atoms=1000, fee_value="5.17")
        self.link(other, txid=test_receipt_match.OTHER, atoms=-124456, fee=1000)
        self.assertIsNone(self.scan(FINAL, COMPLETE))
        self.assertEqual(self.scan(PHONE, PENDING), self.event)
        self.assertIsNone(self.scan(PHOTO, QUOTE))
        with self.db:
            verification.apply(
                self.db,
                self.event,
                {
                    "action": "verify",
                    "checked": "yes",
                    "snapshot": verification.states(self.db)[self.event]["key"],
                },
            )
        self.assertIsNone(self.scan(PHONE, PENDING + "\nNote"))
        self.assertTrue(verification.states(self.db)[self.event]["verified"])
