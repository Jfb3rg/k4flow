from contextlib import closing
from unittest import TestCase
from app import imports, manage, wallets, web, watch
from tests import test_journal
from tests.test_watch import BTC
from tests.test_discovery import FIRST, ZPUB84


class Wallets(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post

    def current(self, coin="BTC"):
        with closing(web.connect()) as db:
            return manage.current(db, coin)

    def send(self, action, target="", coin="BTC", **params):
        url = "/planbocker?asset=" + coin
        page = self.client.get(url, auth=self.auth)
        self.assertEqual(page.status_code, 200)
        with self.client.session_transaction() as session:
            token = session["token"]
        params.setdefault("revision", imports.digest(self.current(coin)))
        return self.client.post(url, auth=self.auth, data=dict(params, action=action,
                                token=token, target=wallets.field(target)))

    def test_edit_remove_keeps_journal(self):
        self.post("Köp","1","200")
        other = FIRST[44][0]
        self.assertEqual(self.send("add",name="A",addresses=BTC).status_code,303)
        self.send("add",name="B",addresses=other)
        self.send("edit",BTC,name="Ny",addresses=FIRST[49][0])
        self.assertEqual(self.current(),{FIRST[49][0]:"Ny",other:"B"})
        self.send("remove",other)
        self.assertIn(other, self.current())
        self.send("remove",other,confirm="yes")
        self.assertEqual(self.current(),{FIRST[49][0]:"Ny"})
        self.send("remove",FIRST[49][0],confirm="yes")
        self.assertFalse(self.current())
        with closing(web.connect()) as db:
            self.assertEqual(len(web.rows(db,"BTC")),1)

    def test_multiple_and_xpub_confirmation(self):
        self.send("add",name="A",addresses=BTC)
        page = self.send("add",name="A",addresses=ZPUB84)
        self.assertIn('action="/planbocker"',page.text)
        self.assertEqual(self.current(),{BTC:"A"})
        self.send("add",name="A",addresses=ZPUB84,confirm_keys="1",format_0="84")
        self.assertEqual(self.current(),{BTC:"A","84:"+ZPUB84:"A"})
        self.send("rename_group",BTC,name="B")
        self.assertEqual(set(self.current().values()),{"B"})
        self.send("remove_group",BTC,confirm="yes")
        self.assertFalse(self.current())

    def test_conflict_lock_and_stale(self):
        self.send("add",name="A",addresses=BTC)
        with watch.LOCK:
            self.assertIn("Synk pågår",self.send("remove",BTC,confirm="yes").text)
        self.assertIn("finns redan",self.send("add",name="B",addresses=BTC).text)
        self.assertIn("ändrats",self.send("edit",BTC,name="B",revision="old").text)
        self.assertEqual(self.current(),{BTC:"A"})

    def test_sol(self):
        address = "1"*32
        self.send("add",coin="SOL",name="Test",addresses=address)
        self.send("edit",address,coin="SOL",name="Ny")
        self.assertEqual(self.current("SOL"),{address:"Ny"})
        self.assertFalse(self.current())

    def test_rename_keeps_balance_and_unnamed_accounts(self):
        other = FIRST[44][0]
        self.send("add",name="A",addresses=BTC)
        with closing(web.connect()) as db, db:
            watch.configure(db, "BTC", BTC+" "+other)
            db.execute("UPDATE wallets SET atoms=222,observed=88")
        self.send("edit",BTC,name="Ny")
        self.assertEqual(self.current(),{BTC:"Ny",other:""})
        with closing(web.connect()) as db:
            self.assertEqual(tuple(db.execute("SELECT atoms,observed FROM wallets").fetchone()),(222,88))
