"""Settlement deadlines, linked entries, and historical fee review on synthetic data."""

from contextlib import closing
from datetime import date
from decimal import Decimal as D
from unittest import TestCase
from unittest.mock import patch
import re

from app import backups, charges, exchanges, legacy, readers, web, years
from tests import test_journal, test_edits, test_years
from tests.test_import_fixes import k4


class Exchange(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post
    report = test_journal.Journal.report
    form = test_edits.Editor.form
    send = test_edits.Editor.send
    save = test_edits.Editor.save
    mark = test_years.YearMarks.mark
    url = "/andra?asset=BTC&year=2024&id=2"
    path = "/byten?year=2024"

    def buy(self):
        self.assertEqual(self.post("Köp", "1", "5000", "2023-01-03T10:00").status_code, 303)

    def usd(self, **kwargs):
        return self.post("Sälj", "0.1", "100", "2024-12-20T14:00", currency="USD", **kwargs)

    def swap(self, action="create", **more):
        html = self.client.get(self.path, auth=self.auth).text

        def value(key):
            return re.search(f'name="{key}" value="([^"]+)"', html)[1]

        fields = dict(
            token=value("token"),
            revision=value("revision"),
            action=action,
            confirm="yes",
            stamp="2024-01-07T10:00",
            asset="BTC",
            sold="0.1",
            received="3",
            value="800",
        )
        return self.client.post(self.path, auth=self.auth, data={**fields, **more})

    def test_deadlines(self):
        for day in ("2024-02-28", "2024-03-29"):
            self.assertEqual(
                exchanges.settlement({"fx_date": day}, "Sälj", "EUR", "2024-02-28", True, date(2025, 1, 1)),
                day,
            )
        for day in ("2024-02-27", "2024-03-30", "2026-02-28"):
            with self.assertRaises(ValueError):
                exchanges.settlement({"fx_date": day}, "Sälj", "USD", "2024-02-28", True, date(2025, 1, 1))
        with self.assertRaises(ValueError):
            exchanges.settlement({"fx_later": "yes"}, "Sälj", "EUR", "2024-02-28", False, date(2024, 3, 29))

    def test_fx_year_boundary(self):
        self.buy()
        with patch("app.web.quote", side_effect=AssertionError):
            self.assertIn("faktiskt SEK", self.usd(fx_date="2025-01-19").text)
            self.assertIn("Mer än 30", self.usd(fx_date="2025-01-20", verified="1150").text)
            self.assertEqual(self.usd(fx_date="2025-01-19", verified="1150").status_code, 303)
        self.assertEqual(self.report()["gain"], 650)
        self.assertEqual(self.report(year=2025)["gain"], 0)
        self.assertIn("Växlat till SEK 2025-01-19", self.client.get("/?year=2024", auth=self.auth).text)
        with closing(web.connect()) as db:
            self.assertFalse(exchanges.review(db, 2024))
            name = backups.create(db, web.DB)
            backups.reset(db, web.DB, False)
            backups.restore(db, web.DB, name)
            self.assertIn("2025-01-19", exchanges.labels(db)[2])

    def test_fx_later_and_editor_undo(self):
        self.buy()
        with patch("app.web.quote", return_value=(D(11), date(2024, 12, 20))) as quote:
            self.assertEqual(self.usd(fx_date="2025-01-20").status_code, 303)
            quote.assert_called_once_with("USD", date(2024, 12, 20))
        self.assertEqual(self.report()["price"], 1100)
        self.save(entry="2", fx_date="2025-01-04", verified="1150")
        self.assertEqual(self.report()["price"], 1150)
        self.save("undo", version="1")
        self.assertEqual(self.report()["price"], 1100)
        with closing(web.connect()) as db:
            self.assertIn("2025-01-20", exchanges.labels(db)[2])

    def test_fx_missing_in_review(self):
        self.buy()
        self.usd(verified="1150")
        page = self.client.get("/deklaration?year=2024", auth=self.auth).text
        self.assertIn("Växlade du till SEK senast 2025-01-19", page)
        self.assertIn("30-dagarsregeln", page)
        self.save(entry="2", fx_date="2025-01-04")
        self.assertNotIn(
            "Växlade du till SEK senast", self.client.get("/deklaration?year=2024", auth=self.auth).text
        )

    def test_create_pair_protection_and_restore(self):
        self.buy()
        self.mark(2024)
        self.assertEqual(self.swap().status_code, 303)
        self.assertIn("Liknande journalpost", self.swap().text)
        self.assertEqual(self.report()["price"], 800)
        self.assertEqual(self.report("SOL")["cost"], 800)
        self.assertIn("Koppla först", self.send(self.form(entry="2", original="701")).text)
        self.assertIn("Koppla först", self.send(self.form("cancel", entry="2")).text)
        with closing(web.connect()) as db:
            self.assertFalse(years.states(db, 2024)[2024]["done"])
            name = backups.create(db, web.DB)
            backups.reset(db, web.DB, False)
            self.assertFalse(exchanges.linked(db))
            backups.restore(db, web.DB, name)
            self.assertEqual(exchanges.linked(db), {2: 3, 3: 2})
        self.assertEqual(self.swap("unlink", sale="2", purchase="3").status_code, 303)
        self.assertEqual(self.report("SOL")["cost"], 800)
        self.assertIn("Bekräfta och koppla ihop", self.client.get(self.path, auth=self.auth).text)
        self.assertEqual(self.swap("link", sale="2", purchase="3").status_code, 303)

    def test_existing_mismatch(self):
        self.buy()
        self.post("Sälj", "0.1", "800")
        self.post("Köp", "2", "760", asset="SOL")
        self.assertIn("Beloppen skiljer sig", self.swap("link", sale="2", purchase="3").text)
        self.assertEqual(self.report("SOL")["cost"], 760)
        self.save(entry="2", original="760")
        self.assertEqual(self.swap("link", sale="2", purchase="3").status_code, 303)

    def test_atomicity(self):
        self.buy()
        for change in (
            dict(asset="SOL"),
            dict(received="0"),
            dict(stamp="2025-01-01T10:00"),
            dict(revision="bad"),
        ):
            self.assertEqual(self.swap(**change).status_code, 200)
            self.assertEqual(self.report()["qty"], 1)
            self.assertEqual(self.report("SOL")["qty"], 0)

    def test_old_fee_preview_and_undo(self):
        raw = k4(
            dict(A="2024-01-01", C="Köp", E=0.01, F=5000),
            dict(A="2024-03-01", C="Sälj", G=0.001, H=0.0001, I=800),
        )
        with closing(web.connect()) as db, db:
            legacy.apply(legacy.prepare(db, readers.parse(raw, "test.xlsx")), db, True)
        before = self.report()
        self.assertEqual(before["gain"], 250)
        self.assertIn("Bekräfta först", self.send(self.form(entry="2", fee_value="40")).text)
        self.save(entry="2", fee_value="40", legacy_split="yes")
        self.assertIn("Bekräfta först", self.send(self.form(entry="2", fee_value="100", original="700")).text)
        after = self.report()
        self.assertEqual((after["gain"], after["loss"]), (260, 10))
        for field in ("qty", "cost", "result", "fees", "sold"):
            self.assertEqual(after[field], before[field])
        with closing(web.connect()) as db:
            self.assertEqual(len(charges.annual(db, {"BTC": after})["lines"]), 1)
            self.assertFalse(exchanges.review(db, 2024))
        self.save("undo", version="1")
        self.assertEqual(self.report()["gain"], 250)

    def test_near_swap(self):
        self.buy()
        self.assertEqual(self.swap().status_code, 303)
        changes = dict(sold="0.101", received="3.03", stamp="2024-01-07T10:10")
        self.assertIn("Nästan samma antal", self.swap(**changes).text)
        self.assertEqual(self.report()["qty"], D("0.9"))
        self.assertEqual(self.swap(**changes, distinct_trade="yes").status_code, 303)

    def test_invalid_fx_history(self):
        self.buy()
        self.usd(verified="1150", fx_date="2025-01-03")
        self.save(entry="2", fx_date="2025-01-04")
        with closing(web.connect()) as db, db:
            db.execute("UPDATE revisions SET payload=replace(payload,'2025-01-03','2024-01-03')")
            db.commit()
            with self.assertRaisesRegex(ValueError, "ändringshistoriken"):
                backups.create(db, web.DB)
        self.assertIn("Växlingsdatum", self.send(self.form("undo", version="1")).text)
