from contextlib import closing
import re
from unittest import TestCase
from app import web, matching
from tests import test_journal


class Matches(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post

    def seed(self, qty=1, price="250", asset="BTC", delay=60, tx="fil-buy"):
        self.assertEqual(self.post("Köp",str(qty),"250",asset=asset).status_code,303)
        with closing(web.connect()) as db, db:
            t, atoms = db.execute("SELECT unixepoch(instant),atoms FROM events ORDER BY id DESC").fetchone()
            db.execute("INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind) VALUES(?,?,?,?,0,'in')",
                       (asset,tx,t+delay,atoms))
            db.execute("INSERT INTO evidence VALUES(?,?, 'Revolut',?,'SEK',?)",(asset,tx,price,t))

    def view(self, asset="BTC"):
        page = self.client.get('/matchning?asset='+asset,auth=self.auth)
        self.assertEqual(page.status_code,200)
        with self.client.session_transaction() as s:
            self.token = s["token"]
        return re.findall('name="pair" value="([^"]+)"',page.text)

    def send(self, keys):
        return self.client.post('/matchning',auth=self.auth,data=dict(token=self.token,pair=keys))

    def test_batch_idempotent(self):
        self.seed(delay=259200)
        self.seed(2,tx="fil-two")
        keys = self.view()
        self.assertEqual(len(keys),2)
        self.assertEqual(self.send(keys).status_code,303)
        self.assertFalse(self.view())
        with closing(web.connect()) as db:
            self.assertEqual(db.execute("SELECT count(event) FROM inbox").fetchone()[0],2)
            self.assertEqual([r["sek"] for r in web.rows(db,"BTC")],["250.00","250.00"])

    def test_changed_evidence_rolls_back_whole_batch(self):
        self.seed()
        self.seed(2,tx="fil-two")
        keys = self.view()
        with closing(web.connect()) as db, db:
            db.execute("UPDATE evidence SET original='210' WHERE txid='fil-two'")
        self.assertIn("Inget sparades",self.send(keys).text)
        with closing(web.connect()) as db:
            self.assertEqual(db.execute("SELECT count(event) FROM inbox").fetchone()[0],0)
        self.assertEqual(len(self.view()),1)

    def test_ambiguous_neither_direction(self):
        self.seed()
        with closing(web.connect()) as db, db:
            db.execute("""INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind)
                          SELECT asset,'fil-dub',timestamp,atoms,fee,kind FROM inbox""")
        self.assertFalse(self.view())
        with closing(web.connect()) as db, db:
            db.execute("DELETE FROM inbox WHERE txid='fil-dub'")
        self.post("Köp","1","250")
        self.assertFalse(self.view())
        with closing(web.connect()) as db:
            self.assertEqual(len(matching.scan(db,"BTC")["duplicates"]),1)

    def test_transfer_not_new_purchase(self):
        self.seed(price=None)
        with closing(web.connect()) as db, db:
            db.execute("""INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind)
                          SELECT asset,'fil-send',timestamp-5,-atoms-20,20,'out' FROM inbox""")
        self.assertFalse(self.view())
        self.assertIn("Möjlig egen flytt",self.client.get('/matchning',auth=self.auth).text)

    def test_sol_and_bad_selection(self):
        self.seed(asset="SOL")
        keys = self.view("SOL")
        self.assertEqual(len(keys),1)
        self.assertIn("Inget sparades", self.send(keys).text)
        self.assertFalse(self.view())

    def test_no_batch_for_missing_price_fee_mismatch_or_old(self):
        self.seed(price=None)
        self.seed(2,tx="fil-fee")
        self.seed(3,tx="fil-old",delay=259201)
        with closing(web.connect()) as db, db:
            db.execute("UPDATE inbox SET fee=1 WHERE txid='fil-fee'")
        self.assertFalse(self.view())

    def test_excel_purchase_document_and_exodus_receipt(self):
        from app import documents, imports, legacy, readers
        from tests.test_documents import TEXT
        from tests.test_readers import krypto_sheet, xlsx, EXODUS, HEX_A, exodus
        book = xlsx(lambda b: krypto_sheet(b, "BTC", [
            dict(A="2024-03-01", C="Köp", E=.02, F=200)]))
        form = dict(reviewed="yes", provider="Revolut", count="2")
        for n, row in enumerate(documents.suggestions(TEXT)):
            form.update({f"{k}_{n}":v for k,v in row.items()})
        deposit = exodus("2024-03-02T07:10:00Z","deposit",inn="0.01",incur="BTC",intx=HEX_A)
        with closing(web.connect()) as db, db:
            legacy.apply(legacy.plan(db, readers.parse(book,"history.xlsx")),db,False)
            imports.preview(db, documents.confirmed(form), True)
            imports.preview(db, readers.parse((EXODUS+"\n"+deposit).encode(),"exodus.csv"), True)
            result = matching.scan(db,"BTC")
            self.assertEqual(len(result["ready"]),1,result)
            self.assertEqual([why for _,why in result["review"]],["Möjlig egen flytt"]*2)
        keys = self.view()
        self.assertEqual(self.send(keys).status_code,303)
        with closing(web.connect()) as db:
            self.assertEqual(len(web.rows(db,"BTC")),1)
            self.assertEqual(db.execute("SELECT COUNT(event) FROM inbox").fetchone()[0],1)

    def test_journal_has_candidates_on_opposite_sides(self):
        self.seed(delay=2*86400)
        with closing(web.connect()) as db, db:
            db.execute("""INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind)
                          SELECT asset,'fil-second',timestamp-345600,atoms,fee,kind FROM inbox""")
            db.execute("""INSERT INTO evidence SELECT asset,'fil-second',source,original,currency,
                          timestamp FROM evidence""")
        self.assertFalse(self.view())

    def test_distinct_chain_references_are_not_duplicates(self):
        self.seed()
        self.seed(tx="fil-other")
        with closing(web.connect()) as db, db:
            db.execute("""UPDATE events SET legacy=json_object('txid',printf('%064d',id))""")
            self.assertFalse(matching.scan(db,"BTC")["duplicates"])

    def test_sol_post_and_storage_error(self):
        import sqlite3
        from unittest.mock import patch
        self.seed(asset="SOL")
        keys = self.view("SOL")
        url = "/matchning?asset=SOL"
        data = dict(token=self.token,pair=keys)
        with patch.object(matching,"apply",side_effect=sqlite3.OperationalError()):
            page = self.client.post(url,auth=self.auth,data=data)
            self.assertEqual(page.status_code,409)
            self.assertIn("Inget sparades",page.text)
        self.assertEqual(self.client.post(url,auth=self.auth,data=data).status_code,303)
        self.assertFalse(self.view("SOL"))
