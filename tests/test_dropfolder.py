import os
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from app import backups, dropfolder, web

HEAD = "Datum;Typ;Antal BTC;Avgift BTC;Belopp SEK;Txid;Kommentar"


def csv(*lines):
    return ("\n".join((HEAD,) + lines) + "\n").encode()


CLEAN = csv("2024-06-07 12:00;Köp;0,0015;;1 049,50;;", "2024-06-08 12:00;Köp;0,002;;1 500;;")


class DropFolder(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "journal.sqlite"
        for target, key, value in [(web, "DB", self.path),
                                   (dropfolder, "EXTERNAL", self.root / "imports")]:
            p = patch.object(target, key, value)
            p.start()
            self.addCleanup(p.stop)
        self.db = web.initialize()
        self.addCleanup(self.db.close)
        dropfolder.schema(self.db)
        dropfolder.reset(self.db)
        self.db.commit()
        dropfolder.configure(self.db, self.path, "local")
        self.folder = self.root / "import"

    def inbox(self):
        return self.db.execute("SELECT count(*) FROM inbox").fetchone()[0]

    def twice(self):
        return dropfolder.scan(self.db, self.path) + dropfolder.scan(self.db, self.path)

    def test_imports_stable_clean_file_once(self):
        f = self.folder / "a.csv"
        f.write_bytes(CLEAN)
        before = f.stat()
        self.assertEqual(dropfolder.scan(self.db, self.path), 0)
        self.assertEqual(self.inbox(), 0)
        self.assertEqual(dropfolder.scan(self.db, self.path), 1)
        self.assertEqual(self.inbox(), 2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM events").fetchone()[0], 0)
        self.assertEqual(f.read_bytes(), CLEAN)
        self.assertEqual(f.stat().st_mtime_ns, before.st_mtime_ns)
        view = dropfolder.view(self.db, self.path)
        self.assertEqual(view["latest"]["status"], "imported")
        self.assertEqual(view["imported_rows"], 2)
        self.assertEqual(view["choice"], "local")
        # Same content under another name, and rescans, are idempotent.
        (self.folder / "copy.csv").write_bytes(CLEAN)
        self.twice()
        dropfolder._clear_memory()
        self.twice()
        self.assertEqual(self.inbox(), 2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM dropfolder_files").fetchone()[0], 1)

    def test_changing_file_waits(self):
        f = self.folder / "a.csv"
        f.write_bytes(CLEAN[:-30] + b"\n")
        dropfolder.scan(self.db, self.path)
        f.write_bytes(CLEAN)
        dropfolder.scan(self.db, self.path)
        self.assertEqual(self.inbox(), 0)
        dropfolder.scan(self.db, self.path)
        self.assertEqual(self.inbox(), 2)

    def test_ignores_symlinks_other_types_and_hidden(self):
        outside = self.root / "outside.csv"
        outside.write_bytes(CLEAN)
        os.symlink(outside, self.folder / "link.csv")
        (self.folder / "a.txt").write_bytes(CLEAN)
        (self.folder / ".a.csv").write_bytes(CLEAN)
        (self.folder / "dir.csv").mkdir()
        self.twice()
        self.assertEqual(self.inbox(), 0)
        self.assertIsNone(dropfolder.view(self.db, self.path)["latest"])

    def test_symlinked_folder_refused(self):
        real = self.root / "real"
        real.mkdir()
        os.symlink(real, self.root / "imports")
        with self.assertRaises(ValueError):
            dropfolder.configure(self.db, self.path, "external")
        self.assertEqual(dropfolder.choice(self.db), "local")

    def test_ambiguous_files_cause_no_writes(self):
        (self.folder / "bad.csv").write_bytes(b"nonsense\n")
        (self.folder / "review.csv").write_bytes(csv("2024-06;Köp;0,0015;;1000;;"))
        (self.folder / "fee.csv").write_bytes(csv("2024-06-07 12:00;Köp;0,0015;0,0001;1000;;"))
        self.twice()
        self.assertEqual(self.inbox(), 0)
        for table in ("incomplete", "receipts", "evidence", "events"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        statuses = sorted(r[0] for r in self.db.execute("SELECT status FROM dropfolder_files"))
        self.assertIn("unreadable", statuses)
        self.assertNotIn("imported", statuses)

    def test_conflict_with_existing_inbox_is_manual(self):
        (self.folder / "a.csv").write_bytes(CLEAN)
        self.twice()
        changed = csv("2024-06-07 12:00;Köp;0,0015;;1 049,50;;", "2024-06-08 12:00;Köp;0,002;;1 500;;",
                      "2024-06-09 12:00;Köp;0,003;;2 000;;")
        (self.folder / "b.csv").write_bytes(changed)
        self.twice()
        # Already-imported rows are skipped, only the new row is added.
        self.assertEqual(self.inbox(), 3)

    def test_locks_and_reset_block_import(self):
        (self.folder / "a.csv").write_bytes(CLEAN)
        dropfolder.scan(self.db, self.path)
        backups.RESETTING.set()
        try:
            dropfolder.scan(self.db, self.path)
        finally:
            backups.RESETTING.clear()
        with backups.MUTATION:
            dropfolder.scan(self.db, self.path)
        with backups.WORKER:
            dropfolder.scan(self.db, self.path)
        self.assertEqual(self.inbox(), 0)
        dropfolder.scan(self.db, self.path)
        self.assertEqual(self.inbox(), 2)

    def test_off_and_reset(self):
        dropfolder.configure(self.db, self.path, "off")
        (self.folder / "a.csv").write_bytes(CLEAN)
        self.twice()
        self.assertEqual(self.inbox(), 0)
        self.assertFalse(dropfolder.view(self.db, self.path)["available"])
        dropfolder.configure(self.db, self.path, "local")
        self.twice()
        self.assertEqual(self.inbox(), 2)
        dropfolder.reset(self.db)
        self.db.commit()
        view = dropfolder.view(self.db, self.path)
        self.assertEqual((view["choice"], view["recent"]), ("off", []))
        with self.assertRaises(ValueError):
            dropfolder.configure(self.db, self.path, "cloud")

    def test_xlsx_and_start(self):
        from openpyxl import Workbook
        from io import BytesIO
        book = Workbook()
        sheet = book.active
        sheet.append(["Datum", "Typ", "Antal BTC", "Belopp SEK"])
        sheet.append(["2024-06-07 12:00", "Köp", "0.0015", "1000"])
        out = BytesIO()
        book.save(out)
        (self.folder / "a.xlsx").write_bytes(out.getvalue())
        stop = threading.Event()

        def connect():
            conn = sqlite3.connect(self.path)
            conn.row_factory = sqlite3.Row
            return conn

        worker = dropfolder.start(connect, self.path, 0.01, stop=stop)
        try:
            for _ in range(500):
                if self.inbox():
                    break
                stop.wait(0.01)
        finally:
            stop.set()
            worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.inbox(), 1)
