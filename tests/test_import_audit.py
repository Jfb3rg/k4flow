"""Granskning av återimport, samma affär via flera källor och avgifter. Endast syntetiska data."""

from contextlib import closing

from app import legacy, readers, web
from tests.test_import_fixes import HEX_A, Base, k4

BUY = dict(A="2024-05-01", C="Köp", E=0.1, F=500)
HEAD = "Datum;Typ;Antal BTC;Avgift BTC;Belopp SEK;Txid\n"


def sale(fee="", txid=""):
    return f"{HEAD}2024-05-01 10:00;Sälj;0,1;{fee};500;{txid}\n".encode()


def trade(source, **values):
    row = readers.entry(source, "BTC", readers.when("2024-05-01 10:00"), "Köp", 10_000_000, 0, "500", "SEK")
    return dict(row, **values)


class Reimport(Base):
    def history(self, *rows):
        with closing(web.connect()) as db, db:
            legacy.apply(legacy.plan(db, readers.parse(k4(*rows), "k4.xlsx")), db, True)

    def test_extra_equal_row_after_history_is_not_hidden(self):
        self.history(BUY)
        both = readers.parse(k4(BUY, BUY), "k4.xlsx")
        self.assertEqual(self.states(both[:1]), ["Redan inläst"])
        first, second = self.preview(both, True)
        self.assertEqual((first["status"], second["status"]), ("Redan inläst", "Ny"))
        self.assertFalse(second["eligible"])
        self.assertEqual(self.states(both, True), ["Redan inläst"] * 2)
        self.assertEqual(self.count("inbox"), 1)

    def test_same_file_with_fee_twice(self):
        self.assertEqual(self.states(sale("0,0001", HEX_A), True), ["Ny"])
        self.assertEqual(self.states(sale("0,0001", HEX_A), True), ["Redan inläst"])
        self.assertEqual(self.count("inbox"), 1)


class SeveralSources(Base):
    def test_same_trade_from_two_sources(self):
        self.assertEqual(self.states([trade("Ramp", ref="r1")], True), ["Ny"])
        self.assertEqual(self.states([trade("MoonPay", ref="m1")], True), ["Redan inläst"])
        self.assertEqual(self.count("inbox"), 1)

    def test_charge_note_does_not_make_the_same_source_another_source(self):
        self.assertEqual(self.states([trade("Revolut", fiat_charge="5")], True), ["Ny"])
        self.assertEqual(self.states([trade("Revolut", fiat_charge="6")]), ["Konflikt"])
        self.assertEqual(self.states([trade("Ramp", ref="r1")]), ["Redan inläst"])
        self.assertEqual(self.states([trade("Ramp", ref="r1", fiat_charge="6")]), ["Konflikt"])


class Fees(Base):
    def test_missing_fee_warns_without_transaction_id(self):
        self.states(sale("0,0001", HEX_A), True)
        (row,) = self.preview(sale())
        self.assertFalse(row["eligible"])
        self.assertTrue(row["overlap"])

    def test_fee_is_taken_from_the_same_transaction_id(self):
        self.states(sale("0,0001", HEX_A), True)
        rows = [dict(r, source="Ramp") for r in readers.parse(sale("", HEX_A), "fil.csv")]
        (row,) = self.preview(rows)
        self.assertEqual((row["status"], row["fee"], row["inferred_fee"]), ("Redan inläst", 10_000, True))
