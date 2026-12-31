import json
import time
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from http.client import IncompleteRead
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from app import prices, web
from tests import test_journal

NOON = 1717754400  # 2024-06-07 10:00 UTC, 12:00 in Stockholm


class PriceBook(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post

    def open(self):
        db = web.connect()
        self.addCleanup(db.close)
        return db

    def event(self, db, moment=NOON, asset="BTC", kind="Köp", atoms=10000000, sek="60000", **extra):
        utc = datetime.fromtimestamp(moment, UTC)
        row = dict(asset=asset, kind=kind, atoms=atoms, sek=sek, instant=utc.isoformat(),
                   stamp=utc.astimezone(web.TZ).strftime("%Y-%m-%d %H:%M"))
        row.update(extra)
        with db:
            return db.execute(f"INSERT INTO events({','.join(row)}) VALUES({','.join('?' * len(row))})",
                              tuple(row.values())).lastrowid

    def inbox(self, db, txid, moment, event=None):
        with db:
            db.execute("""INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind,event)
                VALUES('BTC',?,?,10000000,0,'in',?)""", (txid, moment, event))

    def cache(self, db, price="600000", minute=NOON // 60, asset="BTC"):
        with db:
            db.execute("INSERT OR REPLACE INTO quotes VALUES(?,?,?,'Test',1720000000)", (asset, minute, price))

    def fill(self, db, **kwargs):
        with patch("app.prices.market", **(kwargs or dict(return_value=(Decimal(600000), "Test")))) as market:
            prices.fill(db)
        return [call.args for call in market.call_args_list]

    def test_booked_trades_use_their_own_utc_time(self):
        self.assertEqual(self.post("Köp", "0,1", "60000").status_code, 303)
        db = self.open()
        self.event(db, NOON + 3600, asset="SOL", kind="Sälj")
        before = [tuple(r) for r in db.execute("SELECT * FROM events")]
        self.assertEqual(self.fill(db), [("SOL", NOON // 60 + 60), ("BTC", NOON // 60)])
        self.assertEqual(self.fill(db), [])
        self.assertEqual([tuple(r) for r in db.execute("SELECT * FROM events")], before)

    def test_linked_inbox_row_does_not_hide_the_trade(self):
        db = self.open()
        event = self.event(db)
        self.inbox(db, "linked", NOON + 7200, event)
        self.assertEqual(self.fill(db), [("BTC", NOON // 60)])

    def test_rows_without_a_usable_trade_time_or_price_are_skipped(self):
        db = self.open()
        self.event(db, stamp="2024-06")
        self.event(db, cancelled=1)
        self.event(db, kind="Egen flytt")
        self.event(db, kind="Startsaldo")
        self.event(db, asset="ETH")
        self.event(db, int(time.time()) + 86400)
        self.event(db, 0)
        self.event(db, instant="skräp")
        self.event(db, instant=None)
        self.assertEqual(self.fill(db), [])

    def test_same_minute_is_fetched_once(self):
        db = self.open()
        self.event(db)
        self.event(db, NOON + 59)
        self.inbox(db, "open", NOON + 30)
        self.assertEqual(self.fill(db), [("BTC", NOON // 60)])

    def test_inbox_first_without_starving_the_journal(self):
        db = self.open()
        for n in range(60):
            self.event(db, NOON + 86400 + n * 60)
            self.inbox(db, f"tx{n}", NOON - n * 60)
        calls = self.fill(db, side_effect=OSError())
        self.assertEqual(len(calls), prices.BATCH)
        split = prices.BATCH - prices.RESERVED
        self.assertTrue(all(minute <= NOON // 60 for _, minute in calls[:split]))
        self.assertTrue(all(minute > NOON // 60 for _, minute in calls[split:]))

    def test_unused_share_goes_to_the_other_source(self):
        db = self.open()
        for n in range(60):
            self.event(db, NOON + n * 60)
        self.assertEqual(len(self.fill(db)), prices.BATCH)
        self.assertEqual(len(self.fill(db)), 10)
        for n in range(60):
            self.inbox(db, f"tx{n}", NOON - 86400 - n * 60)
        self.assertEqual(len(self.fill(db)), prices.BATCH)

    def test_failures_rotate_and_untried_go_first(self):
        db = self.open()
        for n in range(60):
            self.event(db, NOON + n * 60)
        first = self.fill(db, side_effect=OSError())
        with db:
            db.execute("UPDATE price_retry SET retry=unixepoch()-5")
        second = self.fill(db, side_effect=OSError())
        self.assertEqual({m for _, m in first + second}, {NOON // 60 + n for n in range(60)})
        self.assertFalse(set(second[:10]) & set(first))
        with db:
            db.execute("UPDATE price_retry SET retry=unixepoch()-5")
            db.execute("UPDATE price_retry SET retry=1 WHERE minute=?", (NOON // 60,))
        self.assertEqual(self.fill(db, side_effect=OSError())[0], ("BTC", NOON // 60))

    def test_broken_answer_is_retried_later_and_does_not_stop_the_round(self):
        db = self.open()
        self.event(db)
        self.event(db, NOON - 60)
        good = Decimal(600000), "Test"
        self.assertEqual(len(self.fill(db, side_effect=[IncompleteRead(b""), good])), 2)
        self.assertEqual(self.fill(db), [])
        with db:
            db.execute("UPDATE price_retry SET retry=0")
        self.assertEqual(self.fill(db), [("BTC", NOON // 60)])
        self.assertEqual(db.execute("SELECT COUNT(*) FROM price_retry").fetchone()[0], 0)

    def test_wrong_candle_or_absurd_price_uses_fallback(self):
        start = (NOON // 60 - 1) * 60000
        for opened, close in ((start + 60000, "60000"), (start, "NaN"), (start, "0"), (start, "1e12")):
            candle = json.dumps([[opened, 0, 0, 0, close, 0, opened + 59999]]).encode()
            daily = b'{"market_data":{"current_price":{"sek":500000}}}'
            with (patch("app.prices.urlopen", side_effect=[BytesIO(candle), BytesIO(daily)]),
                  patch("app.prices.quote", return_value=(Decimal(11), "2024-06-07"))):
                price, source = prices.market("BTC", NOON // 60)
            self.assertEqual(price, 500000)
            self.assertIn("CoinGecko", source)

    def test_absurd_fallback_is_refused(self):
        for sek in (b"0", b"-1", b"NaN", b"1e12", b"null"):
            daily = b'{"market_data":{"current_price":{"sek":' + sek + b"}}}"
            with (patch("app.prices.urlopen", side_effect=[OSError(), BytesIO(daily)]),
                  self.assertRaises(prices.FAILURES)):
                prices.market("BTC", NOON // 60)

    def test_comparison(self):
        db = self.open()
        self.cache(db)
        ids = [self.event(db, sek=sek) for sek in ("60000", "66000", "65999.99", "54000", "30000")]
        with patch("app.prices.urlopen") as get, patch("app.prices.quote") as fx:
            result = prices.comparisons(db, "BTC", 2024)
            get.assert_not_called()
            fx.assert_not_called()
        self.assertEqual(list(result), ids)
        self.assertEqual(result[ids[0]], dict(status="ok", price=Decimal(600000), total=Decimal(60000),
                                              percent=Decimal(0), warning=False, source="Test", fetched=1720000000))
        self.assertEqual([result[i]["warning"] for i in ids], [False, True, False, True, True])
        self.assertEqual(result[ids[4]]["percent"], -50)
        self.assertIsInstance(result[ids[4]]["percent"], Decimal)

    def test_status_and_selection(self):
        db = self.open()
        missing = self.event(db, NOON + 60)
        month = self.event(db, stamp="2024-06")
        self.cache(db)
        self.event(db, cancelled=1)
        self.event(db, kind="Avgift")
        self.event(db, asset="SOL")
        # 2024 in UTC but 2025 in Stockholm, where the tax year is decided.
        late = self.event(db, 1735687800)
        self.assertEqual(prices.comparisons(db, "BTC", 2024),
                         {missing: dict(status="missing"), month: dict(status="month")})
        self.assertEqual(prices.comparisons(db, "BTC", 2025), {late: dict(status="missing")})

    def test_unusable_cache_or_amount_is_missing(self):
        db = self.open()
        self.event(db)
        for price in ("NaN", "0", "-5", "skräp", "1e12"):
            self.cache(db, price)
            self.assertEqual([r["status"] for r in prices.comparisons(db, "BTC", 2024).values()], ["missing"])
        self.cache(db)
        with db:
            db.execute("UPDATE events SET atoms=0")
        self.assertEqual([r["status"] for r in prices.comparisons(db, "BTC", 2024).values()], ["missing"])

    def test_legacy_precision_and_fee(self):
        db = self.open()
        self.cache(db)
        exact = json.dumps(dict(precision=dict(atoms="0.1000000005", fee="0.0100000005")))
        buy = self.event(db, atoms=None, fee_atoms=None, legacy=exact)
        sale = self.event(db, kind="Sälj", atoms=None, fee_atoms=None, legacy=exact)
        rounded = self.event(db, kind="Sälj", fee_atoms=1000000, legacy=json.dumps(dict(source="Krypto-K4")))
        # Outside the old worksheet the fee has its own value and is not part of the sale.
        normal = self.event(db, kind="Sälj", fee_atoms=1000000, fee_value="6000")
        result = prices.comparisons(db, "BTC", 2024)
        self.assertEqual(result[buy]["total"], Decimal("60000.0003"))
        self.assertEqual(result[sale]["total"], Decimal("66000.0006"))
        self.assertEqual(result[rounded]["total"], 66000)
        self.assertEqual(result[normal]["total"], 60000)

    def test_comparison_never_writes(self):
        self.post("Köp", "0,1", "60000")
        with closing(web.connect()) as db:
            self.cache(db)
            db.execute("PRAGMA query_only=1")
            self.assertEqual([r["status"] for r in prices.comparisons(db, "BTC", 2024).values()], ["ok"])

    def test_latest_available_eur_preserves_minute_not_future(self):
        day = datetime.fromtimestamp(NOON, UTC).date()
        start = (NOON // 60 - 1) * 60000
        candle = json.dumps([[start, 0, 0, 0, "60000", 0, start + 59999]]).encode()
        with (patch("app.prices.urlopen", return_value=BytesIO(candle)) as get,
              patch("app.prices.quote", side_effect=ValueError()),
              patch("app.prices.observations", return_value={
                  day.replace(day=6): Decimal("11.2"), day.replace(day=8): Decimal(20)
              })):
            price, source = prices.market("BTC", NOON // 60)
            self.assertEqual(price, 672000)
            self.assertIn("Riksbanken 2024-06-06", source)
            self.assertIn("09:59 UTC", source)
            get.assert_called_once()

    def test_too_old_or_future_fx_not_used(self):
        day = datetime.fromtimestamp(NOON, UTC).date()
        with (patch("app.prices.quote", side_effect=ValueError()),
              patch("app.prices.observations", return_value={
                  day.replace(month=5): Decimal(11), day.replace(day=8): Decimal(20)
              }), self.assertRaises(ValueError)):
            prices.reference_fx(day)

    def test_transfer_price_is_for_fee_and_never_replaces_booked_value(self):
        db = self.open()
        event = self.event(db, kind="Egen flytt", atoms=0, fee_atoms=1000, sek="5.10", fee_value="5.10")
        self.assertEqual(self.fill(db), [("BTC", NOON // 60)])
        self.assertEqual(self.fill(db), [])
        self.assertEqual(prices.comparisons(db, "BTC", 2024)[event]["total"], 6)
        self.assertEqual(tuple(db.execute("SELECT sek,fee_value FROM events").fetchone()), ("5.10", "5.10"))
