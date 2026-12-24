from contextlib import closing
from unittest import TestCase
from unittest.mock import patch

from app import alerts, chains, prices, review, watch, web, years
from tests import test_journal


class NetworkActivity(TestCase):
    setUp = test_journal.Journal.setUp

    def add(self, db, txid, asset="SOL"):
        db.execute("""INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind)
                      VALUES(?,?,1717754400,0,0,'unknown')""", (asset,txid))
        db.execute("INSERT INTO wallet_moves VALUES(?,?,'',0,0)",(asset,txid))

    def test_existing_without_reimport(self):
        with closing(web.connect()) as db, db:
            for n in range(3):
                self.add(db,str(n))
            db.commit()
        with closing(web.connect()) as db, patch("app.alerts.channels",return_value={"NTFY_URL":"dummy"}), \
                patch("app.alerts.deliver") as deliver, patch("app.prices.market") as market:
            self.assertFalse(review.groups(db,"SOL",2024))
            alerts.notify(db)
            prices.fill(db)
            deliver.assert_not_called()
            market.assert_not_called()
            self.assertEqual(db.execute("SELECT COUNT(*) FROM inbox WHERE ignored=0").fetchone()[0],3)
            self.assertFalse(web.rows(db,"SOL"))
            self.assertEqual(len(watch.view(db,"SOL")["network"]),3)
            self.add(db,"ordinary","BTC")
            alerts.notify(db)
            deliver.assert_called_once_with("NTFY_URL","dummy",1,False)
        page = self.client.get("/oversikt?year=2024",auth=self.auth).text
        self.assertIn("SOL · 0",page)
        self.assertNotIn("SOL · Oklar transaktionstyp",page)

    def test_never_hide_mixed_incomplete_or_conflicting(self):
        with closing(web.connect()) as db, db:
            for t in ("missing","changed","fee","typed","proof","conflict","stale","ignored"):
                self.add(db,t)
            db.execute("DELETE FROM wallet_moves WHERE txid='missing'")
            db.execute("INSERT INTO wallet_moves VALUES('SOL','changed','wallet',1717754400,50)")
            db.execute("UPDATE inbox SET fee=1 WHERE txid='fee'")
            db.execute("UPDATE inbox SET kind='transfer' WHERE txid='typed'")
            db.execute("INSERT INTO evidence VALUES('SOL','proof','CSV','1','SEK',1717754400)")
            db.execute("UPDATE inbox SET conflict=1 WHERE txid='conflict'")
            db.execute("UPDATE inbox SET stale=1 WHERE txid='stale'")
            db.execute("UPDATE inbox SET ignored=1 WHERE txid='ignored'")
            data = watch.view(db,"SOL")
            self.assertFalse(data["network"])
            self.assertEqual(len(data["items"]),8)
            self.assertEqual(data["count"],6)

    def test_year_mark_compatibility(self):
        with closing(web.connect()) as db, db:
            before = years.states(db,2025)[2025]["fingerprint"]
            self.add(db,"first")
            self.assertEqual(years.states(db,2025)[2025]["fingerprint"],before)
            db.execute("DELETE FROM wallet_moves")
            previous = years.states(db,2025)[2025]["fingerprint"]
            self.assertNotEqual(previous,before)
            db.execute("INSERT INTO year_marks VALUES(2025,?, '2025')",(previous,))
            db.execute("INSERT INTO wallet_moves VALUES('SOL','first','',0,0)")
            self.assertTrue(years.states(db,2025)[2025]["done"])
            db.execute("UPDATE inbox SET atoms=1")
            self.assertFalse(years.states(db,2025)[2025]["done"])

    def test_incomplete_rpc_does_not_certify_zero(self):
        with self.assertRaises(chains.ChainError):
            chains._sol_row("test",dict(meta=dict(preBalances=[1],postBalances=[]),
                transaction=dict(message=dict(accountKeys=["test"]))),{"test"})

    def test_restore_keeps_rows_but_requires_fresh_proof(self):
        from app import backups
        with closing(web.connect()) as db:
            with db:
                self.add(db,"old")
            snapshot = backups.create(db, web.DB)
            backups.restore(db, web.DB, snapshot)
            inbox = watch.view(db, "SOL")
            self.assertEqual(len(inbox["items"]),1)
            self.assertFalse(inbox["network"])
            with db:
                db.execute("INSERT INTO wallet_moves VALUES('SOL','old','',0,0)")
            self.assertEqual(len(watch.view(db,"SOL")["network"]),1)

    def test_unnamed_upgrade_fetches_only_uncertain_rows(self):
        from tests.test_sol_notice_sync import A, TXS
        with closing(web.connect()) as db, db:
            db.execute("INSERT INTO watches VALUES('SOL',?,1,0)",(A,))
            db.execute("""INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind)
                          VALUES('SOL','inc',1714564800,2000000,0,'in'),
                                ('SOL','tok1',1710072000,0,0,'unknown')""")
        requested = []
        def rpc(url, method, params):
            if method == "getSignaturesForAddress":
                return [] if "before" in params[1] else [dict(signature=s) for s in ("inc","tok1")]
            requested.append(params[0])
            return TXS[params[0]]
        with patch("app.chains._rpc",side_effect=rpc):
            watch.sync(web.connect)
            watch.sync(web.connect)
        self.assertEqual(requested,["tok1"])
        with closing(web.connect()) as db:
            data = watch.view(db,"SOL")
            self.assertEqual([r["txid"] for r in data["network"]],["tok1"])
            self.assertEqual(data["count"],1)
        self.assertIn("Övriga nätverkshändelser · 1",self.client.get("/kopior",auth=self.auth).text)
