from contextlib import closing
from decimal import Decimal
from unittest import TestCase

from app import backups, watch, web
from tests import test_watch
from tests.test_watch import TX


class OwnTransfer(TestCase):
    setUp = test_watch.WatchTest.setUp
    post = test_watch.WatchTest.post
    sync = test_watch.WatchTest.sync

    def snapshot(self, tx):
        return web.transfer_snapshot(dict(tx, asset="BTC"))

    def confirm(self, tx):
        return self.post(inbox="1", txid=tx["txid"], own_transfer="1", snapshot=self.snapshot(tx))

    def fund(self):
        self.assertEqual(self.post(kind="Köp", units="1", currency="SEK",
                                   original="10000", stamp="2024-01-03T10:00").status_code, 303)

    def test_two_transfers_one_pending_and_reopen(self):
        self.fund()
        other = dict(TX, txid="a"*64)
        remaining = dict(TX, txid="b"*64)
        self.sync(TX, other, remaining)
        with closing(web.connect()) as db:
            before = web.report(web.rows(db, "BTC"), 2024)
        for tx in (TX, other):
            self.assertEqual(self.confirm(tx).status_code, 303)
        self.sync(TX, other, remaining)
        with closing(web.connect()) as db:
            view = watch.view(db, "BTC")
            self.assertEqual(view["count"], 1)
            self.assertEqual(sum(r["own"] for r in view["items"]), 2)
            self.assertEqual(web.report(web.rows(db, "BTC"), 2024), before)
            copy = backups.create(db, web.DB)
        self.assertEqual(self.post(inbox="1", ignore=TX["txid"]).status_code, 303)
        with closing(web.connect()) as db:
            self.assertEqual(watch.view(db, "BTC")["count"], 2)
            backups.restore(db, web.DB, copy)
            self.assertEqual(watch.view(db, "BTC")["count"], 1)

    def test_transfer_even_with_existing_purchase_candidate(self):
        self.post(kind="Köp", units="0.1", currency="SEK", original="320", stamp="2024-06-07T12:00")
        self.sync(TX)
        self.assertEqual(self.confirm(TX).status_code, 303)
        with closing(web.connect()) as db:
            self.assertEqual(len(web.rows(db, "BTC")), 1)
            self.assertFalse(watch.view(db, "BTC")["items"][0]["event"])
        self.assertEqual(self.confirm(TX).status_code, 200)

    def test_reject_changed_row(self):
        self.sync(TX)
        latest = dict(TX, atoms=TX["atoms"]+1)
        self.sync(latest)
        self.assertEqual(self.confirm(TX).status_code, 200)
        self.assertEqual(self.confirm(latest).status_code, 303)
        self.sync(TX)
        with closing(web.connect()) as db:
            self.assertEqual(watch.view(db, "BTC")["count"], 1)

    def test_only_fee_is_disposed(self):
        self.fund()
        tx = dict(TX, kind="out", atoms=-10100000, fee=100000)
        self.sync(tx)
        self.assertEqual(self.confirm(tx).status_code, 200)
        fields = dict(txid=tx["txid"], kind="Egen flytt", currency="SEK", snapshot=self.snapshot(tx))
        self.assertEqual(self.post(**fields).status_code, 200)
        self.assertEqual(self.post(**fields, fee_value="15").status_code, 303)
        with closing(web.connect()) as db:
            report = web.report(web.rows(db, "BTC"), 2024)
            self.assertEqual(report["qty"], Decimal(".999"))
            self.assertEqual(report["cost"], 9990)
            self.assertEqual(report["fees"], Decimal(".001"))
            self.assertEqual(report["sold"], 0)
            self.assertEqual(report["price"], 15)
            self.assertEqual(report["basis"], 10)
            self.assertEqual(report["result"], 5)
            self.assertEqual(report["entries"][0]["atoms"], 0)
            self.assertTrue(watch.view(db,"BTC")["items"][0]["own"])
        second = dict(tx, txid="c"*64)
        self.sync(second)
        fields.update(txid=second["txid"], snapshot=self.snapshot(second))
        self.assertIn("Samma avgiftsantal", self.post(**fields, fee_value="15").text)
        self.assertEqual(self.post(**fields, fee_value="15", distinct_fee="1").status_code, 303)
