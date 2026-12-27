"""Review assistant on synthetic data. Every item must follow from an existing check."""

from contextlib import closing
from unittest import TestCase
from unittest.mock import patch

from app import archive, charges, readiness, verification, web, years
from app.ledger import ASSETS, k4_view, report
from tests import test_annual_checks, test_archive, test_journal, test_past, test_verification


class Readiness(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post
    report = test_journal.Journal.report
    send = test_archive.Archive.send
    sql = test_annual_checks.AnnualChecks.sql
    inbox = test_annual_checks.AnnualChecks.inbox
    wallet = test_annual_checks.AnnualChecks.wallet
    state = test_verification.Verification.state
    verify = test_verification.Verification.verify
    history = test_past.Past.history
    form = test_past.Past.form

    def build(self, year=2024):
        with closing(web.connect()) as db:
            portfolio = {c: k4_view(report(web.rows(db, c), year)) for c in ASSETS}
            checks, docs = verification.states(db), archive.event_docs(db)
            before = list(db.iterdump())
            db.execute("PRAGMA query_only=ON")
            with patch("urllib.request.urlopen", side_effect=AssertionError("nätverk")):
                result = readiness.build(db, year, portfolio, checks, docs)
            self.assertEqual(list(db.iterdump()), before)
        self.assertEqual(set(result), {"total", "verified", "blockers", "done", "items"})
        self.assertTrue(all(isinstance(b, str) for b in result["blockers"]))
        for event, found in result["items"].items():
            self.assertIs(type(event), int)
            self.assertTrue(found)
            for item in found:
                self.assertEqual(set(item), {"title", "detail", "action", "href", "level"})
                self.assertIn(item["level"], ("warn", "info"))
                self.assertEqual(self.client.get(item["href"], auth=self.auth).status_code, 200, item["href"])
        return result

    def titles(self, event=1, year=2024):
        return [i["title"] for i in self.build(year)["items"].get(event, [])]

    def original(self, event=1):
        with closing(web.connect()) as db, db:
            key, _ = archive.save(db, "demo.pdf", b"%PDF-1.6")
            archive.link(db, key, "event", str(event))

    def confirm(self):
        with closing(web.connect()) as db:
            line = charges.annual(db, {"BTC": self.report()})["lines"][0]
        self.send("/bekrafta-avgift?year=2024", action="verify", confirm="yes", snapshot=line["snapshot"])

    def test_empty(self):
        result = self.build()
        self.assertEqual((result["total"], result["verified"], result["done"], result["items"]), (0, 0, False, {}))
        self.assertTrue(any("inget är inläst" in b for b in result["blockers"]))

    def test_complete_entry_has_no_demands(self):
        self.post("Köp", "1", "300")
        self.original()
        self.assertEqual(self.titles(), ["Ej verifierad"])
        self.assertIn("Ingen avgift är registrerad", self.build()["items"][1][0]["detail"])
        self.verify()
        self.wallet(100000000, ("a" * 64, test_annual_checks.JUNE, 100000000))
        result = self.build()
        self.assertEqual((result["total"], result["verified"], result["blockers"], result["items"]), (1, 1, [], {}))
        self.assertFalse(result["done"])

    def test_counts_only_the_selected_year_and_all_assets(self):
        self.post("Köp", "1", "300", "2023-06-07T12:00")
        self.post("Köp", "1", "300")
        self.post("Köp", "1", "300", asset="SOL")
        self.verify(1)
        self.verify(3)
        result = self.build()
        self.assertEqual((result["total"], result["verified"]), (2, 1))
        self.assertNotIn(1, result["items"])
        self.sql("UPDATE events SET sek='310' WHERE id=3")
        self.assertEqual(self.build()["items"][3][0]["href"], "/?asset=SOL&year=2024&post=3#affar-3")

    def test_evidence(self):
        self.post("Köp", "1", "300")
        self.assertEqual(self.titles(), ["Underlag saknas", "Ej verifierad"])
        self.verify()
        self.assertEqual(self.titles(), ["Underlag saknas"])
        self.inbox("a" * 64, atoms=100000000, event=1)
        self.verify()
        found = self.build()["items"][1]
        self.assertEqual([(i["title"], i["level"]) for i in found], [("Original saknas", "info")])
        self.sql("UPDATE inbox SET conflict=1")
        self.assertEqual(self.titles(), ["Kontrollera kopplingen", "Underlag saknas"])

    def test_changed_entry(self):
        self.post("Köp", "1", "300")
        self.original()
        self.verify()
        self.sql("UPDATE events SET sek='310'")
        self.assertEqual(self.titles(), ["Ändrat underlag"])

    def test_values(self):
        self.post("Startsaldo", "1", "300")
        self.sql("UPDATE events SET sek='0'")
        self.post("Aktiveringsbelopp", "1", "0")
        self.assertEqual(self.titles(1), ["Inköpsvärde saknas", "Ej verifierad"])
        self.assertEqual(self.titles(2), ["Omkostnadsbelopp saknas"])
        self.verify(2, purpose="Aktiveringsbelopp")
        self.assertEqual(self.titles(2), [])

    def test_duplicate_and_tag(self):
        self.post("Köp", "1", "300")
        self.post("Köp", "2", "300", "2024-06-09T12:00")
        self.sql("""UPDATE events SET (stamp,instant,atoms)=(SELECT stamp,instant,atoms FROM events WHERE id=1)
                    WHERE id=2""")
        self.sql("INSERT INTO event_notes VALUES(2,'','Gåva mottagen','')")
        found = {n: self.build()["items"][n] for n in (1, 2)}
        self.assertIn("journalpost 2", found[1][0]["detail"])
        self.assertIn("journalpost 1", found[2][0]["detail"])
        self.assertIn("Märkt Gåva mottagen", [i["title"] for i in found[2]])
        self.verify(2)
        self.assertNotIn("Märkt Gåva mottagen", self.titles(2))

    def test_transfer_fee_is_asked_for_once(self):
        self.post("Köp", "1", "300")
        self.post("Egen flytt", "", "", "2024-07-01T10:00", fee="0.001", fee_value="4")
        self.assertEqual(self.titles(2), ["Ej verifierad"])
        self.sql("UPDATE events SET source='Test · uppskattning' WHERE id=2")
        self.assertEqual(self.titles(2), ["Uppskattad avgift", "Ej verifierad"])
        self.verify(2)
        self.confirm()
        self.assertEqual(self.titles(2), [])
        self.sql("UPDATE events SET fee_value='5' WHERE id=2")
        self.assertEqual(self.titles(2), ["Ändrat underlag", "Granska avgiften igen"])

    def test_cash_fee(self):
        self.post("Köp", "1", "300", cash_charge="5", charge_category="Handelsavgift")
        self.original()
        self.verify()
        self.assertEqual(self.titles(), [])
        self.sql("UPDATE cash_charges SET category='Uttagsavgift'")
        self.verify()
        self.assertEqual(self.titles(), ["Kontrollera avgiften"])
        self.confirm()
        self.assertEqual(self.titles(), [])

    def test_statement_fee(self):
        self.post("Köp", "1", "300")
        self.original()
        self.sql("UPDATE events SET source='Test · Avgift enligt utdrag 2,50 SEK'")
        self.assertEqual(self.titles(), ["Avgift enligt utdrag"])
        self.verify()
        self.assertEqual(self.titles(), [])

    def test_bundled_fee(self):
        self.post("Köp", "1", "300")
        self.post("Sälj", "0.1", "40", "2024-07-01T10:00")
        self.original(2)
        self.sql("UPDATE events SET fee_atoms=10,legacy=json_object('test',1) WHERE id=2")
        self.verify(2)
        self.assertEqual(self.titles(2), ["Samlad avgift"])
        self.confirm()
        self.assertEqual(self.titles(2), [])

    def test_fee_without_value(self):
        self.post("Köp", "1", "300")
        self.post("Avgift", "", "", "2024-07-01T10:00", fee="0.001", fee_value="4")
        self.sql("UPDATE events SET sek='0',fee_value='0' WHERE id=2")
        self.verify(2)
        found = self.build()["items"][2]
        self.assertEqual([(i["title"], i["level"]) for i in found], [("Avgiftens värde saknas", "warn")])
        self.assertTrue(found[0]["href"].startswith("/andra?asset=BTC&year=2024&id=2"))

    def test_foreign_sale(self):
        self.post("Köp", "1", "300")
        self.post("Sälj", "0.1", "100", "2024-07-01T10:00", currency="USD", verified="1000")
        self.original(2)
        self.verify(2)
        found = self.build()["items"][2]
        self.assertEqual([i["title"] for i in found], ["Kontrollera 30-dagarsregeln"])
        self.assertIn("2024-07-31", found[0]["detail"])
        self.sql("INSERT INTO fx_checks VALUES(2,'2024-07-10')")
        self.verify(2)
        self.assertEqual(self.titles(2), [])

    def test_adjustment_is_separate(self):
        self.history()
        result = self.build()
        self.assertEqual((result["total"], result["verified"]), (1, 0))
        self.assertEqual([i["title"] for i in result["items"][2]], ["Justering ej granskad"])
        self.assertTrue(any("historisk justering" in b for b in result["blockers"]))
        self.send("/deklaration?year=2024", **self.form())
        result = self.build()
        self.assertEqual(result["total"], 1)
        self.assertNotIn(2, result["items"])
        self.assertFalse(any("historisk justering" in b for b in result["blockers"]))

    def test_done_follows_the_year_mark(self):
        self.post("Köp", "1", "300")
        with closing(web.connect()) as db, db:
            key = years.states(db, 2024)[2024]["fingerprint"]
            db.execute("INSERT INTO year_marks VALUES(2024,?,'2025-01-02 10:00')", (key,))
        result = self.build()
        self.assertTrue(result["done"])
        self.assertTrue(result["items"])  # A personal mark never hides open questions.
        self.sql("UPDATE events SET sek='310'")
        result = self.build()
        self.assertFalse(result["done"])
        self.assertIn("klarmarkerades 2025-01-02 10:00", result["blockers"][-1])
