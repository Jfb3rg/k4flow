from contextlib import closing
from decimal import Decimal as D
from unittest import TestCase
from app import backups, charges, legacy, past, readers, web, years
from app.imports import digest
from tests import test_journal, test_diagnostics
from tests.test_import_fixes import k4


class Past(TestCase):
    setUp = test_journal.Journal.setUp
    report = test_journal.Journal.report
    post = test_journal.Journal.post
    seed = test_diagnostics.History.seed
    path = "/planbocker?asset=BTC&year=2024"
    decl = "/deklaration?year=2024"
    fee = "/bekrafta-avgift?year=2024"

    def get(self, path):
        r = self.client.get(path, auth=self.auth)
        self.assertEqual(r.status_code, 200)
        return r.text

    def send(self, url, **form):
        self.get(self.path)
        with self.client.session_transaction() as s:
            form["token"] = s["token"]
        return self.client.post(url, auth=self.auth, data=form, follow_redirects=True).text

    def account(self, **other):
        with closing(web.connect()) as db:
            form = dict(
                action="past_save",
                name="Revolut",
                destination="Exodus",
                emptied="2024",
                snapshot=digest(past.accounts(db, "BTC")),
            )
        return self.send(self.path, **{**form, **other})

    def history(self):
        raw = k4(
            dict(A="2024-01-03", C="Köp", E="1.000000004", F=1000),
            dict(A="2024-12-31", C="Justering", H="0.000000004"),
        )
        with closing(web.connect()) as db, db:
            legacy.apply(legacy.prepare(db, readers.parse(raw, "example.xlsx")), db, True)

    def form(self):
        with closing(web.connect()) as db:
            event, r = next(iter(past.reviews(db, "BTC", 2024).items()))
        return dict(
            snapshot=r["snapshot"],
            asset="BTC",
            event=str(event),
            previous=r["reviewed"] or "",
            confirm="yes",
            action="review_adjustment",
        )

    def test_adjustment_reviewed_separately(self):
        self.history()
        html = self.get("/?asset=BTC&year=2024")
        self.assertIn("0 av 1 verifierade", html)
        self.assertIn("Återstår att granska · 1", html)
        self.assertIn("Justeringar granskas separat", html)

    def test_account(self):
        self.assertIn("Tömt 2024", self.account())
        self.assertIn("Kontot finns redan", self.account(name="REVOLUT"))
        self.assertIn("Välj året", self.account(emptied="2099"))
        self.assertIn("ändrats", self.account(snapshot="bad"))
        self.assertIn("Tömning ej bekräftad", self.account(target="1", emptied=""))
        self.assertNotIn("Revolut →", self.get(self.path.replace("BTC", "SOL")))
        with closing(web.connect()) as db:
            for t in ("events", "watches", "wallets", "inbox"):
                self.assertEqual(db.execute("SELECT COUNT(*) FROM " + t).fetchone()[0], 0)
        self.assertIn("Bekräfta borttagningen", self.account(action="past_remove", target="1"))
        self.assertIn("Anteckningen togs bort", self.account(action="past_remove", target="1", confirm="yes"))

    def test_review(self):
        self.history()
        self.seed()
        self.account()
        page = self.get(self.decl)
        for word in (
            "1,000000004 BTC",
            "0,000000004 BTC",
            "Saldona stämmer",
            "Mottaget under året",
            "Revolut",
        ):
            self.assertIn(word, page)
        data = self.form()
        with closing(web.connect()) as db:
            before = years.states(db, 2026)[2024]["fingerprint"]
        self.assertIn("Granskad som saldojustering", self.send(self.decl, **data))
        self.assertNotIn("Markera som granskad", self.get(self.decl))
        self.assertIn("Underlaget har ändrats", self.send(self.decl, **data))
        with closing(web.connect()) as db:
            self.assertEqual(before, years.states(db, 2026)[2024]["fingerprint"])
            self.assertFalse(charges.annual(db, {"BTC": self.report()})["totals"])
            name = backups.create(db, web.DB)
            backups.reset(db, web.DB, False)
            self.assertFalse(past.accounts(db, "BTC"))
            backups.restore(db, web.DB, name)
            self.assertEqual(len(past.accounts(db, "BTC")), 1)
        self.assertIn("Granskad ", self.get(self.decl))
        self.assertIn(
            "Markera som granskad", self.send(self.decl, **dict(self.form(), action="reopen_adjustment"))
        )
        self.assertEqual(self.report()["qty"], D("1"))

    def test_stale(self):
        self.history()
        old = self.form()
        self.account()
        self.assertIn("Underlaget har ändrats", self.send(self.decl, **old))
        self.send(self.decl, **self.form())
        self.post("Köp", "0.1", "50")
        self.assertIn("Markera som granskad", self.get(self.decl))

    def test_verified(self):
        self.post("Köp", "1", "1000", cash_charge="10", charge_category="Handelsavgift")
        with closing(web.connect()) as db:
            snap = charges.annual(db, {"BTC": self.report()})["lines"][0]["snapshot"]
        args = dict(action="verify", confirm="yes", snapshot=snap)
        self.assertIn("Underlaget har ändrats", self.send(self.fee.replace("2024", "2025"), **args))
        self.assertIn("Ångra bekräftelse", self.send(self.fee, **args))
        self.assertIn("Bekräftelsen togs bort", self.send(self.fee, action="undo", snapshot=snap))
        self.send(self.fee, **args)
        with closing(web.connect()) as db, db:
            name = backups.create(db, web.DB)
            backups.reset(db, web.DB, False)
            self.assertFalse(db.execute("SELECT * FROM fee_confirmations").fetchall())
            backups.restore(db, web.DB, name)
            self.assertIn("Ångra bekräftelse", self.get("/oversikt?year=2024"))
            db.execute("UPDATE cash_charges SET amount='11'")
        self.assertNotIn("Ångra bekräftelse", self.get("/oversikt?year=2024"))
        self.assertEqual(self.report()["cost"], 1000)

    def test_scope_and_fee_changes(self):
        self.history()
        self.send(self.decl, **self.form())
        self.account(emptied="2025")
        self.assertIn("Granskad ", self.get(self.decl))
        self.assertNotIn("Revolut", self.get(self.decl))
        with closing(web.connect()) as db, db:
            db.execute("INSERT INTO cash_charges VALUES(1,'Handelsavgift','10','SEK')")
        self.assertIn("Markera som granskad", self.get(self.decl))
