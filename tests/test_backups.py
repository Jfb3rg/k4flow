import os
import sqlite3
from contextlib import closing
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from openpyxl import load_workbook

from app import alerts, backups, web
from tests import test_journal


class Backups(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post
    report = test_journal.Journal.report

    def request_copy(self, **form):
        self.assertEqual(self.client.get("/kopior", auth=self.auth).status_code, 200)
        with self.client.session_transaction() as state:
            form["token"] = state["token"]
        return self.client.post("/kopior", auth=self.auth, data=form)

    def test_roundtrip(self):
        self.post("Köp", "1", "10000")
        self.post("Sälj", "0.1", "1200", fee="0.01", fee_value="80")
        before = self.report()
        self.assertEqual(self.request_copy(create="1").status_code, 303)
        name = backups.listing(web.DB)[0]["name"]
        self.assertEqual(self.client.get("/kopior/" + name).status_code, 401)
        reply = self.client.get("/kopior/" + name, auth=self.auth)
        self.assertEqual(reply.data, (backups.folder(web.DB) / name).read_bytes())
        reply.close()
        self.post("Köp", "3", "30000")
        changed = self.report()
        self.assertNotEqual(before, changed)
        self.assertEqual(
            self.request_copy(restore=name, confirm="ÅTERSTÄLL").status_code, 303
        )
        self.assertEqual(self.report(), before)
        book = load_workbook(
            BytesIO(web.DB.with_name("K4Flow-utkast.xlsx").read_bytes())
        )
        self.assertEqual(book["K4-utkast"]["G2"].value, 100)
        book.close()
        shield = backups.listing(web.DB)[0]
        self.assertEqual(shield["kind"], "skydd")
        self.request_copy(restore=shield["name"], confirm="ÅTERSTÄLL")
        self.assertEqual(self.report(), changed)

    def test_corrupt_and_wrong_confirmation(self):
        self.post("Köp", "1", "1000")
        self.request_copy(create="1")
        name = backups.listing(web.DB)[0]["name"]
        self.post("Köp", "1", "900")
        before = self.report()
        self.assertEqual(self.request_copy(restore=name, confirm="no").status_code, 200)
        self.assertEqual(before, self.report())
        file = backups.folder(web.DB) / name
        file.write_bytes(b"invalid")
        self.assertIn(
            "kontrollsumman", self.request_copy(restore=name, confirm="ÅTERSTÄLL").text
        )
        self.assertEqual(before, self.report())
        with self.assertRaises(ValueError):
            backups.checked(web.DB, "../journal.sqlite")

    def test_atomic_rollback(self):
        self.post("Köp", "1", "1000")
        with closing(web.connect()) as db:
            name = backups.create(db, web.DB)
            self.post("Köp", "2", "2000")
            db.execute("INSERT INTO watches(asset,addresses) VALUES ('BTC','')")
            db.execute(
                "CREATE TRIGGER stop BEFORE DELETE ON watches BEGIN SELECT RAISE(ABORT,'stop'); END"
            )
            db.commit()
            before = self.report()
            with self.assertRaises(sqlite3.IntegrityError):
                backups.restore(db, web.DB, name)
            self.assertEqual(before, self.report())

    def test_auto_and_worker_lock(self):
        self.post("Köp", "1", "1000")
        with closing(web.connect()) as db:
            db.execute("INSERT INTO previews(id,payload) VALUES ('test','private')")
            db.commit()
            name = backups.create(db, web.DB, "auto")
            self.assertIsNone(backups.create(db, web.DB, "auto"))
            with closing(sqlite3.connect(backups.checked(web.DB, name))) as snap:
                self.assertEqual(
                    snap.execute("SELECT COUNT(*) FROM previews").fetchone()[0], 0
                )
            with backups.WORKER, self.assertRaises(ValueError):
                backups.restore(db, web.DB, name)

    def test_alerts(self):
        with (
            patch.dict(
                os.environ,
                {
                    "NTFY_URL": "https://example.invalid/test",
                    "HA_WEBHOOK": "https://example.invalid/ha",
                },
            ),
            closing(web.connect()) as db,
            patch("app.alerts.deliver") as send,
        ):
            alerts.notify(db)
            send.assert_not_called()
            db.execute(
                "INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind) VALUES ('BTC','private',1,123,0,'in')"
            )
            db.commit()
            alerts.notify(db)
            alerts.notify(db)
            self.assertEqual(send.call_count, 2)
            for args in send.call_args_list:
                self.assertEqual(args.args[2:], (1, False))
            db.execute(
                "INSERT INTO watches(asset,addresses,failed) VALUES ('BTC','private',1)"
            )
            db.commit()
            alerts.notify(db)
            self.assertEqual(send.call_count, 4)
            self.assertNotIn(
                "example.invalid", self.client.get("/kopior", auth=self.auth).text
            )

    def test_retention_and_stale_request(self):
        from datetime import datetime

        self.post("Köp", "1", "1000")
        with closing(web.connect()) as db:
            protected = backups.create(db, web.DB)
            with patch("app.backups.datetime", wraps=datetime) as clock:
                for day in range(1, 17):
                    clock.now.return_value = datetime(2026, 1, day, 12)
                    backups.create(db, web.DB, "auto")
            self.assertEqual(len(backups.listing(web.DB)), 15)
            self.assertTrue(backups.checked(web.DB, protected).is_file())
        other = web.app.test_client()
        other.get("/", auth=self.auth)
        with other.session_transaction() as state:
            old_token = state["token"]
        self.request_copy(restore=protected, confirm="ÅTERSTÄLL")
        self.assertEqual(
            other.post(
                "/kopior", auth=self.auth, data={"token": old_token, "create": "1"}
            ).status_code,
            409,
        )

    def test_retry(self):
        with (
            patch.dict(
                os.environ,
                {"NTFY_URL": "https://example.invalid/test", "HA_WEBHOOK": ""},
            ),
            closing(web.connect()) as db,
            patch("app.alerts.deliver", side_effect=[OSError(), None]) as send,
        ):
            db.execute(
                "INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind) VALUES ('BTC','test',1,123,0,'in')"
            )
            db.commit()
            alerts.notify(db)
            alerts.notify(db)
            alerts.notify(db)
            self.assertEqual(send.call_count, 2)
