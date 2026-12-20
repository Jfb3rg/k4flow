from contextlib import closing
from unittest import TestCase

from app import imports, readers, web
from tests import test_watch
from tests.test_readers import EXODUS, HEX_A, HEX_B, exodus
from tests.test_watch import TX


class Matching(TestCase):
    setUp = test_watch.WatchTest.setUp
    post = test_watch.WatchTest.post
    sync = test_watch.WatchTest.sync

    def deposit(self, txid=HEX_A, note=""):
        line = exodus("2024-06-07T10:00:00Z", "deposit", inn="0.1", incur="BTC", intx=txid)
        return readers.parse((EXODUS+"\n"+line+note).encode(), "test.csv")[0]

    def test_equal_amount_distinct_ids_and_reimport(self):
        with closing(web.connect()) as db, db:
            for txid in (HEX_A, HEX_B):
                row = self.deposit(txid)
                self.assertEqual(imports.preview(db, [row], True)[0]["status"], "Ny")
                self.assertEqual(imports.preview(db, [row], True)[0]["status"], "Redan inläst")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM inbox").fetchone()[0], 2)

    def test_origin_does_not_change_fingerprint(self):
        row = self.deposit(note="Från Proton Wallet")
        with closing(web.connect()) as db, db:
            imports.preview(db, [row], True)
            self.assertEqual(imports.preview(db, [self.deposit()])[0]["status"], "Redan inläst")
            self.assertFalse(web.rows(db, "BTC"))
        page = self.client.get(self.url, auth=self.auth).text
        self.assertIn("Proton som avsändare", page)
        self.assertNotIn("origin", self.deposit(note="An arbitrary private note"))

    def test_fee_adjusted_suggestion_only_when_unique(self):
        with closing(web.connect()) as db, db:
            row = self.deposit(txid="")
            imports.preview(db, [dict(row, kind="Sälj", fee=100, timestamp=TX["timestamp"]-300)], True)
        self.sync(TX)
        self.assertIn("Samma belopp skickades", self.client.get(self.url, auth=self.auth).text)
        self.sync(TX, dict(TX, txid=HEX_B))
        self.assertNotIn("Samma belopp skickades", self.client.get(self.url, auth=self.auth).text)
        with closing(web.connect()) as db:
            self.assertFalse(web.rows(db, "BTC"))

    def test_ambiguous_sheet_does_not_take_first_match(self):
        self.sync(TX)
        with closing(web.connect()) as db, db:
            row = self.deposit(txid="")
            other = dict(row, timestamp=row["timestamp"] + 60)
            results = imports.preview(db, [row, other], True)
            self.assertEqual([r["status"] for r in results], ["Konflikt", "Konflikt"])
            self.assertFalse(db.execute("SELECT 1 FROM evidence").fetchone())

    def test_placeholder_and_real_are_ambiguous(self):
        with closing(web.connect()) as db, db:
            imports.preview(db, [self.deposit(txid="")], True)
            db.execute("INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind) VALUES('BTC',?,?,?,0,'in')",
                       (HEX_B, TX["timestamp"], TX["atoms"]))
            result = imports.preview(db, [self.deposit()], True)
            self.assertEqual(result[0]["status"], "Konflikt")
            self.assertEqual(db.execute("SELECT count(*) FROM inbox").fetchone()[0], 2)

    def test_placeholder_reserves_destination(self):
        with closing(web.connect()) as db, db:
            imports.preview(db, [self.deposit(txid="")], True)
            row = self.deposit()
            other = dict(row, ref="other", atoms=row["atoms"]+1)
            results = imports.preview(db, [row, other], True)
            self.assertEqual([r["status"] for r in results], ["Kopplas", "Konflikt"])
            self.assertEqual(db.execute("SELECT txid FROM inbox").fetchone()[0], HEX_A)

    def test_new_export_links_unique_history_without_rebooking(self):
        from app import legacy
        from tests.test_reconcile import history, BUY
        with closing(web.connect()) as db, db:
            legacy.apply(legacy.plan(db, history(BUY)), db, True)
            imports.preview(db, [self.deposit()], True)
            self.assertEqual(len(web.rows(db, "BTC")), 1)
            self.assertEqual(db.execute("SELECT event FROM inbox").fetchone()[0], web.rows(db, "BTC")[0]["id"])
