from contextlib import closing
from io import BytesIO
from shutil import which
from unittest import TestCase, skipUnless
from zipfile import ZipFile

from reportlab.pdfgen.canvas import Canvas

from app import archive, web
from tests import test_journal


class Viewer(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post

    def add(self, name, data, *events):
        with closing(web.connect()) as db, db:
            key, _ = archive.save(db, name, data)
            for event in events:
                archive.link(db, key, "event", event)
            return key

    @skipUnless(all(which(tool) for tool in ("pdfinfo", "pdftoppm", "prlimit")), "Poppler eller prlimit saknas")
    def test_preview(self):
        pdf = BytesIO()
        canvas = Canvas(pdf)
        for text in ("One", "Two"):
            canvas.drawString(40, 100, text)
            canvas.showPage()
        canvas.save()
        key = self.add("kvitto.PDF", pdf.getvalue())
        path = f"/arkiv/{key}/visa/"
        self.assertEqual(self.client.get(path+"1").status_code, 401)
        first = self.client.get(path+"1", auth=self.auth)
        self.assertEqual(first.mimetype, "image/png")
        self.assertEqual(first.headers["X-Page-Count"], "2")
        self.assertEqual(first.headers["Cache-Control"], "no-store")
        self.assertNotEqual(first.data, self.client.get(path+"2", auth=self.auth).data)
        self.assertEqual(self.client.get(path+"3", auth=self.auth).status_code, 404)
        image = self.add("foto.png", first.data)
        self.assertEqual(self.client.get(f"/arkiv/{image}/visa/1", auth=self.auth).data, first.data)
        self.assertEqual(self.client.get(f"/arkiv/{key}", auth=self.auth).data, pdf.getvalue())

    def test_zip_scope(self):
        self.post("Köp", "1", "100")
        self.post("Köp", "1", "200")
        self.post("Köp", "1", "300", asset="SOL")
        self.post("Köp", "1", "400", stamp="2025-01-01T00:00")
        key = self.add("demo.csv", b"a", 1, 2)
        self.add("demo.csv", b"b", 1)
        self.add("other.csv", b"c", 3, 4)
        self.assertEqual(self.client.get(f"/arkiv/{key}/visa/1", auth=self.auth).status_code, 404)
        html = self.client.get("/?year=2024", auth=self.auth).text
        path = "/underlag/BTC/2024"
        self.assertEqual(self.client.get(path+".zip").status_code, 401)
        for suffix, expected in [(".zip", [b"a", b"b"]), ("/1.zip", [b"a", b"b"]), ("/2.zip", [b"a"])]:
            if len(expected) > 1:
                self.assertIn(path+suffix, html)
            with self.client.get(path+suffix, auth=self.auth) as response:
                self.assertEqual(response.mimetype, "application/zip")
                with ZipFile(BytesIO(response.data)) as package:
                    self.assertEqual(sorted(package.read(n) for n in package.namelist()), expected)
        for suffix in ("/3.zip", "/4.zip", "/999.zip"):
            self.assertEqual(self.client.get(path+suffix, auth=self.auth).status_code, 404)
