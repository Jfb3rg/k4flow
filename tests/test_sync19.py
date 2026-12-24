from contextlib import closing
from unittest import TestCase
from unittest.mock import patch
import os
from app import backups, chains, syncstate, wallets, web, watch
from tests import test_manage
from tests.test_watch import BTC
from tests.test_chains import Net, btx, EXT, stx
from tests.test_discovery import FIRST, ZPUB84
from tests.test_sol_notice_sync import A, X

OTHER = FIRST[44][0]
MOVE = btx("move", [(BTC, 50000)], [(OTHER, 49500)], 500)


class Sync(TestCase):
    setUp = test_manage.Wallets.setUp
    send = test_manage.Wallets.send
    current = test_manage.Wallets.current
    post = test_manage.Wallets.post

    def setup_wallets(self, same=False):
        with closing(web.connect()) as db:
            watch.configure(db, "BTC", BTC + " " + OTHER, {BTC: "One", OTHER: "One" if same else "Two"})

    def run_node(self, route, manual=False):
        net = Net(route)
        with patch.object(chains, "urlopen", net), patch.dict(
            os.environ, {"BTC_API": "https://mock.invalid/node"}
        ):
            watch.sync(web.connect, live=True, manual=manual)
        return net.calls

    def node(self, url, body):
        if url.endswith("/txs/chain"):
            return [MOVE]
        if url.endswith("/txs/chain/move"):
            return []
        if url.endswith("/status"):
            return dict(confirmed=True)
        if url.endswith("/mempool"):
            return [dict(txid="later", status=dict(confirmed=False))]
        return dict(chain_stats=dict(funded_txo_sum=49500, spent_txo_sum=0))

    def test_targeted_transfer_and_privacy(self):
        self.setup_wallets()
        self.assertEqual(self.send("sync", BTC).status_code, 303)
        calls = self.run_node(self.node, manual=True)
        self.assertTrue(calls)
        self.assertFalse(any(OTHER in url for url, _ in calls))
        with closing(web.connect()) as db:
            self.assertEqual(tuple(db.execute("SELECT kind,atoms FROM inbox").fetchone()), ("transfer", -500))
            self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone()[0], 0)
            self.assertEqual(
                db.execute("SELECT count(*) FROM wallets WHERE observed IS NOT NULL").fetchone()[0], 1
            )
            self.assertEqual(
                db.execute("SELECT count(*) FROM wallet_moves WHERE txid='move'").fetchone()[0], 2
            )
        with patch.dict(os.environ, {"BTC_API": "https://mock.invalid/private"}):
            response = self.client.get("/synk/BTC", auth=self.auth)
            self.assertEqual(response.json["pending"], ["later"])
            self.assertTrue(response.json["custom"])
            for part in (BTC, OTHER, "private", "mock.invalid"):
                self.assertNotIn(part, response.text)
        self.assertEqual(web.app.test_client().get("/synk/BTC").status_code, 401)

    def test_group_pause_resume(self):
        self.setup_wallets(True)
        self.assertEqual(self.send("pause", BTC).status_code, 303)
        self.assertFalse(self.run_node(self.node))
        self.assertIn("Återuppta", self.client.get("/planbocker", auth=self.auth).text)
        self.assertEqual(self.send("resume", OTHER).status_code, 303)
        calls = self.run_node(self.node, manual=True)
        for address in (BTC, OTHER):
            self.assertTrue(any(address in url for url, _ in calls))
        self.assertIn("Senast", self.client.get("/planbocker", auth=self.auth).text)

    def test_pause_between_requests(self):
        self.setup_wallets()

        def node(url, body):
            self.send("pause", BTC)
            return self.node(url, body)

        self.assertEqual(len(self.run_node(node)), 1)
        with closing(web.connect()) as db:
            self.assertFalse(db.execute("SELECT 1 FROM inbox").fetchone())

    def test_paused_still_owned(self):
        self.setup_wallets()
        self.send("pause", OTHER)
        calls = self.run_node(self.node)
        self.assertFalse(any(OTHER in url for url, _ in calls))
        with closing(web.connect()) as db:
            self.assertEqual(db.execute("SELECT kind FROM inbox").fetchone()[0], "transfer")

    def test_checkpoint_retry_and_expiry(self):
        self.setup_wallets()

        def broken(url, body):
            if url.endswith("/chain/move"):
                return chains.ChainError("hidden", status=429)
            return self.node(url, body)

        for expire in (False, True):
            self.run_node(broken)
            with closing(web.connect()) as db, db:
                self.assertGreater(syncstate.view(db, "BTC")["cached"], 0)
                self.assertIn("begränsar", syncstate.view(db, "BTC")["message"])
                if expire:
                    db.execute("UPDATE sync_cache SET saved=0")
            calls = self.run_node(self.node)
            self.assertEqual(sum(u.endswith("/txs/chain") for u, b in calls), 2 if expire else 1)
            with closing(web.connect()) as db:
                self.assertEqual(syncstate.view(db, "BTC")["cached"], 0)
                self.assertEqual(db.execute("SELECT count(*) FROM inbox").fetchone()[0], 1)

    def test_lost_confirmation_and_return(self):
        self.setup_wallets()
        self.run_node(self.node)
        self.post("Köp", "1", "100")
        with closing(web.connect()) as db, db:
            db.execute("UPDATE inbox SET event=1")
        with patch.object(chains, "recheck", return_value={"move"}):
            self.run_node(self.node)
        with closing(web.connect()) as db:
            self.assertEqual(tuple(db.execute("SELECT stale,event FROM inbox").fetchone()), (1, 1))
            self.assertTrue(watch.view(db, "BTC")["items"][0]["lost"])
            self.assertEqual(db.execute("SELECT cancelled FROM events").fetchone()[0], 0)
        self.run_node(self.node)
        with closing(web.connect()) as db:
            self.assertEqual(tuple(db.execute("SELECT stale,event FROM inbox").fetchone()), (0, 1))

    def test_empty_xpub(self):
        spec = "84:" + ZPUB84
        with closing(web.connect()) as db:
            watch.configure(db, "BTC", spec, {spec: "Account"})
        with patch.dict(os.environ, {"BTC_GAP": "2"}):
            calls = self.run_node(
                lambda u, b: dict(chain_stats=dict(tx_count=0), mempool_stats=dict(tx_count=0))
            )
        self.assertEqual(len(calls), 4)
        self.assertFalse(any(ZPUB84 in u for u, b in calls))
        self.assertIn("Ingen aktivitet hittad", self.client.get("/planbocker", auth=self.auth).text)

    def test_reset_and_restore(self):
        self.setup_wallets()
        self.send("pause", OTHER)
        self.run_node(self.node)
        with closing(web.connect()) as db:
            copy = backups.create(db, web.DB)
            backups.reset(db, web.DB, False)
            self.assertEqual(syncstate.controls(db, "BTC"), {})
            backups.restore(db, web.DB, copy)
            self.assertTrue(syncstate.controls(db, "BTC")[wallets.field(OTHER)]["paused"])
            for table in syncstate.TEMP:
                self.assertFalse(db.execute(f"SELECT 1 FROM {table}").fetchone())

    def test_failed_sol(self):
        with closing(web.connect()) as db:
            watch.configure(db, "SOL", A, {A: "Demo"})

        def node(url, body):
            method = body["method"]
            if method == "getSignaturesForAddress":
                opt = body["params"][1]
                return dict(
                    result=[] if "before" in opt else [dict(signature="bad", confirmationStatus="finalized")]
                )
            if method == "getBalance":
                return dict(result=dict(value=5000))
            return dict(result=stx([10000, 0], [5000, 0], 5000, [A, X], err={"InstructionError": []}))

        self.run_node(node)
        self.run_node(node)
        with closing(web.connect()) as db:
            self.assertEqual(tuple(db.execute("SELECT kind,atoms FROM inbox").fetchone()), ("fee", -5000))
            self.assertTrue(watch.view(db, "SOL")["items"][0]["unsuccessful"])
        self.assertIn("Misslyckad SOL", self.client.get("/?asset=SOL&scope=all", auth=self.auth).text)

    def test_paused_xpub_new_address_and_no_previous_scan(self):
        spec = "84:" + ZPUB84
        with closing(web.connect()) as db:
            watch.configure(db, "BTC", spec, {spec: "Savings"})
        self.send("pause", spec)
        self.send("add", name="Active", addresses=BTC)
        destination = FIRST[84][0]

        def route(url, body):
            if url.endswith("/txs/chain"):
                return [btx("move", [(BTC, 50000)], [(destination, 49500)], 500)]
            return self.node(url, body)

        calls = self.run_node(route)
        self.assertTrue(calls)
        self.assertFalse(any(destination in u or ZPUB84 in u for u, b in calls))
        with closing(web.connect()) as db:
            self.assertEqual(tuple(db.execute("SELECT kind,atoms FROM inbox").fetchone()), ("transfer", -500))

    def test_remember_pause_on_add_edit_and_restore(self):
        self.setup_wallets()
        with closing(web.connect()) as db:
            copy = backups.create(db, web.DB)
        self.send("pause", BTC)
        with closing(web.connect()) as db:
            backups.restore(db, web.DB, copy)
            self.assertTrue(syncstate.controls(db, "BTC")[wallets.field(BTC)]["paused"])
        added = FIRST[84][0]
        self.send("add", name="One", addresses=added)
        self.send("edit", BTC, name="Renamed", addresses=FIRST[49][0])
        with closing(web.connect()) as db:
            state = syncstate.controls(db, "BTC")
            for key in (added, FIRST[49][0]):
                self.assertTrue(state[wallets.field(key)]["paused"])

    def test_recheck_active_while_other_paused(self):
        self.setup_wallets()
        self.run_node(self.node)
        self.send("pause", OTHER)
        with patch.object(chains, "recheck", return_value={"move"}) as recheck:
            self.run_node(self.node)
        recheck.assert_called_once_with("BTC", ["move"])
        with closing(web.connect()) as db:
            self.assertTrue(db.execute("SELECT stale FROM inbox").fetchone()[0])
        self.run_node(lambda u, b: chains.ChainError("unavailable"))
        with closing(web.connect()) as db:
            self.assertTrue(db.execute("SELECT failed FROM watches").fetchone()[0])

    def test_old_solana_history_not_marked_missing(self):
        with patch.object(chains, "recheck", return_value={"bad"}) as recheck:
            self.test_failed_sol()
        recheck.assert_not_called()
        with closing(web.connect()) as db:
            self.assertFalse(db.execute("SELECT stale FROM inbox").fetchone()[0])

    def test_pause_while_discovering(self):
        spec = "84:" + ZPUB84
        with closing(web.connect()) as db:
            watch.configure(db, "BTC", spec, {spec: "Test"})

        def pause(url, body):
            self.send("pause", spec)
            return dict(chain_stats=dict(tx_count=0), mempool_stats=dict(tx_count=0))

        self.assertEqual(len(self.run_node(pause)), 1)
        with closing(web.connect()) as db:
            self.assertFalse(db.execute("SELECT failed FROM watches").fetchone()[0])
            self.assertIn("paus", syncstate.view(db, "BTC")["message"])

    def test_partial_balance_snapshot(self):
        self.setup_wallets()
        self.run_node(self.node)
        self.send("pause", OTHER)

        def snapshot():
            with closing(web.connect()) as db:
                return tuple(
                    db.execute("SELECT atoms,observed FROM wallets WHERE spec=?", (OTHER,)).fetchone()
                )

        before = snapshot()
        self.assertIsNotNone(before[0])
        self.run_node(self.node)
        self.assertEqual(snapshot(), before)

    def test_partial_after_restore_preserves_high_index_own_transfer(self):
        from app import discovery

        spec = "84:" + ZPUB84
        purpose, key = discovery._parse(spec)
        dest = discovery._address(purpose, key.child(0), 25)
        with closing(web.connect()) as db, db:
            watch.configure(db, "BTC", BTC + " " + spec, {spec: "Savings", BTC: "Active"})
            db.execute(
                """INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind,ignored)
                          VALUES('BTC','move',1700000000,-500,500,'transfer',2)"""
            )
        self.send("pause", spec)
        with closing(web.connect()) as db:
            backups.restore(db, web.DB, backups.create(db, web.DB))

        def node(url, body):
            if url.endswith("/txs/chain"):
                return [btx("move", [(BTC, 50000)], [(dest, 49500)], 500)]
            return self.node(url, body)

        self.run_node(node)
        with closing(web.connect()) as db:
            self.assertEqual(
                tuple(db.execute("SELECT kind,atoms,ignored FROM inbox").fetchone()), ("transfer", -500, 2)
            )
            self.assertIn("full BTC-synk", syncstate.view(db, "BTC")["message"])

    def test_preserve_paused_history_on_address_addition(self):
        self.setup_wallets()

        def node(url, body):
            if url.endswith("/txs/chain"):
                return [btx("move", [(EXT, 50000)], [(OTHER, 49500)], 500)] if OTHER in url else []
            return self.node(url, body)

        self.run_node(node)
        self.send("pause", OTHER)
        self.send("add", name="Third", addresses=FIRST[84][0])
        self.run_node(node)
        with closing(web.connect()) as db:
            self.assertEqual(db.execute("SELECT stale FROM inbox").fetchone()[0], 0)
            self.assertEqual(
                db.execute("SELECT delta FROM wallet_moves WHERE txid='move'").fetchone()[0], 49500
            )
