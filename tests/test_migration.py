from contextlib import closing
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from app import backups, imports, readers, wallets, web, watch
from tests import test_journal, test_watch
from tests.test_readers import krypto_sheet, xlsx
from tests.test_discovery import FIRST


def month_book():
    return xlsx(lambda book: krypto_sheet(book, "BTC", [
        dict(A="2024-03", C="Köp", E=.1, F=4000),
        dict(A="2024-05-01", C="Köp", E=.2, F=8000),
    ]))


def legacy_book(both=False):
    def build(book):
        ws = book.create_sheet("2024")
        for col, title in enumerate(readers.YEAR_HEAD + ["Avgift SEK"], 1):
            ws.cell(4, col, title)
        for row, values in enumerate([
            ("2024-03-08", "Exodus", "Köp", .1, .02 if both else 0, 4000, 0, 0),
            ("2024-04-04", "Exodus", "Betalning", 0, .01, 0, 500, 0)
        ], 6):
            for col, value in enumerate(values, 1):
                ws.cell(row, col, value)
    return xlsx(build)


class Migration(TestCase):
    setUp = test_journal.Journal.setUp

    def send(self, path, **values):
        self.client.get("/", auth=self.auth)
        with self.client.session_transaction() as state:
            values["token"] = state["token"]
        return self.client.post(path, auth=self.auth, data=values)

    def upload(self, data, batch=False):
        result = self.send("/import", file=(BytesIO(data), "syntetisk.xlsx"))
        self.assertIn("Bekräfta import", result.text)
        with self.client.session_transaction() as state:
            key = state["preview"]
        response = self.send("/import", apply=key, batch="on" if batch else "")
        self.assertEqual(response.status_code, 303, response.text[:300])
        return result.text

    def test_partial_month_roundtrip(self):
        page = self.upload(month_book(), True)
        self.assertIn("2024-03 · Dag saknas", page)
        self.assertNotIn("2024-03-01", page)
        with closing(web.connect()) as db:
            self.assertEqual(len(web.rows(db, "BTC")), 1)
            item, = imports.incomplete(db, "BTC")
            self.assertIsNone(item["timestamp"])
            self.assertEqual(item["month"], "2024-03")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM inbox").fetchone()[0], 1)
        self.assertIn("Redan inläst", self.upload(month_book()))
        self.assertEqual(self.send("/", inbox="1", resolve=item["id"], day="2024-04-01").status_code, 200)
        with closing(web.connect()) as db:
            self.assertEqual(len(imports.incomplete(db, "BTC")), 1)
        self.assertEqual(self.send("/", inbox="1", resolve=item["id"], day="2024-03-18").status_code, 303)
        with closing(web.connect()) as db:
            self.assertFalse(imports.incomplete(db, "BTC"))
            self.assertEqual(len(web.rows(db, "BTC")), 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM inbox").fetchone()[0], 2)

    def test_matching_chain_and_restore(self):
        self.upload(month_book())
        with closing(web.connect()) as db:
            with db:
                db.execute("INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind) VALUES('BTC',?,?,10000000,0,'in')",
                           ('a'*64, readers.when("2024-03-21")))
            item, = imports.incomplete(db, "BTC")
            self.assertIn("2024-03-21", item["hits"][0]["when"])
            backup = backups.create(db, web.DB)
            self.assertEqual(self.send("/", inbox="1", resolve=item["id"], hit="a"*64).status_code,303)
            self.assertFalse(imports.incomplete(db, "BTC"))
            self.assertEqual(db.execute("SELECT original FROM evidence WHERE txid=?",("a"*64,)).fetchone()[0], "4000")
            backups.restore(db, web.DB, backup)
            self.assertEqual(len(imports.incomplete(db, "BTC")), 1)

    def test_legacy_zero(self):
        self.upload(legacy_book(), True)
        with closing(web.connect()) as db:
            self.assertFalse(imports.incomplete(db, "BTC"))
            self.assertEqual([x["atoms"] for x in web.rows(db, "BTC")], [10000000,1000000])

    def test_both_positive(self):
        self.upload(legacy_book(True))
        with closing(web.connect()) as db:
            item, = imports.incomplete(db, "BTC")
            self.assertEqual(item["both"], [10000000,2000000])
            self.assertEqual(self.send("/", inbox="1", resolve=item["id"]).status_code, 200)
            self.assertEqual(len(imports.incomplete(db, "BTC")), 1)
            self.assertEqual(self.send("/", inbox="1", resolve=item["id"],accept_side="on").status_code,303)

    def test_wallet_groups(self):
        addresses = [test_watch.BTC, FIRST[44][0], FIRST[84][0]]
        self.send("/", inbox="1", save_addresses="1", addresses=" ".join(addresses))
        labels = {wallets.field(s): n for s,n in zip(addresses, ["Exodus","Exodus","Ledger"])}
        self.assertEqual(self.send("/", inbox="1", save_wallets="1", **labels).status_code,303)
        with patch("app.chains.btc", return_value=[]), patch("app.chains._fetch", return_value={
            "chain_stats": {"funded_txo_sum":200000000,"spent_txo_sum":100000000}}) as get:
            watch.sync(web.connect)
            self.assertEqual(get.call_count,3)
            self.assertNotIn("Exodus",str(get.call_args_list))
        with closing(web.connect()) as db:
            groups = wallets.groups(db,"BTC")
            self.assertEqual([g["balance"] for g in groups], [2,1])
            self.assertFalse(web.rows(db,"BTC"))
            self.assertIn("Exodus",self.client.get("/oversikt",auth=self.auth).text)
            snap = backups.create(db, web.DB)
            with db:
                db.execute("DELETE FROM wallets")
            backups.restore(db, web.DB, snap)
            self.assertEqual(len(wallets.groups(db,"BTC")),2)

    def test_sol(self):
        spec = "1"*32
        self.send("/?asset=SOL",inbox="1",save_addresses="1",addresses=spec)
        self.send("/?asset=SOL",inbox="1",save_wallets="1",**{wallets.field(spec):"Sol"})
        with patch("app.chains.sol",return_value=[]),patch("app.chains._rpc",return_value={"value":3000000000}):
            watch.sync(web.connect)
        with closing(web.connect()) as db:
            self.assertEqual(wallets.groups(db,"SOL")[0]["balance"],3)

    def test_account_overlap(self):
        from tests.test_discovery import ZPUB84
        spec = "84:" + ZPUB84
        addr = FIRST[84][0]
        with closing(web.connect()) as db:
            watch.configure(db, "BTC", spec + " " + addr)
            def set_names(name):
                with db:
                    wallets.save(db, "BTC", {wallets.field(spec): "Exodus", wallets.field(addr): name})
                def discover(specs, base, gap, stats):
                    stats[addr] = dict(funded_txo_sum=12000000, spent_txo_sum=2000000)
                    return {addr}
                with patch("app.discovery.discover", side_effect=discover), patch("app.chains.btc", return_value=[]):
                    watch.sync(web.connect)
                return wallets.groups(db, "BTC")
            self.assertEqual(str(set_names("Exodus")[0]["balance"]), "0.10000000")
            self.assertEqual([x["balance"] for x in set_names("Ledger")], [None, None])

    def test_import_both_books_same_month(self):
        self.upload(month_book())
        self.upload(legacy_book())
        with closing(web.connect()) as db:
            item, = imports.incomplete(db, "BTC")
            self.assertIn("2024-03-08", item["related"][0])
            self.assertIsNone(item["timestamp"])
            self.assertFalse(web.rows(db, "BTC"))

    def test_fractional_satoshi(self):
        data = xlsx(lambda book: krypto_sheet(book, "BTC", [
            dict(A="2024-01-05", C="Köp", E="0,012345678", F=100),
            dict(A="2024-01-10", C="Köp", E=0.2, F=200),
        ]))
        page = self.upload(data, batch=True)
        self.assertIn("0,012345678", page)
        with closing(web.connect()) as db:
            item, = imports.incomplete(db, "BTC")
            self.assertIsNone(item["atoms"])
            self.assertEqual(len(web.rows(db, "BTC")), 1)
            self.assertIn("Redan inläst", self.upload(data))
            for invalid in ("", "0", "0,012345678", "-0,1"):
                response = self.send("/", inbox="1", resolve=item["id"], correct_atoms=invalid)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(imports.incomplete(db, "BTC")), 1)
            response = self.send("/", inbox="1", resolve=item["id"], correct_atoms="0,01234567")
            self.assertEqual(response.status_code, 303)
            self.assertFalse(imports.incomplete(db, "BTC"))
            self.assertEqual(db.execute("SELECT atoms FROM inbox WHERE event IS NULL").fetchone()[0], 1234567)
            self.assertEqual(len(web.rows(db, "BTC")), 1)

    def test_month_and_fractional_fee(self):
        data = xlsx(lambda book: krypto_sheet(book, "BTC", [
            dict(A="2024-04", C="Sälj", G=0.123456789, H=0.000000019, I=300),
        ]))
        self.assertIn("0,000000019", self.upload(data))
        with closing(web.connect()) as db:
            item, = imports.incomplete(db, "BTC")
            self.assertIsNone(item["fee"])
            self.assertEqual(self.send("/",inbox="1",resolve=item["id"],
                                       correct_atoms="0.12345678",correct_fee="0.00000002").status_code,303)
            corrected, = imports.incomplete(db,"BTC")
            self.assertIsNone(corrected["timestamp"])
            self.assertEqual(corrected["fee"],2)
            self.assertFalse(db.execute("SELECT 1 FROM inbox").fetchone())
            self.assertEqual(self.send("/",inbox="1",resolve=item["id"],day="2024-04-04").status_code,303)
            self.assertEqual(db.execute("SELECT atoms FROM inbox").fetchone()[0],-12345680)

    def test_precision_in_regular_workbook(self):
        def build(book):
            ws = book.create_sheet("BTC")
            ws.append(["Datum","Typ","Antal BTC","Belopp SEK"])
            ws.append(["2024-01-03","Köp",0.000000009,200])
        self.assertIn("Fler än 8 decimaler", self.upload(xlsx(build)))
