from contextlib import closing
from io import BytesIO
from shutil import which
from unittest import TestCase, skipUnless
from zipfile import ZipFile

import cairocffi as cairo
import pyvips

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
        surface = cairo.PDFSurface(pdf, 595, 842)
        canvas = cairo.Context(surface)
        for text in ("One", "Two"):
            canvas.move_to(40, 100)
            canvas.show_text(text)
            canvas.show_page()
        surface.finish()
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

    def test_broken_file_identified_and_escaped(self):
        self.post("Köp", "1", "100")
        self.add("good.csv", b"ok", 1)
        key = self.add("<bad>.csv", b"original", 1)
        with closing(web.connect()) as db, db:
            archive.attach(db)
            db.execute("DELETE FROM vault.files WHERE digest=?", (key,))
        response = self.client.get("/underlag/BTC/2024.zip", auth=self.auth)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.mimetype, "text/plain")
        self.assertIn("<bad>.csv", response.text)

    def test_thumbnails_and_overview(self):
        from pathlib import Path
        self.post("Köp", "1", "100")
        self.post("Köp", "2", "300", asset="SOL")
        key = self.add("bild.png", Path("app/static/ikon.png").read_bytes(), 1)
        url = f"/arkiv/{key}/visa/1?mini=1"
        self.assertEqual(self.client.get(url).status_code, 401)
        response = self.client.get(url, auth=self.auth)
        self.assertEqual(response.status_code, 200)
        image = pyvips.Image.jpegload_buffer(response.data)
        self.assertEqual((image.width, image.height), (240, 240))
        html = self.client.get("/?year=2024", auth=self.auth).text
        self.assertIn("0 av 2 verifierade", html)
        self.assertIn("Återstår att granska · 2", html)
        self.assertIn(url, html)
        self.assertIn('id="retry"', html)
        self.assertIn('id="file-nav"', html)

    def test_transparent_thumbnail_and_busy_pdf(self):
        from unittest.mock import patch
        data = BytesIO()
        cairo.ImageSurface(cairo.FORMAT_ARGB32, 30, 30).write_to_png(data)
        key = self.add("transparent.png", data.getvalue())
        image = self.client.get(f"/arkiv/{key}/visa/1?mini=1", auth=self.auth)
        self.assertEqual(image.status_code, 200)
        thumb = pyvips.Image.jpegload_buffer(image.data)
        self.assertEqual((thumb.width, thumb.height), (30, 30))
        self.assertEqual(thumb.getpoint(0, 0), [255, 255, 255])
        key = self.add("demo.pdf", b"%PDF-1.6")
        with patch("app.documents.preview_page", side_effect=web.documents.PreviewBusy):
            result = self.client.get(f"/arkiv/{key}/visa/1?mini=1", auth=self.auth)
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result.headers["Retry-After"], "2")

    def test_jpeg_orientation_metadata_and_original(self):
        image = pyvips.Image.black(900, 480, bands=3).copy()
        image.set_type(pyvips.GValue.gint_type, "orientation", 6)
        data = image.jpegsave_buffer()
        key = self.add("camera.jpg", data)
        path = f"/arkiv/{key}/visa/1"
        result = self.client.get(path + "?mini=1", auth=self.auth)
        self.assertEqual(result.status_code, 200)
        thumb = pyvips.Image.jpegload_buffer(result.data)
        self.assertEqual((thumb.width, thumb.height), (128, 240))
        self.assertFalse(thumb.get_typeof("exif-data"))
        self.assertEqual(self.client.get(path, auth=self.auth).data, data)

    def test_bad_image_does_not_render(self):
        for data in (b"not an image", b"\\xff\\xd8\\xffinvalid", b"\\x89PNG\\r\\n\\x1a\\ninvalid"):
            with self.assertRaises(ValueError):
                web.documents.thumbnail(data)
