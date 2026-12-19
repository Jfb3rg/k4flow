from contextlib import closing
from decimal import Decimal
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from openpyxl import load_workbook

from app import dashboard, web
from tests import test_journal


class Overview(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post

    def test_annual_export(self):
        self.post("Köp", "2", "1000", "2023-12-01T10:00")
        self.post("Sälj", "1", "800", "2024-02-01T10:00")
        self.post("Köp", "3", "900", "2025-02-01T10:00")
        result = self.client.get("/utkast.xlsx?year=2024", auth=self.auth)
        book = load_workbook(BytesIO(result.data))
        self.assertEqual(book.active.title, "Årsöversikt")
        self.assertEqual(list(book.active.values)[1][:9], (2024,"BTC",2,0,1,0,1,500,300))
        self.assertEqual(book["BTC"].max_row, 2)
        self.assertEqual(book["BTC"]["A2"].value, "2024-02-01 10:00")
        self.assertEqual(book["Avyttringar"]["I2"].value, 300)

    def test_chart_carries_balance_and_resets_result(self):
        self.post("Köp", "2", "1000", "2023-01-03T10:00")
        self.post("Sälj", "1", "300", "2024-02-03T10:00")
        self.post("Köp", "1", "220", "2024-02-04T10:00", asset="SOL")
        with closing(web.connect()) as db:
            history = {c: web.rows(db, c) for c in web.ASSETS}
        stats = {c: web.report(rows, 2024) for c, rows in history.items()}
        charts = dashboard.series(history, stats, 2024, 3)
        values = {chart["key"]: [x["value"] for x in chart["bars"]] for chart in charts}
        self.assertEqual(values["cost"], [1000, 720, 720])
        self.assertEqual(values["result"], [0, -200, 0])
        self.assertEqual(values["BTC"], [2, 1, 1])
        self.assertEqual(values["SOL"], [0, 1, 1])

    def test_historical_and_invalid(self):
        for path in ["/oversikt", "/marknad", "/utkast.xlsx?year=2024"]:
            self.assertEqual(self.client.get(path).status_code, 401)
        for path in ["/oversikt?year=2008", "/utkast.xlsx?year=bad", "/oversikt?year=9999"]:
            self.assertEqual(self.client.get(path, auth=self.auth).status_code, 400)
        view = self.client.get("/oversikt?year=2024", auth=self.auth).text
        self.assertNotIn('id="market"', view)
        self.assertIn("Årsrapport · 2024", view)

    def test_unrealized_and_missing(self):
        portfolio = {"BTC": dict(qty=Decimal("0.5"), cost=100),
                     "SOL": dict(qty=2, cost=500)}
        prices = {"BTC": (Decimal(800), 123), "SOL": (Decimal(75), 123)}
        view = dashboard.valuation(portfolio, prices)
        self.assertEqual(view["total"], 550)
        self.assertEqual(view["change"], -50)
        del prices["SOL"]
        self.assertIsNone(dashboard.valuation(portfolio, prices)["total"])

    def test_no_network_if_disabled(self):
        with patch.dict("os.environ", MARKET_PRICES="0"), patch("app.dashboard.urlopen") as api:
            self.assertEqual(dashboard.spot(), {})
            self.assertNotIn('id="market"', self.client.get("/oversikt", auth=self.auth).text)
            api.assert_not_called()

    def test_timeout_and_expiry(self):
        data = b'{"bitcoin":{"sek":500,"last_updated_at":1000},"solana":{"sek":30.5,"last_updated_at":1000}}'
        with patch.dict("os.environ", MARKET_PRICES="1"), patch.object(dashboard, "CACHE", {}), \
             patch("app.dashboard.time.time") as clock, patch("app.dashboard.urlopen") as api:
            clock.return_value = 1100
            api.side_effect = [BytesIO(data), OSError(), BytesIO(data)]
            self.assertEqual(dashboard.spot()["SOL"][0], Decimal("30.5"))
            self.assertIn("BTC", dashboard.spot())
            self.assertEqual(api.call_count, 1)
            clock.return_value = 1500
            self.assertIn("BTC", dashboard.spot())
            clock.return_value = 1901
            self.assertEqual(dashboard.spot(), {})
