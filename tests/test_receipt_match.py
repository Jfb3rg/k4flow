"""Synthetic receipts only. Nothing here comes from a real purchase."""
from contextlib import closing
from datetime import datetime, timezone
from unittest import TestCase

from app import imports, web
from app.receipt_match import suggest
from tests import test_journal

TXID = "0123456789abcdef" * 4
OTHER = "fedcba9876543210" * 4
SIGNATURE = "5" + "abcdefgh" * 10 + "XYZ2345"

MOONPAY = """MoonPay
Order confirmation
You bought 0,00123456 BTC
Purchase date
June 7, 2024 12:01
Rate
1 BTC = 405 002,59 kr
Amount 480,00 kr
Processing fee 20,00 kr
Total paid 500,00 kr"""

RAMP = """Transaction completed
BOUGHT 0,00100000 BTC
for 510,00 kr
Total 510,00 kr
Fees & Promo illegible 10,00 kr
Rate 1BTC = 500 000,00 kr
You received
Amount 0,00100000 BTC
Service provider Ramp Swaps (Ireland) Ltd.
Completed 7 jun. 2024 12:01"""

EXODUS = """Exodus
Received
1.2345 SOL
≈ 1 999,00 kr
Jun 7, 2024 12:03 PM
Transaction ID
""" + SIGNATURE


class ReceiptMatch(TestCase):
    def setUp(self):
        test_journal.Journal.setUp(self)
        self.db = web.connect()
        self.addCleanup(self.db.close)

    def add(self, units="0.00123456", price="500", stamp="2024-06-07 12:01", asset="BTC", kind="Köp", **extra):
        month = len(stamp) == 7
        local = datetime.strptime(stamp, "%Y-%m" if month else "%Y-%m-%d %H:%M").replace(tzinfo=imports.TZ)
        row = dict(asset=asset, kind=kind, stamp=stamp, instant=local.astimezone(timezone.utc).isoformat(),
                   atoms=int(imports.Decimal(units).scaleb(imports.ASSETS[asset])), original=price, sek=price,
                   currency="SEK", source="Manuellt", verified=0, fee_atoms=0, fee_value="0")
        row.update(extra)
        with self.db:
            return self.db.execute(f"INSERT INTO events({','.join(row)}) VALUES({','.join('?'*len(row))})",
                                   list(row.values())).lastrowid

    def link(self, event, txid=TXID, atoms=123456, asset="BTC", fee=0, **flags):
        with self.db:
            self.db.execute("""INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind,event,stale)
                VALUES(?,?,1717754460,?,?,?,?,?)""",
                            (asset, txid, atoms, fee, "in" if atoms > 0 else "out", event, flags.get("stale", 0)))

    def ids(self, text):
        return [row["id"] for row in suggest(self.db, text)]

    def test_moonpay(self):
        event = self.add()
        self.add("0.5", "99000")
        row, = suggest(self.db, MOONPAY)
        self.assertEqual(set(row), {"id", "stamp", "asset", "kind", "reason"})
        self.assertIs(type(row["id"]), int)
        self.assertEqual((row["id"], row["stamp"], row["asset"], row["kind"]),
                         (event, "2024-06-07 12:01", "BTC", "Köp"))
        self.assertEqual(row["reason"], "Samma antal BTC, samma belopp i SEK, samma dag.")

    def test_ramp(self):
        event = self.add("0.001", "510", source="Ramp")
        row, = suggest(self.db, RAMP)
        self.assertEqual(row["id"], event)
        self.assertIn("Båda kommer från Ramp", row["reason"])

    def test_exodus_without_price(self):
        event = self.add("1.2345", "1800", asset="SOL")
        row, = suggest(self.db, EXODUS)
        self.assertEqual(row["id"], event)
        self.assertIn("Kunde inte jämföra beloppet", row["reason"])
        self.assertNotIn("transaktions-ID", row["reason"])

    def test_sale(self):
        text = "MoonPay\nYou sold 2.5 SOL\nYou received 3 400,00 kr\n2024-06-07 12:01"
        event = self.add("2.5", "3400", asset="SOL", kind="Sälj")
        self.add("2.5", "3400", asset="SOL")
        self.assertEqual(self.ids(text), [event])

    def test_sale_after_network_fee(self):
        event = self.add("2.5", "3410", asset="SOL", kind="Sälj", fee_atoms=5000, fee_value="10")
        self.assertEqual(self.ids("Sold 2.5 SOL\nPayout 3400,00 kr\n2024-06-07"), [event])

    def test_nothing_is_written(self):
        self.link(self.add())
        before = list(self.db.iterdump())
        changes = self.db.total_changes
        self.assertTrue(suggest(self.db, MOONPAY + "\n" + TXID))
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.db.total_changes, changes)
        self.assertEqual(list(self.db.iterdump()), before)
        with closing(web.connect()) as other:
            other.execute("PRAGMA query_only=ON")
            self.assertTrue(suggest(other, MOONPAY))
            other.row_factory = None
            self.assertTrue(suggest(other, MOONPAY))

    def test_conflicts_give_nothing(self):
        for change in (dict(units="0.00123457"), dict(price="520"), dict(stamp="2024-06-12 12:01"),
                       dict(asset="SOL"), dict(kind="Sälj"), dict(cancelled=1), dict(source="Ramp"),
                       dict(kind="Startsaldo"), dict(stamp="2024-05")):
            with self.subTest(change):
                self.add(**change)
                self.assertEqual(suggest(self.db, MOONPAY), [])
                with self.db:
                    self.db.execute("DELETE FROM events")

    def test_equal_purchases_are_all_shown(self):
        first = self.add(stamp="2024-06-07 18:00")
        second = self.add(stamp="2024-06-07 12:00")
        rows = suggest(self.db, MOONPAY)
        self.assertEqual([r["id"] for r in rows], [second, first])
        for row in rows:
            self.assertTrue(row["reason"].startswith("2 möjliga poster. Välj själv"))

    def test_id_separates_equal_purchases(self):
        first, second = self.add(), self.add()
        self.link(first, OTHER)
        self.link(second)
        row, = suggest(self.db, MOONPAY + "\nTransaction hash " + TXID.upper())
        self.assertEqual((row["id"], row["reason"]), (second, "Samma transaktions-ID."))
        # The start and end of an id also tell them apart.
        row, = suggest(self.db, MOONPAY + "\nHash 012345...89abcdef")
        self.assertEqual(row["id"], second)

    def test_wrapped_and_misread_id(self):
        event = self.add()
        self.link(event)
        only = "Transaction ID\n"
        self.assertEqual(self.ids(only + TXID[:40] + "\n" + TXID[40:]), [event])
        self.assertEqual(self.ids(only + TXID.replace("0", "O").replace("1", "l")), [event])
        self.assertEqual(self.ids(only + "https://example.test/tx/" + TXID), [event])
        self.assertEqual(self.ids(only + TXID[:-1]), [])
        # One wrong character is no evidence, but does not rule out the purchase either.
        row, = suggest(self.db, MOONPAY + "\n" + TXID[:-1] + "0")
        self.assertNotIn("transaktions-ID", row["reason"])

    def test_other_id_rules_out(self):
        self.link(self.add())
        self.assertEqual(suggest(self.db, MOONPAY + "\n" + OTHER), [])

    def test_uncertain_link_is_no_id(self):
        self.link(self.add(), stale=1)
        self.assertEqual(suggest(self.db, "Transaction ID " + TXID), [])

    def test_id_with_other_numbers_warns(self):
        event = self.add("0.002", "700")
        self.link(event, atoms=200000)
        row, = suggest(self.db, MOONPAY + "\n" + TXID)
        self.assertIn("Kontrollera antalet och beloppet", row["reason"])

    def test_solana_id(self):
        event = self.add("0", "0", asset="SOL", kind="Egen flytt", fee_atoms=5000)
        self.link(event, SIGNATURE, -5000, "SOL", 5000)
        row, = suggest(self.db, "Exodus\nSent\nTransaction ID\n" + SIGNATURE)
        self.assertEqual((row["id"], row["kind"]), (event, "Egen flytt"))

    def test_order_number(self):
        first, second = self.add(), self.add()
        self.link(first, "fil-a")
        self.link(second, "fil-b")
        with self.db:
            for number, txid in (("a1b2c3d4-0001", "fil-a"), ("a1b2c3d4-0002", "fil-b")):
                self.db.execute("INSERT INTO receipts VALUES(?,?,?,?)",
                                (imports.digest(["MoonPay", "BTC", number]), "x", "BTC", txid))
        row, = suggest(self.db, MOONPAY + "\nOrder ID: a1b2c3d4-0002")
        self.assertEqual((row["id"], row["reason"]), (second, "Samma ordernummer från MoonPay."))

    def test_rounding(self):
        event = self.add("0.00123456", "499.75")
        text = "MoonPay\nBought 0,00123 BTC\nTotal 500 kr\n2024-06-07"
        row, = suggest(self.db, text)
        self.assertEqual(row["id"], event)
        self.assertEqual(row["reason"].count("efter avrundning"), 2)
        # Too few figures, or no day, is not enough for a rounded match.
        self.assertEqual(suggest(self.db, text.replace("0,00123 ", "0,0012 ")), [])
        self.assertEqual(suggest(self.db, text.replace("2024-06-07", "")), [])
        self.assertEqual(suggest(self.db, text.replace("500 kr", "500,00 kr").replace("499", "498")
                                 .replace("500,00", "501,00")), [])

    def test_rounding_keeps_all_candidates(self):
        self.add("0.00123")
        self.add("0.00123456")
        rows = suggest(self.db, "MoonPay\nBought 0,00123 BTC\nTotal 500,00 kr\n2024-06-07")
        self.assertEqual(len(rows), 2)
        self.assertIn("2 möjliga poster", rows[0]["reason"])

    def test_fee_outside_the_booked_amount(self):
        event = self.add(price="480")
        self.assertEqual(self.ids(MOONPAY), [event])
        row, = suggest(self.db, MOONPAY.replace("Amount 480,00 kr\n", ""))
        self.assertIn("avgiften räknas bort", row["reason"])
        with self.db:
            self.db.execute("UPDATE events SET original='20'")
        self.assertEqual(suggest(self.db, MOONPAY), [])

    def test_nearby_days(self):
        event = self.add(stamp="2024-06-08 00:30")
        self.assertIn("en dags skillnad", suggest(self.db, MOONPAY)[0]["reason"])
        later = self.add(stamp="2024-06-10 12:01")
        self.assertEqual(self.ids(MOONPAY), [event, later])
        same = self.add()
        self.assertEqual(self.ids(MOONPAY), [same, event])

    def test_time_zone(self):
        event = self.add(stamp="2024-06-08 00:30")
        row, = suggest(self.db, MOONPAY.replace("12:01", "22:30 UTC"))
        self.assertEqual(row["id"], event)
        self.assertIn("samma dag", row["reason"])

    def test_two_possible_dates(self):
        event = self.add(stamp="2024-07-06 12:00")
        row, = suggest(self.db, MOONPAY.replace("June 7, 2024 12:01", "06/07/2024"))
        self.assertEqual(row["id"], event)
        self.assertIn("två sätt", row["reason"])
        text = "MoonPay\nBought 0.00123456 BTC\n06/07/2024"
        self.assertEqual(suggest(self.db, text), [])

    def test_month_only(self):
        self.add(stamp="2024-06")
        row, = suggest(self.db, MOONPAY)
        self.assertEqual(row["stamp"], "2024-06")
        self.assertIn("saknar dag", row["reason"])

    def test_missing_fields(self):
        event = self.add()
        row, = suggest(self.db, MOONPAY.replace("June 7, 2024 12:01", ""))
        self.assertIn("Kunde inte jämföra datumet", row["reason"])
        row, = suggest(self.db, "MoonPay\nBuy Bitcoin\nTotal paid 500,00 kr\n2024-06-07")
        self.assertEqual(row["id"], event)
        self.assertIn("Kunde inte jämföra antalet", row["reason"])
        for text in ("Buy Bitcoin\nTotal paid 500,00 kr\n2024-06-08", "Buy Bitcoin\nTotal paid 500,00 kr",
                     "Buy\nTotal paid 500,00 kr\n2024-06-07", "Buy Bitcoin\n500,00 kr\n2024-06-07",
                     "Buy Bitcoin\n2024-06-07", "Bought 0.00123456 BTC"):
            with self.subTest(text):
                self.assertEqual(suggest(self.db, text), [])

    def test_round_quantity_alone_is_not_enough(self):
        self.add("0.01", "5000")
        self.assertEqual(suggest(self.db, "Exodus\nReceived 0.01 BTC\n2024-06-07"), [])

    def test_unfinished(self):
        self.add()
        for status in ("Status: Pending", "Transaction failed", "Refunded", "Din betalning behandlas",
                       "Order cancelled", "Quote refreshes in 10s", "On hold"):
            with self.subTest(status):
                self.assertEqual(suggest(self.db, MOONPAY + "\n" + status), [])
        self.assertTrue(suggest(self.db, MOONPAY + "\nCompleted transactions cannot be refunded"))

    def test_rate_fee_and_balance_are_not_amounts(self):
        self.add("0.00123456", "20")
        self.assertEqual(suggest(self.db, "Bought 0.00123456 BTC\nFee 20 kr\nTotal 500 kr\n2024-06-07"), [])
        self.add("0.00999", "500")
        self.assertEqual(suggest(self.db, "Buy\nBalance 0.00999 BTC\nTotal 700 kr\n2024-06-07"), [])

    def test_ocr_noise(self):
        event = self.add()
        self.assertEqual(self.ids(MOONPAY.replace("0,00123456 BTC", "O,OOl23456 BTC")), [event])
        self.assertEqual(self.ids(MOONPAY.replace("0,00123456 BTC", "0,00123456 BIC")), [event])
        self.assertEqual(self.ids(MOONPAY.replace(" kr", "\u00a0kr")), [event])

    def test_list_rows_do_not_mix(self):
        first = self.add("0.00123456", "500")
        self.add("0.00123456", "900", "2024-06-09 12:00")
        second = self.add("0.00222222", "900", "2024-06-09 12:00")
        text = ("Bought 0.00123456 BTC 500,00 kr 2024-06-07 12:01\n"
                "Bought 0.00222222 BTC 900,00 kr 2024-06-09 12:00")
        self.assertEqual(sorted(self.ids(text)), [first, second])
        self.assertEqual(self.ids(text + " pending"), [first])

    def test_swap_shows_both_sides(self):
        sale = self.add("0.0123", "8000", kind="Sälj")
        buy = self.add("5.4321", "8000", asset="SOL")
        rows = suggest(self.db, "Exodus\nExchange\n0.0123 BTC\n5.4321 SOL\nJun 7, 2024")
        self.assertEqual({r["id"] for r in rows}, {sale, buy})
        self.assertFalse(any("möjliga poster" in r["reason"] for r in rows))

    def test_other_currency(self):
        event = self.add(price="45", currency="EUR", sek="500", verified=1)
        text = "MoonPay\nBought 0.00123456 BTC\nTotal paid {}\n2024-06-07"
        self.assertEqual(self.ids(text.format("€45.00")), [event])
        self.assertEqual(self.ids(text.format("500,00 kr")), [event])
        self.assertEqual(self.ids(text.format("€46.00")), [])

    def test_existing_document_is_mentioned(self):
        event = self.add()
        with self.db:
            self.db.execute("INSERT INTO original_links VALUES('x','event',?)", (str(event),))
        self.assertIn("har redan ett underlag", suggest(self.db, MOONPAY)[0]["reason"])

    def test_unreadable(self):
        self.add()
        for text in ("", "  \n", None, "kvitto", "%&/()", "0" * 400001, "99/99/9999 1 BTC 1 kr"):
            self.assertEqual(suggest(self.db, text), [])
