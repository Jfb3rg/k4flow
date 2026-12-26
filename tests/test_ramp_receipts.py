from contextlib import closing
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from app import archive, documents, edits, web
from tests import test_journal, test_years

RECEIPT = """Transaction completed
BOUGHT 0,00100000 BTC
for 510,00 kr
Total 510,00 kr
Fees & Promo illegible 10,00 kr
Rate 1BTC = 500 000,00 kr
You received
Amount 0,00100000 BTC
Service provider Ramp Swaps (Ireland) Ltd.
Completed 7 jun. 2024 12:01"""


class Ramp(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post
    report = test_journal.Journal.report

    def send(self, path, **args):
        with self.client.session_transaction() as state:
            args["token"] = state["token"]
        return self.client.post(path, auth=self.auth, data=args)

    def upload(self, keep=True):
        self.client.get("/", auth=self.auth)
        with patch.object(documents, "extract", return_value=RECEIPT):
            return self.send(
                "/dokument",
                file=(BytesIO(b"%PDF-test"), "receipt.pdf"),
                keep_original="1" if keep else "",
            ).text

    def preview(self, keep=True):
        self.assertIn("Köpet finns redan", self.upload(keep))
        with self.client.session_transaction() as state:
            return state["ramp_preview"]["nonce"]

    def test_matched(self):
        self.post("Köp", "0.001", "510")
        nonce = self.preview()
        with closing(web.connect()) as db:
            prior = edits.states(db, "BTC")[1]
            self.assertFalse(prior["charge"])
        self.assertEqual(
            self.send("/ramp/avgift", nonce=nonce, checked="yes", fee="99").status_code,
            303,
        )
        self.assertEqual(
            self.send("/ramp/avgift", nonce=nonce, checked="yes").status_code, 409
        )
        self.assertIn("redan en avgift", self.upload())
        self.assertEqual(self.report()["cost"], 510)
        with closing(web.connect()) as db, db:
            data = edits.states(db, "BTC")
            self.assertEqual(list(data), [1])
            self.assertEqual(data[1]["charge"]["amount"], "10.00")
            self.assertEqual(dict(data[1], charge=None), prior)
            self.assertEqual(archive.linked(db)[1], {archive.fingerprint(b"%PDF-test")})
            edits.undo(db, "BTC", data, edits.logbook(db, "BTC")[0]["id"])
        self.preview()

    def test_chain_and_archived(self):
        self.post("Köp", "0.001", "510")
        with closing(web.connect()) as db, db:
            db.execute(
                "INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind,event) VALUES('BTC','test',1717754400,100000,0,'in',1)"
            )
            key, _ = archive.save(db, "original.jpg", b"\xff\xd8\xfftest")
            archive.link(db, key, "event", 1)
        self.client.get("/", auth=self.auth)
        with patch.object(documents, "extract", return_value=RECEIPT):
            self.assertIn(
                "Köpet finns redan", self.send("/dokument", archived=key).text
            )
        with self.client.session_transaction() as state:
            nonce = state["ramp_preview"]["nonce"]
        self.assertEqual(
            self.send("/ramp/avgift", nonce=nonce, checked="yes").status_code, 303
        )
        with closing(web.connect()) as db:
            self.assertEqual(db.execute("SELECT event FROM inbox").fetchone()[0], 1)
            self.assertEqual(archive.linked(db)[1], {key})
            self.assertEqual(
                db.execute("SELECT count(*) FROM cash_charges").fetchone()[0], 1
            )

    def test_year_closed(self):
        self.post("Köp", "0.001", "510")
        test_years.YearMarks.mark(self, 2024)
        self.assertIn("klarmarkerade", self.upload())

    def test_other_receipts(self):
        from app import ramp

        for other in (
            RECEIPT.replace("BTC", "SOL"),
            RECEIPT.replace("kr", "EUR"),
            "MoonPay\nYou buy BTC\nProcessing fee\nNetwork fee",
            "Exodus\nTransfer from Ramp Network",
        ):
            self.assertIsNone(ramp.receipt(other))

    def test_near_match(self):
        self.post("Köp", "0.00100001", "510")
        self.assertIn("Möjlig dubblett", self.upload())

    def test_discount(self):
        free = RECEIPT.replace("510,00", "500,00").replace(" 10,00 kr", " 0,00 kr")
        self.assertEqual(documents.suggestions(free)[0]["fee"], "")
        big = RECEIPT.replace("510,00", "1 510,00").replace(
            "illegible 10,00", "1 010,00"
        )
        self.assertEqual(documents.suggestions(big)[0]["fee"], "1010.00")

    def test_stale(self):
        self.post("Köp", "0.001", "510")
        nonce = self.preview(False)
        with closing(web.connect()) as db, db:
            db.execute("UPDATE events SET stamp='2024-06-07 12:02'")
        self.assertIn(
            "ändrats", self.send("/ramp/avgift", nonce=nonce, checked="yes").text
        )
        with closing(web.connect()) as db:
            self.assertFalse(db.execute("SELECT * FROM cash_charges").fetchall())

    def test_unmatched_and_conflict(self):
        html = self.upload()
        self.assertIn('value="10.00"', html)
        self.assertIn('value="510.00"', html)
        self.post("Köp", "0.001", "520")
        self.assertIn("samma BTC-antal", self.upload())
        self.post("Köp", "0.001", "510", stamp="2024-06-07T12:15")
        self.assertIn("Flera möjliga", self.upload())

    def test_fee_formats(self):
        for fee in (
            "Fees 10,00 kr",
            "Fees Promo 23,99 kr 10,00 kr",
            "Fees Promo 10,00 kr",
        ):
            self.assertEqual(
                documents.suggestions(
                    RECEIPT.replace("Fees & Promo illegible 10,00 kr", fee)
                )[0]["fee"],
                "10.00",
            )

    def test_reject(self):
        for bad in [
            "Buy Bitcoin\nQuote refreshes",
            "Saving on your next transaction\nYou buy 0,1 BTC\nBTC value\nProcessing fee\nNetwork fee",
            RECEIPT * 2,
            RECEIPT + "\nOn hold",
            RECEIPT.replace("Transaction completed", "In progress"),
            RECEIPT.replace("10,00 kr\nRate", "15,00 kr\nRate"),
            RECEIPT.replace("Amount 0", "Amount 1"),
            RECEIPT.replace("Total 510", "Total 610"),
            RECEIPT.replace("jun", "xyz"),
        ]:
            with self.assertRaises(ValueError):
                documents.suggestions(bad)
