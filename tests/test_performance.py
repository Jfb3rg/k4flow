import json
from contextlib import closing
from decimal import Decimal
from unittest import TestCase

from app import dashboard, history, web
from tests import test_journal


class Series(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post

    def charts(self, year, months=12):
        with closing(web.connect()) as db:
            events = {c: web.rows(db, c) for c in web.ASSETS}
        portfolio = {c: web.report(rows, year) for c, rows in events.items()}
        return dashboard.series(events, portfolio, year, months)

    def invested(self, year, months=12):
        return [b["invested"] for b in self.charts(year, months)[0]["bars"]]

    def test_invested_accumulates_across_years_and_assets(self):
        self.post("Köp", "2", "1000", "2023-12-31T23:59")
        self.post("Köp", "1", "250.55", "2024-01-31T23:59")
        self.post("Sälj", "2", "5000", "2024-02-03T10:00")
        self.post("Köp", "3", "300", "2024-03-01T00:00", asset="SOL")
        self.post("Köp", "1", "9999", "2025-01-01T00:00")
        self.assertEqual(self.invested(2022, 2), [0, 0])
        self.assertEqual(self.invested(2023)[-2:], [0, 1000])
        self.assertEqual(self.invested(2024, 4),
                         [Decimal("1250.55"), Decimal("1250.55"), Decimal("1550.55"), Decimal("1550.55")])
        self.assertEqual(self.invested(2025, 1), [Decimal("11549.55")])

    def test_invested_excludes_opening_transfers_fees_and_cancelled(self):
        self.post("Startsaldo", "5", "7000", "2024-01-01T10:00")
        self.post("Köp", "1", "100", "2024-01-02T10:00")
        self.post("Egen flytt", "", "", "2024-01-03T10:00", fee="0.1", fee_value="50")
        self.post("Avgift", "", "", "2024-01-04T10:00", fee="0.2", fee_value="60")
        self.post("Köp", "1", "400", "2024-01-05T10:00")
        with closing(web.connect()) as db, db:
            kinds = [r["kind"] for r in web.rows(db, "BTC")]
            self.assertEqual(kinds, ["Startsaldo", "Köp", "Egen flytt", "Avgift", "Köp"])
            changed = db.execute("UPDATE events SET cancelled=1 WHERE id=(SELECT max(id) FROM events)")
            self.assertEqual(changed.rowcount, 1)
        self.assertEqual(self.invested(2024, 2), [100, 100])

    def test_invested_excludes_legacy_receipts(self):
        base = dict(asset="BTC", atoms=10**8, fee_atoms=0, fee_value="0", legacy=None)
        events = {"SOL": [], "BTC": [
            dict(base, kind="Köp", stamp="2024-01-01T10:00", sek="100"),
            dict(base, kind="Mottaget", stamp="2024-01-02T10:00", sek="900", legacy=json.dumps({"id": 1})),
        ]}
        portfolio = {c: web.report(rows, 2024) for c, rows in events.items()}
        bar = dashboard.series(events, portfolio, 2024, 1)[0]["bars"][0]
        self.assertEqual((bar["invested"], bar["cost"]), (100, 1000))

    def test_existing_charts_are_kept(self):
        self.post("Köp", "2", "1000", "2024-01-03T10:00")
        charts = self.charts(2024, 1)
        self.assertEqual([c["key"] for c in charts], ["cost", "result", "BTC", "SOL"])
        self.assertTrue(all(c["bars"][0]["invested"] == 1000 for c in charts))

    def test_series_feeds_comparison(self):
        self.post("Köp", "2", "1000", "2024-01-03T10:00")
        self.post("Sälj", "1", "800", "2024-02-03T10:00")
        rows = history.chart(self.charts(2024, 2), {("BTC", 1): (Decimal(400), None),
                                                    ("BTC", 2): (Decimal(700), None)})
        self.assertEqual([(r["value"], r["invested"], r["cost"], r["unrealized"]) for r in rows],
                         [(800, 1000, 1000, -200), (700, 1000, 500, 200)])


class Comparison(TestCase):
    def chart(self, bars, quotes):
        # bars: (BTC quantity, invested, cost) for each month
        rows = [dict(month=str(i), invested=Decimal(p), cost=Decimal(c), BTC=Decimal(q), SOL=Decimal(0))
                for i, (q, p, c) in enumerate(bars, 1)]
        charts = [dict(key=k, bars=[dict(r, value=r[k]) for r in rows]) for k in ("BTC", "SOL")]
        return history.chart(charts, {("BTC", m): (Decimal(p), None) for m, p in quotes.items()})

    def heights(self, row):
        return [row[k] for k in ("compare_height", "invested_height", "cost_height")]

    def test_shared_scale_and_own_scale(self):
        first, last = self.chart([(1, 1000, 1000), (1, 2000, 500)], {1: 250, 2: 500})
        self.assertEqual(self.heights(first), [12.5, 50, 50])
        self.assertEqual(self.heights(last), [25, 100, 25])
        self.assertEqual((first["height"], last["height"]), (50, 100))
        self.assertEqual((first["unrealized"], last["unrealized"]), (-750, 0))

    def test_market_can_set_the_scale(self):
        row, = self.chart([(2, 100, 50)], {1: 200})
        self.assertEqual(self.heights(row), [100, 25, 12.5])

    def test_missing_quote(self):
        row, known = self.chart([(1, 100, 80), (1, 100, 80)], {2: 200})
        self.assertIsNone(row["value"])
        self.assertIsNone(row["unrealized"])
        self.assertEqual((row["invested"], row["cost"]), (100, 80))
        self.assertEqual(self.heights(row), [0, 50, 40])
        self.assertEqual(known["unrealized"], 120)

    def test_sold_out_and_empty(self):
        sold, = self.chart([(0, 100, 0)], {})
        self.assertEqual((sold["value"], sold["unrealized"]), (0, 0))
        self.assertEqual(self.heights(sold), [0, 100, 0])
        empty, = self.chart([(0, 0, 0)], {})
        self.assertEqual(self.heights(empty)+[empty["height"]], [0, 0, 0, 0])


class Share(TestCase):
    def shares(self, btc, sol, prices):
        portfolio = {c: dict(qty=Decimal(q), cost=Decimal(10)) for c, q in (("BTC", btc), ("SOL", sol))}
        view = dashboard.valuation(portfolio, {c: (Decimal(p), 100) for c, p in prices.items()})
        return [view["coins"][c]["share"] for c in ("BTC", "SOL")]

    def test_percent(self):
        shares = self.shares(1, 2, {"BTC": 300, "SOL": 50})
        self.assertEqual(shares, [75, 25])
        self.assertTrue(all(isinstance(s, Decimal) for s in shares))
        self.assertAlmostEqual(sum(self.shares(1, 1, {"BTC": 1, "SOL": 2})), Decimal(100))

    def test_unknown_or_empty_total(self):
        self.assertEqual(self.shares(1, 2, {"BTC": 300}), [None, None])
        self.assertEqual(self.shares(0, 0, {"BTC": 300, "SOL": 50}), [None, None])

    def test_unpriced_coin_without_holding(self):
        self.assertEqual(self.shares(1, 0, {"BTC": 300}), [100, 0])
