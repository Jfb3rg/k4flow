import json
import sqlite3
from decimal import Decimal
from unittest import TestCase

from app import portions

HEX_A, HEX_B = "a" * 64, "b" * 64


def event(**changes):
    row = dict(id=7, token="t" * 48, asset="BTC", stamp="2024-06-07 12:00", kind="Köp",
               instant="2024-06-07T10:00:00+00:00", atoms=100_000_000, original="1000.50",
               currency="SEK", rate="1", observed="2024-06-07", sek="1000.50", verified=0,
               cancelled=0, fee_atoms=0, fee_value="0", source="Manuellt", legacy=None)
    row.update(changes)
    return row


def legacy(txid="", **record):
    return json.dumps(dict(source="Krypto-K4", txid=txid, line="rad 3", **record))


class Split(TestCase):
    def test_splits_btc_purchase_exactly(self):
        row = event()
        snapshot = dict(row)
        first, second = portions.split(row, "0,25", "250,10")
        self.assertEqual(row, snapshot)
        self.assertEqual((first["id"], second["id"]), (7, None))
        self.assertEqual((first["atoms"], second["atoms"]), (25_000_000, 75_000_000))
        self.assertEqual((first["original"], second["original"]), ("250.10", "750.40"))
        self.assertEqual((first["sek"], second["sek"]), ("250.10", "750.40"))
        for part in (first, second):
            self.assertIsNot(part, row)
            unchanged = {k: v for k, v in row.items() if k not in ("id", "atoms", "original", "sek")}
            self.assertEqual({k: part[k] for k in unchanged}, unchanged)

    def test_sale_sol_smallest_unit_and_point_input(self):
        row = event(asset="SOL", kind="Sälj", atoms=3, original="1000", sek="1000.00")
        first, second = portions.split(row, "0.000000001", "400.5")
        self.assertEqual((first["atoms"], second["atoms"]), (1, 2))
        self.assertEqual((first["original"], second["original"]), ("400.5", "599.5"))
        self.assertEqual((first["sek"], second["sek"]), ("400.50", "599.50"))

    def test_totals_always_preserved(self):
        row = event(atoms=123_456_789, original="98765.43", sek="98765.43")
        for units, value in [("0,00000001", "0,01"), ("1,23456788", "98765,42"), ("0,5", "1")]:
            first, second = portions.split(row, units, value)
            self.assertEqual(first["atoms"] + second["atoms"], row["atoms"])
            for key in ("original", "sek"):
                self.assertEqual(Decimal(first[key]) + Decimal(second[key]), Decimal(row["sek"]))

    def test_accepts_sqlite_row(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        row = event()
        db.execute(f"CREATE TABLE events ({','.join(row)})")
        db.execute(f"INSERT INTO events VALUES ({','.join('?' * len(row))})", list(row.values()))
        first, second = portions.split(db.execute("SELECT * FROM events").fetchone(), "0,5", "500")
        self.assertEqual((first["atoms"], second["sek"]), (50_000_000, "500.50"))

    def test_rejects_unsplittable_rows(self):
        for changes in [
            dict(id=None), dict(cancelled=1), dict(kind="Avgift", atoms=0, fee_atoms=5, fee_value="1"),
            dict(kind="Startsaldo"), dict(kind="Egen flytt", atoms=0, fee_atoms=5, fee_value="1"),
            dict(currency="EUR", rate="11.5"), dict(verified=1), dict(fee_atoms=1000),
            dict(fee_value="0.01"), dict(legacy=legacy()), dict(linked=HEX_A), dict(rate="1.1"),
            dict(original="1000.40"), dict(original="", sek="0"), dict(original="1000.501", sek="1000.501"),
            dict(atoms=1),
        ]:
            with self.subTest(changes), self.assertRaises(ValueError):
                portions.split(event(**changes), "0,00000001", "1")

    def test_rejects_invalid_first_part(self):
        for units, value in [
            ("0", "1"), ("1", "1"), ("2", "1"), ("-0,1", "1"), ("0,000000001", "1"), ("abc", "1"),
            ("1 000", "1"), ("", "1"), (None, "1"), (0.5, "1"),
            ("0,5", "0"), ("0,5", "1000,50"), ("0,5", "2000"), ("0,5", "1,001"), ("0,5", ""), ("0,5", 1),
        ]:
            with self.subTest(units=units, value=value), self.assertRaises(ValueError):
                portions.split(event(), units, value)

    def test_rejects_invalid_rows(self):
        for row in [None, [], event(atoms=True), event(atoms="100"), event(instant="2024-06-07T10:00:00"),
                    event(asset="ETH"), event(legacy="{"), {k: v for k, v in event().items() if k != "rate"}]:
            with self.subTest(row=row), self.assertRaises(ValueError):
                portions.split(row, "0,5", "500")


class Duplicate(TestCase):
    def test_equal_trades_within_three_days(self):
        a = event()
        for instant in ("2024-06-09T10:00:00+00:00", "2024-06-10T10:00:00+00:00",
                        "2024-06-04T12:00:00+02:00"):
            b = event(id=8, token="u" * 48, instant=instant, stamp="2024-06-09 12:00")
            self.assertTrue(portions.duplicate(a, b))
            self.assertTrue(portions.duplicate(b, a))
        b = event(id=8, token="u", instant="2024-06-10T10:00:01+00:00")
        self.assertFalse(portions.duplicate(a, b))

    def test_numbers_compare_by_value_and_unsaved_candidate(self):
        b = event(id=None, token=None, original="1000.5", sek="1000.500", fee_value="0.00", verified=False)
        self.assertTrue(portions.duplicate(event(), b))

    def test_any_difference_is_not_duplicate(self):
        for changes in [dict(asset="SOL"), dict(kind="Sälj"), dict(atoms=99_999_999),
                        dict(original="1000.51"), dict(currency="EUR"), dict(sek="1000.51"),
                        dict(verified=1), dict(kind="Sälj", fee_atoms=1, fee_value="1"),
                        dict(fee_value="0.01")]:
            with self.subTest(changes):
                self.assertFalse(portions.duplicate(event(), event(id=8, token="u", **changes)))
        sale = dict(kind="Sälj", fee_atoms=500)
        self.assertTrue(portions.duplicate(event(fee_value="2", **sale), event(id=8, token="u", fee_value="2", **sale)))
        self.assertFalse(portions.duplicate(event(fee_value="2", **sale), event(id=8, token="u", fee_value="3", **sale)))

    def test_same_event_cancelled_and_non_trades(self):
        self.assertFalse(portions.duplicate(event(), event()))
        self.assertFalse(portions.duplicate(event(), event(id=8)))
        self.assertFalse(portions.duplicate(event(), event(id=8, token="u", cancelled=1)))
        fee = dict(kind="Avgift", atoms=0, fee_atoms=5, fee_value="1", original="1", sek="1")
        self.assertFalse(portions.duplicate(event(**fee), event(id=8, token="u", **fee)))
        self.assertFalse(portions.duplicate(event(original="", sek="0"), event(id=8, token="u", original="", sek="0")))

    def test_legacy_txids_precision_and_months(self):
        a, b = event(legacy=legacy(HEX_A)), event(id=8, token="u", legacy=legacy(HEX_B))
        self.assertFalse(portions.duplicate(a, b))
        self.assertTrue(portions.duplicate(a, event(id=8, token="u", legacy=legacy(HEX_A))))
        self.assertTrue(portions.duplicate(a, event(id=8, token="u", legacy=legacy())))
        self.assertTrue(portions.duplicate(a, event(id=8, token="u")))
        inexact = event(id=8, token="u", atoms=None, legacy=legacy(precision={"atoms": "1.000000005"}))
        self.assertFalse(portions.duplicate(event(), inexact))
        month = dict(stamp="2024-06", legacy=legacy(month="2024-06"))
        self.assertFalse(portions.duplicate(event(**month), event(id=8, token="u", **month)))

    def test_invalid_rows_raise(self):
        good = event(id=8, token="u")
        for bad in [None, "row", {k: v for k, v in event().items() if k != "sek"},
                    event(instant="nonsense"), event(instant="2024-06-07T10:00:00"), event(asset="ETH"),
                    event(atoms=True), event(atoms=0), event(atoms=-1), event(fee_atoms=None),
                    event(currency="NOK"), event(verified=2), event(cancelled=None), event(sek="abc"),
                    event(sek="-1"), event(original="NaN"), event(fee_value="x"), event(legacy="[]"),
                    event(legacy="{"), event(legacy=legacy(precision=[])), event(stamp="2024/06/07"),
                    event(id=0), event(id="7"), event(kind=None)]:
            for pair in ((bad, good), (good, bad)):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    portions.duplicate(*pair)
