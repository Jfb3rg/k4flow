from contextlib import closing
from decimal import Decimal
from io import BytesIO
from unittest import TestCase

from app import backups, imports, legacy, readers, web
from tests import test_migration
from tests.test_readers import krypto_sheet, xlsx


def sample():
    def build(book):
        krypto_sheet(book, "BTC", [
            dict(A="2023-02", C="Köp", E="0.500000004", F=500),
            dict(A="2023-02", C="Justering", G=0, H="0.000000004"),
            dict(A="2024-01-03", C="Köp", E=.25, F=250),
            dict(A="2024-01-03", C="Köp", E=.25, F=250),
            dict(A="2024-01-04", C="Sälj", G=.4, H=.1, I=600),
        ])
        krypto_sheet(book, "SOL", [dict(A="2024-02-01", C="Mottaget", E=2, F=0)])
    return xlsx(build)


class Legacy(TestCase):
    setUp = test_migration.Migration.setUp
    send = test_migration.Migration.send

    def test_group_import(self):
        data = sample()
        page = self.send("/import", file=(BytesIO(data), "test.xlsx"))
        self.assertIn("Identiska värden", page.text)
        with self.client.session_transaction() as state:
            key = state["preview"]
        self.assertIn("Bekräfta först", self.send("/import", apply=key, historical="1").text)
        with closing(web.connect()) as db:
            self.assertFalse(web.rows(db, "BTC"))
        self.assertEqual(self.send("/import", apply=key, historical="1", duplicates="on").status_code, 303)
        with closing(web.connect()) as db:
            btc = web.rows(db, "BTC")
            self.assertEqual(len(btc), 5)
            self.assertEqual(btc[0]["stamp"], "2023-02")
            first = web.report(btc, 2023)
            self.assertEqual(first["qty"], Decimal(".5"))
            self.assertEqual(first["adjusted"], Decimal("0.000000004"))
            self.assertEqual(first["result"], 0)
            last = web.report(btc, 2024)
            self.assertEqual(last["qty"], Decimal(".5"))
            self.assertEqual(last["fees"], Decimal(".1"))
            self.assertEqual(len(last["entries"][0]["parts"]), 1)
            self.assertEqual(web.report(web.rows(db, "SOL"), 2024)["qty"], 2)
            records = readers.parse(data, "test.xlsx")
            self.assertIn("error", legacy.plan(db, records))
            self.assertEqual({r["status"] for r in imports.preview(db, records, True)}, {"Redan inläst"})
            name = backups.create(db, web.DB)
            with db:
                db.execute("DELETE FROM events")
            backups.restore(db, web.DB, name)
            self.assertEqual(web.report(web.rows(db, "BTC"), 2024), last)

    def test_no_guessing(self):
        with closing(web.connect()) as db:
            records = readers.parse(sample(), "test.xlsx")
            self.assertIn("error", legacy.plan(db, records[:1]))
            self.assertIn("error", legacy.plan(db, records[4:]))
            imports.preview(db, records[:2], True)
            self.assertEqual(len(imports.incomplete(db, "BTC")), 2)

    def test_filters(self):
        with closing(web.connect()) as db, db:
            for name, kind, year in [("missing", "in", 2023), ("pending", "out", 2024),
                                     ("fee", "fee", 2024), ("later", "out", 2025)]:
                db.execute("INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind) VALUES('BTC',?,?,10,0,?)",
                           ("id-" + name, readers.when(f"{year}-06-01"), kind))
        page = self.client.get("/oversikt?year=2024", auth=self.auth).text
        for group in ("missing", "pending", "fee"):
            self.assertIn("review=" + group + "#watch", page)
            url = "/?asset=BTC&year=2024&review=" + group
            view = self.client.get(url, auth=self.auth).text
            self.assertIn("id-" + group, view)
            self.assertEqual(view.count("<code>id-"), 1)
            response = self.send(url, inbox="1", ignore="id-" + group)
            self.assertIn("review=" + group + "#watch", response.location)
            self.assertIn("Inga rader kvar", self.client.get(response.location, auth=self.auth).text)

    def test_restore_pre_history_schema(self):
        import sqlite3
        with closing(web.connect()) as db:
            with db:
                db.execute("INSERT INTO events(asset,stamp,kind,atoms,sek) VALUES('BTC','2024-01-01','Köp',100, '5')")
            name = backups.create(db, web.DB)
            path = backups.folder(web.DB) / name
            with closing(sqlite3.connect(path)) as old, old:
                old.execute("ALTER TABLE events DROP COLUMN legacy")
            renamed = path.with_name(name[:-71] + backups.checksum(path) + ".sqlite")
            path.rename(renamed)
            with db:
                db.execute("DELETE FROM events")
            backups.restore(db, web.DB, renamed.name)
            entry, = web.rows(db, "BTC")
            self.assertIsNone(entry["legacy"])
            self.assertEqual(entry["atoms"], 100)
