"""Numerical reference from Skatteverket, Kryptovalutor, Jonathan's example.

https://www.skatteverket.se/privat/skatter/vardepapper/andratillgangar/kryptovalutor
Reuse the arithmetic with each supported asset. These are synthetic entries.
"""
from contextlib import closing
from decimal import Decimal
from io import BytesIO
import shutil
import subprocess
from unittest import TestCase

from openpyxl import load_workbook

from app import excel, reports, tax, web
from tests import test_journal


class AverageCostReference(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post
    report = test_journal.Journal.report

    def test_journal_and_exports(self):
        operations = [
            ("Köp", "10", "10000"),
            ("Köp", "10", "50000"),
            ("Sälj", "15", "60000"),
            ("Köp", "5", "25000"),
            ("Sälj", "0.345", "2000"),
            ("Sälj", "5", "15000"),
        ]
        for asset in ("BTC", "SOL"):
            with self.subTest(asset=asset):
                for day, (kind, units, sek) in enumerate(operations, 1):
                    response = self.post(kind, units, sek, asset=asset, stamp=f"2024-06-{day:02d}T12:00")
                    self.assertEqual(response.status_code, 303)
                data = self.report(asset)
                self.assertEqual((data["gain"], data["loss"]), (15620, 5000))
                self.assertEqual((data["qty"], data["cost"]), (Decimal("4.655"), 18620))
                self.assertEqual(tax.estimate(data["gain"], data["loss"])["deductible"], 3500)
                following = self.report(asset, 2025)
                self.assertEqual((following["opening"], following["cost"]), (data["qty"], data["cost"]))
                with closing(web.connect()) as db:
                    portfolio = {asset: data}
                    book = excel.workbook(db, 2024, portfolio=portfolio)
                    pdf = reports.k4_document(db, 2024, portfolio, {"date": "2025-01-02"}, 2026)
                with closing(load_workbook(BytesIO(book))) as wb:
                    self.assertEqual(list(wb["K4 per grupp"].values)[1:], [
                        (2024, asset, "Vinst", 15.345, 62000, 46380, 15620, 0),
                        (2024, asset, "Förlust", 5, 15000, 20000, 0, 5000),
                    ])
                self.assertTrue(pdf.startswith(b"%PDF"))
                if shutil.which("pdftotext"):
                    extracted = subprocess.run(
                        ["pdftotext", "-layout", "-", "-"], input=pdf, capture_output=True, check=True
                    )
                    text = " ".join(extracted.stdout.decode().split())
                    self.assertIn(f"{asset} Vinst 15,345 62 000,00 46 380,00 15 620,00 0,00", text)
                    self.assertIn(f"{asset} Förlust 5 15 000,00 20 000,00 0,00 5 000,00", text)
