from contextlib import closing
import csv
from io import BytesIO, StringIO
import re
from unittest import TestCase
from zipfile import ZipFile

from openpyxl import load_workbook
from app import archive, reports, web
from tests import test_journal, test_years


class Reports(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post
    mark = test_years.YearMarks.mark
    url = "/rapporter?year=2024"

    def fields(self, url):
        response = self.client.get(url, auth=self.auth)
        self.assertEqual(response.status_code, 200)
        return {
            key: re.search(f'name="{key}" value="([^"]+)"', response.text)[1] for key in ("token", "revision")
        }

    def download(self, kind, url=None, status=200, **extra):
        url = url or self.url
        data = dict(self.fields(url), format=kind)
        data.update(extra)
        with self.client.post(url, data=data, auth=self.auth) as response:
            self.assertEqual(response.status_code, status)
            if status == 200:
                self.assertIn("attachment", response.headers["Content-Disposition"])
            return response.data

    def test_scoped_journal_carries_opening_and_excludes_future(self):
        for kind, n, amount, year, coin in [
            ("Köp", "2", "400", 2023, "BTC"),
            ("Köp", "1", "700", 2024, "SOL"),
            ("Sälj", "0.5", "300", 2024, "BTC"),
            ("Köp", "1", "800", 2025, "BTC"),
        ]:
            self.assertEqual(
                self.post(kind, n, amount, stamp=f"{year}-05-02T15:11", asset=coin).status_code, 303
            )
        url = self.url + "&asset=BTC"
        rows = list(csv.DictReader(StringIO(self.download("csv", url).decode("utf-8-sig")), delimiter=";"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Resultat SEK"], "200,00")
        book = load_workbook(BytesIO(self.download("xlsx", url)))
        self.assertNotIn("SOL", book.sheetnames)
        self.assertEqual(book["Saldoavstämning"]["B2"].value, 2)
        self.assertEqual(book["Saldoavstämning"]["C2"].value, 1.5)
        self.assertEqual(book["Beräkningar"]["H2"].value, 200)
        self.assertEqual(book["Journal"].max_row, 2)
        self.assertEqual(book["Saknade original"].max_row, 2)
        self.assertTrue(self.download("pdf", url).startswith(b"%PDF"))
        with ZipFile(BytesIO(self.download("zip"))) as z:
            self.assertEqual(z.read("Journal-2024-BTC-SOL.csv"), self.download("csv"))
            self.assertIn("CSV/Öppna frågor till och med året.csv", z.namelist())
            self.assertFalse(any(n.startswith("K4-D-") for n in z.namelist()))
        self.mark(2024)
        with ZipFile(BytesIO(self.download("zip", url))) as z:
            self.assertTrue(z.read("K4-D-2024-BTC.pdf").startswith(b"%PDF"))

    def test_private_originals_opt_in_scope_and_integrity(self):
        self.post("Köp", "1", "120")
        self.post("Köp", "2", "123", asset="SOL")
        with closing(web.connect()) as db, db:
            key, _ = archive.save(db, "demo.csv", b"example")
            archive.link(db, key, "event", 1)
            other, _ = archive.save(db, "demo.csv", b"second")
            archive.link(db, other, "event", 2)
        url = self.url + "&asset=BTC"
        with ZipFile(BytesIO(self.download("zip", url))) as z:
            self.assertFalse(any(n.startswith("Underlag/") for n in z.namelist()))
        with ZipFile(BytesIO(self.download("zip", url, original=key))) as z:
            self.assertEqual(z.read("Underlag/001-demo.csv"), b"example")
            self.assertEqual(len(z.read("CSV/Saknade original.csv").splitlines()), 1)
        for selection in ([key, key], [other]):
            self.download("zip", url, status=409, original=selection)
        with closing(web.connect()) as db, db:
            archive.attach(db)
            db.execute("UPDATE vault.files SET data=? WHERE digest=?", (b"damaged", key))
        self.assertIn("Exporten avbröts", self.download("zip", url, status=409, original=key).decode())

    def test_stale_selection_and_validation(self):
        rev = self.fields(self.url)["revision"]
        self.post("Köp", "1", "80")
        self.assertIn("Underlaget har ändrats", self.download("zip", status=409, revision=rev).decode())
        self.download("csv", status=403, token="invalid")
        self.download("other", status=400)
        self.assertEqual(self.client.get(self.url + "&asset=ETH", auth=self.auth).status_code, 400)
        with self.assertRaises(ValueError):
            reports.pick({"docs": [dict(key="a", size=reports.LIMIT + 1)]}, ["a"])

    def test_notes_cannot_add_formulas(self):
        self.post("Köp", "1", "80")
        with closing(web.connect()) as db, db:
            db.execute("INSERT INTO event_notes VALUES (1,?,?,?)", ("=1+1", "@example", '\t+1;"ok"'))
        row = list(csv.reader(StringIO(self.download("csv").decode("utf-8-sig")), delimiter=";"))[-1]
        self.assertEqual(row[-3:], ["'=1+1", "'@example", '\'\t+1;"ok"'])

    def test_transfer_fee_and_confirmed_sek(self):
        self.assertEqual(self.post("Köp", "1", "8", currency="EUR", verified="90").status_code, 303)
        self.assertEqual(self.post("Egen flytt", "", "", fee="0.001", fee_value="4").status_code, 303)
        with ZipFile(BytesIO(self.download("zip"))) as z:

            def table(name):
                return list(
                    csv.reader(StringIO(z.read("CSV/" + name + ".csv").decode("utf-8-sig")), delimiter=";")
                )

            self.assertEqual(table("Kurser")[1][3:5], ["EUR", ""])
            self.assertEqual(table("Egna överföringar")[1][4:], ["", "0,00100000"])
            self.assertEqual(len(table("Avgifter")), 2)

    def test_complete_year_includes_register_status_and_only_scoped_files(self):
        self.post("Köp", "1", "120")
        self.post("Köp", "2", "123", asset="SOL")
        self.post("Köp", "3", "100", stamp="2023-01-03T11:00")
        with closing(web.connect()) as db, db:
            for index in range(1,4):
                key, _ = archive.save(db, "a\u030ar.csv", str(index).encode())
                archive.link(db, key, "event", index)
        with ZipFile(BytesIO(self.download("annual"))) as z:
            names = [name for name in z.namelist() if name.startswith("Underlag/")]
            self.assertEqual(sorted(z.read(n) for n in names), [b"1", b"2"])
            self.assertTrue(all(n.endswith("år.csv") for n in names))
            for n in ["Originalregister","Granskning","Avgifter","K4-utkast"]:
                self.assertIn(f"CSV/{n}.csv", z.namelist())
            self.assertEqual(z.read("CSV/Granskning.csv").count(b"Ej verifierad"), 2)
            self.assertEqual(len(z.read("CSV/Originalregister.csv").splitlines()), 3)
            self.assertFalse(any(n.startswith("K4-D-") for n in z.namelist()))
        with ZipFile(BytesIO(self.download("annual", self.url + "&asset=SOL"))) as z:
            self.assertEqual([z.read(n) for n in z.namelist() if n.startswith("Underlag/")], [b"2"])
