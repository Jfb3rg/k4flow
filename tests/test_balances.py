from contextlib import closing
from io import BytesIO
from unittest import TestCase

from app import web
from tests import test_watch
from tests.test_readers import EXODUS, HEX_A, HEX_B, exodus
from tests.test_watch import BTC


class Balances(TestCase):
    setUp = test_watch.WatchTest.setUp
    post = test_watch.WatchTest.post

    def check_file(self, *entries):
        self.client.get("/", auth=self.auth)
        with self.client.session_transaction() as session:
            token = session["token"]
        data = BytesIO("\n".join((EXODUS, *entries)).encode())
        return self.client.post("/import", auth=self.auth, data={
            "token": token, "check_balance": "1", "file": (data, "test.csv")}).text

    def test_file_no_import(self):
        deposit = exodus("2024-01-02T00:00:00Z", "deposit", inn="1", incur="BTC", intx=HEX_A)
        withdrawal = exodus("2024-01-03T00:00:00Z", "withdrawal", "-0.1", "BTC", "-0.00001", "BTC", HEX_B)
        page = self.check_file(withdrawal, deposit)
        self.assertIn("0,89999 BTC mer", page)
        self.assertNotIn("Bekräfta import", page)
        self.assertIn("dubbletter", self.check_file(deposit, deposit))
        self.assertIn("negativt", self.check_file(withdrawal))
        with closing(web.connect()) as db:
            for table in ("events", "inbox", "previews", "incomplete"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        self.post(kind="Köp", units="0.89999", original="300", currency="SEK", stamp="2024-01-01T10:00")
        self.assertIn("Saldona stämmer", self.check_file(deposit, withdrawal))

    def test_network_scope_and_age(self):
        def page(url="/"):
            return self.client.get(url, auth=self.auth).text
        self.assertIn("Namnge alla", page())
        with closing(web.connect()) as db, db:
            db.execute("UPDATE watches SET success=unixepoch()")
            db.execute("INSERT INTO wallets VALUES('BTC',?, 'Test', 1, unixepoch())", (BTC,))
            db.commit()
            self.assertIn("0,00000001 BTC mer", page())
            db.execute("UPDATE wallets SET atoms=0")
            db.commit()
            self.assertIn("Saldona stämmer", page("/oversikt"))
            self.assertNotIn("Saldona stämmer", page("/?year=2020"))
            db.execute("UPDATE wallets SET observed=1")
            db.commit()
            self.assertIn("Inväntar färska", page())
            db.execute("UPDATE watches SET failed=1")
            db.commit()
            self.assertNotIn("Saldona stämmer", page("/oversikt"))
