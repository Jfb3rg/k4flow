from decimal import Decimal as D
import re
import shutil
import socket
import subprocess
from unittest import TestCase, skipUnless
from unittest.mock import patch

from app import reportpdf
from app.declarations import RULE
from app.ledger import report

HEADERS = ("Datum", "ID", "Tillgång", "Typ", "Antal", "Avgift", "Belopp", "Valuta", "SEK", "Saldo")


def event(stamp, asset, kind, atoms, sek, fee=0, fee_value="0"):
    return dict(stamp=stamp, asset=asset, kind=kind, atoms=str(atoms), sek=sek,
                fee_atoms=str(fee), fee_value=fee_value, legacy=None)


def bitcoin():
    return report([
        event("2024-02-01 12:00:00", "BTC", "Köp", 200000000, "200000"),
        event("2025-02-01 12:00:00", "BTC", "Sälj", 50000001, "81234.56"),
        event("2025-03-01 12:00:00", "BTC", "Sälj", 50000000, "40000", 1000, "1"),
    ], 2025)


def solana():
    return report([
        event("2025-01-05 12:00:00", "SOL", "Köp", 10123456789, "15000"),
        event("2025-06-01 12:00:00", "SOL", "Sälj", 1000000001, "1000"),
    ], 2025)


def journal(count):
    return [
        (f"2025-01-01 {n // 60 % 24:02}:{n % 60:02}", n, "BTC", "Köp", D("0.00000001") * n,
         None, D("1234.50"), "USD", D("12999.123456789"), D("1.00000000") + n)
        for n in range(1, count + 1)
    ]


def text(pdf):
    raw = subprocess.run(["pdftotext", "-layout", "-", "-"], input=pdf, stdout=subprocess.PIPE, check=True)
    return raw.stdout.decode()


def flat(value):
    return re.sub(r"\s+", " ", value)


def page_count(pdf):
    return len(re.findall(rb"/Type /Page\b", pdf))


class Formatting(TestCase):
    def test_numbers_keep_every_decimal(self):
        for value, expected in [
            ("1234567.123456789012345678901234567890123", "1 234 567,123456789012345678901234567890123"),
            ("-1234.50", "-1 234,50"), ("-0.00", "0,00"), ("1E+3", "1 000"), ("1E-9", "0,000000001"),
        ]:
            self.assertEqual(reportpdf.text_of(D(value)), expected)
        self.assertEqual([reportpdf.text_of(v) for v in (None, "", 12345, 0)], ["–", "–", "12345", "0"])

    def test_wrap_keeps_text_and_width(self):
        source = "Kort text " + "a1b2" * 40 + " slut på   raden"
        lines = reportpdf.wrap(source, reportpdf.REGULAR, 8, 70)
        self.assertEqual("".join(lines).replace(" ", ""), source.replace(" ", ""))
        self.assertTrue(all(reportpdf.measure(line, reportpdf.REGULAR, 8) <= 70 for line in lines))
        self.assertEqual(reportpdf.wrap("a\n\nb", reportpdf.REGULAR, 8, 70), ["a", "", "b"])

    def test_columns_fill_the_page_and_keep_amounts(self):
        for wanted, numeric in [([50, 60], [False, True]), ([900, 80, 700], [False, True, False]),
                                ([500, 500, 500], [True] * 3)]:
            widths = reportpdf.column_widths(wanted, numeric, 770)
            self.assertAlmostEqual(sum(widths), 770)
            self.assertTrue(all(width > 0 for width in widths))
        self.assertEqual(reportpdf.column_widths([900, 80, 700], [False, True, False], 770)[1], 80)

    def test_missing_glyph_is_visible(self):
        self.assertEqual(reportpdf.fitted("Årets kvitto €")[1], reportpdf.REGULAR)
        self.assertEqual(reportpdf.fitted("a\U0001F600")[0], "a[U+1F600]")
        with patch("app.reportpdf.supported", return_value=False):
            self.assertEqual(reportpdf.fitted("Ł"), ("[U+0141]", reportpdf.FALLBACK))


class Document(TestCase):
    def test_pdf_without_network(self):
        rows = [("2025-01-01", '<img src="http://example.invalid/x.png"/> <b> & </para>', None, D(1))]
        with patch.object(socket, "socket", side_effect=AssertionError), \
                patch("urllib.request.urlopen", side_effect=AssertionError):
            pdf = reportpdf.document(2025, {"BTC": bitcoin()}, [("Avgifter", ("A", "B", "C", "D"), rows)])
        self.assertTrue(pdf.startswith(b"%PDF-"))
        self.assertTrue(pdf.rstrip().endswith(b"%%EOF"))
        self.assertNotIn(b"/URI", pdf)
        boxes = set(re.findall(rb"/MediaBox \[ 0 0 (\d+)\S* (\d+)", pdf))
        self.assertEqual(boxes, {(b"595", b"841"), (b"841", b"595")})

    def test_journal_spans_pages(self):
        few, many = [
            page_count(reportpdf.document(2025, {"BTC": bitcoin()}, [("Journal", HEADERS, journal(n))]))
            for n in (3, 300)
        ]
        self.assertGreater(many, few + 5)
        pdf = reportpdf.document(2025, {"BTC": bitcoin()}, [("Journal", HEADERS, journal(3))])
        self.assertGreater(len(set(re.findall(rb"/Dest \[\s*(\d+) 0 R", pdf))), 1)

    def test_incomplete_input_is_refused(self):
        with self.assertRaises(ValueError):
            reportpdf.document(2025, {"BTC": bitcoin()}, [("Journal", HEADERS, [("2025-01-01", 1)])])
        with self.assertRaises(ValueError):
            reportpdf.document(2025, {}, [])


@skipUnless(shutil.which("pdftotext"), "pdftotext saknas")
class Content(TestCase):
    def test_summary_balances_and_groups(self):
        pdf = reportpdf.document(2025, {"SOL": solana(), "BTC": bitcoin()}, [], "2026-03-02")
        page = flat(text(pdf))
        for value in (
            "Årsrapport 2025", "UTKAST", "Lokalt klarmarkerat 2026-03-02", "Regelversion " + RULE,
            "ingen bekräftelse på inlämning", "Årssammanfattning", "Saldon", "K4-grupper",
            "BTC + SOL", "Ingående saldo 2,00000000", "Utgående saldo 0,99998999 9,123456788",
            "BTC Vinst 0,50000001 81 234,56 50 000,00 31 234,56 0,00",
        ):
            self.assertIn(value, page)
        self.assertNotRegex(page.lower(), r"\binlämnad|\binskickad|har lämnats")

    def test_single_coin(self):
        page = flat(text(reportpdf.document(2025, {"SOL": solana()}, [])))
        self.assertNotIn("BTC", page)
        self.assertIn("Inte klarmarkerat", page)
        self.assertIn("SOL Förlust 1,000000001 1 000,00 1 481,71 0,00 481,71", page)

    def test_no_disposals_or_rows(self):
        data = report([event("2025-01-05 12:00:00", "SOL", "Köp", 10, "1")], 2025)
        page = text(reportpdf.document(2025, {"SOL": data}, [("Avgifter", ("A", "B", "C", "D"), [])]))
        self.assertIn("Inga bokförda avyttringar under året.", page)
        self.assertIn("Inga poster.", page)

    def test_every_transaction_header_and_page_number(self):
        pdf = reportpdf.document(2025, {"BTC": bitcoin()}, [("Journal", HEADERS, journal(300))])
        pages = text(pdf).split("\f")[:-1]
        self.assertEqual(len(pages), page_count(pdf))
        for i, page in enumerate(pages, 1):
            self.assertIn(f"Sida {i} av {len(pages)}", page)
            self.assertIn("UTKAST", page)
            self.assertIn(RULE, page)
        landscape = [page for page in pages if "Journal" in page]
        for page in landscape:
            self.assertRegex(page, r"\s+".join(HEADERS))
        ids = [int(n) for page in landscape for n in re.findall(r"^\s*2025-01-01 \d\d:\d\d\s+(\d+)\s+BTC", page, re.M)]
        self.assertEqual(ids, list(range(1, 301)))
        self.assertEqual("".join(landscape).count("12 999,123456789"), 300)

    def test_long_text_continues_across_pages(self):
        words = [f"ord{n:05}" for n in range(6000)]
        txid = "0123456789abcdef" * 4
        rows = [("2025-01-01", " ".join(words), D("1.5"), None), ("2025-01-02", txid, D(2), "Łódź <b>")]
        pdf = reportpdf.document(2025, {"BTC": bitcoin()},
                                 [("Anteckningar", ("Datum", "Text", "Antal", "Övrigt"), rows)])
        content = text(pdf)
        self.assertEqual(re.findall(r"ord\d{5}", content), words)
        self.assertIn(txid, content)
        self.assertIn("Łódź <b>", content)
        self.assertGreater(content.count("Anteckningar (fortsättning)"), 1)
