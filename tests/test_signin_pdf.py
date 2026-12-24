from contextlib import closing
from datetime import date
from decimal import Decimal
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from openpyxl import load_workbook
from app import login, rates, web, years
from app.ledger import k4_groups
from tests import test_journal, test_years


class Login(TestCase):
    setUp = test_journal.Journal.setUp
    headers = {"Accept": "text/html", "User-Agent": "Mozilla/5.0"}

    def login(self, password="example"):
        form = self.client.get("/logga-in")
        self.assertIn('autocomplete="current-password"', form.text)
        with self.client.session_transaction() as state:
            token = state["signin_token"]
        return self.client.post(
            "/logga-in", data=dict(username="k4flow", password=password, signin_token=token)
        )

    def test_browser_no_popup(self):
        target = "/oversikt?year=2024"
        page = self.client.get(target, headers=self.headers, auth=self.auth)
        self.assertEqual(page.location, "/logga-in")
        self.assertNotIn("WWW-Authenticate", page.headers)
        self.assertEqual(self.client.post("/logga-in", data={}).status_code, 403)
        failure = self.login("wrong")
        self.assertEqual(failure.status_code, 401)
        self.assertNotIn("WWW-Authenticate", failure.headers)
        success = self.login()
        self.assertEqual(success.location, target)
        self.assertIn("HttpOnly", success.headers["Set-Cookie"])
        self.assertIn("Logga ut", self.client.get(target).text)
        self.assertEqual(self.client.post("/logga-ut").status_code, 403)
        with self.client.session_transaction() as state:
            token = state["logout_token"]
            sid = state["sid"]
        self.assertEqual(self.client.post("/logga-ut", data=dict(logout_token=token)).status_code, 303)
        self.assertFalse(login.valid(sid, "k4flow"))
        self.assertEqual(self.client.get("/").status_code, 401)

    def test_expiry(self):
        self.login()
        with patch("app.login.time.monotonic", return_value=10**14):
            self.assertEqual(self.client.get("/").status_code, 401)

    @patch.dict("app.login.FAILURES", clear=True)
    def test_rate_limit(self):
        for _ in range(8):
            self.assertEqual(self.client.get("/", auth=("test", "wrong")).status_code, 401)
        self.assertEqual(self.login().status_code, 429)
        self.assertEqual(self.client.get("/", auth=self.auth).status_code, 429)

    def test_renaming_revokes_session(self):
        self.login()
        self.client.get("/")
        with self.client.session_transaction() as state:
            token = state["token"]
        self.client.post("/kopior", data=dict(token=token, login_name="Demo", repeat_name="Demo"))
        self.assertEqual(self.client.get("/").status_code, 401)


class Export(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post
    mark = test_years.YearMarks.mark
    report = test_journal.Journal.report
    path = "/k4.pdf?year=2024"

    def test_download_gate(self):
        self.assertEqual(self.client.get(self.path).status_code, 401)
        self.assertEqual(self.client.get(self.path, auth=self.auth).status_code, 303)
        self.assertIn(self.path, self.mark(2024))
        result = self.client.get(self.path, auth=self.auth)
        self.assertEqual(result.mimetype, "application/pdf")
        self.assertTrue(result.data.startswith(b"%PDF-"))
        self.assertIn("K4Flow-K4-D-2024.pdf", result.headers["Content-Disposition"])
        self.assertIn("no-store", result.headers["Cache-Control"])
        self.mark(2024, "open")
        self.assertEqual(self.client.get(self.path, auth=self.auth).status_code, 303)
        self.mark(2024)
        self.post("Köp", "1", "100", "2023-02-01T10:00")
        self.assertEqual(self.client.get(self.path, auth=self.auth).status_code, 303)
        self.assertNotIn(self.path, self.client.get("/?year=2024", auth=self.auth).text)

    def test_excel_group_parity(self):
        self.post("Köp", "3", "300")
        for value in ("150", "80", "100"):
            self.post("Sälj", "1", value)
        groups = k4_groups(self.report())
        self.assertEqual(
            groups,
            [("Vinst", 1, 150, 100, 50, 0), ("Förlust", 1, 80, 100, 0, 20), ("Noll", 1, 100, 100, 0, 0)],
        )
        self.mark(2024)
        result = self.client.get(self.path, auth=self.auth)
        self.assertEqual(result.mimetype, "application/pdf")
        book = load_workbook(BytesIO(self.client.get("/utkast.xlsx?year=2024", auth=self.auth).data))
        self.assertEqual([r[2:] for r in list(book["K4 per grupp"].values)[1:]], groups)

    def test_price_alert_does_not_change_mark(self):
        self.post("Köp", "1", "100")
        self.mark(2024)
        with closing(web.connect()) as db, db:
            db.execute(
                "INSERT INTO quotes(asset,minute,price,source) SELECT asset,unixepoch(instant)/60,'80','Test' FROM events"
            )
            self.assertTrue(years.states(db, 2024)[2024]["done"])
        page = self.client.get("/?year=2024", auth=self.auth)
        self.assertIn("Kontrollera priset", page.text)
        self.assertIn("+25 %", page.text)
        self.assertEqual(self.report()["cost"], 100)

    @patch.dict("app.rates.CACHE", clear=True)
    def test_gap_no_future_rate(self):
        data = BytesIO(b'[{"date":"2024-06-05","value":10.25},{"date":"2024-06-07","value":11.06}]')
        with patch("app.rates.urlopen", return_value=data) as api:
            self.assertEqual(rates.quote("EUR", date(2024, 6, 6)), (Decimal("10.25"), date(2024, 6, 5)))
            self.assertEqual(rates.quote("EUR", date(2024, 6, 7))[0], Decimal("11.06"))
            with self.assertRaises(ValueError):
                rates.quote("EUR", date(2024, 6, 10))
            api.assert_called_once()
