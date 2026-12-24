from contextlib import closing
import json
from unittest import TestCase
from unittest.mock import patch

from app import annual_checks, web
from app.ledger import report
from app.wallets import field
from tests import test_diagnostics, test_journal
from tests.test_watch import BTC

TITLES = ["Saldo", "Omkostnadsbelopp", "Överföringar", "Avgifter", "Underlag/inkorg"]
JUNE = 1717754400  # 2024-06-07
NEW_YEAR = 1735687800  # 2024-12-31 23:30 UTC, already 2025 in Stockholm


class AnnualChecks(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post

    def build(self, year=2024, asset="BTC"):
        with closing(web.connect()) as db:
            portfolio = {c: report(web.rows(db, c), year) for c in web.ASSETS}
            before = list(db.iterdump())
            db.execute("PRAGMA query_only=ON")
            with patch("urllib.request.urlopen", side_effect=AssertionError("nätverk")):
                items = annual_checks.build(db, year, portfolio)
            self.assertEqual(list(db.iterdump()), before)
        self.assertEqual([(i["asset"], i["title"]) for i in items],
                         [(c, t) for c in web.ASSETS for t in TITLES])
        for i in items:
            self.assertEqual(set(i), {"asset", "title", "detail", "attention", "href"})
            self.assertIs(type(i["attention"]), bool)
            self.assertIn(f"asset={i['asset']}&year={year}", i["href"])
            self.assertEqual(self.client.get(i["href"], auth=self.auth).status_code, 200, i["href"])
        return {i["title"]: i for i in items if i["asset"] == asset}

    def sql(self, query, *values):
        with closing(web.connect()) as db, db:
            db.execute(query, values)

    def buy(self, units="1", price="300", stamp="2024-06-07T12:00", **extra):
        self.assertEqual(self.post("Köp", units, price, stamp, **extra).status_code, 303)

    def inbox(self, txid, kind="in", atoms=10000000, fee=0, stamp=JUNE, asset="BTC", **extra):
        row = dict(asset=asset, txid=txid, timestamp=stamp, atoms=atoms, fee=fee, kind=kind, **extra)
        self.sql(f"INSERT INTO inbox({','.join(row)}) VALUES({','.join('?' * len(row))})", *row.values())

    def incomplete(self, key, **payload):
        self.sql("INSERT INTO incomplete(id,asset,payload) VALUES(?,'BTC',?)", key,
                 json.dumps(dict(dict(asset="BTC", kind="Köp", atoms=1, fee=0, original="", currency="SEK",
                                      source="Test", line="rad 1", location="rad 1"), **payload)))

    def wallet(self, atoms, *moves):
        """A fresh, fully synced wallet. Moves are (txid, timestamp, delta)."""
        self.sql("INSERT INTO watches VALUES('BTC',?,unixepoch(),0)", BTC)
        self.sql("INSERT INTO wallets VALUES('BTC',?,'Exodus',?,unixepoch())", BTC, atoms)
        self.sql("INSERT INTO wallet_moves VALUES('BTC','','',0,0)")
        for txid, stamp, delta in moves:
            self.sql("INSERT INTO wallet_moves VALUES('BTC',?,?,?,?)", txid, field(BTC), stamp, delta)

    def test_empty_is_not_called_clean(self):
        data = self.build()
        self.assertTrue(data["Underlag/inkorg"]["attention"])
        self.assertIn("inte att innehav saknas", data["Saldo"]["detail"])
        self.buy()
        other = self.build(asset="SOL")
        self.assertFalse(any(i["attention"] for i in other.values()))
        self.assertIn("inget är inläst", other["Underlag/inkorg"]["detail"])

    def test_missing_wallet_is_not_a_mismatch(self):
        self.buy()
        data = self.build()
        saldo = data["Saldo"]
        self.assertTrue(saldo["attention"])
        self.assertIn("Journalen visar 1 BTC vid årets slut 2024", saldo["detail"])
        self.assertIn("Ingen plånbok bevakas", saldo["detail"])
        self.assertNotIn("Skillnad ", saldo["detail"])
        self.assertTrue(saldo["href"].startswith("/planbocker"))
        self.assertTrue(data["Överföringar"]["attention"])
        self.assertIn("kan överföringar saknas", data["Överföringar"]["detail"])

    def test_match_with_linked_evidence(self):
        self.buy(cash_charge="5", charge_category="Handelsavgift")
        self.wallet(100000000, ("a"*64, JUNE, 100000000))
        self.inbox("a"*64, atoms=100000000, event=1)
        data = self.build()
        self.assertEqual([t for t, i in data.items() if i["attention"]], [])
        self.assertIn("Ingen skillnad", data["Saldo"]["detail"])
        self.assertIn("300 kr för 1 BTC", data["Omkostnadsbelopp"]["detail"])
        self.assertIn("Köpavgift 5 SEK", data["Avgifter"]["detail"])
        self.assertIn("1 av 1 köp och sälj 2024 har", data["Underlag/inkorg"]["detail"])

    def test_mismatch_uses_the_stockholm_year(self):
        self.buy()
        self.wallet(90000000, ("a"*64, JUNE, 100000000), ("b"*64, NEW_YEAR, -10000000))
        self.assertFalse(self.build(2024)["Saldo"]["attention"])
        saldo = self.build(2025)["Saldo"]
        self.assertTrue(saldo["attention"])
        self.assertIn("Bevakade plånböcker visar 0,9 BTC. Skillnad -0,1 BTC sedan 2025-01-01", saldo["detail"])
        self.assertTrue(saldo["href"].startswith("/avstamning"))

    def test_failed_sync_is_not_a_mismatch(self):
        self.buy()
        self.wallet(100000000, ("a"*64, JUNE, 100000000))
        self.sql("UPDATE watches SET failed=1")
        data = self.build()
        self.assertTrue(data["Saldo"]["attention"])
        self.assertIn("kunde inte jämföras", data["Saldo"]["detail"])
        self.assertIn("synken misslyckades", data["Underlag/inkorg"]["detail"])
        self.assertTrue(data["Underlag/inkorg"]["attention"])

    def test_unnamed_wallet_is_not_missing(self):
        self.sql("INSERT INTO watches VALUES('BTC',?,NULL,0)", BTC)
        detail = self.build()["Saldo"]["detail"]
        self.assertIn("Namnge alla", detail)
        self.assertNotIn("Ingen plånbok bevakas", detail)

    def test_incomplete_through_selected_year(self):
        self.incomplete("old", month="2023-05")
        self.incomplete("same", timestamp=JUNE)
        self.incomplete("later", timestamp=NEW_YEAR)
        self.sql("INSERT INTO incomplete VALUES('done','BTC','{\"month\":\"2023-01\"}',1)")
        for year, n, later in ((2023, "1 ofullständig importrad till", "2 ofullständiga"),
                               (2024, "2 ofullständiga importrader till", "1 ofullständig importrad från senare"),
                               (2025, "3 ofullständiga importrader till", None)):
            data = self.build(year)
            row = data["Underlag/inkorg"]
            self.assertTrue(row["attention"])
            self.assertIn(n, row["detail"])
            if later:
                self.assertIn(later, row["detail"])
            else:
                self.assertNotIn("senare år", row["detail"])
            self.assertIn("review=incomplete#watch", row["href"])
            self.assertTrue(data["Omkostnadsbelopp"]["attention"])
        self.assertFalse(any(i["attention"] for i in self.build(2022).values() if i["title"] != "Underlag/inkorg"))

    def test_open_rows_follow_the_year(self):
        self.inbox("a"*64)
        self.inbox("b"*64, "out", -5100000, 100000, NEW_YEAR)
        data = self.build(2024)
        self.assertIn("1 öppen post till och med 2024", data["Underlag/inkorg"]["detail"])
        self.assertIn("review=missing", data["Överföringar"]["href"])
        self.assertIn("1 öppen post kan ändra beloppet", data["Omkostnadsbelopp"]["detail"])
        self.assertNotIn("nätverksavgift", data["Avgifter"]["detail"])
        data = self.build(2025)
        self.assertIn("2 öppna poster", data["Underlag/inkorg"]["detail"])
        self.assertIn("scope=all", data["Underlag/inkorg"]["href"])
        self.assertIn("1 öppen post med nätverksavgift", data["Avgifter"]["detail"])

    def test_cost_questions_carry_over(self):
        self.buy(stamp="2023-06-07T12:00")
        self.sql("UPDATE events SET sek='0'")
        row = self.build(2024)["Omkostnadsbelopp"]
        self.assertTrue(row["attention"])
        self.assertIn("2023 · Inköpsvärde saknas · journalpost 1", row["detail"])
        self.assertEqual(row["href"], "/andra?asset=BTC&year=2024&id=1")
        self.assertTrue(self.build(2023)["Omkostnadsbelopp"]["href"].endswith("#journal"))

    def test_received_without_cost_and_long_lists(self):
        for hour in range(10, 15):
            self.buy(stamp=f"2024-06-07T{hour}:00")
        self.sql("UPDATE events SET sek='0'")
        detail = self.build()["Omkostnadsbelopp"]["detail"]
        self.assertIn("(5)", detail)
        self.assertIn("och 2 till", detail)
        legacy = json.dumps(dict(txid=""))
        self.sql("UPDATE events SET kind='Mottaget', legacy=? WHERE id=1", legacy)
        self.assertIn("Mottaget utan omkostnadsbelopp · journalpost 1",
                      " ".join(t for _, t in self.issues()))

    def issues(self):
        with closing(web.connect()) as db:
            data = report(web.rows(db, "BTC"), 2024)
            return annual_checks.collect(db, "BTC", 2024, data, {})["issues"]

    def test_transfers_and_fees(self):
        self.buy()
        self.assertEqual(self.post("Egen flytt", "", "", "2024-06-08T12:00", fee="0.0001",
                                   fee_value="3").status_code, 303)
        self.inbox("c"*64, ignored=2)
        self.inbox("d"*64, stamp=NEW_YEAR, ignored=2)
        self.inbox("e"*64, ignored=1)
        data = self.build()
        self.assertIn("2 egna överföringar registrerade 2024. Flyttavgifter 0,0001 BTC",
                      data["Överföringar"]["detail"])
        self.assertIn("Flyttavgift 0,0001 BTC", data["Avgifter"]["detail"])
        self.assertFalse(data["Avgifter"]["attention"])
        self.assertIn("1 ignorerad post 2024 ingår inte", data["Underlag/inkorg"]["detail"])

    def test_possible_pair_points_to_matching(self):
        self.inbox("fil-1", "out", -10100000, 100000)
        self.inbox("a"*64, "in", 10000000, 0, JUNE + 600)
        row = self.build()["Överföringar"]
        self.assertIn("2 poster kan höra ihop", row["detail"])
        self.assertTrue(row["href"].startswith("/matchning"))
        self.assertTrue(row["attention"])

    def test_changed_link(self):
        self.buy()
        self.inbox("a"*64, event=1, conflict=1)
        row = self.build()["Underlag/inkorg"]
        self.assertIn("Kontrollera tidigare koppling (1)", row["detail"])
        self.assertIn("1 av 1 köp och sälj 2024 saknar", row["detail"])
        self.assertIn("review=link", row["href"])

    def test_fees_without_evidence(self):
        self.buy()
        row = self.build()["Avgifter"]
        self.assertTrue(row["attention"])
        self.assertIn("saknade avgifter syns inte", row["detail"])
        self.sql("UPDATE events SET source='Revolut · Avgift enligt utdrag 1,50 SEK'")
        row = self.build()["Avgifter"]
        self.assertTrue(row["attention"])
        self.assertIn("Köpavgift 1,5 SEK", row["detail"])
        self.assertIn("Kontrollera om avgiften ingår", row["detail"])

    def test_missing_original_then_linked(self):
        self.buy()
        row = self.build()["Underlag/inkorg"]
        self.assertTrue(row["attention"])
        self.assertIn("1 av 1 köp och sälj 2024 saknar", row["detail"])
        self.assertTrue(row["href"].startswith("/arkiv"))
        self.sql("INSERT INTO original_links(digest,kind,ref) VALUES('x','event','1')")
        with closing(web.connect()) as db:
            row = annual_checks.build(db, 2024, {"BTC": report(web.rows(db, "BTC"), 2024)})[-1]
        self.assertFalse(row["attention"])


class SyncedWallets(TestCase):
    """The same check against data written by the real sync, with a stubbed node."""
    setUp = test_diagnostics.History.setUp
    post = test_diagnostics.History.post
    seed = test_diagnostics.History.seed
    buy = test_diagnostics.History.buy

    def test_transfer_fee_across_new_year(self):
        self.buy()
        self.seed()
        for year, attention, text in ((2024, False, "Ingen skillnad"), (2025, True, "Skillnad -0,00001 BTC")):
            with closing(web.connect()) as db:
                row = annual_checks.build(db, year, {"BTC": report(web.rows(db, "BTC"), year)})[0]
            self.assertEqual(row["attention"], attention)
            self.assertIn(text, row["detail"])
