"""SOL network notices through sync, view and journal. Synthetic data, mocked RPC, no network."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from app import review, watch, web
from tests.test_chains import stx

A, B = "1" * 32, "11111111111111111111111111111112"
X, Y = "ExternalPayer111", "UnwatchedThird222"
STOCKHOLM_NEW_YEAR = 1735687800  # 2024-12-31 23:30 UTC = 2025-01-01 00:30 Stockholm


def token(owner, amount, index=2):
    return dict(accountIndex=index, mint="MintTest", owner=owner, uiTokenAmount=dict(amount=amount))


def receipt(owner, t):
    """Someone else pays fee and rent. Only the owner's token balance changes."""
    return stx([10**9, 0, 0], [10**9 - 5000 - 2039280, 0, 2039280], 5000, [X, owner, "TokAcct"],
               tokens=([], [token(owner, "10")]), t=t)


TXS = {
    "tok1": receipt(A, 1710072000),
    "tok2": receipt(A, 1720000000),
    "tok3": receipt(A, STOCKHOLM_NEW_YEAR),
    "inc": stx([10**9, 0], [10**9 - 2005000, 2000000], 5000, [X, A], t=1714564800),
    # Zero net and zero fee, but A -> B moved SOL and a third party was paid.
    "mixed": stx([10**9, 500000, 0, 0, 0], [10**9 - 5050, 400000, 100000, 50, 0], 5000, [X, A, B, Y, "TokAcct"],
                 tokens=([token(A, "5", 4)], [token(A, "0", 4)]), t=1718452800),
    # Token receipt where the watched address pays the network fee.
    "tokfee": stx([10**6, 2039280], [10**6 - 5000, 2039280], 5000, [B, "TokAcct"],
                  tokens=([], [token(B, "7", 1)]), t=1724155200),
    "fee": stx([3000000, 1], [2995000, 1], 5000, [A, "Memo111"], t=1740830400),
}
PAGES = {A: ["fee", "tok3", "tok2", "mixed", "inc", "tok1"], B: ["tokfee", "mixed"]}
BALANCE = {A: 2000000 - 100000 - 5000, B: 100000 - 5000}
NETWORK = {"tok1", "tok2", "tok3"}
ITEMS = {"inc", "mixed", "tokfee", "fee"}


class SolNotices:
    names = None

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for key, value in [("DB", Path(tmp.name) / "journal.sqlite"), ("PASSWORD", "example")]:
            p = patch.object(web, key, value)
            p.start()
            self.addCleanup(p.stop)
        offline = patch("app.chains.urlopen", side_effect=AssertionError("network"))
        offline.start()
        self.addCleanup(offline.stop)
        self.client = web.app.test_client()
        with closing(web.connect()) as db:
            watch.configure(db, "SOL", A + " " + B, self.names)
        self.fetched = []

    def rpc(self, url, method, params):
        if method == "getBalance":
            return dict(value=BALANCE[params[0]])
        if method == "getSignaturesForAddress":
            sigs = [] if "before" in params[1] else PAGES[params[0]]
            return [dict(signature=s, confirmationStatus="finalized") for s in sigs]
        self.assertEqual(method, "getTransaction")
        self.fetched.append(params[0])
        return TXS[params[0]]

    def sync(self):
        with patch("app.chains._rpc", side_effect=self.rpc):
            watch.sync(web.connect)

    def view(self):
        with closing(web.connect()) as db:
            self.assertFalse(db.execute("SELECT failed FROM watches WHERE asset='SOL'").fetchone()[0])
            return watch.view(db, "SOL")

    def page(self, query):
        reply = self.client.get("/?asset=SOL&" + query, auth=("k4flow", "example"))
        self.assertEqual(reply.status_code, 200)
        return reply.get_data(as_text=True)

    def test_rows_and_counts(self):
        self.sync()
        data = self.view()
        rows = {i["txid"]: (i["atoms"], i["fee"], i["kind"]) for i in data["items"]}
        self.assertEqual(rows, {"inc": (2000000, 0, "in"), "mixed": (0, 0, "unknown"),
                                "tokfee": (-5000, 5000, "unknown"), "fee": (-5000, 5000, "fee")})
        self.assertEqual(data["count"], len(ITEMS))
        self.assertEqual({n["txid"] for n in data["network"]}, NETWORK)
        self.assertEqual(len(data["network"]), 3)
        self.assertTrue(all(set(n) >= {"txid", "time"} for n in data["network"]))
        times = {n["txid"]: n["time"] for n in data["network"]}
        self.assertEqual(times["tok3"], "2025-01-01 00:30")
        self.assertRegex(times["tok1"], r"^2024-03-10 \d\d:\d\d$")
        with closing(web.connect()) as db:
            flagged = set().union(*review.groups(db, "SOL", 2025).values())
        self.assertFalse(flagged & NETWORK)
        self.assertTrue(ITEMS - {"fee"} <= flagged)

    def test_resync_is_stable(self):
        self.sync()
        first = self.view()
        fetched = list(self.fetched)
        self.assertEqual(sorted(fetched), sorted(TXS))
        self.sync()
        second = self.view()
        self.assertEqual(self.fetched, fetched)  # known signatures are not fetched again
        self.assertEqual(second["network"], first["network"])
        self.assertEqual(second["count"], first["count"])

    def test_journal_year_filter(self):
        self.sync()
        cases = [("year=2024", ["tok1", "tok2"], 3),
                 ("year=2025", ["tok3"], 1),
                 ("year=2024&scope=all", sorted(NETWORK), 4)]
        for query, shown, count in cases:
            with self.subTest(query):
                html = self.page(query)
                self.assertIn(f"Övriga nätverkshändelser · {len(shown)}", html)
                self.assertIn(f"Att granska {count}", html)
                for txid in NETWORK:
                    (self.assertIn if txid in shown else self.assertNotIn)(f"<code>{txid}</code>", html)
        html = self.page("year=2023")
        self.assertNotIn("Övriga nätverkshändelser", html)
        self.assertIn("Att granska 0", html)

    def test_without_history_marker_rows_stay_in_inbox(self):
        self.sync()
        with closing(web.connect()) as db, db:
            db.execute("DELETE FROM wallet_moves")
        data = self.view()
        self.assertEqual(data["network"], [])
        self.assertEqual({i["txid"] for i in data["items"]}, NETWORK | ITEMS)
        self.assertEqual(data["count"], len(TXS))


class Unnamed(SolNotices, TestCase):
    names = None


class Named(SolNotices, TestCase):
    names = {A: "Huvud", B: "Spar"}

    def test_balances_and_history(self):
        self.sync()
        with closing(web.connect()) as db:
            atoms = {r["spec"]: r["atoms"] for r in db.execute("SELECT spec,atoms FROM wallets WHERE asset='SOL'")}
            moves = {r[0] for r in db.execute("SELECT txid FROM wallet_moves WHERE asset='SOL' AND delta!=0")}
        self.assertEqual(atoms, BALANCE)
        self.assertEqual(moves, {"inc", "mixed", "tokfee", "fee"})
