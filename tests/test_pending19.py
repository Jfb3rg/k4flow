"""Väntande och återkontrollerade transaktioner. Syntetiska data, inga nätverksanrop."""
from http.client import IncompleteRead
import os
import time
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from app import chains
from app.chains import ChainError, pending, recheck
from tests.test_chains import A, B, S1, S2, SX, Net, stx

ENV = {"BTC_API": "http://node.local/api/", "SOL_RPC": "http://rpc.local"}
BASE = "http://node.local/api"


class Offline(TestCase):
    def setUp(self):
        for p in (patch.dict(os.environ, ENV), patch.object(chains.RESETTING, "wait")):
            p.start()
            self.addCleanup(p.stop)

    def net(self, routes):
        net = Net(routes)
        p = patch.object(chains, "urlopen", net)
        p.start()
        self.addCleanup(p.stop)
        return net


class Pending(Offline):
    def test_btc_mempool_unique_and_unconfirmed(self):
        pages = {A: [dict(txid="t1", status=dict(confirmed=False)), dict(txid="t2", status=dict(confirmed=True))],
                 B: [dict(txid="t1", status=dict(confirmed=False)), dict(txid="t3")]}
        net = self.net(lambda url, body: pages[url.split("/")[-3]])
        self.assertEqual(pending("BTC", [B.upper(), A, B, ""]), ["t1", "t3"])
        self.assertEqual([u for u, _ in net.calls], [f"{BASE}/address/{a}/txs/mempool" for a in (A, B)])

    def test_sol_only_confirmed_and_limited(self):
        page = [dict(signature="new", confirmationStatus="confirmed"), dict(signature="odd"),
                dict(signature="done", confirmationStatus="finalized")]
        net = self.net(lambda url, body: dict(result=page))
        self.assertEqual(pending("SOL", {S1, S2}), ["new"])
        self.assertEqual([b["method"] for _, b in net.calls], ["getSignaturesForAddress"] * 2)
        self.assertEqual(net.calls[0][1]["params"], [S1, {"limit": chains.SOL_PENDING, "commitment": "confirmed"}])

    def test_error_is_silent_single_attempt(self):
        for asset, address in (("BTC", A), ("SOL", S1)):
            net = self.net(lambda url, body: HTTPError(url, 503, "busy", {}, None))
            with self.subTest(asset), self.assertNoLogs(level="DEBUG"), self.assertRaises(ChainError) as ctx:
                pending(asset, [address])
            self.assertEqual(len(net.calls), 1)
            self.assertNotIn(address, str(ctx.exception))

    def test_malformed(self):
        for reply in (None, {}, ["x"], [{}], [dict(txid=1)]):
            self.net(lambda url, body: reply if body is None else dict(result=reply))
            for asset in ("BTC", "SOL"):
                with self.subTest(asset=asset, reply=reply), self.assertRaises(ChainError):
                    pending(asset, ["x"])

    def test_empty_and_unknown_asset(self):
        net = self.net(lambda url, body: AssertionError())
        self.assertEqual((pending("BTC", []), pending("SOL", [""])), ([], []))
        self.assertEqual((recheck("BTC", []), recheck("SOL", ["", "fil-1"])), (set(), set()))
        self.assertEqual(net.calls, [])
        for call in (pending, recheck):
            with self.assertRaises(ValueError):
                call("ETH", ["x"])


class RecheckBtc(Offline):
    def routes(self, statuses, blocks=None):
        blocks = [dict(timestamp=int(time.time()) - 600)] if blocks is None else blocks

        def reply(url, body):
            if url == f"{BASE}/blocks":
                return blocks
            value = statuses[url.removeprefix(f"{BASE}/tx/").removesuffix("/status")]
            return HTTPError(url, value, "x", {}, None) if type(value) is int else value
        return reply

    def test_missing_and_unconfirmed(self):
        net = self.net(self.routes({"ok": dict(confirmed=True), "back": dict(confirmed=False), "gone": 404}))
        self.assertEqual(recheck("BTC", ["ok", "back", "gone", "ok", "fil-abc"]), {"back", "gone"})
        self.assertEqual(len(net.calls), 4)

    def test_all_confirmed_needs_no_tip(self):
        net = self.net(self.routes({"ok": dict(confirmed=True)}))
        self.assertEqual(recheck("BTC", {"ok"}), set())
        self.assertEqual(len(net.calls), 1)

    def test_unsynced_node_or_wrong_path(self):
        for blocks in ([], {}, ["x"], [dict(timestamp=None)], [dict(timestamp=1700000000)]):
            self.net(self.routes({"gone": 404}, blocks))
            with self.subTest(blocks), self.assertRaises(ChainError):
                recheck("BTC", ["gone"])
        self.net(lambda url, body: HTTPError(url, 404, "x", {}, None))
        with self.assertRaises(ChainError):
            recheck("BTC", ["gone"])

    def test_unreliable_replies(self):
        for reply in ({}, [], None, dict(confirmed=None), dict(confirmed="false"), 400):
            self.net(self.routes({"a": 404, "b": reply}))
            with self.subTest(reply), self.assertRaises(ChainError):
                recheck("BTC", ["a", "b"])

    def test_unavailable(self):
        for error in (URLError("down"), IncompleteRead(b""), HTTPError("u", 503, "x", {}, None)):
            self.net(lambda url, body: error)
            with self.subTest(type(error)), self.assertLogs(chains.log, "WARNING") as logs, \
                    self.assertRaises(ChainError) as ctx:
                recheck("BTC", ["secretid"])
            self.assertNotIn("secretid", str(ctx.exception) + " ".join(logs.output))


class RecheckSol(Offline):
    def routes(self, statuses, health=None):
        def reply(url, body):
            if body["method"] == "getHealth":
                return health or dict(result="ok")
            return dict(result=dict(context=dict(slot=1), value=[statuses.get(s) for s in body["params"][0]]))
        return reply

    def test_statuses(self):
        level = lambda name, err=None: dict(slot=1, confirmations=None, err=err, confirmationStatus=name)
        net = self.net(self.routes({"fin": level("finalized"), "conf": level("confirmed"),
                                    "proc": level("processed"), "err": level("finalized", {"InstructionError": []})}))
        self.assertEqual(recheck("SOL", ["fin", "conf", "proc", "err", "gone"]), {"conf", "proc", "gone"})
        self.assertEqual(net.calls[0][1]["params"][1], {"searchTransactionHistory": True})

    def test_batches(self):
        net = self.net(self.routes({}))
        ids = {f"s{i}" for i in range(300)}
        self.assertEqual(recheck("SOL", ids), ids)
        sizes = [len(b["params"][0]) for _, b in net.calls if b["method"] == "getSignatureStatuses"]
        self.assertEqual(sizes, [256, 44])

    def test_node_behind(self):
        self.net(self.routes({}, dict(error=dict(code=-32005, message="behind"))))
        with self.assertRaises(ChainError):
            recheck("SOL", ["gone"])

    def test_unreliable_replies(self):
        for reply in ([], {}, dict(result=None), dict(result=dict(value=None)), dict(result=dict(value=[])),
                      dict(result=dict(value=["x"])), dict(result=dict(value=[{}])),
                      dict(error=None), dict(error="x"), dict(error=dict(code=-32011))):
            self.net(lambda url, body: reply)
            with self.subTest(reply), self.assertRaises(ChainError):
                recheck("SOL", ["a"])


class Failed(TestCase):
    ERR = {"InstructionError": [0, "Custom"]}

    def test_fee_only(self):
        row = chains._sol_row("f", stx([10**9, 0], [10**9 - 5000, 0], 5000, [S1, SX], err=self.ERR), {S1})
        self.assertEqual(row, dict(txid="f", timestamp=1700000100, atoms=-5000, fee=5000, kind="fee", failed=True))

    def test_unexpected_change_stays_unknown(self):
        row = chains._sol_row("f", stx([10**9, 0], [10**9 - 6000, 1000], 5000, [S1, SX], err=self.ERR), {S1})
        self.assertEqual((row["kind"], row["failed"]), ("unknown", True))

    def test_other_payer_has_no_row(self):
        self.assertIsNone(chains._sol_row("f", stx([9000, 7], [4000, 7], 5000, [SX, S1], err=self.ERR), {S1}))

    def test_success_has_no_key(self):
        self.assertNotIn("failed", chains._sol_row("s", stx([10**9, 0], [10**9 - 5000, 0], 5000, [S1, SX]), {S1}))
