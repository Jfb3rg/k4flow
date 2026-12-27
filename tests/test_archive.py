from contextlib import closing
from io import BytesIO
from pathlib import Path
import sqlite3
import shutil
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from app import archive, backups, dropfolder, web, years
from tests import test_journal, test_years
from tests.test_dropfolder import CLEAN
from tests.test_legacy import sample

KEY = archive.fingerprint(CLEAN)


class Archive(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post
    mark = test_years.YearMarks.mark

    def send(self, path="/arkiv", **fields):
        self.client.get("/", auth=self.auth)
        with self.client.session_transaction() as state:
            fields["token"] = state["token"]
        return self.client.post(path, auth=self.auth, data=fields)

    def get(self, path="/arkiv"):
        response = self.client.get(path, auth=self.auth)
        self.assertEqual(response.status_code, 200)
        return response

    def upload(self, **kwargs):
        return self.send(action="upload", original=(BytesIO(CLEAN), "Demo.csv"), **kwargs)

    def apply(self, **extra):
        with self.client.session_transaction() as s:
            key = s["preview"]
        result = self.send("/import", apply=key, **extra)
        self.assertEqual(result.status_code, 303, result.text[-500:])

    def test_multi_duplicate_search(self):
        self.assertEqual(
            self.send(
                action="upload",
                original=[
                    (BytesIO(CLEAN), "demo.csv"),
                    (BytesIO(CLEAN), "ny.csv"),
                    (BytesIO(b"%PDF-1.6"), "kvitto.pdf"),
                ],
                provider="Bank",
                docasset="SOL",
                docyear="2023",
            ).status_code,
            303,
        )
        self.assertIn("Redan i arkivet: 1", self.get().text)
        self.assertIn("demo.csv", self.get("/arkiv?year=2023&asset=SOL&source=Bank&q=DEMO").text)
        self.assertNotIn("demo.csv", self.get("/arkiv?year=2024").text)
        self.assertNotIn("ny.csv", self.get().text)
        download = self.get("/arkiv/" + KEY)
        self.assertEqual(download.data, CLEAN)
        self.assertIn("attachment", download.headers["Content-Disposition"])
        self.assertEqual(self.client.get("/arkiv/" + KEY).status_code, 401)
        self.assertEqual(self.client.post("/arkiv", auth=self.auth).status_code, 403)
        self.assertEqual(self.client.get("/arkiv/absent", auth=self.auth).status_code, 404)

    def test_upload_total_limit(self):
        big = b"a" * (4 * 1024 * 1024 + 1)
        page = self.send(action="upload", original=[(BytesIO(big), "a.csv"), (BytesIO(big), "b.csv")])
        self.assertIn("8 MB totalt", page.text)
        with closing(web.connect()) as db:
            self.assertFalse(db.execute("SELECT 1 FROM originals").fetchone())

    def test_partial_import_allows_retry(self):
        self.upload()
        with closing(web.connect()) as db, db:
            archive.record_import(db, KEY, [], [dict(status="Ny"), dict(status="Konflikt")])
            self.assertFalse(archive.info(db, KEY)["applied"])

    def test_pdf_review_uses_saved_original(self):
        from tests.test_documents import TEXT, documents

        data = b"%PDF-1.4 demo"
        key = archive.fingerprint(data)
        with patch.object(documents, "extract", return_value=TEXT):
            page = self.send("/dokument", file=(BytesIO(data), "demo.pdf"), keep_original="1")
        self.assertIn(key, page.text)
        form = dict(count="2", provider="Revolut", document_review="1", reviewed="yes", original_key=key)
        for i, row in enumerate(documents.suggestions(TEXT)):
            form.update({f"{k}_{i}": v for k, v in row.items()})
        self.assertIn("Utgående", self.send("/import", **form).text)
        self.apply()
        with closing(web.connect()) as db:
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM original_links WHERE kind='receipt' AND digest=?", (key,)
                ).fetchone()[0],
                2,
            )

    def test_bad_batch_is_atomic(self):
        result = self.send(
            action="upload", original=[(BytesIO(CLEAN), "a.csv"), (BytesIO(b"bad"), "bad.pdf")]
        )
        self.assertIn("filtypen", result.text)
        self.assertNotIn("a.csv", self.get().text)
        self.upload()
        self.assertEqual(self.get("/arkiv/" + KEY).data, CLEAN)

    def test_link_does_not_change_ledger_or_year(self):
        self.post("Köp", "1", "100")
        self.mark(2024)
        self.assertIn("utan kopplat original · 1", self.get().text)
        self.upload(event="1")
        self.assertIn("Koppla loss", self.get("/arkiv?event=1").text)
        self.assertIn(KEY, self.get("/?year=2024").text)
        self.assertIn("Demo.csv", self.get("/arkiv?asset=BTC&year=2024").text)
        self.send(action="unlink", digest=KEY, event="1")
        self.assertNotIn(KEY, self.get("/?year=2024").text)
        self.send(action="link", digest=KEY, event="1")
        self.assertIn(KEY, self.get("/?year=2024").text)
        self.send(action="delete", digest=KEY)
        self.assertIn(KEY, self.get("/?year=2024").text)
        self.send(action="delete", digest=KEY, confirm="yes")
        self.assertNotIn(KEY, self.get("/?year=2024").text)
        with closing(web.connect()) as db:
            self.assertTrue(years.states(db, 2024)[2024]["done"])

    def test_automatic_link_and_duplicate_protection(self):
        page = self.send("/import", file=(BytesIO(CLEAN), "demo.csv"), keep_original="1")
        self.assertIn("Bekräfta import", page.text)
        self.apply(batch="1")
        with closing(web.connect()) as db:
            self.assertEqual(set(archive.linked(db)), {1, 2})
        again = self.send("/import", file=(BytesIO(CLEAN), "new.csv"), keep_original="1")
        self.assertIn("redan importerat", again.text)
        self.assertNotIn("Bekräfta import", again.text)
        self.send(action="unlink", digest=KEY, event="1")
        with closing(web.connect()) as db:
            self.assertEqual(set(archive.linked(db)), {2})

    def test_legacy_and_multiple_years(self):
        data = sample()
        page = self.send("/import", file=(BytesIO(data), "demo.xlsx"), keep_original="1")
        self.assertIn("Bekräfta import", page.text)
        self.apply(historical="1", duplicates="on")
        self.assertIn("demo.xlsx", self.get("/arkiv?asset=BTC&year=2023").text)
        self.assertNotIn("demo.xlsx", self.get("/arkiv?asset=SOL&year=2023").text)
        with closing(web.connect()) as db:
            self.assertEqual(len(archive.linked(db)), 6)

    def test_default_no_files(self):
        self.send("/import", file=(BytesIO(CLEAN), "demo.csv"))
        self.apply()
        self.assertNotIn("demo.csv", self.get().text)
        self.assertFalse((web.DB.parent / "arkiv").exists())

    def test_dropfolder_opt_in(self):
        self.get()
        with closing(web.connect()) as db:
            dropfolder.configure(db, web.DB, "local", True)
            folder = web.DB.parent / "import"
            (folder / "a.csv").write_bytes(CLEAN)
            (folder / "b.pdf").write_bytes(b"%PDF-1.6")
            for _ in range(2):
                dropfolder.scan(db, web.DB)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM originals").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM inbox").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone()[0], 0)
            self.assertEqual(archive.read(db, KEY)[1], CLEAN)

    def test_archive_only_backup_reset_restore(self):
        self.upload()
        with closing(web.connect()) as db:
            name = backups.create(db, web.DB, "auto")
            self.assertTrue(name)
            backups.reset(db, web.DB, False)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM originals").fetchone()[0], 0)
            backups.restore(db, web.DB, name)
        self.assertEqual(self.get("/arkiv/" + KEY).data, CLEAN)
        file = backups.checked(web.DB, name)
        with TemporaryDirectory() as root, patch.object(web, "DB", Path(root) / "new.sqlite"):
            shutil.copyfile(file, backups.folder(web.DB) / name)
            with closing(web.connect()) as db:
                backups.restore(db, web.DB, name)
                self.assertEqual(archive.read(db, KEY)[1], CLEAN)

    def test_missing_storage_prevents_reset(self):
        self.upload()
        folder = web.DB.parent / "arkiv"
        folder.rename(folder.with_name("old"))
        with closing(web.connect()) as db:
            with self.assertRaises(ValueError):
                backups.reset(db, web.DB, False)
            self.assertEqual(db.execute("SELECT count(*) FROM originals").fetchone()[0], 1)
        self.assertFalse(folder.exists())

    def test_backup_detects_corrupt_original(self):
        self.upload()
        with closing(web.connect()) as db:
            name = backups.create(db, web.DB)
            with closing(sqlite3.connect(backups.checked(web.DB, name))) as copy:
                copy.row_factory = sqlite3.Row
                copy.execute("UPDATE original_bytes SET data=zeroblob(length(data))")
                with self.assertRaises(ValueError):
                    backups.validate(copy, db)

    def test_repair_after_disconnect(self):
        self.upload()
        with closing(web.connect()) as db:
            name = backups.create(db, web.DB)
        folder = web.DB.parent / "arkiv"
        folder.rename(folder.with_name("old"))
        with closing(web.connect()) as db:
            self.assertEqual(backups.repair_archive(db, web.DB, name), 1)
            self.assertEqual(archive.read(db, KEY)[1], CLEAN)

    def test_repair_after_damage(self):
        self.upload()
        with closing(web.connect()) as db, db:
            archive.attach(db)
            db.execute("UPDATE vault.files SET data=x'00'")
        self.upload()
        self.assertEqual(self.get("/arkiv/" + KEY).data, CLEAN)

    def test_multiple_read_only(self):
        self.upload()
        result = self.send("/arkiv/tolka", digest=KEY)
        self.assertEqual(result.json["years"], ["2024"])
        self.assertEqual(result.json["assets"], ["BTC"])
        self.assertEqual(result.json["count"], 2)
        with closing(web.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM inbox").fetchone()[0], 0)

    def test_backfill_folder(self):
        self.get()
        with closing(web.connect()) as db:
            dropfolder.configure(db, web.DB, "local")
            (web.DB.parent / "import" / "a.csv").write_bytes(CLEAN)
            for _ in range(2):
                dropfolder.scan(db, web.DB)
            dropfolder.configure(db, web.DB, "local", True)
            for _ in range(2):
                dropfolder.scan(db, web.DB)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM originals").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM inbox").fetchone()[0], 2)

    def test_dropfolder_retry(self):
        self.get()
        with closing(web.connect()) as db:
            dropfolder.configure(db, web.DB, "local", True)
            (web.DB.parent / "import" / "a.csv").write_bytes(CLEAN)
            dropfolder.scan(db, web.DB)
            with patch.object(archive, "save", side_effect=OSError):
                dropfolder.scan(db, web.DB)
            self.assertEqual(dropfolder.scan(db, web.DB), 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM originals").fetchone()[0], 1)

    def test_suggested_link_requires_confirmation_and_fresh_entry(self):
        self.post("Köp", "1", "100")
        demo = b"%PDF-1.6"
        key = archive.fingerprint(demo)
        self.send(action="upload", original=(BytesIO(demo), "demo.pdf"))
        self.assertIn("data-auto", self.get().text)
        hit = dict(id=1, stamp="2024-06-07", asset="BTC", kind="Köp", reason="Datum och belopp")
        with patch("app.documents.extract", return_value="BTC"), patch(
            "app.receipt_match.suggest", return_value=[hit]
        ):
            result = self.send("/arkiv/tolka", digest=key)
            suggestion = result.json["matches"][0]
        self.assertEqual(suggestion["id"], 1)
        fields = dict(action="suggested", digest=key, event="1", inline="1")
        self.assertEqual(self.send(**fields, snapshot="old").status_code, 409)
        with closing(web.connect()) as db:
            self.assertFalse(archive.linked(db))
        linked = self.send(**fields, snapshot=suggestion["snapshot"]).json
        self.assertEqual(linked["linked"], 1)
        self.assertNotEqual(linked["snapshot"], suggestion["snapshot"])
        with closing(web.connect()) as db:
            self.assertEqual(archive.linked(db)[1], {key})
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)

    def test_existing_receipt_never_offers_another_identical_order(self):
        for _ in range(2):
            self.post("Köp","1","500")
        with closing(web.connect()) as db, db:
            key, _ = archive.save(db, "demo.pdf", b"%PDF-1.6")
        text = "MoonPay\nBuy 1 BTC\nTotal 500 SEK\nOrder completed 2024-06-07 12:00"
        with patch("app.documents.extract", return_value=text):
            hits = self.send("/arkiv/tolka", digest=key).json["matches"]
            self.assertEqual(len(hits), 2)
            for i, hit in enumerate(hits):
                response = self.send(action="suggested", digest=key, event=str(hit["id"]),
                                     inline="1", snapshot=hit["snapshot"])
                self.assertEqual(response.status_code, 409 if i else 200)
            result = self.send("/arkiv/tolka", digest=key).json
            self.assertEqual(result["matches"], [])
            self.assertEqual(result["existing"], [hits[0]["id"]])

    def test_old_ramp_summary_is_only_used_to_suggest_a_link(self):
        self.post("Köp","0.00123456","500")
        with closing(web.connect()) as db, db:
            key, _ = archive.save(db, "summary.pdf", b"%PDF-1.6")
        text = """Transaction completed
Bought 0,001235 BTC
for 500,00 kr
Completed 7 jun. 2024 12:00
Service provider Ramp Swaps (Ireland) Ltd.
Fees in total 20,00 kr
Price 1 BTC = 388 802,49 kr
Fees in total 20,00 kr"""
        with self.assertRaises(ValueError):
            web.documents.suggestions(text)
        with patch("app.documents.extract", return_value=text):
            result = self.send("/arkiv/tolka", digest=key).json
            self.assertEqual(result["provider"], "Ramp")
            self.assertEqual(result["years"], ["2024"])
            self.assertEqual([m["id"] for m in result["matches"]], [1])
        with patch("app.documents.extract", return_value=text+"\nSaving on your next transaction"):
            self.assertEqual(self.send("/arkiv/tolka", digest=key).status_code,400)
        with patch("app.documents.extract", return_value=text+"\nPending"):
            self.assertEqual(self.send("/arkiv/tolka", digest=key).status_code,400)
