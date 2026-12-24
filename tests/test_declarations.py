from contextlib import closing
from datetime import datetime
from decimal import Decimal
from io import BytesIO
from unittest import TestCase
from openpyxl import load_workbook
from app import backups, declarations, web, years
from tests import test_edits, test_years


class Declaration(TestCase):
    setUp = test_edits.Editor.setUp
    post = test_edits.Editor.post
    form = test_edits.Editor.form
    send = test_edits.Editor.send
    save = test_edits.Editor.save
    url = test_edits.Editor.url
    mark = test_years.YearMarks.mark
    path = "/deklaration?year=2024"

    def get(self):
        page = self.client.get(self.path, auth=self.auth)
        self.assertEqual(page.status_code, 200)
        return page.text

    def state(self):
        with closing(web.connect()) as db:
            return years.states(db, 2024)[2024]

    def fields(self, **changes):
        self.get()
        state = self.state()
        with self.client.session_transaction() as s:
            data = dict(
                action="file",
                filed="2025-03-16",
                snapshot=state["fingerprint"],
                revision=str(state["revision"]),
                confirm="yes",
                token=s["token"],
            )
        return dict(data, **changes)

    def store(self, data=None):
        resp = self.client.post(self.path, auth=self.auth, data=data or self.fields())
        self.assertEqual(resp.status_code, 303)
        self.assertTrue(resp.location.endswith(self.path + "#filing"))
        return self.get()

    def test_auth_csrf_year(self):
        self.assertEqual(self.client.get(self.path).status_code, 401)
        self.assertEqual(self.client.post(self.path, auth=self.auth).status_code, 403)
        self.assertEqual(self.client.get("/deklaration?year=0", auth=self.auth).status_code, 400)
        for link in ("/?year=2024", "/oversikt?year=2024"):
            self.assertIn(self.path, self.client.get(link, auth=self.auth).text)
        self.assertIn("Inga bokförda avyttringar", self.get())

    def test_independent_status_and_history(self):
        self.assertIn("Klarmarkera ett avslutat", self.store())
        self.mark(2024)
        self.assertIsNone(self.state()["filed"])
        self.assertIn("Inlämning antecknad 2025-03-16", self.store())
        self.mark(2024, "open")
        self.assertFalse(self.state()["done"])
        self.assertEqual(self.state()["filed"], "2025-03-16")
        self.assertIn("Återöppnat", self.get())
        self.assertIn("Anteckning om inlämning borttagen", self.store(self.fields(action="undo_file")))
        self.assertIsNone(self.state()["filed"])

    def test_constraints(self):
        self.mark(2024)
        for data in [
            dict(filed="2024-12-31"),
            dict(filed="2999-01-01"),
            dict(filed=""),
            dict(confirm=""),
            dict(snapshot="x"),
            dict(revision="1a"),
        ]:
            self.store(self.fields(**data))
            self.assertIsNone(self.state()["filed"])
        now = datetime.now(web.TZ).year
        self.mark(now)
        with closing(web.connect()) as db:
            state = years.states(db, now)[now]
            with self.assertRaises(ValueError):
                declarations.submit(
                    db,
                    now,
                    state,
                    self.fields(snapshot=state["fingerprint"], revision=str(state["revision"])),
                    {},
                    datetime.now(web.TZ).date(),
                )

    def test_stale_tab(self):
        self.mark(2024)
        data = self.fields()
        self.store()
        self.assertIn("årsstatusen har ändrats", self.store(data))
        self.assertIn("årsstatusen har ändrats", self.store(self.fields(snapshot="bad")))
        self.assertEqual(self.state()["revision"], 2)

    def test_prior_year_correction_and_undo(self):
        self.post("Köp", "1", "100", "2023-01-01T10:00")
        self.post("Sälj", "0.5", "110")
        self.mark(2024)
        self.store()
        self.assertIn("berör en antecknad inlämning", self.save(original="120"))
        self.assertTrue(self.state()["changed"])
        self.assertIn("Vid antecknad inlämning", self.get())
        self.assertIn("Granska 2024", self.client.get("/oversikt?year=2025", auth=self.auth).text)
        self.mark(2024)
        self.assertTrue(self.state()["changed"])
        self.save("undo", version="1")
        self.assertFalse(self.state()["changed"])
        self.assertIn("Oförändrade K4-rader", self.get())

    def test_preserve_old_groups_and_tax(self):
        self.post("Köp", "3", "300")
        self.post("Sälj", "1", "200")
        self.post("Sälj", "1", "80")
        self.post("Sälj", "1", "100")
        self.mark(2024)
        html = self.store()
        self.assertIn("25,8 kr", html)
        for label in ("Vinst", "Förlust", "Noll"):
            self.assertIn("BTC · " + label, html)
        with closing(web.connect()) as db:
            prev = declarations.history(db, 2024)[0]
            self.assertEqual(len(prev["rows"]), 3)
            self.assertEqual(prev["rows"][1][-1], 20)
        book = load_workbook(BytesIO(self.client.get("/utkast.xlsx?year=2024", auth=self.auth).data))
        self.assertEqual(book.active["K2"].value, declarations.RULE)

    def test_rounding(self):
        self.assertEqual(declarations.entry_quantity(Decimal("0.000000079")), Decimal("0.00000008"))
        self.assertIsNone(declarations.entry_quantity(Decimal("1000000000000")))
        self.post("Köp", "1", "100", asset="SOL")
        self.post("Sälj", "0.123456785", "55", asset="SOL")
        page = self.get()
        self.assertIn("0,123456785", page)
        self.assertIn("I e-tjänsten · 0,12345679", page)

    def test_backup_reset_restore(self):
        self.post("Köp", "2", "20")
        self.post("Sälj", "1", "11")
        self.mark(2024)
        self.store()
        with closing(web.connect()) as db:
            name = backups.create(db, web.DB)
            backups.reset(db, web.DB, False)
            self.assertFalse(declarations.history(db, 2024))
            backups.restore(db, web.DB, name)
            self.assertEqual(len(declarations.history(db, 2024)), 2)
        self.assertEqual(self.state()["filed"], "2025-03-16")
        self.assertFalse(self.state()["changed"])

    def test_acknowledge_without_claiming_another_filing(self):
        self.post("Köp", "1", "120")
        self.mark(2024)
        self.store()
        self.post("Köp", "1", "130", stamp="2024-07-11T13:00")
        self.assertIn("Ändrat underlag men oförändrade K4-rader", self.get())
        self.assertIn("2024 · Journal · 1 → 2 poster", self.get())
        self.mark(2024)
        self.store(self.fields(action="review"))
        state = self.state()
        self.assertTrue(state["reviewed"])
        self.assertFalse(state["changed"])
        self.assertEqual(state["filed"], "2025-03-16")
        self.post("Sälj", "1", "200", stamp="2024-08-03T11:00")
        self.assertTrue(self.state()["changed"])
        self.assertIn("K4-raderna har ändrats", self.get())
        with closing(web.connect()) as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM year_activity WHERE action='file'").fetchone()[0], 1
            )
            backups.create(db, web.DB)

    def test_compare_latest_by_id(self):
        self.mark(2024)
        self.store()
        self.store(self.fields(filed="2025-05-01"))
        with closing(web.connect()) as db, db:
            db.execute("UPDATE year_activity SET stamp='2025-10-26 02:10:00' WHERE id=3")
            db.execute("UPDATE year_activity SET stamp='2025-10-26 02:50:00' WHERE id=2")
        self.assertIn("Vid antecknad inlämning · 2025-05-01", self.get())

    def test_original_backup_and_invalid_snapshot(self):
        import sqlite3

        self.mark(2024)
        with closing(web.connect()) as db:
            path = backups.folder(web.DB) / backups.create(db, web.DB)
            with closing(sqlite3.connect(path)) as old, old:
                old.execute("DROP TABLE year_activity")
            name = path.name.rsplit("-", 1)[0] + "-" + backups.checksum(path) + ".sqlite"
            path.rename(path.parent / name)
            self.store()
            backups.restore(db, web.DB, name)
            self.assertTrue(self.state()["done"])
            self.assertIsNone(self.state()["filed"])
            self.store()
            with db:
                db.execute("UPDATE year_activity SET amounts='[123]'")
            with self.assertRaises(ValueError):
                backups.create(db, web.DB)

    def test_small_units_warning(self):
        self.post("Köp", "1", "10", asset="SOL")
        self.post("Sälj", "0.000000001", "1", asset="SOL")
        self.assertIn("Avrundas till 0", self.get())
