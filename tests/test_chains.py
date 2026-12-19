"""Kedjeläsning med syntetiska data. Inga riktiga nätverks- eller plånboksanrop."""
from io import BytesIO
import json
import os
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError
from app import chains
from app.chains import ChainError, btc, sol

A, B, EXT = "bc1qtestownaaaa", "bc1qtestownbbbb", "bc1qtestforeign"
S1, S2, SX = "SoLOwnTestOne111", "SoLOwnTestTwo222", "SoLForeignTest999"


class Net:
    """Ersätter urlopen. routes(url, body) -> svar; ett Exception-svar kastas."""
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, req, timeout):
        body = json.loads(req.data) if req.data else None
        self.calls.append((req.full_url, body))
        reply = self.routes(req.full_url, body)
        if isinstance(reply, Exception):
            raise reply
        return BytesIO(json.dumps(reply).encode())


def btx(txid, vin, vout, fee, confirmed=True, t=1700000000):
    return dict(txid=txid, fee=fee, status=dict(confirmed=confirmed, block_time=t),
                vin=[dict(prevout=None if a is None else dict(scriptpubkey_address=a, value=v)) for a, v in vin],
                vout=[dict(scriptpubkey_address=a, value=v) for a, v in vout])


BTC_TXS = {
    "in": btx("in", [(EXT, 60000)], [(A, 50000), (EXT, 9000)], 1000),
    "out": btx("out", [(A, 100000)], [(EXT, 30000), (B, 69000)], 1000),
    "move": btx("move", [(A, 50000)], [(B, 49500), (None, 0)], 500),
    "mixed": btx("mixed", [(A, 40000), (EXT, 60000)], [(EXT, 99000)], 1000),
    "coinbase": btx("coinbase", [(None, 0)], [(B, 312500000)], 0),
    "pending": btx("pending", [(EXT, 1000)], [(A, 900)], 100, confirmed=False),
    "old": btx("old", [(EXT, 1000)], [(A, 900)], 100),
}
BTC_PAGES = {
    f"/address/{A}/txs/chain": ["pending", "in", "out"],
    f"/address/{A}/txs/chain/out": ["move", "mixed"],
    f"/address/{A}/txs/chain/mixed": [],
    f"/address/{B}/txs/chain": ["move", "old", "coinbase", "out"],
    f"/address/{B}/txs/chain/out": [],
}


def btc_routes(base):
    return lambda url, body: [BTC_TXS[t] for t in BTC_PAGES[url.removeprefix(base)]]


class Bitcoin(TestCase):
    def test_classify_paginate_dedupe(self):
        net = Net(btc_routes("https://mempool.space/api"))
        with patch.object(chains, "urlopen", net), patch.dict(os.environ, {}, clear=True):
            rows = list(btc({A, B.upper(), ""}, {"old"}))
        got = {r["txid"]: (r["atoms"], r["fee"], r["kind"]) for r in rows}
        self.assertEqual(got, {
            "in": (50000, 0, "in"),
            "out": (-31000, 1000, "out"),
            "move": (-500, 500, "transfer"),
            "mixed": (-40000, 0, "unknown"),
            "coinbase": (312500000, 0, "in"),
        })
        self.assertEqual(len(rows), len(got))
        self.assertEqual(set(rows[0]), {"txid", "timestamp", "atoms", "fee", "kind"})
        self.assertTrue(all(type(r["timestamp"]) is int for r in rows))
        self.assertEqual(len(net.calls), 5)

    def test_env_api(self):
        net = Net(btc_routes("http://node.local:3000"))
        with patch.object(chains, "urlopen", net), patch.dict(os.environ, {"BTC_API": "http://node.local:3000/"}):
            self.assertEqual(len(list(btc({A}, set()))), 4)
        self.assertTrue(all(u.startswith("http://node.local:3000/address/") for u, _ in net.calls))

    def test_errors_hide_address(self):
        def fail(url, body):
            return HTTPError(url, 503, "busy", {}, None)
        with patch.object(chains, "urlopen", Net(fail)), patch.object(chains.RESETTING, "wait") as sleep, \
                self.assertLogs(chains.log, "WARNING") as logs, self.assertRaises(ChainError) as ctx:
            list(btc({A}, set()))
        self.assertEqual(sleep.call_count, 3)
        text = str(ctx.exception) + " ".join(logs.output)
        self.assertNotIn(A, text)
        self.assertNotIn("mempool", text)
        self.assertTrue(ctx.exception.__suppress_context__)

    def test_no_retry_on_client_error(self):
        net = Net(lambda url, body: HTTPError(url, 400, "bad", {}, None))
        with patch.object(chains, "urlopen", net), self.assertRaises(ChainError):
            list(btc({A}, set()))
        self.assertEqual(len(net.calls), 1)

    def test_stuck_pagination(self):
        net = Net(lambda url, body: [BTC_TXS["in"]])
        with patch.object(chains, "urlopen", net), self.assertRaises(ChainError):
            list(btc({A}, set()))


def stx(pre, post, fee, keys, err=None, loaded=None, tokens=((), ()), t=1700000100):
    meta = dict(fee=fee, err=err, preBalances=pre, postBalances=post,
                preTokenBalances=list(tokens[0]), postTokenBalances=list(tokens[1]))
    if loaded:
        meta["loadedAddresses"] = loaded
    return dict(blockTime=t, meta=meta, transaction=dict(message=dict(accountKeys=keys)))


def token(owner, amount):
    return dict(accountIndex=2, mint="MintTest", owner=owner, uiTokenAmount=dict(amount=amount))


SOL_TXS = {
    "in": stx([10**9, 0], [10**9 - 2005000, 2000000], 5000, [SX, S1]),
    "out": stx([10**9, 0], [10**9 - 1005000, 1000000], 5000, [S1, SX]),
    "failed": stx([10**9, 0], [10**9 - 5000, 0], 5000, [S1, SX], err={"InstructionError": [0, "Custom"]}),
    "move": stx([10**9, 1, 0], [10**9 - 505000, 1, 500000], 5000, [S1, "Prog111"], loaded=dict(writable=[S2], readonly=[])),
    "spam": stx([10**9, 0, 1], [10**9 - 5000, 0, 1], 5000, [SX, "Prog111", S2]),
    "token": stx([10**9, 0, 2039280], [10**9 - 5000, 0, 2039280], 5000, [S2, SX, "TokAcct"],
                 tokens=([token(S2, "10")], [token(S2, "0")])),
    "memo": stx([10**9, 1], [10**9 - 5000, 1], 5000, [S2, "Memo111"]),
    "old": stx([0, 5], [0, 10], 0, [SX, S1]),
}
SOL_PAGES = {
    (S1, None): ["in", "out"], (S1, "out"): ["failed", "move"], (S1, "move"): [],
    (S2, None): ["move", "old", "spam", "token", "memo"], (S2, "memo"): [],
}


def sol_routes(url, body):
    method, params = body["method"], body["params"]
    assert params[1]["commitment"] == "finalized"
    if method == "getSignaturesForAddress":
        sigs = SOL_PAGES[params[0], params[1].get("before")]
        return dict(jsonrpc="2.0", id=1, result=[dict(signature=s, confirmationStatus="finalized") for s in sigs])
    return dict(jsonrpc="2.0", id=1, result=SOL_TXS.get(params[0]))


class Solana(TestCase):
    def test_classify_paginate_dedupe(self):
        net = Net(sol_routes)
        with patch.object(chains, "urlopen", net), patch.dict(os.environ, {"SOL_RPC": "http://rpc.local:8899"}):
            rows = list(sol({S1, S2}, {"old"}))
        got = {r["txid"]: (r["atoms"], r["fee"], r["kind"]) for r in rows}
        self.assertEqual(got, {
            "in": (2000000, 0, "in"),
            "out": (-1005000, 5000, "out"),
            "failed": (-5000, 5000, "fee"),
            "move": (-5000, 5000, "transfer"),
            "token": (-5000, 5000, "unknown"),
            "memo": (-5000, 5000, "fee"),
        })
        self.assertEqual(len(rows), len(got))
        self.assertTrue(all(type(r["timestamp"]) is int for r in rows))
        self.assertTrue(all(u == "http://rpc.local:8899" for u, _ in net.calls))
        fetched = [b["params"][0] for _, b in net.calls if b["method"] == "getTransaction"]
        self.assertEqual(sorted(fetched), sorted(set(fetched)))
        self.assertNotIn("old", fetched)

    def test_default_rpc_and_unconfirmed_skipped(self):
        def routes(url, body):
            if body["method"] == "getSignaturesForAddress":
                sigs = [] if body["params"][1].get("before") else [dict(signature="x", confirmationStatus="confirmed")]
                return dict(result=sigs)
            raise AssertionError("ofinaliserad transaktion hämtades")
        net = Net(routes)
        with patch.object(chains, "urlopen", net), patch.dict(os.environ, {}, clear=True):
            self.assertEqual(list(sol({S1}, set())), [])
        self.assertTrue(net.calls[0][0].startswith("https://api.mainnet-beta.solana.com"))

    def test_rpc_error_hides_address(self):
        net = Net(lambda url, body: dict(error=dict(code=-32602, message=f"Invalid param {S1}")))
        with patch.object(chains, "urlopen", net), self.assertRaises(ChainError) as ctx:
            list(sol({S1}, set()))
        self.assertNotIn(S1, str(ctx.exception))
        self.assertIn("-32602", str(ctx.exception))

    def test_missing_transaction_is_error(self):
        def routes(url, body):
            if body["method"] == "getSignaturesForAddress":
                return dict(result=[dict(signature="gone")])
            return dict(result=None)
        with patch.object(chains, "urlopen", Net(routes)), self.assertRaises(ChainError):
            list(sol({S1}, set()))

    def test_sponsored_move(self):
        tx = dict(blockTime=1700000000, transaction=dict(message=dict(accountKeys=["sponsor", S1, S2])),
                  meta=dict(fee=5000, preBalances=[6000,100,10], postBalances=[1000,10,100]))
        transfer = chains._sol_row("sponsored", tx, {S1, S2})
        self.assertEqual((transfer["kind"], transfer["fee"], transfer["atoms"]), ("transfer", 0, 0))
        self.assertEqual(chains._sol_row("sponsored", tx, {S2})["kind"], "in")
