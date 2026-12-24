from contextlib import closing
from decimal import Decimal
from io import BytesIO
import re
import shutil
import subprocess
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from app import annual_checks, imports, legacy, matching, reports, review, web
from tests import test_edits, test_watch, test_years
from tests.test_watch import TX

OUT = dict(TX, kind="out", atoms=-1010000, fee=10000)
SALE = dict(
    source="CSV",
    asset="BTC",
    timestamp=TX["timestamp"],
    kind="Sälj",
    atoms=1000000,
    fee=0,
    original="6000",
    currency="SEK",
    txid="",
    ref="sale1",
)


class OutgoingReview(TestCase):
    post = test_watch.WatchTest.post
    sync = test_watch.WatchTest.sync

    def setUp(self):
        test_watch.WatchTest.setUp(self)
        self.assertEqual(
            self.post(
                kind="Köp", units="1", currency="SEK", original="400000", stamp="2024-01-03T10:00"
            ).status_code,
            303,
        )

    def totals(self):
        with closing(web.connect()) as db:
            d = web.report(web.rows(db, "BTC"), 2024)
            return (d["sold"], d["fees"], d["price"])

    def import_sale(self):
        with closing(web.connect()) as db, db:
            rows = imports.preview(db, [SALE], True)
            imports.book_verified(db, rows)
            return rows[0]

    def move(self, **extra):
        return self.post(
            txid=OUT["txid"],
            kind="Egen flytt",
            currency="SEK",
            fee_value="60",
            snapshot=web.transfer_snapshot(dict(OUT, asset="BTC")),
            **extra,
        )

    form = test_edits.Editor.form
    send = test_edits.Editor.send
    save = test_edits.Editor.save

    def test_undo_requires_confirmation(self):
        self.import_sale()
        home = self.url
        self.url = "/andra?asset=BTC&year=2024&id=2"
        self.save("cancel", entry="2")
        self.url = home
        self.sync(OUT)
        self.assertEqual(self.move().status_code, 303)
        self.url = "/andra?asset=BTC&year=2024"
        data = self.form("undo", version="1")
        self.assertIn("Möjlig överlappning", self.send(data).text)
        self.assertEqual(self.send(dict(data, confirm="yes")).status_code, 200)
        self.assertEqual(self.totals()[0], 0)
        self.assertIn('name="separate"', self.send(data).text)
        self.assertEqual(self.send(dict(data, confirm="yes", separate="yes")).status_code, 303)

    def test_edit_moves_sale_to_transfer_day(self):
        self.post(kind="Sälj", units="0.01", original="6000", currency="SEK", stamp="2024-02-01T10:00")
        self.sync(OUT)
        self.assertEqual(self.move().status_code, 303)
        self.url = "/andra?asset=BTC&year=2024&id=2"
        data = self.form(entry="2", stamp="2024-06-07T10:00")
        self.assertIn("Möjlig överlappning", self.send(data).text)

    def test_all_hits_including_month_only(self):
        for day in ("01", "07"):
            self.assertEqual(
                self.post(
                    kind="Sälj", units="0.01", original="6000", currency="SEK", stamp=f"2024-06-{day}T12:00"
                ).status_code,
                303,
            )
        with closing(web.connect()) as db, db:
            db.execute("UPDATE events SET stamp='2024-06' WHERE id=2")
        self.sync(OUT)
        page = self.move().text
        self.assertIn("Journalpost 2 · 2024-06 · Sälj", page)
        self.assertIn("Journalpost 3 · 2024-06-07", page)

    def test_history_after_free_transfer(self):
        self.sync(dict(OUT, fee=0, atoms=-1000000))
        sale = dict(SALE, source="Krypto-K4", line="Affär", month="2024-06")
        buy = dict(sale, kind="Köp", month="2024-01", line="Köp", atoms=100000000)
        with closing(web.connect()) as db, db:
            db.execute("DELETE FROM events")
            plan = legacy.prepare(db, [buy, sale])
            db.execute("UPDATE inbox SET ignored=2")
            with self.assertRaisesRegex(ValueError, "egen flytt"):
                legacy.prepare(db, [buy, sale])
            with self.assertRaisesRegex(ValueError, "egen flytt"):
                legacy.apply(plan, db, True)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)

    def test_file_before_chain(self):
        self.assertTrue(self.import_sale()["eligible"])
        self.sync(OUT)
        fields = dict(txid=OUT["txid"], kind="Sälj", currency="SEK", original="6000", fee_value="60")
        response = self.post(**fields)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Möjlig överlappning", response.text)
        self.assertEqual(self.totals(), (Decimal(".01"), 0, 6000))
        key = re.search('name="separate" value="([0-9a-f]+)"', response.text)[1]
        self.assertEqual(self.post(**fields, separate="1").status_code, 200)
        self.assertEqual(self.post(**fields, separate=key).status_code, 303)

    def test_chain_before_file(self):
        self.sync(OUT)
        item = self.import_sale()
        self.assertFalse(item["eligible"])
        self.assertTrue(item["overlap"])
        self.assertEqual(self.totals(), (0, 0, 0))

    def test_sale_before_move(self):
        self.assertEqual(
            self.post(
                kind="Sälj",
                units="0.01",
                fee="0.0001",
                fee_value="60",
                original="6060",
                currency="SEK",
                stamp="2024-06-07T12:00",
            ).status_code,
            303,
        )
        self.sync(OUT)
        self.assertIn("Möjlig överlappning", self.move().text)
        self.assertEqual(self.totals(), (Decimal(".01"), Decimal(".0001"), 6060))

    def test_move_before_sale(self):
        self.sync(OUT)
        self.assertEqual(self.move().status_code, 303)
        self.assertFalse(self.import_sale()["eligible"])
        response = self.post(
            kind="Sälj", units="0.01", original="6000", currency="SEK", stamp="2024-06-07T12:00"
        )
        self.assertIn("Möjlig överlappning", response.text)
        self.assertEqual(self.totals(), (0, Decimal(".0001"), 60))

    def test_separate_chain_ids(self):
        other = dict(OUT, txid="a" * 64, fee=0, atoms=-1000000)
        self.sync(OUT, other)
        self.assertEqual(self.move().status_code, 303)
        self.assertEqual(
            self.post(txid=other["txid"], kind="Sälj", currency="SEK", original="6000").status_code, 303
        )

    def test_own_send_without_fee_after_sale(self):
        self.assertEqual(
            self.post(
                kind="Sälj", units="0.01", original="6000", currency="SEK", stamp="2024-06-07T12:00"
            ).status_code,
            303,
        )
        sent = dict(OUT, fee=0, atoms=-1000000)
        self.sync(sent)
        response = self.post(
            inbox="1",
            txid=sent["txid"],
            own_transfer="1",
            snapshot=web.transfer_snapshot(dict(sent, asset="BTC")),
        )
        self.assertIn("Möjlig överlappning", response.text)


class ReviewConsistency(TestCase):
    setUp = test_watch.WatchTest.setUp
    post = test_watch.WatchTest.post
    sync = test_watch.WatchTest.sync
    mark = test_years.YearMarks.mark

    def buy_twice(self):
        for _ in range(2):
            self.assertEqual(
                self.post(
                    kind="Köp", units="0.1", original="1000", currency="SEK", stamp="2024-06-07T12:00"
                ).status_code,
                303,
            )

    def test_nonadjacent_duplicate_id(self):
        rows = [
            dict(
                kind="Köp",
                time="2024-06-07",
                timestamp=i,
                qty=1,
                currency="SEK",
                original="100",
                ref=ref * 64,
            )
            for i, ref in enumerate("aba")
        ]
        self.assertEqual(list(matching.duplicates(rows)), [(rows[0], rows[2])])

    def test_duplicate_warning_only_resolved_by_distinct_links(self):
        self.buy_twice()
        other = dict(TX, txid="b" * 64, timestamp=TX["timestamp"] + 1200)
        self.sync(TX, other)

        def warning():
            with closing(web.connect()) as db:
                data = web.report(web.rows(db, "BTC"), 2024)
                self.assertEqual(data["qty"], Decimal(".2"))
                return any("dubblett" in msg for _, msg, _ in review.checks(db, 2024, {"BTC": data}))

        self.assertTrue(warning())
        for n, i in enumerate((TX, other), 1):
            self.assertEqual(self.post(inbox="1", txid=i["txid"], link=str(n)).status_code, 303)
        self.assertFalse(warning())
        with closing(web.connect()) as db:
            self.assertFalse(matching.scan(db, "BTC")["duplicates"])
            with db:
                db.execute("UPDATE inbox SET stale=1 WHERE event=1")
        self.assertTrue(warning())

    def test_pdf_uses_annual_warnings_including_earlier_year(self):
        self.buy_twice()
        self.post(kind="Sälj", units="0.05", original="800", currency="SEK", stamp="2025-06-07T12:00")
        self.mark(2025)
        with closing(web.connect()) as db:
            data = reports.snapshot(db, 2025, "", 2026)
            count = sum(r["attention"] for r in annual_checks.build(db, 2025, data["portfolio"]))
            with patch("app.reports.k4pdf.document", return_value=b"abc") as render:
                reports.k4_document(db, 2025, data["portfolio"], data["mark"], 2026)
                self.assertEqual(render.call_args.args[3], count)
            if shutil.which("pdftotext"):
                with reports.export(db, data, "zip", []) as stream, ZipFile(stream) as z:
                    packaged = z.read("K4-D-2025-BTC-SOL.pdf")
                for pdf in (packaged, self.client.get("/k4.pdf?year=2025", auth=self.auth).data):
                    text = subprocess.check_output(["pdftotext", "-layout", "-", "-"], input=pdf).decode()
                    self.assertIn(f"Kontrollpunkter {count}", text)
                    self.assertIn("2024", text)
                    self.assertIn("dubblett", text.lower())
