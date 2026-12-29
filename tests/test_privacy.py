from contextlib import closing
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from openpyxl import Workbook

from app import archive, network, privacy, web, watch
from tests import test_archive, test_journal


class Privacy(TestCase):
    setUp = test_journal.Journal.setUp
    send = test_archive.Archive.send
    get = test_archive.Archive.get

    def test_return_navigation_only(self):
        self.client.get("/?year=2025&asset=BTC&q=hidden&token=sensitive", headers={"Accept": "text/html"})
        with self.client.session_transaction() as state:
            self.assertEqual(state["return_to"], "/?year=2025&asset=BTC")

    def test_browser_boundaries(self):
        page = self.client.get("/logga-in")
        self.assertIn("connect-src 'self'", page.headers["Content-Security-Policy"])
        self.assertIn("blob:", page.headers["Content-Security-Policy"])
        self.assertEqual(page.headers["Cross-Origin-Resource-Policy"], "same-origin")
        with self.client.session_transaction() as state:
            token = state["signin_token"]
        resp = self.client.post("/logga-in", headers={"Sec-Fetch-Site": "cross-site"},
                                data=dict(username="k4flow", password="example", signin_token=token))
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(self.client.get("/").status_code, 401)

    def test_https_mode(self):
        with patch.dict(web.app.config, SESSION_COOKIE_SECURE=True):
            page = self.client.get("/logga-in", base_url="https://localhost")
            self.assertIn("Secure", page.headers["Set-Cookie"])
            self.assertIn("Strict-Transport-Security", page.headers)

    def test_private_input_not_echoed_or_archived(self):
        phrase = " ".join(["apple"] * 12)
        response = self.send(action="upload", provider=phrase, original=(BytesIO(b"data"), "example.csv"))
        self.assertEqual(response.status_code, 400)
        self.assertNotIn(phrase, response.text)
        self.assertIn(privacy.WARNING, response.text)
        for text in [phrase, "xprv" + "A" * 107, "L" + "A" * 51, "f" * 64, "[" + "1," * 63 + "1]"]:
            with self.assertRaisesRegex(ValueError, privacy.WARNING):
                watch.addresses("BTC", text)
        with closing(web.connect()) as db:
            self.assertFalse(db.execute("SELECT 1 FROM originals").fetchone())

    def test_transaction_references(self):
        for ref in ["a" * 64, "A" * 88, "xpub" + "A" * 107, "2024-01-03 · köp av BTC"]:
            privacy.check(ref)

    def test_documents(self):
        value = " ".join(["apple"] * 12)
        with self.assertRaisesRegex(ValueError, privacy.WARNING):
            archive.check_upload("table.csv", value.encode("utf-16"))
        book = Workbook()
        book.active.append(["Note", value])
        out = BytesIO()
        book.save(out)
        with self.assertRaisesRegex(ValueError, privacy.WARNING):
            archive.check_upload("table.xlsx", out.getvalue())
        for part in ["xl/vbaProject.bin", "../test"]:
            out = BytesIO()
            with ZipFile(out, "w") as z:
                z.writestr("xl/workbook.xml", "<test/>")
                z.writestr(part, "data")
            with self.assertRaises(ValueError):
                archive.check_upload("table.xlsx", out.getvalue())

    def test_limits_and_redirect_policy(self):
        with self.assertRaises(ValueError):
            network.read_json(BytesIO(b"[123]"), limit=4)
        self.assertEqual(network.read_json(BytesIO(b"[123]"), limit=5), [123])
        self.assertIsNone(network.NoRedirect().redirect_request())
        with patch("app.network.build_opener") as build:
            with self.assertRaises(ValueError):
                network.urlopen("file:///example", timeout=1)
            build.assert_not_called()
            network.urlopen("https://example.invalid", timeout=1)
            self.assertIsInstance(build.call_args.args[0], network.NoRedirect)

    def test_exception_log_does_not_include_input(self):
        with web.app.test_request_context("/?q=hidden"):
            with self.assertLogs(web.app.logger, level="ERROR") as logs:
                web.app.log_exception((ValueError, ValueError("private message"), None))
        self.assertNotIn("hidden", str(logs.output))
        self.assertNotIn("private message", str(logs.output))
        self.assertIn("ValueError", str(logs.output))
