import json
import tempfile
import unittest
from datetime import datetime
from decimal import Decimal as D
from pathlib import Path

from app import web
from app.revx_match import TZ, annotate

TX = "ab" * 32
OTHER = "cd" * 32


def record(kind="buy", **other):
    return {
        **dict(
            id="r1",
            kind=kind,
            status="completed",
            stamp="2024-03-05 12:00",
            asset="BTC",
            quantity=D("0.01"),
            txid="",
            currency="SEK",
            value=D("5000"),
        ),
        **other,
    }


def move(kind="send", **other):
    return record(kind, **{**dict(txid=TX, currency="", value=None), **other})


class RevolutMatch(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = web.initialize(Path(folder.name) / "test.sqlite")
        self.addCleanup(self.db.close)

    def event(
        self,
        kind="Köp",
        stamp="2024-03-05 12:00",
        atoms=1_000_000,
        original="5000",
        asset="BTC",
        currency="SEK",
        sek=None,
        fee=0,
        legacy=None,
        cancelled=0,
    ):
        day = stamp if len(stamp) > 7 else stamp + "-01"
        return self.db.execute(
            """INSERT INTO events(asset,stamp,kind,instant,atoms,original,currency,sek,fee_atoms,legacy,cancelled)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                asset,
                stamp,
                kind,
                day,
                atoms,
                original,
                currency,
                sek or original,
                fee,
                json.dumps(legacy) if legacy else None,
                cancelled,
            ),
        ).lastrowid

    def inbox(
        self,
        txid=TX,
        kind="in",
        atoms=1_000_000,
        stamp="2024-03-05 12:20",
        source="Exodus",
        asset="BTC",
        fee=0,
        original=None,
        **flags,
    ):
        t = int(datetime.fromisoformat(stamp).replace(tzinfo=TZ).timestamp())
        row = {**dict(asset=asset, txid=txid, timestamp=t, atoms=atoms, fee=fee, kind=kind), **flags}
        self.db.execute(f"INSERT INTO inbox({','.join(row)}) VALUES(:{',:'.join(row)})", row)
        if source:
            self.db.execute(
                "INSERT INTO evidence VALUES(?,?,?,?,?,?)", (asset, txid, source, original, "SEK", t)
            )

    def check(self, level, text, *records):
        annotate(self.db, list(records))
        self.assertIn(text, records[0]["match"])
        self.assertEqual(records[0]["level"], level, records[0]["match"])

    def test_reads_only(self):
        self.event()
        self.inbox()
        self.db.commit()
        self.db.execute("PRAGMA query_only=ON")
        before = self.db.total_changes
        rows = [record(), move(id="r2")]
        self.assertIsNone(annotate(self.db, rows))
        self.assertEqual(self.db.total_changes, before)
        self.assertFalse(self.db.in_transaction)
        self.assertTrue(all(r["match"] and r["level"] in ("ok", "warn") for r in rows))

    def test_empty(self):
        annotate(self.db, [])
        self.check("ok", "Ingen motsvarighet", record())

    # Trades

    def test_booked_trade(self):
        number = self.event()
        self.check("ok", f"Finns redan: journalpost {number}", record())
        self.event("Sälj", asset="SOL", atoms=2_000_000_000, original="3000")
        self.check("ok", "Finns redan", record("sell", asset="SOL", quantity=D(2), value=D(3000)))

    def test_cancelled_entry_is_not_a_match(self):
        self.event(cancelled=1)
        self.check("ok", "Ingen motsvarighet", record())

    def test_month_only_worksheet_row(self):
        self.event(stamp="2024-03", legacy={"source": "Krypto-K4", "txid": ""})
        self.check("ok", "bara månad", record(stamp="2024-03-31 23:50"))
        self.check("warn", "datumet skiljer", record(stamp="2024-04-01 00:30"))
        self.check("ok", "Ingen motsvarighet", record(stamp="2024-04-05 10:00"))

    def test_worksheet_precision(self):
        self.event(stamp="2024-03", atoms=None, legacy={"txid": "", "precision": {"atoms": "0.0100000004"}})
        self.check("ok", "Finns redan", record())

    def test_two_records_one_entry(self):
        self.event(stamp="2024-03")
        rows = [record(), record(id="r2", stamp="2024-03-20 09:00")]
        self.check("warn", "Flera Revolut-transaktioner", *rows)
        self.assertEqual(rows[1]["level"], "warn")

    def test_booked_twice(self):
        self.event()
        self.event(stamp="2024-03")
        self.check("warn", "dubbelbokat", record())

    def test_month_only_same_price_different_quantity(self):
        self.event(stamp="2024-03", legacy={"source": "Krypto-K4", "txid": ""})
        self.check("warn", "samma belopp men antalet skiljer", record(quantity=D("0.011")))

    def test_partial_matches(self):
        self.event()
        self.check("warn", "beloppet skiljer", record(value=D("5050")))
        self.check("warn", "beloppet kan inte jämföras", record(value=D("480"), currency="USD"))
        self.check("warn", "beloppet kan inte jämföras", record(value=None))
        self.check("warn", "datumet skiljer", record(stamp="2024-03-07 12:00"))
        self.check("warn", "antalet skiljer", record(quantity=D("0.0101")))
        self.check("ok", "Ingen motsvarighet", record(quantity=D("0.02")))

    def test_recurring_purchase_does_not_borrow_a_claimed_entry(self):
        self.event()
        rows = [record(id="r2", quantity=D("0.0101")), record()]
        self.check("ok", "Ingen motsvarighet", *rows)
        self.assertIn("Finns redan", rows[1]["match"])

    def test_unreviewed_worksheet_row(self):
        self.db.execute(
            "INSERT INTO incomplete(id,asset,payload) VALUES('x','BTC',?)",
            (
                json.dumps(
                    dict(
                        asset="BTC",
                        kind="Köp",
                        month="2024-03",
                        timestamp=1709251200,
                        atoms=1_000_000,
                        fee=0,
                        original="5000",
                        currency="SEK",
                        txid="",
                    )
                ),
            ),
        )
        self.check("warn", "ogranskad Excelrad", record())
        self.db.execute("UPDATE incomplete SET done=1")
        self.check("ok", "Ingen motsvarighet", record())

    def test_priced_inbox_row_but_not_plain_deposit(self):
        self.inbox()
        self.check("ok", "Ingen motsvarighet", record())
        self.inbox(OTHER, source="Revolut", original="5000")
        self.check("warn", "ännu inte bokförd", record())

    def test_reward(self):
        self.event("Mottaget", asset="SOL", atoms=1_000, original="0")
        self.check(
            "ok",
            "Finns redan",
            record("reward", asset="SOL", quantity=D("0.000001"), value=None, currency=""),
        )

    # Transfers

    def test_own_transfer_by_txid(self):
        self.inbox()
        self.check("ok", "Egen flytt till Exodus", move(txid=TX.upper()))

    def test_own_transfer_from_wallet_excludes_network_fee(self):
        self.inbox(kind="out", atoms=-1_000_500, fee=500)
        self.check("ok", "Egen flytt från Exodus", move("receive"))
        self.check("warn", "antalet skiljer", move("receive", quantity=D("0.010005")))

    def test_solana_signature_is_case_sensitive(self):
        self.inbox("AbC", asset="SOL", atoms=10**9)
        self.check("ok", "Egen flytt", move(asset="SOL", quantity=D(1), txid="AbC"))
        self.check("warn", "Ingen mottagning", move(asset="SOL", quantity=D(1), txid="abc"))

    def test_marked_and_booked_transfers(self):
        self.inbox(ignored=2)
        self.check("ok", "Redan markerad", move())
        self.db.execute("UPDATE inbox SET ignored=1")
        self.check("warn", "dold", move())
        self.db.execute("UPDATE inbox SET ignored=0,event=?", (self.event("Egen flytt"),))
        self.check("ok", "Finns redan som journalpost", move())

    def test_deposit_booked_as_purchase(self):
        self.inbox(event=self.event())
        self.check("warn", "Risk för dubbelbokning", move())

    def test_send_also_booked_as_sale(self):
        self.inbox()
        self.event("Sälj", stamp="2024-03")
        self.check("warn", "Risk för dubbelbokning", move())

    def test_purchase_then_send_of_same_quantity(self):
        self.inbox()
        self.event()
        rows = [move(id="r2"), record()]
        self.check("ok", "Egen flytt till Exodus", *rows)
        self.assertEqual(rows[1]["level"], "ok")

    def test_transfer_conflicts(self):
        self.inbox(atoms=999_999)
        self.check("warn", "antalet skiljer", move())
        self.check("warn", "inte i motsatt riktning", move("receive"))
        self.check("warn", "datumen skiljer", move(quantity=D("0.00999999"), stamp="2024-05-01 10:00"))
        self.db.execute("UPDATE inbox SET conflict=1")
        self.check("warn", "konflikt", move())

    def test_transfer_without_common_txid(self):
        self.inbox("fil-1")
        self.check("warn", "Möjlig egen flytt", move())
        self.inbox("fil-2")
        self.check("warn", "Flera möjliga", move())

    def test_different_network_ids_never_match(self):
        self.inbox(OTHER)
        self.check("warn", "Ingen mottagning", move())
        self.check("warn", "Möjlig egen flytt", move(txid=""))

    def test_txid_in_worksheet_entry(self):
        self.event(legacy={"txid": TX})
        self.check("warn", "Samma transaktions-ID som journalpost", move())

    def test_unknown_receipt(self):
        self.check("warn", "omkostnadsbelopp", move("receive"))

    # Status, duplicates and staking

    def test_unfinished(self):
        self.check("warn", "Bokför inte ännu", record(status="pending"))
        for status in ("failed", "cancelled", "reverted"):
            self.check("ok", "Ska inte bokföras", record(status=status))
        self.event()
        self.check("warn", "liknar den", record(status="reverted"))

    def test_repeats_in_download(self):
        self.check("warn", "Samma Revolut-id", record(), record(stamp="2024-06-01 10:00"))
        self.check("warn", "likadana", record(), record(id="r2"))
        self.inbox()
        self.check("warn", "Samma transaktions-ID förekommer", move(), move(id="r2"))

    def test_staking(self):
        self.check("ok", "Staking", move("stake", txid=""))
        self.event("Sälj")
        self.check("warn", "samma antal", move("un_stake", txid=""))

    def test_unknown_asset(self):
        self.check("warn", "Okänd", record(asset="ETH"))


if __name__ == "__main__":
    unittest.main()
