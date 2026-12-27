"""Journalnummer visas intill datum eller typ, men bara för befintliga poster."""
import re
from contextlib import closing
from decimal import Decimal
from html import unescape
from unittest import TestCase

from app import web
from tests import test_annual_checks, test_edits, test_history_matches, test_journal
from tests import test_ramp_receipts, test_revx as mock, test_revx_review, test_wallet_flows


def plain(html):
    html = re.sub(r"<(style|script)\b.*?</\1>", " ", html, flags=re.S)
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


class Numbers(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post
    sql = test_annual_checks.AnnualChecks.sql
    inbox = test_annual_checks.AnnualChecks.inbox

    def view(self, path):
        page = self.client.get(path, auth=self.auth)
        self.assertEqual(page.status_code, 200)
        return plain(page.text)

    def adjust(self, *ids):
        for key in ids:
            self.sql("UPDATE events SET kind='Justering',legacy=json_object('test',1),sek='0',original='0' WHERE id=?", key)

    def test_adjustments_and_fees(self):
        self.post("Köp", "1", "100", "2024-06-01T10:00", cash_charge="7", charge_category="Handelsavgift")
        for _ in range(2):
            self.post("Köp", "0.1", "1", "2024-06-02T10:00")
        self.post("Köp", "0.2", "1", "2024-06-03T10:00")
        self.adjust(2, 3, 4)
        self.sql("UPDATE cash_charges SET event=41")
        self.sql("UPDATE events SET id=id+40")
        page = self.view("/oversikt?year=2024")
        self.assertIn("2024-06-01 10:00 · #41 · BTC · Köpavgift", page)
        # Identical adjustments keep one number each.
        for key, day in [(42, "02"), (43, "02"), (44, "03")]:
            self.assertEqual(page.count(f"2024-06-{day} 10:00 · #{key} · BTC · Historisk justering"), 1)
        page = self.view("/deklaration?year=2024")
        for key in (42, 43, 44):
            self.assertEqual(page.count(f"#{key} · BTC · Justering"), 1)

    def test_declaration_check(self):
        self.post("Köp", "1", "100", "2024-06-01T10:00", currency="USD", verified="1000")
        self.post("Sälj", "0.5", "100", "2024-06-02T10:00", currency="USD", verified="1000")
        self.assertRegex(self.view("/deklaration?year=2024"), r"2024-06-02 10:00 · #2 · BTC · Sälj")

    def test_reconciliation(self):
        self.post("Startsaldo", "1", "100", "2024-06-01T10:00")
        self.post("Köp", "1", "100", "2024-06-02T10:00")
        page = self.view("/avstamning?asset=BTC&year=2024")
        self.assertIn("startsaldo 2024-06-01 10:00 · #1.", page)
        self.assertIn("2024-06-01 10:00 · Startsaldo · #1", page)
        self.assertIn("2024-06-02 10:00 · Köp · #2", page)

    def test_timeline(self):
        point = dict(day="2024-06-02", diff=Decimal(1), total=Decimal(1), journal=Decimal(0), hints=[],
                     observations=[dict(units=Decimal(1), txid=None)],
                     entries=[dict(id=42, kind="Köp", stamp="2024-06-02 10:00")])
        with web.app.test_request_context():
            page = plain(str(web.app.jinja_env.get_template("timeline.html").module.points("BTC", [point], None, None)))
        self.assertIn("Köp · 2024-06-02 10:00 · #42 · Visa i journalen", page)
        self.assertEqual(page.count("#"), 1)

    def test_prices(self):
        self.post("Köp", "0.1", "60000")
        self.assertRegex(self.view("/?asset=BTC&year=2024"), r"2024-06-07 12:00 · #1 · Köp · 60.000 kr Visa affär")

    def test_swaps(self):
        self.post("Köp", "1", "100", "2024-06-01T10:00")
        self.post("Sälj", "0.5", "100", "2024-06-02T10:00")
        self.post("Köp", "1", "100", "2024-06-02T10:00", asset="SOL")
        page = self.view("/byten?year=2024")
        self.assertIn("2024-06-02 10:00 · #2 · Sälj 0,5 BTC", page)
        self.assertIn("2024-06-02 10:00 · #3 · 1 SOL", page)
        self.assertNotIn("kr · #", page)

    def test_inbox(self):
        self.post("Köp", "0.1", "100")
        stamp = 1717754400
        self.inbox("a" * 64, stamp=stamp + 60)
        self.inbox("b" * 64, atoms=777, stamp=stamp)
        page = self.view("/?asset=BTC&year=2024&scope=all")
        self.assertIn("Koppla till 2024-06-07 12:00 · #1 · 100 kr", page)
        self.assertNotIn("Post 1 ·", page)
        self.assertEqual(page.count("Koppla till"), 1)
        self.sql("UPDATE inbox SET event=1 WHERE txid=?", "a" * 64)
        page = self.view("/?asset=BTC&year=2024&scope=all")
        self.assertIn("Journalpost #1 ·", page)
        self.assertEqual(page.count("Journalpost #"), 1)


class Editor(TestCase):
    setUp = test_edits.Editor.setUp
    post = test_edits.Editor.post
    form = test_edits.Editor.form
    send = test_edits.Editor.send
    save = test_edits.Editor.save
    url = test_edits.Editor.url

    def view(self, path):
        return plain(self.client.get(path, auth=self.auth).text)

    def test_new_part_has_no_number_until_saved(self):
        self.post("Köp", "1", "100")
        page = plain(self.save("split", part_units="0,3", part_value="45"))
        self.assertEqual(page.count("2024-06-07 12:00 · #1 ·"), 2)
        self.assertNotIn("#2", page)
        page = self.view(self.url)
        self.assertIn("2024-06-07 12:00 · #1 ·", page)
        self.assertIn("2024-06-07 12:00 · #2 ·", page.split("Ändringshistorik")[-1])
        page = self.view("/andra?asset=BTC&year=2024")
        for key in (1, 2):
            self.assertIn(f"2024-06-07 12:00 · #{key} · Köp", page)

    def test_duplicate_and_cancelled(self):
        self.post("Köp", "1", "100")
        self.post("Köp", "1", "100")
        self.assertIn("2024-06-07 12:00 · #2 ·", self.view(self.url).split("Dubbletter")[1])
        self.save("cancel", entry="2")
        self.assertIn("2024-06-07 12:00 · #2 · Köp · Utanför", self.view("/andra?asset=BTC&year=2024"))


class Matches(TestCase):
    setUp = test_history_matches.Matches.setUp
    post = test_history_matches.Matches.post
    seed = test_history_matches.Matches.seed

    def view(self):
        return plain(self.client.get("/matchning?asset=BTC", auth=self.auth).text)

    def test_matching(self):
        self.seed()
        page = self.view()
        self.assertIn("Journal · 2024-06-07 12:00 · #1 ·", page)
        self.assertIn("Inkorg · 2024-06-07 12:01 · Revolut", page)
        self.post("Köp", "1", "250")
        page = self.view()
        for key in (1, 2):
            self.assertEqual(page.count(f"2024-06-07 12:00 · #{key} · Granska"), 1)


class Flows(TestCase):
    setUp = test_wallet_flows.Flows.setUp
    post = test_wallet_flows.Flows.post
    page = test_wallet_flows.Flows.page
    send = test_wallet_flows.Flows.send
    upload = test_wallet_flows.Flows.upload
    seed = test_wallet_flows.Flows.seed
    path = test_wallet_flows.Flows.path

    def test_flows(self):
        form = self.seed()
        page = plain(self.page())
        self.assertIn("2024-12-01 00:00 · #2 · Justering", page)
        self.assertIn("Journalpost #1 ·", page)
        page = plain(self.send("review", **form).text)
        self.assertIn("Justering · #2", page)
        self.assertNotIn("#3", page)
        self.assertIn("Egen flytt · Safello", page)


class Ramp(TestCase):
    setUp = test_ramp_receipts.Ramp.setUp
    post = test_ramp_receipts.Ramp.post
    send = test_ramp_receipts.Ramp.send
    upload = test_ramp_receipts.Ramp.upload

    def test_ramp(self):
        self.post("Köp", "0.001", "510")
        self.assertIn("Journalen visar 2024-06-07 12:00 · #1", plain(self.upload()))


class Revolut(TestCase):
    setUp = test_revx_review.Review.setUp
    path = test_revx_review.Review.path
    page = test_revx_review.Review.page
    send = test_revx_review.Review.send
    wait = test_revx_review.Review.wait
    connect = test_revx_review.Review.connect
    post = test_revx_review.Review.post
    form = test_revx_review.Review.form
    submit = test_revx_review.Review.submit

    def test_existing_and_new(self):
        self.post("Köp", "0.0098", "500")
        self.post("Köp", "0.0001", "1", stamp="2024-06-30T00:00")
        with closing(web.connect()) as db, db:
            db.execute("UPDATE events SET kind='Justering',legacy=json_object('test',1),sek='0',original='0' WHERE id=2")
        self.connect()
        page = plain(self.page())
        self.assertIn("2024-06-07 12:00 · #1 · 0,0098 BTC", page)
        self.assertIn("(2024-06-30 · #2)", page)
        page = plain(self.submit(self.form(mock.UID, "correct", event="1")).text)
        self.assertIn("2024-06-07 12:00 · #1 · Köp", page)

    def test_new_sale_has_no_number(self):
        self.post("Köp", "0.01", "500")
        self.connect()
        page = plain(self.submit(self.form(mock.OUT, "payment", event="new", sek="600", network="0.0001",
                                           fee_value="4")).text)
        self.assertIn("Bekräfta och spara", page)
        self.assertRegex(page, r"2024-06-07 \d\d:\d\d · Sälj")
        self.assertNotIn("#", page)
