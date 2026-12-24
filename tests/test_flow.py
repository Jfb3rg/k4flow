from contextlib import closing
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from app import web, watch
from tests import test_watch


class Flow(TestCase):
    setUp = test_watch.WatchTest.setUp
    post = test_watch.WatchTest.post
    sync = test_watch.WatchTest.sync

    @patch.dict("app.rates.CACHE", clear=True)
    def test_preview(self):
        for currency in ("USD", "EUR"):
            url = f"/kurs?currency={currency}&day=2024-06-08"
            self.assertEqual(self.client.get(url).status_code, 401)
            data = BytesIO(b'[{"date":"2024-06-07","value":10.37576}]')
            with patch("app.rates.urlopen", return_value=data):
                self.assertEqual(self.client.get(url, auth=self.auth).json,
                                 dict(rate="10.37576", observed="2024-06-07"))
            with patch("app.rates.urlopen", side_effect=OSError):
                self.assertEqual(self.client.get(url, auth=self.auth).status_code, 200)
            with patch.dict("app.rates.CACHE", clear=True), patch("app.rates.urlopen", side_effect=OSError):
                self.assertEqual(self.client.get(url, auth=self.auth).status_code, 503)

    def test_bad_queries(self):
        with patch("app.rates.urlopen", side_effect=AssertionError):
            for args in ["USD&day=no", "EUR&day=2099-01-01", "BTC&day=2024-06-08"]:
                self.assertEqual(self.client.get("/kurs?currency="+args, auth=self.auth).status_code, 400)

    def test_zero_fee_transfer(self):
        tx = dict(test_watch.TX, kind="transfer", atoms=0)
        self.sync(tx)
        self.assertIn("Bekräfta flytt utan avgift", self.client.get(self.url, auth=self.auth).text)
        self.assertEqual(self.post(inbox="1", confirm_transfer=tx["txid"]).status_code, 303)
        self.assertEqual(self.post(inbox="1", confirm_transfer=tx["txid"]).status_code, 200)
        with closing(web.connect()) as db:
            self.assertEqual(watch.view(db, "BTC")["count"], 0)
            self.assertEqual(web.rows(db, "BTC"), [])
        self.sync(dict(tx, atoms=-200, fee=200))
        self.assertEqual(self.post(inbox="1", confirm_transfer=tx["txid"]).status_code, 200)
        with closing(web.connect()) as db:
            self.assertEqual(watch.view(db, "BTC")["count"], 1)

    def test_evidence_and_retry(self):
        tx = test_watch.TX
        self.sync(tx)
        page = self.client.get(self.url, auth=self.auth).text
        self.assertIn("Överföring från egen plånbok", page)
        self.assertNotIn("Inkommande · köp?", page)
        with closing(web.connect()) as db, db:
            db.execute("INSERT INTO evidence VALUES('BTC',?,'Ramp','100','EUR',?)",
                       (tx["txid"], tx["timestamp"] - 86400))
        page = self.client.get(self.url, auth=self.auth).text
        self.assertIn('data-day="2024-06-06"', page)
        self.assertIn("Köp · Ramp", page)
        with patch("app.web.quote", side_effect=ValueError("Kurs saknas")):
            reply = self.post(txid=tx["txid"], kind="Köp", original="125", currency="USD")
        self.assertIn('value="125"', reply.text.split("</details>\n</details>")[0])
        with closing(web.connect()) as db:
            self.assertFalse(web.rows(db, "BTC"))

    def test_overview_both_coins(self):
        for coin in ["BTC", "SOL"]:
            self.url = "/?year=2024&asset="+coin
            self.post(kind="Köp", units="1", original="500", currency="SEK", stamp="2024-01-01T10:00")
            self.post(kind="Sälj", units="1", original="620", currency="SEK", stamp="2024-03-01T10:00")
        self.assertIn("Resultat 240 kr", self.client.get(self.url, auth=self.auth).text)
