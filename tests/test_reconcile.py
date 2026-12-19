from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from app import backups, imports, legacy, readers, reconcile, watch, web
from tests import test_backups, test_watch
from tests.test_readers import krypto_sheet, xlsx
from tests.test_watch import TX


def history(*rows):
    return readers.parse(xlsx(lambda b: krypto_sheet(b, "BTC", list(rows))), "demo.xlsx")


BUY = dict(A="2024-06-07", C="Köp", E=.1, F=750)
SELL = dict(A="2024-06-07", C="Sälj", G=.05, H=.001, I=450)
OUT = dict(TX, txid="a"*64, kind="out", atoms=-5100000, fee=100000)


class Reconcile(TestCase):
    setUp = test_watch.WatchTest.setUp
    post = test_watch.WatchTest.post
    sync = test_watch.WatchTest.sync
    settings = test_backups.Backups.request_copy

    def book(self, *rows):
        with closing(web.connect()) as db, db:
            legacy.apply(legacy.plan(db, history(*rows)), db, True)

    def test_watch_first_and_rematch(self):
        self.sync(TX, OUT)
        self.book(BUY, SELL)
        with closing(web.connect()) as db:
            self.assertEqual(watch.view(db, "BTC")["count"], 0)
            with db:
                db.execute("UPDATE inbox SET event=NULL")
        self.assertEqual(self.settings(reconcile="1").status_code, 303)
        with closing(web.connect()) as db:
            items = watch.view(db, "BTC")["items"]
            self.assertEqual({i["booked_sek"] for i in items}, {"750", "450"})
            self.assertEqual(len(web.rows(db, "BTC")), 2)
            self.assertEqual(reconcile.link_history(db, "BTC"), 0)
        page = self.client.get(self.url, auth=self.auth).text
        self.assertIn("Krypto-K4 · Blad BTC, rad 6 · 450 kr", page)

    def test_history_first(self):
        self.book(BUY, SELL)
        self.sync(TX, OUT)
        with closing(web.connect()) as db:
            self.assertEqual(watch.view(db, "BTC")["count"], 0)
            self.assertEqual(len(web.rows(db, "BTC")), 2)
            trade = dict(history(BUY)[0], source="BTC-Declaration")
            self.assertEqual(imports.preview(db, [trade], True)[0]["status"], "Möjlig dubblett")
            self.assertEqual(len(watch.view(db, "BTC")["items"]), 2)

    def test_multiple_candidates_are_not_linked(self):
        self.sync(TX, dict(TX, txid="b"*64))
        self.book(BUY)
        with closing(web.connect()) as db:
            self.assertEqual(watch.view(db, "BTC")["count"], 2)

    def test_multiple_purchases_are_not_linked(self):
        self.book(BUY, BUY)
        self.sync(TX)
        with closing(web.connect()) as db:
            self.assertEqual(watch.view(db, "BTC")["count"], 1)
            self.assertEqual(len(web.candidates(db, "BTC", TX)), 2)

    def test_month_suggests_only(self):
        self.book(dict(BUY, A="2024-06"))
        self.sync(TX)
        with closing(web.connect()) as db:
            self.assertEqual(watch.view(db, "BTC")["count"], 1)
            self.assertTrue(web.candidates(db, "BTC", TX)[0]["month"])
        self.assertIn("Förslag 750 kr", self.client.get(self.url, auth=self.auth).text)

    def test_unbooked_month_evidence(self):
        self.sync(TX)
        with closing(web.connect()) as db, db:
            imports.preview(db, history(dict(BUY, A="2024-06")), True)
            item, = imports.incomplete(db, "BTC")
        self.assertIn("Använd 750 SEK", self.client.get(self.url, auth=self.auth).text)
        self.assertEqual(self.post(inbox="1", resolve=item["id"], hit=TX["txid"]).status_code, 303)
        with closing(web.connect()) as db:
            row, = watch.view(db, "BTC")["items"]
            self.assertEqual(row["imported"]["original"], "750")

    def test_reset_requires_confirmation_and_backup(self):
        self.book(BUY)
        self.sync(TX)
        self.assertEqual(self.settings(reset="1", scope="all", confirm="").status_code, 303)
        with patch.object(backups, "create", side_effect=OSError):
            failed = self.settings(reset="1", scope="all", confirm="RENSA")
            self.assertEqual(failed.status_code, 303)
            self.assertIn("Rensningen avbröts", self.client.get(failed.location, auth=self.auth).text)
        with closing(web.connect()) as db:
            self.assertEqual(len(web.rows(db, "BTC")), 1)
        self.assertEqual(self.settings(reset="1", scope="all", confirm="RENSA").status_code, 303)
        copy, = backups.listing(web.DB)
        self.assertEqual(copy["kind"], "skydd")
        with closing(web.connect()) as db:
            for table in backups.TABLES + backups.NEW_TABLES + ("previews",):
                self.assertFalse(db.execute(f"SELECT 1 FROM {table}").fetchall())
            backups.restore(db, web.DB, copy["name"])
            self.assertEqual(len(web.rows(db, "BTC")), 1)
            self.assertEqual(len(watch.view(db, "BTC")["items"]), 1)

    def test_keep_addresses_and_reimport(self):
        self.book(BUY)
        self.sync(TX)
        self.assertEqual(self.settings(reset="1", scope="history", confirm="RENSA").status_code, 303)
        with closing(web.connect()) as db:
            self.assertTrue(watch.view(db, "BTC")["addresses"])
            self.assertFalse(web.rows(db, "BTC"))
        self.book(BUY)
        self.sync(TX)
        with closing(web.connect()) as db:
            self.assertEqual(watch.view(db, "BTC")["count"], 0)

    def test_exact_evidence_is_not_added_twice(self):
        with closing(web.connect()) as db, db:
            buy, = history(BUY)
            imports.preview(db, [buy], True)
            other = dict(buy, source="BTC-Declaration")
            self.assertEqual(imports.preview(db, [other], True)[0]["status"], "Redan inläst")
            self.assertEqual(imports.preview(db, [dict(other, original="900")], True)[0]["status"], "Konflikt")
            self.assertEqual(db.execute("SELECT original FROM evidence").fetchall()[0][0], "750")
            self.assertEqual(len(watch.view(db, "BTC")["items"]), 1)

    def test_different_id_does_not_match(self):
        self.book(dict(BUY, P="a"*64))
        self.sync(TX)
        with closing(web.connect()) as db:
            self.assertEqual(watch.view(db, "BTC")["count"], 1)
            self.assertFalse(web.candidates(db, "BTC", TX))

    def test_busy_reset_redirects_to_safe_status(self):
        self.book(BUY)
        with backups.WORKER, patch.object(backups, "RESET_WAIT", 0):
            failed = self.settings(reset="1", scope="all", confirm="RENSA")
        self.assertEqual(failed.status_code, 303)
        page = self.client.get(failed.location, auth=self.auth)
        self.assertIn("Inget har rensats", page.text)
        self.assertFalse(backups.RESETTING.is_set())
        self.assertIn("Journalposter · 1", page.text)
        self.assertFalse(backups.listing(web.DB))
        self.settings(reset="1", scope="all", confirm="RENSA")
        for _ in range(2):
            page = self.client.get("/kopior", auth=self.auth)
            self.assertIn("Senaste genomförda rensning", page.text)
            self.assertIn("Journalposter · 0", page.text)
            self.assertEqual(len(backups.listing(web.DB)), 1)

    def test_reset_interrupts_running_worker_before_old_results_are_written(self):
        self.book(BUY)
        started = Event()
        paused = Event()

        def fetch(*args):
            started.set()
            if backups.RESETTING.wait(5):
                paused.set()
            return [TX]

        def run_worker():
            with backups.WORKER, patch("app.chains.btc", side_effect=fetch):
                watch.sync(web.connect)

        with ThreadPoolExecutor(1) as pool:
            worker = pool.submit(run_worker)
            self.assertTrue(started.wait(5))
            response = self.settings(reset="1", scope="all", confirm="RENSA")
            worker.result(timeout=5)
        self.assertTrue(paused.is_set())
        self.assertFalse(backups.RESETTING.is_set())
        page = self.client.get(response.location, auth=self.auth)
        self.assertIn("Journal och importer rensade", page.text)
        copy, = backups.listing(web.DB)
        with closing(web.connect()) as db:
            self.assertFalse(web.rows(db, "BTC"))
            self.assertFalse(watch.view(db, "BTC")["addresses"])
            backups.restore(db, web.DB, copy["name"])
            self.assertEqual(len(web.rows(db, "BTC")), 1)
            self.assertFalse(watch.view(db, "BTC")["items"])
            self.assertFalse(watch.view(db, "BTC")["failed"])
