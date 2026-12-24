from contextlib import closing
from decimal import Decimal as D
from unittest import TestCase
from unittest.mock import patch

from app import backups, diagnostics, wallets, watch, web
from tests import test_watch
from tests.test_watch import BTC
from tests.test_discovery import FIRST
from tests.test_chains import btx

SECOND = FIRST[44][0]


class History(TestCase):
    setUp = test_watch.WatchTest.setUp
    post = test_watch.WatchTest.post

    def seed(self, bad=False):
        with closing(web.connect()) as db:
            watch.configure(db, "BTC", BTC+" "+SECOND, {BTC:"Exodus",SECOND:"Reserv"})
        # 23:30 UTC on 31 Dec 2024 is 00:30 in Stockholm in 2025.
        txs = [btx("b"*64, [(BTC,100000000)], [(SECOND,99999000)],1000,t=1735687800),
               btx("a"*64, [("other",100000500)],[(BTC,100000000)],500,t=1717754400)]
        def fetch(url):
            if "/txs/" in url:
                return txs if url.endswith("/chain") else []
            value = (99999000 + int(bad)) if url.endswith(SECOND) else 0
            return {"chain_stats":dict(funded_txo_sum=value,spent_txo_sum=0)}
        with patch("app.chains._fetch",side_effect=fetch):
            watch.sync(web.connect)

    def page(self, year):
        response = self.client.get("/avstamning?asset=BTC&year="+str(year), auth=self.auth)
        self.assertEqual(response.status_code,200)
        return response.text

    def buy(self,kind="Köp"):
        self.assertEqual(self.post(kind=kind,stamp="2024-06-07T12:00",units="1",
                                   original="300",currency="SEK").status_code,303)

    def analyze(self, moves):
        with closing(web.connect()) as db:
            return diagnostics.analyze(db,"BTC",2025,web.rows(db,"BTC"),moves)

    def test_internal_transfer_and_stockholm_year(self):
        self.buy()
        self.seed()
        self.seed()
        with closing(web.connect()) as db:
            result = diagnostics.network(db,"BTC",2024,web.rows(db,"BTC"),600)
            self.assertEqual([g["total"] for g in result["groups"]],[1,0])
            self.assertEqual(result["diff"],0)
            result = diagnostics.network(db,"BTC",2025,web.rows(db,"BTC"),600)
            self.assertEqual([g["opening"] for g in result["groups"]],[1,0])
            self.assertEqual([g["total"] for g in result["groups"]],[0,D(".99999")])
            self.assertEqual(result["diff"],D("-.00001"))
            self.assertEqual(result["current"]["day"],"2025-01-01")
            self.assertEqual(len(result["current"]["observations"]),1)
        self.assertIn("avgiften saknas",self.page(2025))
        self.assertIn("Ingen skillnad",self.page(2024))

    def test_empty_year_carries_balances_but_hides_older_dates(self):
        self.buy()
        self.seed()
        page = self.page(2026)
        main, earlier = page.split('<details id="earlier">')
        self.assertIn("Ingående saldo · 2026", main)
        self.assertIn("Inga journalposter under 2026", main)
        self.assertIn("Inga rörelser i bevakade plånböcker under 2026", main)
        self.assertIn("fanns redan vid årets början", main)
        self.assertNotIn("2025-01-01", main)
        self.assertIn("2025-01-01", earlier)
        self.assertIn("year=2025&scope=all", earlier)
        with closing(web.connect()) as db:
            rows = web.rows(db, "BTC")
            old = diagnostics.network(db, "BTC", 2025, rows, 600)
            new = diagnostics.network(db, "BTC", 2026, rows, 600, year_view=True)
            self.assertEqual(old["total"], new["opening"])
            self.assertEqual(old["diff"], new["diff"])
            self.assertFalse(new["this_year"])
            self.assertEqual(web.report(rows, 2025)["qty"], web.report(rows, 2026)["opening"])

    def test_show_matched_events_and_exclude_other_years(self):
        self.buy()
        self.seed()
        page = self.page(2024)
        section = page.split('id="events"')[1].split('</section>')[0]
        self.assertIn("2024-06-07 12:00 · Köp", section)
        self.assertIn("2024-06-07 · +1 BTC", section)
        self.assertNotIn("2025-01-01", page)
        self.assertIn("Ingen skillnad", page)
        self.assertIn("Utgående saldo · 2024", page)
        next_page = self.page(2025)
        self.assertIn("2025-01-01 · -0,00001 BTC", next_page)
        self.assertNotIn("2024-06-07", next_page)
        self.assertNotIn('id="earlier"', next_page)

    def test_start_during_year_and_missing_sync(self):
        self.buy("Startsaldo")
        page = self.page(2024)
        self.assertIn("Saldot vid årets början är okänt", page)
        self.assertIn("2024-06-07 12:00 · Startsaldo", page)
        self.assertIn("Namnge alla", page)
        self.assertNotIn("Ingen skillnad", page)

    def test_journal_before_first_wallet_movement(self):
        self.buy()
        self.seed()
        with closing(web.connect()) as db, db:
            db.execute("UPDATE events SET stamp='2024-06-05 12:00'")
        self.assertIn("Enbart journalhistorik", self.page(2024))
        self.assertIn("Enbart journalhistorik", self.page(2025))

    def test_month_only_keeps_actual_wallet_dates(self):
        self.buy()
        self.seed()
        with closing(web.connect()) as db, db:
            db.execute("UPDATE events SET stamp='2024-06'")
        page = self.page(2024)
        self.assertIn("2024-06 · Köp", page)
        self.assertIn("2024-06-07 · +1 BTC", page)
        self.assertIn("Ingen skillnad", page)

    def test_failed_or_incomplete_sync(self):
        self.assertIn("Namnge alla",self.page(2024))
        self.seed(bad=True)
        self.assertIn("Historiken är inte avstämd",self.page(2024))
        with patch("app.chains._fetch",side_effect=ValueError()):
            watch.sync(web.connect)
        self.assertIn("Synken misslyckades",self.page(2024))

    def test_first_and_current(self):
        self.buy()
        data = self.analyze([("2024-06-06","t",D(1)),("2024-06-09","u",D(".00000001"))])
        self.assertEqual(data["first"]["day"],"2024-06-06")
        self.assertEqual(data["current"]["day"],"2024-06-09")
        self.assertIn("avrundning",str(data["current"]["hints"]))
        self.assertEqual(len(data["changes"]),3)

    def test_start_excludes_prior_history(self):
        self.buy("Startsaldo")
        data = self.analyze([("2023-01-01","t",D(1))])
        self.assertIsNone(data["first"])
        self.assertEqual(data["diff"],0)
        self.assertFalse(data["changes"])

    def test_equal_fees(self):
        self.buy()
        for hour in ("12","13"):
            self.post(kind="Avgift", stamp="2024-06-08T"+hour+":00", fee="0.01",
                      currency="SEK", fee_value="1", check_fee="yes")
        data = self.analyze([("2024-06-07","a",D(1)),("2024-06-08","b",D("-.01"))])
        self.assertIn("dubbel avgift",str(data["current"]["hints"]))

    def test_cache_cleared_on_restore_and_address_change(self):
        self.seed()
        with closing(web.connect()) as db:
            name = backups.create(db, web.DB)
            backups.restore(db,web.DB,name)
            self.assertFalse(db.execute("SELECT * FROM wallet_moves").fetchall())
        self.seed()
        with closing(web.connect()) as db:
            watch.configure(db,"BTC",BTC)
            self.assertFalse(db.execute("SELECT * FROM wallet_moves").fetchall())

    def test_month_only_and_ignored_later_journal(self):
        self.buy()
        with closing(web.connect()) as db, db:
            db.execute("UPDATE events SET stamp='2024-06'")
            statement = [dict(asset="BTC", timestamp=1717754400, atoms=50000000, fee=0,
                              txid="sample", kind="Köp")]
            result = diagnostics.statement(db,"BTC",statement,web.rows(db,"BTC"))
            self.assertIn("saknar dag",result["error"])
            statement[0]["timestamp"] = 1719741600
            result = diagnostics.statement(db,"BTC",statement,web.rows(db,"BTC"))
            self.assertEqual(result["first"]["day"],"2024-06")
            self.assertEqual(result["diff"], D("-.5"))

    def test_sol_reuse_and_own_transfer(self):
        from tests.test_chains import stx
        a, b = "1"*32, "11111111111111111111111111111112"
        with closing(web.connect()) as db:
            watch.configure(db, "BTC", "")
            watch.configure(db, "SOL", a+" "+b, {a:"A",b:"B"})
        calls = []
        def rpc(url, method, params):
            if method == "getBalance":
                return dict(value=400 if params[0] == a else 500)
            if method == "getSignaturesForAddress":
                return [] if "before" in params[1] else [dict(signature="transfer"),dict(signature="initial"),dict(signature="spam")]
            calls.append(params[0])
            if params[0] == "spam":
                return stx([2000,0],[1900,0],100,["other",a],t=1717754300)
            if params[0] == "initial":
                return stx([2000,0],[900,1000],100,["other",a],t=1717754400)
            return stx([1000,0],[400,500],100,[a,b],t=1735687800)
        with patch("app.chains._rpc",side_effect=rpc):
            watch.sync(web.connect)
            watch.sync(web.connect)
        self.assertEqual(len(calls),3)
        with closing(web.connect()) as db:
            first = diagnostics.network(db,"SOL",2024,[],600)
            second = diagnostics.network(db,"SOL",2025,[],600)
            self.assertEqual(first["total"],D(".000001"))
            self.assertEqual(second["total"],D(".0000009"))
            self.assertEqual([g["total"] for g in second["groups"]],[D(".0000004"),D(".0000005")])

    def test_file_fee_even_without_import(self):
        self.buy()
        self.post(kind="Sälj",stamp="2024-06-08T10:00",units="0.1",original="20",currency="SEK")
        self.post(kind="Köp",stamp="2024-06-10T10:00",units="1",original="30",currency="SEK")
        deposit = dict(asset="BTC",timestamp=1717754400,atoms=100000000,fee=0,txid="sample",kind="Köp")
        withdrawal = dict(deposit,timestamp=1717840800,atoms=10000000,fee=1000,txid="out",kind="Sälj")
        with closing(web.connect()) as db:
            data = diagnostics.statement(db,"BTC",[deposit,withdrawal],web.rows(db,"BTC"))
        self.assertEqual(data["journal"],D(".9"))
        self.assertIn("avgiften saknas",str(data["current"]["hints"]))

    def test_bad_ledger_shows_error(self):
        self.buy()
        with closing(web.connect()) as db, db:
            db.execute("UPDATE events SET kind='Sälj'")
        self.assertIn("Otillräckligt saldo",self.page(2024))

    def test_net_zero_sol_with_other_movements(self):
        from app import chains
        from tests.test_chains import stx
        tx = stx([500,150,0,0],[350,50,100,50],100,["external","A","B","third"])
        changes = {}
        row = chains._sol_row("abc",tx,{"A","B"},changes)
        self.assertEqual(row["kind"],"unknown")
        self.assertEqual(changes["abc"],{"A":-100,"B":100})
