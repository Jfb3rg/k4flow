"""Per-adress nettoförändring via changes=. Endast syntetiska data, inga nätverksanrop."""
import os
from unittest import TestCase
from unittest.mock import patch
from app import chains
from app.chains import btc, sol
from tests.test_chains import A, B, EXT, S1, S2, SX, Net, btc_routes, btx, sol_routes

ROW_KEYS = {"txid", "timestamp", "atoms", "fee", "kind"}


class BitcoinChanges(TestCase):
    def fetch(self, **kw):
        with patch.object(chains, "urlopen", Net(btc_routes("https://mempool.space/api"))), \
                patch.dict(os.environ, {}, clear=True):
            return list(btc({A, B.upper(), ""}, {"old"}, **kw))

    def test_per_address_changes(self):
        changes = {}
        rows = self.fetch(changes=changes)
        self.assertEqual(changes, {
            "in": {A: 50000},
            "out": {A: -100000, B: 69000},
            "move": {A: -50000, B: 49500},
            "mixed": {A: -40000},
            "coinbase": {B: 312500000},
        })
        self.assertEqual(set(changes), {r["txid"] for r in rows})
        for r in rows:
            self.assertEqual(sum(changes[r["txid"]].values()), r["atoms"], r["txid"])
            self.assertTrue(all(type(v) is int for v in changes[r["txid"]].values()))

    def test_rows_unchanged_and_default_call(self):
        changes = {}
        self.assertEqual(self.fetch(changes=changes), self.fetch())
        self.assertTrue(all(set(r) == ROW_KEYS for r in self.fetch()))

    def test_lazy_and_only_emitted(self):
        changes = {}
        with patch.object(chains, "urlopen", Net(btc_routes("https://mempool.space/api"))), \
                patch.dict(os.environ, {}, clear=True):
            gen = btc({A}, {"old"}, changes=changes)
            self.assertEqual(changes, {})
            first = next(gen)
            self.assertEqual(list(changes), [first["txid"]])
            list(gen)
        self.assertNotIn("pending", changes)
        self.assertNotIn("old", changes)

    def test_normalized_keys(self):
        tx = btx("case", [(A.upper(), 10000)], [(B.upper(), 9000), (EXT, 500)], 500)
        changes = {}
        row = chains._btc_row(tx, {A, B}, changes=changes)
        self.assertEqual(changes, {"case": {A: -10000, B: 9000}})
        self.assertEqual((row["atoms"], row["kind"]), (-1000, "out"))
        self.assertEqual(chains._btc_row(tx, {A, B}), row)

    def test_net_zero_address_omitted(self):
        tx = btx("self", [(A, 10000), (B, 5000)], [(A, 10000), (B, 4800)], 200)
        changes = {}
        chains._btc_row(tx, {A, B}, changes=changes)
        self.assertEqual(changes, {"self": {B: -200}})


class SolanaChanges(TestCase):
    def fetch(self, **kw):
        with patch.object(chains, "urlopen", Net(sol_routes)), \
                patch.dict(os.environ, {"SOL_RPC": "http://rpc.local:8899"}):
            return list(sol({S1, S2}, {"old"}, **kw))

    def test_raw_deltas_before_fee_adjustment(self):
        changes = {}
        rows = self.fetch(changes=changes)
        self.assertEqual(changes, {
            "in": {S1: 2000000},
            "out": {S1: -1005000},
            "failed": {S1: -5000},
            "move": {S1: -505000, S2: 500000},
            "token": {S2: -5000},
            "memo": {S2: -5000},
        })
        self.assertNotIn("spam", changes)  # ingen rad, ingen post
        self.assertEqual(set(changes), {r["txid"] for r in rows})
        for r in rows:
            self.assertEqual(sum(changes[r["txid"]].values()), r["atoms"], r["txid"])

    def test_rows_unchanged_and_default_call(self):
        self.assertEqual(self.fetch(changes={}), self.fetch())
        self.assertTrue(all(set(r) == ROW_KEYS for r in self.fetch()))

    def test_sponsored_transfer(self):
        tx = dict(blockTime=1700000000, transaction=dict(message=dict(accountKeys=["sponsor", S1, S2])),
                  meta=dict(fee=5000, preBalances=[6000, 100, 10], postBalances=[1000, 10, 100]))
        changes = {}
        row = chains._sol_row("sponsored", tx, {S1, S2}, changes=changes)
        self.assertEqual(row["kind"], "transfer")
        self.assertEqual(changes, {"sponsored": {S1: -90, S2: 90}})
        self.assertEqual(chains._sol_row("sponsored", tx, {S1, S2}), row)

    def test_no_effect_not_recorded(self):
        tx = dict(blockTime=1700000000, transaction=dict(message=dict(accountKeys=[SX, S1])),
                  meta=dict(fee=5000, preBalances=[10**6, 7], postBalances=[10**6 - 5000, 7]))
        changes = {}
        self.assertIsNone(chains._sol_row("noop", tx, {S1}, changes=changes))
        self.assertEqual(changes, {})
