from contextlib import closing
from decimal import Decimal as D
from unittest import TestCase

from app import charges, web
from tests import test_journal


class ChargeStatus(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post
    report = test_journal.Journal.report

    def add(self, kind, atoms=1000, sek="100", fee=0, fee_value="0", source="Manuellt", legacy=None, charge=None):
        with closing(web.connect()) as db, db:
            n = db.execute("SELECT count(*) FROM events").fetchone()[0]
            event = db.execute(
                """INSERT INTO events(token,asset,stamp,kind,instant,atoms,original,currency,sek,fee_atoms,fee_value,
                source,legacy) VALUES(?,'BTC','2024-06-07 12:00',?,?,?,?,'SEK',?,?,?,?,?)""",
                (str(n), kind, f"2024-06-07T10:00:{n:02}+00:00", atoms, sek, sek, fee, fee_value, source, legacy),
            ).lastrowid
            if charge:
                db.execute("INSERT INTO cash_charges VALUES(?,'Handelsavgift',?,'SEK')", (event, charge))

    def annual(self):
        with closing(web.connect()) as db:
            return charges.annual(db, {"BTC": self.report()})

    def status(self):
        return {x["label"]: x["status"] for x in self.annual()["lines"]}

    def page(self):
        response = self.client.get("/oversikt?year=2024", auth=self.auth)
        self.assertEqual(response.status_code, 200)
        return response.text

    def test_stated(self):
        self.add("Köp", 100000, charge="5")
        self.add("Köp", source="Revolut · Avgift enligt utdrag 1,50 SEK")
        self.add("Sälj", fee=10, fee_value="2")
        self.add("Egen flytt", 0, "3", fee=10, fee_value="3", source="Kedja")
        data = self.annual()
        self.assertEqual({x["status"] for x in data["lines"]}, {"Angiven"})
        self.assertEqual(len(data["lines"]), 4)
        self.assertEqual(data["missing"], 0)
        self.assertNotIn("Bekräftad", {w for x in data["lines"] for w in x["reason"].split()})

    def test_estimate_only_covers_value_in_sek(self):
        self.add("Köp", 100000, charge="5", source="Kedja · uppskattning Testkurs")
        self.add("Sälj", fee=10, fee_value="2", source="Kedja · uppskattning Testkurs")
        self.assertEqual(self.status(), {"Köpavgift": "Angiven", "Nätverksavgift": "Uppskattad"})

    def test_unknown(self):
        self.add("Köp", 100000)
        self.add("Sälj", fee=10, legacy='{"line": "test"}')
        self.add("Avgift", 0, "0", fee=10)
        self.add("Egen flytt", 500, "0")
        data = self.annual()
        self.assertEqual(self.status(), {"Avgift vid sälj": "Okänd", "Nätverksavgift": "Okänd"})
        self.assertEqual(data["missing"], 2)
        self.assertEqual(len(data["lines"]), 2)  # Missing fees never become lines or amounts.

    def test_adjustment_is_never_a_fee(self):
        self.add("Köp", 100000, charge="5")
        for source in ("Krypto-K4", "Krypto-K4 · uppskattning Testkurs"):
            self.add("Justering", sek="0", source=source, legacy='{"line": "test"}')
        data = self.annual()
        self.assertEqual(self.status()["Historisk justering"], "Saldojustering")
        self.assertEqual(data["adjustments"], 2)
        self.assertEqual(data["totals"], [("Köpavgift", "SEK", D(5))])
        self.assertEqual(list(data["statuses"]), [("Köpavgift", "SEK")])

    def test_mixed_total_and_page(self):
        self.add("Köp", 100000)
        self.add("Sälj", fee=10, fee_value="2")
        self.add("Sälj", fee=30, fee_value="6", source="Kedja · uppskattning Testkurs")
        self.add("Justering", sek="0", source="Krypto-K4", legacy='{"line": "test"}')
        data = self.annual()
        key = ("Nätverksavgift", "BTC")
        self.assertEqual(data["totals"], [(*key, D("0.0000004"))])
        self.assertEqual(data["statuses"][key], [("Angiven", D("0.0000001")), ("Uppskattad", D("0.0000003"))])
        page = self.page()
        self.assertIn("Underlag · Angiven 0,0000001 BTC · Uppskattad 0,0000003 BTC", page)
        self.assertIn("<span>Okänd avgift</span><b>1 post</b>", page)
        self.assertIn("<span>Saldojustering</span><b>1 post</b>", page)
        self.assertIn("aldrig en styrkt avgift", page)
        self.assertIn("<b>Uppskattad.</b>", page)

    def test_empty_page(self):
        page = self.page()
        self.assertIn("Inga särredovisade avgifter", page)
        self.assertNotIn("Okänd avgift", page)
        self.assertNotIn("<span>Saldojustering</span>", page)

    def test_edited_estimate_stays_estimated(self):
        self.add("Köp", 100000)
        self.add("Sälj", fee=10, fee_value="2", source="Kedja · uppskattning Testkurs")
        with closing(web.connect()) as db, db:
            db.execute("UPDATE events SET fee_value='3' WHERE id=2")
        self.assertEqual(self.status(), {"Nätverksavgift": "Uppskattad"})

    def test_confirmed_amount_does_not_hide_import_warning(self):
        self.add("Köp", source="Revolut · Avgift enligt utdrag 1,50 SEK")
        key = self.annual()["lines"][0]["snapshot"]
        with closing(web.connect()) as db, db:
            db.execute("INSERT INTO fee_confirmations VALUES(?)", (key,))
        self.assertIn("Ångra bekräftelse", self.page())
        page = self.client.get("/deklaration?year=2024", auth=self.auth).text
        self.assertIn("Kontrollera om avgiften ingår i bokfört belopp", page)
