import sqlite3
from contextlib import closing
from unittest import TestCase

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app import backups, revx_links, revx_sync, web
from tests import test_journal

UID = "01234567-aaaa-bbbb-cccc-123456789012"
OTHER = "01234567-aaaa-bbbb-cccc-123456789013"
FP = "a" * 64
HASH = "b" * 64
OWN = (UID, FP, "own", "Exodus", None, "")
SALE = (OTHER, FP, "sale", "", 1, HASH)


class RevolutLinks(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post

    def connect(self):
        db = web.connect()
        self.addCleanup(db.close)
        return db

    def save(self, db, *rows):
        with db:
            db.executemany("INSERT INTO revx_links VALUES(?,?,?,?,?,?)", rows)

    def rows(self, db):
        return [tuple(r) for r in db.execute("SELECT * FROM revx_links ORDER BY uid")]

    def altered(self, name, *statements):
        """Change a finished copy and give it a matching checksum."""
        path = backups.folder(web.DB) / name
        with closing(sqlite3.connect(path)) as copy, copy:
            for sql in statements:
                copy.execute(sql)
        target = path.with_name(name[:-71] + backups.checksum(path) + ".sqlite")
        path.rename(target)
        return target.name

    def test_schema(self):
        db = self.connect()
        self.assertEqual(
            [tuple(r)[1:] for r in db.execute("PRAGMA table_info(revx_links)")],
            [
                ("uid", "TEXT", 0, None, 1),
                ("fingerprint", "TEXT", 1, None, 0),
                ("choice", "TEXT", 1, None, 0),
                ("wallet", "TEXT", 1, None, 0),
                ("event", "INTEGER", 0, None, 0),
                ("event_hash", "TEXT", 1, None, 0),
            ],
        )
        self.assertFalse(db.execute("PRAGMA foreign_key_list(revx_links)").fetchall())
        # Several decisions may lack a journal entry, but an entry belongs to one transaction.
        self.save(db, OWN, (OTHER, *OWN[1:]))
        with db:
            db.execute("UPDATE revx_links SET event=1,event_hash=? WHERE uid=?", (HASH, UID))
        for sql in ("UPDATE revx_links SET event=1 WHERE uid=?", "UPDATE revx_links SET uid='x',event=1 WHERE uid=?"):
            with self.assertRaises(sqlite3.IntegrityError), db:
                db.execute(sql, (OTHER,))

    def test_upgrade_keeps_journal(self):
        self.post("Köp", "1", "1000")
        db = self.connect()
        with db:
            db.execute("DROP TABLE revx_links")
        before = [tuple(r) for r in db.execute("SELECT * FROM events")]
        db = self.connect()
        self.assertEqual(self.rows(db), [])
        self.assertEqual([tuple(r) for r in db.execute("SELECT * FROM events")], before)

    def test_check(self):
        for choice in ("own", "sale", "payment", "gift", "unknown", "keep", "correct"):
            revx_links.check(UID, FP, choice, "Å" * 80, 7, HASH)
        revx_links.check(*OWN)
        for field, value in (
            (0, "id"),
            (0, UID + "\n"),
            (0, None),
            (1, "A" * 64),
            (1, "a" * 63),
            (1, ""),
            (2, "buy"),
            (2, ""),
            (3, "x" * 81),
            (3, "a\nb"),
            (3, None),
            (4, None),
            (4, 0),
            (4, "1"),
            (4, True),
            (5, ""),
            (5, "B" * 64),
            (5, None),
        ):
            row = list(SALE)
            row[field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                revx_links.check(*row)
        with self.assertRaises(ValueError):
            revx_links.check(*OWN[:5], HASH)

    def test_roundtrip(self):
        self.post("Köp", "1", "1000")
        db = self.connect()
        self.save(db, OWN, SALE)
        for phrase in ("", "en lång lösenfras 123"):
            with self.subTest(encrypted=bool(phrase)):
                name = backups.create(db, web.DB, phrase=phrase)
                self.assertEqual(backups.trial(db, web.DB, name, phrase)[0], 1)
                with db:
                    db.execute("DELETE FROM revx_links WHERE uid=?", (UID,))
                    db.execute("UPDATE revx_links SET choice='payment'")
                backups.restore(db, web.DB, name, phrase)
                self.assertEqual(self.rows(db), [OWN, SALE])

    def test_older_copy_clears_decisions(self):
        self.post("Köp", "1", "1000")
        db = self.connect()
        name = self.altered(backups.create(db, web.DB), "DROP TABLE revx_links")
        self.save(db, OWN, SALE)
        backups.restore(db, web.DB, name)
        self.assertEqual(self.rows(db), [])
        self.assertEqual(len(web.rows(db, "BTC")), 1)
        shield = next(r["name"] for r in backups.listing(web.DB) if r["kind"] == "skydd")
        backups.restore(db, web.DB, shield)
        self.assertEqual(self.rows(db), [OWN, SALE])

    def test_invalid_copy_changes_nothing(self):
        db = self.connect()
        self.save(db, OWN, SALE)
        loose = (
            """CREATE TABLE t(uid TEXT PRIMARY KEY,fingerprint TEXT NOT NULL,choice TEXT NOT NULL,
            wallet TEXT NOT NULL,event INTEGER,event_hash TEXT NOT NULL)""",
            "INSERT INTO t SELECT * FROM revx_links",
            "DROP TABLE revx_links",
            "ALTER TABLE t RENAME TO revx_links",
            f"UPDATE revx_links SET event=1,event_hash='{HASH}'",
        )
        for statements in (
            ("UPDATE revx_links SET choice='buy'",),
            ("UPDATE revx_links SET uid='x' WHERE event IS NULL",),
            ("UPDATE revx_links SET event_hash=''",),
            ("UPDATE revx_links SET event='x' WHERE event=1",),
            ("UPDATE revx_links SET wallet=x'00'",),
            ("ALTER TABLE revx_links ADD COLUMN key TEXT",),
            ("ALTER TABLE revx_links DROP COLUMN wallet",),
            loose,
        ):
            with self.subTest(statements=statements):
                name = self.altered(backups.create(db, web.DB), *statements)
                with self.assertRaisesRegex(ValueError, "Revolut-valen|Kopians tabeller"):
                    backups.restore(db, web.DB, name)
                self.assertEqual(self.rows(db), [OWN, SALE])

    def test_outdated_event_never_blocks_backup(self):
        self.post("Köp", "1", "1000")
        db = self.connect()
        self.save(db, SALE, (UID, FP, "keep", "", 999, HASH))
        with db:
            db.execute("UPDATE events SET cancelled=1")
        backups.restore(db, web.DB, backups.create(db, web.DB))
        self.assertEqual([r[4] for r in self.rows(db)], [999, 1])

    def test_reset(self):
        self.post("Köp", "1", "1000")
        db = self.connect()
        for keep in (True, False):
            with self.subTest(keep_wallets=keep):
                with db:
                    db.execute("DELETE FROM revx_links")
                self.save(db, OWN, SALE)
                backups.reset(db, web.DB, keep)
                self.assertEqual(self.rows(db), [])
                backups.restore(db, web.DB, backups.listing(web.DB)[0]["name"])
                self.assertEqual(self.rows(db), [OWN, SALE])

    def test_failed_reset_and_restore_keep_decisions(self):
        db = self.connect()
        name = backups.create(db, web.DB)
        self.save(db, OWN)
        with db:
            db.execute(
                "CREATE TRIGGER stop BEFORE DELETE ON revx_links BEGIN SELECT RAISE(ABORT,'stop'); END"
            )
        for action in (lambda: backups.reset(db, web.DB, False), lambda: backups.restore(db, web.DB, name)):
            with self.assertRaises(sqlite3.IntegrityError):
                action()
            self.assertEqual(self.rows(db), [OWN])

    def test_daily_copy_with_only_decisions(self):
        db = self.connect()
        self.assertIsNone(backups.create(db, web.DB, "auto"))
        self.save(db, OWN)
        self.assertIsNotNone(backups.create(db, web.DB, "auto"))

    def test_copy_has_no_keys(self):
        key = "7" * 64
        private = Ed25519PrivateKey.generate().private_bytes_raw()
        revx_sync.store(
            web.DB, web.PASSWORD, dict(private=private.hex(), key=key, auto=False, version="1")
        )
        db = self.connect()
        self.save(db, OWN)
        data = (backups.folder(web.DB) / backups.create(db, web.DB)).read_bytes()
        self.assertIn(UID.encode(), data)
        for secret in (key.encode(), private, private.hex().encode(), revx_sync.vault(web.DB).read_bytes()):
            self.assertNotIn(secret, data)
