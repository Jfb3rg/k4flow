from contextlib import closing
from datetime import datetime
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

from app import backups, dashboard, history, imports, web
from tests import test_backups, test_watch
from tests.test_watch import TX


class Automation(TestCase):
    setUp = test_watch.WatchTest.setUp
    post = test_watch.WatchTest.post
    sync = test_watch.WatchTest.sync
    request_copy = test_backups.Backups.request_copy

    def test_schedule(self):
        for at, days in [("24:00", "14"), ("01:30", "0"), ("03:40", "366")]:
            self.assertEqual(self.request_copy(schedule="1", at=at, days=days).status_code, 200)
        self.assertEqual(backups.schedule(web.DB), ("00:00", 14))
        self.assertEqual(self.request_copy(schedule="1", at="02:30", days="3").status_code, 303)
        self.assertEqual(backups.schedule(web.DB), ("02:30", 3))
        with closing(web.connect()) as db, patch("app.backups.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 3, 29, 1, 59)
            manual = backups.create(db, web.DB)
            self.assertIsNone(backups.create(db, web.DB, "auto"))
            clock.now.return_value = datetime(2026, 3, 29, 3)
            first = backups.create(db, web.DB, "auto")
            self.assertTrue(first)
            self.assertIsNone(backups.create(db, web.DB, "auto"))
            clock.now.return_value = datetime(2026, 4, 2, 4)
            with patch("app.backups.validate", side_effect=ValueError), self.assertRaises(ValueError):
                backups.create(db, web.DB, "auto")
            self.assertTrue(backups.checked(web.DB, first).exists())
            backups.create(db, web.DB, "auto")
            self.assertFalse((backups.folder(web.DB) / first).exists())
            self.assertTrue(backups.checked(web.DB, manual).exists())

    def test_fee_from_chain(self):
        self.sync(dict(TX, atoms=-101, kind="out", fee=1))
        row = dict(asset="BTC", txid=TX["txid"], ref="trade", timestamp=TX["timestamp"],
                   source="Ramp", kind="Sälj", fee=0, atoms=100, original="1", currency="SEK")
        with closing(web.connect()) as db:
            match = imports.preview(db, [row])[0]
            self.assertEqual(match["status"], "Kopplas")
            self.assertTrue(match["inferred_fee"])
            self.assertEqual(match["fee"], 1)
            self.assertFalse(match["eligible"])
            bad = imports.preview(db, [dict(row, atoms=101)])[0]
            self.assertEqual(bad["status"], "Konflikt")

    def test_match_ranking(self):
        for price, stamp in [("100", "2024-06-07T12:00"), ("300", "2024-06-07T13:00")]:
            self.post(kind="Köp", units="0.1", original=price, currency="SEK", stamp=stamp)
        self.sync(TX)
        with closing(web.connect()) as db:
            db.execute("INSERT INTO evidence VALUES('BTC',?,'Ramp','300','SEK',?)",
                       (TX["txid"], TX["timestamp"]))
            matches = web.candidates(db, "BTC", TX)
            self.assertEqual([m["id"] for m in matches], [2, 1])
            self.assertTrue(matches[0]["same"])

    def test_warnings(self):
        for _ in range(2):
            self.post(kind="Köp", units="1", original="20", currency="SEK", stamp="2024-01-03T11:00")
        self.sync(TX)
        page = self.client.get("/oversikt?year=2024", auth=self.auth).text
        self.assertIn("Möjlig dubblett", page)
        self.assertIn("utan inköpsvärde", page)
        prev = self.client.get("/oversikt?year=2023", auth=self.auth).text
        self.assertNotIn("utan inköpsvärde", prev)

    def test_month_end(self):
        def fake(url):
            if "riksbank" in url:
                return [{"date": "2024-03-28", "value": 11}]
            price = "10" if url.endswith("=2") else "30"
            return [[0, 0, 0, 0, price, 0, 1711922399999]]
        with patch("app.history.fetch", side_effect=fake):
            data = history.load(2024)
        self.assertEqual(data["BTC", 3][0], 110)
        self.assertNotIn(("SOL", 2), data)

    def test_missing_history(self):
        charts = [dict(key=c, bars=[dict(value=n, month="Jan")]) for c,n in [("BTC",1),("SOL",2)]]
        bars = history.chart(charts, {("BTC", 1): (Decimal(10), None)})
        self.assertIsNone(bars[0]["value"])
        with patch.dict("os.environ", MARKET_PRICES="0"), patch("app.history.load") as load:
            self.client.get("/historik?year=2024", auth=self.auth)
            load.assert_not_called()
        self.assertEqual(self.client.get("/historik?year=2024").status_code, 401)

    def test_percentage(self):
        portfolio = {"BTC": dict(qty=1, cost=100)}
        view = dashboard.valuation(portfolio, {"BTC": (Decimal(80), 100)})
        self.assertEqual(view["percent"], -20)
        self.assertIsNone(dashboard.valuation(portfolio, {})["percent"])
