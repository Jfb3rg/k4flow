from contextlib import closing
from datetime import datetime
from io import BytesIO
import json
import sqlite3
import unicodedata
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from app import archive, backup_crypto, backups, web
from tests import test_backups

PHRASE = "Ett långt test med åäö"


class BackupTools(TestCase):
    setUp = test_backups.Backups.setUp
    post = test_backups.Backups.post
    report = test_backups.Backups.report
    request_copy = test_backups.Backups.request_copy

    def seed(self):
        self.post("Köp", "1", "1250")
        with closing(web.connect()) as db, db:
            key, _ = archive.save(db, "Kvitto.csv", b"Example")
            archive.link(db, key, "event", 1)
            return key

    def test_calendar_retention_and_existing_schedule(self):
        self.seed()
        plan = web.DB.parent / ".backup-plan"
        plan.write_text("03:45,21")
        self.assertEqual(backups.plan(web.DB), ("03:45", 21, 0, 0))
        for w, m in [("53", "0"), ("0", "121"), ("-1", "1"), ("", "0")]:
            with self.assertRaises(ValueError):
                backups.save_schedule(web.DB, "02:00", "3", w, m)
        self.assertEqual(plan.read_text(), "03:45,21")
        self.assertEqual(
            self.request_copy(schedule="1", at="02:00", days="2", weeks="2", months="2").status_code, 303
        )
        with closing(web.connect()) as db, patch("app.backups.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2025, 9, 1, 7)
            protected = backups.create(db, web.DB, "skydd")
            for day in (
                "2025-10-22",
                "2025-11-24",
                "2025-11-29",
                "2025-12-01",
                "2025-12-27",
                "2025-12-28",
                "2025-12-31",
                "2026-01-03",
                "2026-01-04",
                "2026-01-05",
                "2026-01-06",
                "2026-01-07",
            ):
                clock.now.return_value = datetime.fromisoformat(day + "T12:00")
                backups.create(db, web.DB, "auto")
        self.assertTrue(backups.checked(web.DB, protected).is_file())
        self.assertEqual(
            [e["date"].date().isoformat() for e in backups.listing(web.DB) if e["kind"] == "auto"],
            ["2026-01-07", "2026-01-06", "2026-01-04", "2025-12-31", "2025-12-28", "2025-11-29"],
        )

    def test_trial_and_documents_are_isolated(self):
        key = self.seed()
        self.request_copy(create="1")
        name = backups.listing(web.DB)[0]["name"]
        self.post("Köp", "3", "42")
        before = web.DB.read_bytes()
        with patch("app.dropfolder.reset", side_effect=AssertionError):
            result = self.request_copy(trial=name)
        self.assertEqual(result.status_code, 303)
        self.assertIn(
            "1 journalpost · 1 original · 1 BTC", self.client.get(result.location, auth=self.auth).text
        )
        self.assertEqual(before, web.DB.read_bytes())
        self.assertEqual(self.report()["qty"], 4)
        self.assertEqual(len(backups.listing(web.DB)), 1)
        with self.request_copy(documents=name) as response, ZipFile(BytesIO(response.data)) as z:
            (item,) = json.loads(z.read("Dokumentregister.json"))
            self.assertEqual(item["digest"], key)
            self.assertEqual(z.read(item["file"]), b"Example")
            self.assertEqual(item["links"], [{"kind": "event", "ref": "1"}])
        self.assertEqual(len(list((web.DB.parent / "arkiv").glob("*.sqlite"))), 1)

    def test_encrypted_manual_recovery(self):
        key = self.seed()
        for repeated in ("", "different"):
            self.assertEqual(
                self.request_copy(create="encrypted", phrase=PHRASE, repeat_phrase=repeated).status_code, 200
            )
        self.assertFalse(backups.listing(web.DB))
        self.assertEqual(
            self.request_copy(create="encrypted", phrase=PHRASE, repeat_phrase=PHRASE).status_code, 303
        )
        (entry,) = backups.listing(web.DB)
        name = entry["name"]
        self.assertTrue(entry["encrypted"])
        with self.client.get("/kopior/" + name, auth=self.auth) as response:
            self.assertTrue(response.data.startswith(backup_crypto.MAGIC))
            self.assertNotIn(b"SQLite format", response.data)
            self.assertNotIn(PHRASE.encode(), response.data)
        self.post("Köp", "2", "85")
        result = self.request_copy(restore=name, confirm="ÅTERSTÄLL", phrase="annan lång lösenfras")
        self.assertIn("kan inte öppnas", result.text)
        self.assertEqual(self.report()["qty"], 3)
        self.assertEqual(len(backups.listing(web.DB)), 1)
        self.assertEqual(
            self.request_copy(trial=name, phrase=unicodedata.normalize("NFD", PHRASE)).status_code, 303
        )
        self.assertEqual(self.request_copy(restore=name, confirm="ÅTERSTÄLL", phrase=PHRASE).status_code, 303)
        self.assertEqual(self.report()["qty"], 1)
        with closing(web.connect()) as db:
            self.assertEqual(archive.read(db, key)[1], b"Example")
            file = backups.checked(web.DB, name)
            raw = file.read_bytes()
            file.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
            renamed = file.with_name(name.replace(backups.NAME.fullmatch(name)[3], backups.checksum(file)))
            file.rename(renamed)
            with self.assertRaisesRegex(ValueError, "kan inte öppnas"):
                backups.trial(db, web.DB, renamed.name, PHRASE)
        self.assertEqual(self.report()["qty"], 1)

    def test_automatic_secret_missing_never_falls_back(self):
        self.seed()
        secret = web.DB.parent / "secret"
        with patch.object(backup_crypto, "SECRET", secret), closing(web.connect()) as db:
            self.assertIn("monterade", self.request_copy(encryption="on").text)
            self.assertFalse(backup_crypto.enabled(web.DB))
            secret.write_text(PHRASE + "\n")
            self.assertEqual(self.request_copy(encryption="on").status_code, 303)
            name = backups.create(db, web.DB, "auto")
            self.assertTrue(name.endswith(".k4enc"))
            self.assertEqual(backups.trial(db, web.DB, name)[1], 1)
            secret.unlink()
            with self.assertRaises(ValueError):
                backups.reset(db, web.DB, False)
            self.assertEqual(self.report()["qty"], 1)
            self.assertEqual(len(backups.listing(web.DB)), 1)
            self.assertEqual(self.request_copy(encryption="off").status_code, 303)
            self.assertTrue(backups.create(db, web.DB).endswith(".sqlite"))

    def test_upgrade_fails_closed_and_can_retry(self):
        self.seed()
        with closing(web.connect()) as db, db:
            db.execute("ALTER TABLE events DROP COLUMN legacy")
        with patch.object(backups, "create", side_effect=OSError), self.assertRaises(ValueError):
            web.connect()
        with patch.object(backups, "create", side_effect=OSError):
            for path in ("/", "/kopior", "/health"):
                response = self.client.get(path, auth=self.auth)
                self.assertEqual(response.status_code, 503)
                if path != "/health":
                    self.assertIn("skyddskopia", response.text)
        with closing(sqlite3.connect(web.DB)) as db:
            self.assertNotIn("legacy", [r[1] for r in db.execute("PRAGMA table_info(events)")])
        with closing(web.connect()) as db:
            (entry,) = backups.listing(web.DB)
            self.assertEqual(entry["kind"], "skydd")
            self.assertEqual(backups.trial(db, web.DB, entry["name"])[:2], (1, 1))
        self.assertEqual(self.report()["qty"], 1)

    def test_move_complete_copy_to_new_installation(self):
        key = self.seed()
        self.request_copy(create="1")
        name = backups.listing(web.DB)[0]["name"]
        with self.client.get("/kopior/" + name, auth=self.auth) as response:
            payload = response.data
        fresh = web.DB.parent / "new" / "journal.sqlite"
        with patch.object(web, "DB", fresh), closing(web.connect()) as db:
            (backups.folder(fresh) / name).write_bytes(payload)
            self.assertEqual(backups.trial(db, fresh, name)[:2], (1, 1))
            self.assertFalse((fresh.parent / "arkiv").exists())
            self.assertEqual(self.report()["qty"], 0)
            backups.restore(db, fresh, name)
            self.assertEqual(self.report()["qty"], 1)
            self.assertEqual(archive.read(db, key)[1], b"Example")
            shield = backups.listing(fresh)[0]
            self.assertEqual(shield["kind"], "skydd")
            backups.restore(db, fresh, shield["name"])
            self.assertEqual(self.report()["qty"], 0)
            self.assertFalse(db.execute("SELECT * FROM originals").fetchall())

    def test_invalid_key_or_missing_mount_does_not_prune(self):
        self.seed()
        backups.save_schedule(web.DB, "00:00", "1", "0", "0")
        with closing(web.connect()) as db, patch("app.backups.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 1, 1)
            old = backups.create(db, web.DB, "auto")
            clock.now.return_value = datetime(2026, 1, 2)
            with patch.object(backup_crypto, "enabled", return_value=True), patch.object(
                backup_crypto, "mounted", side_effect=ValueError
            ), self.assertRaises(ValueError):
                backups.create(db, web.DB, "auto")
            self.assertEqual([e["name"] for e in backups.listing(web.DB)], [old])

    def test_missing_source_and_invalid_confirmation(self):
        self.seed()
        self.assertIn("Ogiltigt filnamn", self.request_copy(trial="../journal.sqlite").text)
        self.assertIn("Ogiltigt filnamn", self.request_copy(documents="../journal.sqlite").text)
        self.assertEqual(self.client.post("/kopior", auth=self.auth, data={"trial": "x"}).status_code, 403)
        self.assertEqual(self.report()["qty"], 1)

    def test_journal_writable_while_copying_documents(self):
        self.seed()
        snapshot = archive.snapshot

        def during_copy(db, copy):
            with closing(sqlite3.connect(web.DB, timeout=0.1)) as writer, writer:
                writer.execute("UPDATE events SET source='Ny källa' WHERE id=1")
            snapshot(db, copy)

        with closing(web.connect()) as db, patch.object(archive, "snapshot", side_effect=during_copy):
            name = backups.create(db, web.DB)
            with backups.opened(db, web.DB, name) as copy:
                self.assertNotEqual(copy.execute("SELECT source FROM events").fetchone()[0], "Ny källa")
            self.assertEqual(db.execute("SELECT source FROM events").fetchone()[0], "Ny källa")

    def test_stale_confirmation_does_not_make_more_files(self):
        from tests.test_edits import Editor

        self.seed()
        self.url = Editor.url
        data = Editor.form(self, action="cancel")
        self.assertIn("Bekräfta och spara", Editor.send(self, data).text)
        with closing(web.connect()) as db, db:
            db.execute("UPDATE events SET source='Ny källa' WHERE id=1")
        for _ in range(2):
            self.assertIn("Underlaget har ändrats", Editor.send(self, dict(data, confirm="yes")).text)
        self.assertEqual(backups.listing(web.DB), [])

    def test_cleanup_after_aborted_trial(self):
        import tempfile

        private = web.DB.parent
        stale = tempfile.mkdtemp(dir=private, prefix=".k4flow-work-")
        from pathlib import Path

        (Path(stale) / "journal.sqlite").write_bytes(b"synthetic")
        safe = private / "unrelated"
        safe.mkdir()
        (private / ".k4flow-work-abcd1234").symlink_to(safe)
        backups.cleanup(web.DB)
        self.assertFalse(Path(stale).exists())
        self.assertTrue(safe.is_dir())
