from contextlib import closing
from decimal import Decimal as D
from unittest import TestCase
from app import charges, web
from tests import test_edits, test_journal, test_watch

ASK = "bekräfta avgiften i kryssrutan"


class SaleAmount(TestCase):
    def amount(self, basis=None, kind="Sälj", currency="SEK", value="1000", fee="12.345", atoms=100):
        form = {} if basis is None else {"sale_basis": basis}
        return charges.sale_amount(form, kind, currency, D(value), D(fee), atoms)

    def test_basis(self):
        self.assertEqual(self.amount(), 1000)
        self.assertEqual(self.amount("before"), 1000)
        self.assertEqual(self.amount("after"), D("1012.345"))
        self.assertEqual(self.amount("before", currency="EUR"), 1000)
        self.assertEqual(self.amount("", atoms=0, fee="0"), 1000)
        self.assertEqual(self.amount("after", kind="Köp"), 1000)

    def test_refused(self):
        for text, args in [
            ("Välj om", dict(basis="")),
            ("Välj om", dict(basis="fel")),
            ("i kronor", dict(basis="after", currency="EUR")),
            ("i kronor", dict(basis="after", currency="USD")),
            ("Ange nätverksavgiften", dict(basis="after", atoms=0, fee="0")),
            ("värde i SEK", dict(basis="after", fee="0")),
            ("positivt tal", dict(basis="after", value="999999999999")),
        ]:
            with self.subTest(args), self.assertRaisesRegex(ValueError, text):
                self.amount(**args)


class Guard(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post
    report = test_journal.Journal.report

    def save(
        self,
        charge="",
        category="Handelsavgift",
        currency="SEK",
        sek="1000",
        original="1000",
        atoms=100,
        fee="50",
        kind="Sälj",
        stored=False,
        **form
    ):
        with closing(web.connect()) as db:
            event = db.execute(
                """INSERT INTO events(token,asset,stamp,kind,instant,atoms,original,currency,sek,fee_atoms,fee_value,source)
                VALUES('t','BTC','2024-06-07 12:00',?,'2024-06-07T10:00:00+00:00',1000,?,?,?,?,?,'Manuellt')""",
                (kind, original, currency, sek, atoms, fee),
            ).lastrowid
            charges.save(
                db,
                event,
                dict(form, cash_charge=charge, charge_category=category, currency=currency),
                kind,
                D(original),
                "Manuellt",
                stored=stored,
            )
            return db.execute("SELECT count(*) FROM cash_charges").fetchone()[0]

    def test_accepted(self):
        self.assertEqual(self.save(), 0)
        self.assertEqual(self.save("10"), 1)
        self.assertEqual(self.save("200", atoms=0, fee="0"), 1)
        self.assertEqual(self.save("900", kind="Köp", atoms=0, fee="0"), 1)

    def test_doubtful(self):
        for args in [
            dict(charge="200.01", atoms=0, fee="0"),
            dict(charge="50"),
            dict(charge="51"),
            dict(charge="5", currency="EUR", original="100"),
            dict(charge="10", category="Nätverksavgift"),
            dict(fee="201"),
        ]:
            with self.subTest(args):
                with self.assertRaisesRegex(ValueError, ASK):
                    self.save(**args)
                self.save(**args, confirm_charge="1")
                self.save(**args, stored=True)

    def test_duplicate(self):
        for args in [dict(charge="50"), dict(charge="5", currency="EUR", original="100")]:
            with self.subTest(args), self.assertRaisesRegex(ValueError, "både pengar och krypto"):
                self.save(**args, category="Nätverksavgift", confirm_charge="1")
        self.assertEqual(self.save("50", category="Nätverksavgift", stored=True), 1)

    def test_old_form_and_explanation(self):
        self.post("Köp", "1", "1000", cash_charge="5", charge_category="Handelsavgift")
        self.assertEqual(
            self.post(
                "Sälj",
                "0.5",
                "1000",
                fee="0.01",
                fee_value="20",
                cash_charge="3",
                charge_category="Handelsavgift",
            ).status_code,
            303,
        )
        report = self.report()
        self.assertEqual(report["price"], 1000)
        with closing(web.connect()) as db:
            lines = charges.annual(db, {"BTC": report})["lines"]
        effects = {x["label"]: x["effect"] for x in lines}
        self.assertIn("omkostnadsbeloppet", effects["Köpavgift"])
        self.assertIn("Redan avdragen från säljbeloppet", effects["Säljavgift"])
        self.assertIn("Summan av försäljningspriserna ändras inte", effects["Nätverksavgift"])

    def test_page(self):
        page = self.client.get("/?asset=BTC", auth=self.auth).text
        self.assertIn('name="sale_basis"', page)
        self.assertIn("Handelsavgift i pengar ingår redan i beloppet", page)
        self.assertNotIn('name="confirm_charge"', page)


class Inbox(TestCase):
    setUp = test_watch.WatchTest.setUp
    post = test_watch.WatchTest.post
    sync = test_watch.WatchTest.sync
    sale = dict(test_watch.TX, kind="out", atoms=-10001000, fee=1000)
    fields = dict(txid=sale["txid"], kind="Sälj", currency="SEK", original="1000", fee_value="20")

    def book(self):
        self.post(kind="Köp", currency="SEK", original="500", units="1", stamp="2024-06-01T12:00")
        self.sync(self.sale)

    def test_required_choice(self):
        self.book()
        page = self.client.get(self.url + "&scope=all", auth=self.auth).text
        self.assertIn('<select name="sale_basis" required>', page)

    def test_net(self):
        self.book()
        self.assertIn("Välj om säljbeloppet", self.post(**self.fields, sale_basis="").text)
        self.assertEqual(self.post(**self.fields, sale_basis="after").status_code, 303)
        with closing(web.connect()) as db:
            self.assertEqual(D(web.rows(db, "BTC")[1]["sek"]), 1020)

    def test_confirmation(self):
        self.book()
        doubtful = dict(self.fields, fee_value="300", sale_basis="before")
        self.assertIn('name="confirm_charge"', self.post(**doubtful).text)
        self.assertEqual(self.post(**doubtful, confirm_charge="1").status_code, 303)


class Editor(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post
    report = test_journal.Journal.report
    form = test_edits.Editor.form
    send = test_edits.Editor.send
    save = test_edits.Editor.save
    url = "/andra?asset=BTC&year=2024&id=2"

    def sell(self, **extra):
        self.post("Köp", "1", "500", "2024-06-01T12:00")
        self.assertEqual(
            self.post("Sälj", "0.5", "1000", fee="0.01", fee_value="20", **extra).status_code, 303
        )

    def test_shows_gross(self):
        self.sell()
        page = self.client.get(self.url, auth=self.auth).text
        self.assertIn('name="original" inputmode="decimal" value="1000"', page)
        self.assertIn('value="before" selected', page)
        self.assertIn("Sparat bruttobelopp", page)

    def test_manual_net_then_edit(self):
        self.sell(sale_basis="after")
        self.assertEqual(self.report()["price"], 1020)
        self.assertIn('value="1020.00"', self.client.get(self.url, auth=self.auth).text)
        self.save(entry="2", sale_basis="before", note="Test")
        self.assertEqual(self.report()["price"], 1020)
        self.save(entry="2", sale_basis="after", original="900")
        self.assertEqual(self.report()["price"], 920)
        self.save(entry="2", sale_basis="after")  # Only the choice changed.
        self.assertEqual(self.report()["price"], 940)

    def test_confirm_once(self):
        self.sell()
        data = self.form(entry="2", sale_basis="before", fee_value="300")
        self.assertIn('name="confirm_charge"', self.send(data).text)
        self.save(entry="2", sale_basis="before", fee_value="300", confirm_charge="1")
        self.save(entry="2", sale_basis="before", note="Test")
        self.save("undo", version="2")

    def test_old_doubtful_entry(self):
        self.sell()
        with closing(web.connect()) as db, db:
            db.execute("INSERT INTO cash_charges VALUES(2,'Nätverksavgift','20','SEK')")
        self.save(entry="2", note="Test")
        self.save("undo", version="1")
        self.save("batch", entry="2", wallet="Test")
        self.assertIn("både pengar och krypto", self.send(self.form(entry="2", original="1100")).text)
