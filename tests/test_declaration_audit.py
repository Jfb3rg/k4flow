"""Whole-year rehearsal with fictional prices, independent of wallet services."""

from contextlib import closing
import csv
from decimal import Decimal as D
from io import BytesIO, StringIO
import shutil
import subprocess
from unittest import TestCase
from zipfile import ZipFile

from openpyxl import load_workbook
from app import backups, declarations, ledger, web, years
from tests import test_declarations, test_import_fixes, test_journal, test_reports


class YearAudit(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post
    report = test_journal.Journal.report
    upload = test_import_fixes.Base.upload
    send = test_import_fixes.Base.send
    url = test_reports.Reports.url
    download = test_reports.Reports.download
    fields = test_reports.Reports.fields
    mark = test_reports.Reports.mark
    path = test_declarations.Declaration.path
    get = test_declarations.Declaration.get
    state = test_declarations.Declaration.state
    store = test_declarations.Declaration.store

    def test_rounding_after_grouping(self):
        for kind, units, price in (
            ("Köp", "4", "400.02"),
            ("Sälj", "1", "150"),
            ("Sälj", "1", "150"),
            ("Sälj", "1", "90"),
        ):
            self.assertEqual(self.post(kind, units, price).status_code, 303)
        r = self.report()
        self.assertEqual(r["cost"], D("100.005"))
        self.assertEqual(r["loss"], D("10.005"))
        gain, loss = ledger.k4_groups(r)
        self.assertEqual(gain[2:], (300, D("200.01"), D("99.99"), 0))
        self.assertEqual(loss[2:], (90, D("100.01"), 0, D("10.01")))
        self.assertIn("99,99 kr", self.get())

    def test_import_to_filing_and_restore(self):
        for asset, price in (("BTC", "150"), ("SOL", "90")):
            raw = (
                f"Datum;Typ;Antal {asset};Belopp SEK\n2023-12-30;Köp;2;200,01\n"
                f"2024-01-03;Sälj;1;{price}\n"
            ).encode()
            self.assertEqual(self.upload(raw, batch=True).status_code, 303)
            self.assertEqual(self.states_for(raw), ["Redan inläst"] * 2)
            self.assertEqual(len(self.report(asset)["entries"]), 1)
            self.assertEqual(self.report(asset)["opening"], 2)
            self.assertEqual(self.report(asset, 2025)["opening"], 1)
        self.assertEqual(self.client.get("/k4.pdf?year=2024", auth=self.auth).status_code, 303)
        self.mark(2024)
        self.assertIn("49,99 kr", self.get())
        self.assertIn("39,98 kr", self.get())
        with ZipFile(BytesIO(self.download("zip"))) as z:
            csv_rows = list(
                csv.reader(StringIO(z.read("CSV/K4-utkast.csv").decode("utf-8-sig")), delimiter=";")
            )
            self.assertEqual(csv_rows[1][-4:], ["150,00", "100,01", "49,99", "0"])
            self.assertEqual(csv_rows[2][-4:], ["90,00", "100,01", "0", "10,01"])
            with closing(load_workbook(BytesIO(z.read("Beräkningar-2024-BTC-SOL.xlsx")))) as wb:
                for sheet in ("K4 per grupp", "K4-utkast"):
                    start = 4 if sheet == "K4 per grupp" else 2
                    self.assertEqual(
                        [r[start : start + 4] for r in list(wb[sheet].values)[1:]],
                        [(150, 100.01, 49.99, 0), (90, 100.01, 0, 10.01)],
                    )
                self.assertEqual(wb["Skatteöversikt"]["E2"].value, 39.98)
            for pdf in (
                z.read("K4-D-2024-BTC-SOL.pdf"),
                z.read("Årsrapport-2024-BTC-SOL.pdf"),
                self.client.get("/k4.pdf?year=2024", auth=self.auth).data,
            ):
                self.assertTrue(pdf.startswith(b"%PDF"))
                if shutil.which("pdftotext"):
                    text = subprocess.run(
                        ["pdftotext", "-layout", "-", "-"], input=pdf, capture_output=True, check=True
                    ).stdout.decode()
                    self.assertIn("49,99", text)
                    self.assertIn("10,01", text)
            self.assertEqual(z.read("Journal-2024-BTC-SOL.csv"), self.download("csv"))
        self.store(test_declarations.Declaration.fields(self))
        with closing(web.connect()) as db:
            rows = declarations.history(db, 2024)[0]["rows"]
            self.assertEqual(rows[0][-2], D("49.99"))
            self.assertEqual(rows[1][-1], D("10.01"))
            name = backups.create(db, web.DB)
            backups.reset(db, web.DB, False)
            backups.restore(db, web.DB, name)
            self.assertEqual(declarations.history(db, 2024)[0]["rows"], rows)
            self.assertTrue(years.states(db, 2026)[2024]["done"])
        self.assertEqual(self.report()["cost"], D("100.005"))
        self.assertEqual(self.post("Köp", "1", "100", "2023-03-03T11:00").status_code, 303)
        self.assertTrue(self.state()["changed"])
        self.assertFalse(self.state()["done"])

    def states_for(self, raw):
        return test_import_fixes.Base.states(self, raw)

    preview = test_import_fixes.Base.preview

    def test_group_price_half_cent(self):
        self.post("Köp", "1", "10")
        self.assertEqual(
            self.post(
                "Egen flytt", "", "", stamp="2024-07-07T10:00", fee="0.1", fee_value="0.995"
            ).status_code,
            303,
        )
        (row,) = ledger.k4_groups(self.report())
        self.assertEqual(row[2:], (1, 1, 0, 0))

    def test_old_mark_survives_with_explanation(self):
        self.post("Köp", "2", "200.01")
        self.post("Sälj", "1", "150")
        self.mark(2024)
        with closing(web.connect()) as db, db:
            db.execute("UPDATE year_activity SET rules='SE-K4-D · 1.0'")
        self.assertIn("Året klarmarkerades före den nya avrundningen", self.get())
        self.assertTrue(self.state()["done"])
        self.assertEqual(self.client.get("/k4.pdf?year=2024", auth=self.auth).status_code, 200)
        self.mark(2024, "open")
        self.mark(2024)
        self.assertNotIn("Året klarmarkerades före den nya avrundningen", self.get())

    def test_existing_filing_keeps_original_figures(self):
        self.post("Köp", "2", "200.01")
        self.post("Sälj", "1", "150")
        self.mark(2024)
        with closing(web.connect()) as db, db:
            state = years.states(db, 2026)[2024]
            declarations.record(
                db,
                2024,
                "file",
                state["fingerprint"],
                "2025-03-16",
                [("BTC", "Vinst", 1, 150, "100.01", 50, 0)],
            )
            db.execute("UPDATE year_activity SET rules='SE-K4-D · 1.0'")
        state = self.state()
        self.assertTrue(state["done"])
        self.assertTrue(state["changed"])
        self.assertIn("Regelversionen har ändrats", self.get())
        with closing(web.connect()) as db:
            self.assertEqual(declarations.history(db, 2024)[0]["rows"][0][-2], 50)
        self.assertEqual(ledger.k4_groups(self.report())[0][-2], D("49.99"))

    def test_fees_and_opening(self):
        for i, category in enumerate(
            ("Handelsavgift", "Växlingsavgift", "Uttagsavgift", "Nätverksavgift"), 1
        ):
            self.assertEqual(
                self.post(
                    "Köp", "1", "100", stamp=f"2023-02-0{i}T12:00", cash_charge="5", charge_category=category
                ).status_code,
                303,
            )
        self.assertEqual(self.report(year=2023)["cost"], 400)
        self.assertIn("hör direkt till köpet", self.client.get("/deklaration?year=2023", auth=self.auth).text)
        for day, kind, units, value, fee, fee_value in (
            (1, "Sälj", "1", "150", "0.1", "12"),
            (8, "Egen flytt", "", "", "0.1", "8"),
            (15, "Avgift", "", "", "0.1", "10"),
        ):
            self.assertEqual(
                self.post(
                    kind, units, value, stamp=f"2024-06-{day:02d}T12:00", fee=fee, fee_value=fee_value
                ).status_code,
                303,
            )
        data = self.report()
        self.assertEqual((data["opening"], data["qty"], data["cost"]), (4, D("2.7"), 270))
        self.assertEqual((data["fees"], data["sold"]), (D("0.3"), 1))
        self.assertEqual((data["price"], data["basis"], data["gain"], data["loss"]), (168, 130, 40, 2))
        self.assertEqual(self.report(year=2025)["opening"], D("2.7"))
