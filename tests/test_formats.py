from contextlib import closing
from io import BytesIO
from unittest import TestCase

from openpyxl import Workbook

from app import columns, dropfolder, imports, legacy, readers, web, backups
from tests import test_journal
from tests.test_reconcile import history, BUY

HEAD = "Symbol,Type,Quantity,Price,Value,Fees,Date"
SAMPLE = (HEAD + '\nBTC,Buy,0.008,100000 SEK,800 SEK,10 SEK,"Apr 6, 2024, 5:01:00 AM"'
          '\nBTC,Send,0.007,100000 SEK,700 SEK,4 SEK,"Apr 6, 2024, 5:15:00 AM"').encode()


def xlsx(rows):
    book = Workbook()
    sheet = book.create_sheet("Affärer")
    for row in rows:
        sheet.append(row)
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()


class Formats(TestCase):
    def test_revolut_csv_and_transfer(self):
        trade, move = readers.parse(SAMPLE, "statement.csv")
        self.assertEqual((trade["source"], trade["original"], trade["fiat_charge"]), ("Revolut", "800", "10"))
        self.assertEqual(move["original"], "")
        self.assertEqual((move["kind"],move["direction"]), ("Okänd","out"))
        self.assertTrue(move["review"])
        self.assertEqual(move["fee"], 0)
        self.assertEqual(move["timestamp"], readers.when("2024-04-06T05:15"))

    def test_excel_and_currency(self):
        data = xlsx([["Transactions"], HEAD.split(","), ["SOL", "Sell", -1, 150, "€150.00", "€2", "2024-04-07"]])
        row, = readers.parse(data, "x.xlsx")
        self.assertEqual((row["asset"],row["currency"],row["original"]), ("SOL","EUR","150"))
        for bad in (b"ETH", b"XYZ"):
            with self.assertRaises(ValueError):
                readers.parse(SAMPLE.replace(b"BTC",bad),"test.csv")
        for bad in (b"10 USD",b"10 GBP"):
            with self.assertRaises(ValueError):
                readers.parse(SAMPLE.replace(b"10 SEK",bad),"test.csv")
        with self.assertRaises(ValueError):
            readers.parse(SAMPLE.replace(b"Buy",b"Swap"),"test.csv")

    def test_custom_map_and_provider(self):
        data = xlsx([["Rubriker"], ["Day", "Operation", "Units", "Cost"], ["2024-04-06", "Buy", 0.1, 500]])
        form = dict(provider="QuickBit", sheet="1", header="2", col_date="0", col_type="1",
                    col_qty="2", col_value="3", fixed_asset="BTC", fixed_currency="SEK")
        self.assertEqual(columns.describe(data,form)["sheets"][1], "Affärer")
        row, = columns.parse(data, form)
        self.assertEqual((row["source"],row["original"],row["atoms"]), ("QuickBit","500",10000000))
        self.assertTrue(row["review"])
        for bad in [dict(col_qty="0"),dict(col_date=""),dict(fixed_currency=""),dict(sheet="-1")]:
            with self.assertRaises(ValueError):
                columns.parse(data,dict(form,**bad))

    def test_proton_send(self):
        data = b"Day;Direction;Units;Network Fee BTC\n2024-01-03;Sent;0.2;0.0001"
        form = dict(provider="Proton Wallet",col_date="0",col_type="1",col_qty="2",col_fee="3",fixed_asset="BTC")
        row, = columns.parse(data,form)
        self.assertEqual((row["direction"],row["fee"],row["review"]), ("out",10000,True))
        with self.assertRaises(ValueError):
            columns.parse(data, dict(form,fixed_asset="SOL"))


class Integration(TestCase):
    setUp = test_journal.Journal.setUp

    def test_revolut_preview_apply_repeat(self):
        self.client.get("/",auth=self.auth)
        with self.client.session_transaction() as s:
            token = s["token"]
        def preview():
            return self.client.post("/import",auth=self.auth,data=dict(token=token,file=(BytesIO(SAMPLE),"r.csv")))
        self.assertIn("10 SEK", preview().text)
        with self.client.session_transaction() as s:
            key = s["preview"]
        response = self.client.post("/import",auth=self.auth,data=dict(token=token,apply=key,batch="1"))
        self.assertEqual(response.status_code,303)
        page = self.client.get("/",auth=self.auth)
        self.assertIn("Avgift enligt utdrag 10 SEK",page.text)
        with self.client.session_transaction() as s:
            token = s["token"]
        self.assertIn("Redan inläst",preview().text)
        with closing(web.connect()) as db:
            self.assertFalse(web.rows(db,"BTC"))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM inbox").fetchone()[0],2)

    def test_monthly_trade_not_booked_twice(self):
        with closing(web.connect()) as db, db:
            legacy.apply(legacy.plan(db, history(dict(BUY,A="2024-04",F=800))), db, True)
            trade, move = readers.parse(SAMPLE, "r.csv")
            results = imports.preview(db,[trade,move],True)
            self.assertEqual([x["status"] for x in results], ["Möjlig dubblett","Ny"])

    def test_reset_and_restore_disable_folder(self):
        with closing(web.connect()) as db:
            dropfolder.configure(db,web.DB,"local")
            name = backups.create(db,web.DB)
            backups.reset(db,web.DB,True)
            self.assertEqual(dropfolder.choice(db),"off")
            dropfolder.configure(db,web.DB,"local")
            backups.restore(db,web.DB,name)
            self.assertEqual(dropfolder.choice(db),"off")

    def test_manual_numeric_statement_and_status(self):
        data = (HEAD+'\nBTC,Buy,0.008,100000,800,10,2024-04-06').encode()
        with self.assertRaises(ValueError):
            readers.parse(data,"test.csv")
        form = dict(provider="Revolut",fixed_currency="SEK",col_asset="0",col_type="1",
                    col_qty="2",col_value="4",col_date="6")
        row, = columns.parse(data,form)
        self.assertEqual((row["original"],row["fiat_charge"]), ("800","10"))
        with self.assertRaises(ValueError):
            readers.parse(b"Date,Type,Amount BTC,Status\n2024-01-01,Buy,0.01,Pending","test.csv")
        with self.assertRaises(ValueError):
            readers.parse(SAMPLE.replace(b"800 SEK",b""),"test.csv")

    def test_transfer_check_by_identity(self):
        from app import balances
        from tests.test_readers import EXODUS, HEX_A, exodus
        data = (EXODUS+'\n'+exodus("2024-01-01T10:00:00Z","deposit",inn="0.05",incur="BTC",intx=HEX_A)).encode()
        rows = readers.parse(data,'history.csv')
        with closing(web.connect()) as db, db:
            self.assertEqual(balances.exodus_history(db,"BTC",rows)["missing"],1)
            imports.preview(db,rows,True)
            self.assertEqual(balances.exodus_history(db,"BTC",rows)["open"],1)
            db.execute("UPDATE inbox SET ignored=2")
            self.assertEqual(balances.exodus_history(db,"BTC",rows)["own"],1)
            db.execute("UPDATE inbox SET atoms=1")
            self.assertEqual(balances.exodus_history(db,"BTC",rows)["different"],1)

    def test_empty_and_oversize(self):
        from unittest.mock import patch
        with closing(web.connect()) as db:
            dropfolder.configure(db,web.DB,"local")
            folder = web.DB.parent / "import"
            (folder/"a.csv").write_bytes(b"")
            (folder/"b.csv").write_bytes(b"too big")
            with patch.object(readers,"MAX_BYTES",4):
                for _ in range(2):
                    dropfolder.scan(db,web.DB)
            self.assertEqual({r["status"] for r in dropfolder.view(db,web.DB)["recent"]},{"blank","size"})
