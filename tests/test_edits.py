from contextlib import closing
from io import BytesIO
from unittest import TestCase

from openpyxl import load_workbook
from app import backups, edits, excel, web, years
from tests import test_journal


class Editor(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post
    report = test_journal.Journal.report
    url = "/andra?asset=BTC&year=2024&id=1"

    def form(self, action="edit", entry="1", **fields):
        self.assertEqual(self.client.get(self.url, auth=self.auth).status_code, 200)
        with self.client.session_transaction() as session:
            token = session["token"]
        with closing(web.connect()) as db:
            rev = edits.revision(db, "BTC", edits.states(db, "BTC"))
        return dict(token=token, revision=rev, action=action, entry=entry, **fields)

    def send(self, data):
        return self.client.post(self.url, data=data, auth=self.auth)

    def save(self, *args, **kwargs):
        data = self.form(*args, **kwargs)
        page = self.send(data).get_data(as_text=True)
        self.assertIn("Bekräfta och spara", page)
        self.assertEqual(self.send(dict(data, confirm="yes")).status_code, 303)
        return page

    def test_downstream(self):
        self.post("Köp", "1", "100", "2023-01-01T10:00")
        self.post("Sälj", "0.5", "110")
        with closing(web.connect()) as db, db:
            years.update(db, 2024, dict(action="mark", snapshot=years.states(db, 2024)[2024]["fingerprint"]))
        page = self.save(original="120")
        self.assertIn("Klarmarkerat år", page)
        self.assertEqual(self.report()["gain"], 50)
        self.save("undo", version="1")
        self.assertEqual(self.report()["gain"], 60)
        with closing(web.connect()) as db:
            self.assertTrue(years.states(db, 2024)[2024]["done"])

    def test_negative_balance(self):
        self.post("Köp", "1", "100")
        self.post("Sälj", "1", "110", "2024-06-08T12:00")
        self.assertIn("Otillräckligt", self.send(self.form("cancel")).get_data(as_text=True))
        self.assertEqual(self.report()["gain"], 10)

    def test_preview_and_tampering(self):
        self.post("Köp", "1", "100")
        data = self.form(original="120")
        self.send(data)
        self.assertEqual(self.report()["cost"], 100)
        self.assertEqual(self.send(dict(data, confirm="yes", original="130")).status_code, 200)
        self.assertEqual(self.report()["cost"], 100)
        self.post("Köp", "1", "20")
        self.assertIn(
            "Underlaget har ändrats",
            self.send(dict(data, **{"token": self.form()["token"]}, confirm="yes")).get_data(as_text=True),
        )
        self.assertEqual(self.report()["cost"], 120)

    def test_split_undo(self):
        self.post("Köp", "1", "100")
        self.save("split", part_units="0,3", part_value="45")
        self.assertEqual(len(self.report()["entries"]), 2)
        self.assertEqual(self.report()["cost"], 100)
        self.save("undo", version="1")
        self.assertEqual(len(self.report()["entries"]), 1)
        self.assertEqual(self.report()["qty"], 1)

    def test_merge_and_batch(self):
        self.post("Köp", "1", "100")
        self.post("Köp", "1", "100")
        self.save("merge", duplicate="2")
        self.assertEqual(self.report()["qty"], 1)
        self.save("undo", version="1")
        self.url = self.url.split("&id")[0]
        self.save("batch", entry=["1", "2"], wallet="Test")
        with closing(web.connect()) as db:
            self.assertEqual([r["wallet"] for r in edits.states(db, "BTC").values()], ["Test", "Test"])
        self.save("undo", version="3")
        self.assertEqual(self.report()["qty"], 2)

    def test_backup_notes_and_fee(self):
        self.post("Köp", "1", "100", cash_charge="7", charge_category="Handelsavgift")
        self.save(note="=2+2", wallet="Test", tag="Okänd")
        with closing(web.connect()) as db:
            cell = load_workbook(BytesIO(excel.workbook(db)))["BTC"]["R2"]
            self.assertEqual((cell.value, cell.data_type), ("=2+2", "s"))
            name = backups.create(db, web.DB)
            backups.reset(db, web.DB, False)
            self.assertFalse(edits.logbook(db, "BTC"))
            backups.restore(db, web.DB, name)
            self.assertEqual(edits.states(db, "BTC")[1]["charge"]["amount"], "7")
            self.assertEqual(len(edits.logbook(db, "BTC")), 1)
        self.save("undo", version="1")

    def test_link_change_and_undo(self):
        self.post("Köp", "1", "100")
        with closing(web.connect()) as db, db:
            db.execute(
                """INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind)
                SELECT asset,'test',unixepoch(instant),atoms,0,'in' FROM events"""
            )
        self.save("link", txid="test")
        self.assertIn("kopplar loss", self.send(self.form(units="2")).get_data(as_text=True))
        self.save(units="2", release="yes")
        self.save("undo", version="2")
        with closing(web.connect()) as db:
            self.assertEqual(edits.states(db, "BTC")[1]["link"]["txid"], "test")
        self.save("unlink")

    def test_imported_sek(self):
        self.post("Köp", "1", "100")
        with closing(web.connect()) as db, db:
            db.execute("UPDATE events SET verified=1")
            values = edits.defaults(edits.states(db, "BTC")[1])
        self.assertEqual(values["verified"], "")
        self.save(**dict(values, original="130"))
        self.assertEqual(self.report()["cost"], 130)

    def test_change_type_and_time(self):
        self.post("Köp", "1", "100")
        self.post("Köp", "2", "200")
        self.save(kind="Egen flytt", stamp="2023-02-01T10:20")
        self.assertEqual(self.report()["qty"], 2)
        self.assertEqual(self.report(year=2023)["cost"], 0)
        self.save("undo", version="1")
        self.assertEqual(self.report()["cost"], 300)

    def test_noop_and_stale_undo(self):
        self.post("Köp", "1", "100")
        self.assertIn("Inga värden", self.send(self.form()).text)
        self.save(wallet="En")
        self.save(wallet="Två")
        self.assertIn("nyare ändringen", self.send(self.form("undo", version="1")).text)

    def test_colliding_time(self):
        self.post("Köp", "1", "100")
        self.post("Sälj", "1", "110", "2024-06-08T12:00")
        self.assertIn("samma klockslag", self.send(self.form(stamp="2024-06-08T12:00")).text)

    def test_cancel_link_and_reuse(self):
        self.post("Köp", "1", "100")
        with closing(web.connect()) as db, db:
            db.execute(
                """INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind,event)
                SELECT asset,'test',unixepoch(instant),atoms,0,'in',id FROM events"""
            )
        self.save(wallet="En")
        with closing(web.connect()) as db, db:
            db.execute("UPDATE inbox SET timestamp=timestamp+1")
        self.save("undo", version="1")
        self.save("cancel")
        self.post("Köp", "1", "100")
        with closing(web.connect()) as db, db:
            db.execute("UPDATE inbox SET event=2")
        self.assertIn("ändringshistoriken", self.send(self.form("restore")).text)
        self.assertIn("används redan", self.send(self.form("undo", version="3")).text)
        self.assertEqual(self.report()["qty"], 1)

    def test_month_precision(self):
        from tests import test_migration, test_legacy

        send = test_migration.Migration.send
        send(self, "/import", file=(BytesIO(test_legacy.sample()), "test.xlsx"))
        with self.client.session_transaction() as state:
            key = state["preview"]
        self.assertEqual(send(self, "/import", apply=key, historical="1", duplicates="on").status_code, 303)
        self.save(original="505")
        with closing(web.connect()) as db, db:
            self.assertEqual(edits.states(db, "BTC")[1]["observed"], "")
            db.execute("UPDATE events SET sek='505.1234',original='505.1234' WHERE id=1")
        self.save(stamp="2023-01-31T12:00")
        with closing(web.connect()) as db:
            self.assertEqual(edits.states(db, "BTC")[1]["sek"], "505.1234")

    def test_confirm_reuses_preview_rate(self):
        from datetime import date
        from decimal import Decimal
        from unittest.mock import patch

        self.post("Köp", "1", "100")
        with patch.object(edits, "quote", return_value=(Decimal("10.50"), date(2024, 6, 7))) as lookup:
            self.save(currency="USD", original="20")
            self.assertEqual(self.report()["cost"], 210)
            self.save(currency="EUR", verified="222")
            self.assertEqual(self.report()["cost"], 222)
            lookup.assert_called_once()

    def test_wallet_keeps_year_mark(self):
        self.post("Köp", "1", "100")
        with closing(web.connect()) as db, db:
            years.update(db, 2024, dict(action="mark", snapshot=years.states(db, 2024)[2024]["fingerprint"]))
        self.assertNotIn("Klarmarkerat år", self.save("batch", wallet="Ny"))
        self.assertIn("Klarmarkerat år", self.save(tag="Okänd"))
