from decimal import Decimal
from time import time
from unittest import TestCase
from unittest.mock import patch

from tests import test_journal


class Personal(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post

    def get(self, url):
        response = self.client.get(url, auth=self.auth)
        self.assertEqual(response.status_code, 200)
        return response.text

    def test_start_only_at_root(self):
        self.assertIn("location.replace('/oversikt')", self.get("/"))
        for path in ("/?year=2024", "/?asset=SOL", "/oversikt", "/kopior"):
            self.assertNotIn("location.replace('/oversikt')", self.get(path))
        self.assertIn('data-pref="start"', self.get("/kopior"))
        view = self.get("/oversikt?year=2024")
        self.assertIn('data-pref="accent"', view)
        self.assertIn('id="full-chart"', view)
        self.assertIn('value="q4"', view)
        self.assertIn('asset=BTC&year=2024&scope=year#watch', view)
        self.assertIn('asset=SOL&year=2024&scope=year#watch', self.get('/?asset=SOL&year=2024'))

    def test_market_shares_require_prices(self):
        self.post("Köp", "1", "100")
        self.post("Köp", "2", "100", asset="SOL")
        quotes = {"BTC": (Decimal(800), int(time())), "SOL": (Decimal(100), int(time()))}
        with patch("app.dashboard.spot", return_value=quotes):
            self.assertIn("80 %", self.get("/marknad"))
            del quotes["BTC"]
            self.assertNotIn('class="ring"', self.get("/marknad"))

    def test_wallet_shares_require_complete_data(self):
        wallets = [dict(name="A", balance=Decimal(3), count=1), dict(name="B", balance=Decimal(1), count=1)]
        with patch("app.wallets.groups", return_value=wallets), patch("app.balances.watched") as watched:
            watched.return_value = dict(total=Decimal(4), journal=Decimal(4), diff=Decimal(0))
            self.assertIn("75 %", self.get("/oversikt"))
            watched.return_value = dict(error="Inväntar saldo")
            self.assertNotIn('class="track"', self.get("/oversikt"))

    def test_comparison_partial_quotes(self):
        self.post("Köp", "2", "500")
        with patch("app.dashboard.enabled", return_value=True), patch("app.history.prices") as prices:
            prices.return_value = {("BTC", 6): (Decimal(300), None)}
            page = self.get("/historik?year=2024")
            self.assertIn("Jun · Marknad 600 kr · Köp 500 kr · Omkostnad 500 kr · Orealiserat 100 kr", page)
            self.assertIn("Jul · Kurs saknas · Köp 500 kr", page)
