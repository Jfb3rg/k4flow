"""Synthetic files only. No real amounts, addresses, ids or hashes."""

import hashlib
import shutil
from decimal import Decimal as D
from unittest import TestCase, skipUnless
from unittest.mock import patch

from app import documents, flow_readers as fr

TX = "ab" * 32
ADDR = "bc1q" + "x" * 38
WID = "00000000-1111-2222-3333-444444444444"
UTC = "GMT+0000 (Coordinated Universal Time)"
KEYS = {"wallet", "kind", "date", "qty", "fee", "sek", "txid"}


def safello(*rows):
    return "\n".join([";".join(fr.SAFELLO), *rows]).encode()


def srow(**change):
    row = dict(
        amount="0.01",
        completed=f"Mon Jan 01 2024 12:05:00 {UTC}",
        created=f"Mon Jan 01 2024 12:00:00 {UTC}",
        currency="BTC",
        fee="0",
        fiat_currency="SEK",
        fiat_fee="0",
        fiat_gross_amount="4000.5",
        status="COMPLETED",
        tx_address="",
        tx_hash="",
        type="BUY",
        order_id="TEST001",
        wallet_id=WID,
    )
    return ";".join({**row, **change}[k] for k in fr.SAFELLO)


def sout(**change):
    return srow(
        **{
            **dict(
                amount="-0.009",
                fee="0.001",
                fiat_fee="400",
                type="WITHDRAWAL",
                order_id="",
                tx_address=ADDR,
                tx_hash=TX,
            ),
            **change,
        }
    )


REJECTED = dict(
    amount="0",
    completed="",
    fiat_gross_amount="",
    status="REJECTED",
    order_id="TEST002",
)


def quickbit(*rows):
    return "\n".join([",".join(fr.QUICKBIT), *rows]).encode()


QBUY = "testid1,2024-02-01 23:30:00,500,SEK,0.001,BTC,,,Bought 0.001 BTC for 500 SEK,"
QOUT = f"testid2,2024-02-02 10:00:00,0.0005,BTC,,,,,Sent 0.0005 BTC ,{TX}"

PROTON = """\
                                  Account statement
                            Report export date: May 5, 2024

Total account value
0.02000000 BTC         1,200.00 SEK

Primary BTC balance
0.02000000 BTC         1,200.00 SEK
3 transactions found

 Date                                   Transaction type Amount          Account balance
 May 4, 2024                            Sent              0.01000000 BTC 0.02000000 BTC
                                                          (600.00 SEK)   (1,200.00 SEK)
 May 2, 2024                            Received          0.02500000 BTC 0.03000000 BTC
                                                          (1,500.00 SEK) (1,800.00 SEK)
 May 2, 2024                            Received          0.00500000 BTC 0.00500000 BTC
                                                          (300.00 SEK)   (300.00 SEK)

                                        Proton Wallet
\f"""


def pdf(text):
    """Smallest possible PDF with one fixed-width text line per row."""
    body = (
        b"BT /F1 7 Tf 9 TL 20 800 Td "
        + b" ".join(
            b"("
            + line.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)").encode()
            + b") Tj T*"
            for line in text.replace("\f", "").splitlines()
        )
        + b" ET"
    )
    parts = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>stream\n%s\nendstream" % (len(body), body),
        b"<</Type/Font/Subtype/Type1/BaseFont/Courier>>",
    ]
    out, places = b"%PDF-1.4\n", []
    for i, part in enumerate(parts, 1):
        places.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, part)
    table = b"".join(b"%010d 00000 n \n" % p for p in places)
    return (
        out
        + b"xref\n0 6\n0000000000 65535 f \n%strailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF"
        % (table, len(out))
    )


class Base(TestCase):
    def bad(self, data, name="x.csv", match=""):
        with self.assertRaisesRegex(ValueError, match):
            fr.parse(data, name)


class Safello(Base):
    def test_buy_and_withdrawal(self):
        out, buy = fr.parse(safello(sout(), srow()), "x.csv")
        self.assertEqual(
            buy,
            dict(
                wallet="Safello",
                kind="buy",
                date="2024-01-01",
                qty=D("0.01"),
                fee=D(0),
                clock="2024-01-01 13:05",
                sek=D("4000.5"),
                fee_sek=D(0),
                order_ref=hashlib.sha256(b"TEST001").hexdigest()[:32],
                txid="",
            ),
        )
        self.assertEqual(
            out,
            dict(
                wallet="Safello",
                kind="out",
                date="2024-01-01",
                qty=D("0.01"),
                fee=D("0.001"),
                clock="2024-01-01 13:05",
                fee_sek=D("400"),
                sek=None,
                txid=TX,
            ),
        )
        self.assertEqual(set(out), KEYS | {"fee_sek", "clock"})

    def test_fee_may_exceed_a_small_withdrawal(self):
        row = fr.parse(safello(sout(amount="-0.0001", fee="0.0002")), "x.csv")[0]
        self.assertEqual((row["qty"], row["fee"]), (D("0.0003"), D("0.0002")))

    def test_date_is_stockholm_time_winter_and_summer(self):
        for month, clock, expected in (
            ("Mon Jan 01", "22:59:59", "2024-01-01"),
            ("Mon Jan 01", "23:00:00", "2024-01-02"),
            ("Mon Jul 01", "21:59:59", "2024-07-01"),
            ("Mon Jul 01", "22:00:00", "2024-07-02"),
        ):
            stamp = f"{month} 2024 {clock} {UTC}"
            self.assertEqual(
                fr.parse(safello(srow(created=stamp, completed=stamp)), "x.csv")[0][
                    "date"
                ],
                expected,
            )

    def test_stated_offset_is_used(self):
        stamp = "Tue Jan 02 2024 00:30:00 GMT+0200 (Eastern European Standard Time)"
        self.assertEqual(
            fr.parse(safello(srow(created=stamp, completed=stamp)), "x.csv")[0]["date"],
            "2024-01-01",
        )

    def test_rejected_is_skipped(self):
        self.assertEqual(len(fr.parse(safello(srow(**REJECTED), srow()), "x.csv")), 1)
        self.assertEqual(fr.parse(safello(srow(**REJECTED)), "x.csv"), [])
        self.bad(safello(srow(**{**REJECTED, "amount": "0.01"})), match="nekat")

    def test_unexpected_values_stop_the_file(self):
        for change in (
            dict(currency="ETH"),
            dict(fiat_currency="EUR"),
            dict(status="PENDING"),
            dict(type="SELL"),
            dict(amount="-0.01"),
            dict(amount="0"),
            dict(amount="1e-7"),
            dict(amount="0,01"),
            dict(amount="0.000000001"),
            dict(fee="0.001"),
            dict(fiat_gross_amount=""),
            dict(fiat_gross_amount="0"),
            dict(order_id=""),
            dict(tx_hash=TX),
            dict(wallet_id="x"),
            dict(completed=""),
            dict(completed="2024-01-01 12:05:00"),
            dict(completed=f"Tue Jan 01 2024 12:05:00 {UTC}"),
            dict(completed=f"Fri Feb 30 2024 12:05:00 {UTC}"),
            dict(completed=f"Mon Jan 01 2024 11:00:00 {UTC}"),
        ):
            with self.subTest(change):
                self.bad(safello(srow(**change)), match="Safello, rad 2")
        for change in (
            dict(amount="0.009"),
            dict(tx_hash="ab"),
            dict(tx_address=""),
            dict(fee="1"),
            dict(order_id="TEST001"),
        ):
            with self.subTest(change):
                self.bad(safello(sout(**change)), match="Safello, rad 2")

    def test_duplicates(self):
        self.bad(safello(srow(), srow()), match="två gånger")
        self.bad(safello(sout(), sout()), match="två gånger")
        self.assertEqual(
            len(fr.parse(safello(sout(), sout(amount="-0.008")), "x.csv")), 2
        )


class QuickBit(Base):
    def test_buy_and_send(self):
        buy, out = fr.parse(quickbit(QBUY, QOUT), "x.CSV")
        self.assertEqual(
            buy,
            dict(
                wallet="QuickBit",
                kind="buy",
                date="2024-02-01",
                qty=D("0.001"),
                fee=None,
                clock="2024-02-01 23:30",
                sek=D(500),
                txid="",
            ),
        )
        self.assertEqual(
            out,
            dict(
                wallet="QuickBit",
                kind="out",
                date="2024-02-02",
                qty=D("0.0005"),
                fee=None,
                clock="2024-02-02 10:00",
                sek=None,
                txid=TX,
            ),
        )

    def test_unexpected_values_stop_the_file(self):
        for row in (
            QBUY.replace("for 500", "for 501"),
            QBUY.replace("500", "0"),
            QBUY.replace("SEK", "EUR"),
            QBUY + TX,
            QBUY.replace("2024-02-01", "2024-02-30"),
            QBUY.replace(" 23:30:00", ""),
            QBUY.replace("2024", "2999"),
            QBUY.replace("testid1", ""),
            QOUT.replace("Sent 0.0005", "Sent 0.0006"),
            QOUT.replace(TX, ""),
            QOUT.replace("BTC", "SOL"),
            QOUT.replace("BTC,,,,,", "BTC,,,0.0001,BTC,"),
            f"testid3,2024-02-02 10:00:00,,,0.1,BTC,,,Got 0.1 BTC,{TX}",
        ):
            with self.subTest(row):
                self.bad(quickbit(row), match="QuickBit, rad 2")
        self.bad(quickbit(QBUY, QBUY), match="två gånger")


class Csv(Base):
    def test_layout(self):
        self.assertEqual(
            len(
                fr.parse(
                    b"\xef\xbb\xbf"
                    + safello(srow()).replace(b"\n", b"\r\n")
                    + b"\r\n\r\n",
                    "x.csv",
                )
            ),
            1,
        )
        for data in (
            b"a,b\n1,2",
            safello(srow()).replace(b"wallet_id", b"wallet"),
            quickbit(QBUY).replace(b"ID,", b"Id,", 1),
        ):
            self.bad(data, match="känns inte igen")
        self.bad(safello(srow() + ";x"), match="kolumner")
        self.bad(safello(srow(), "0.01;x"), match="Rad 3: fel antal kolumner")
        self.bad(safello(), match="inga händelser")
        self.bad(safello(srow(order_id='"TEST')), match="skadad")
        self.bad(safello(srow()) + b"\xff", match="UTF-8")

    def test_file_type_and_size(self):
        self.bad(b"", match="tom")
        self.bad(b"x" * (fr.MAX_SIZE + 1), match="stor")
        for data, name in (
            (safello(srow()), "x.pdf"),
            (b"%PDF-1.4", "x.csv"),
            (safello(srow()), "x.xlsx"),
            (safello(srow()), ""),
        ):
            self.bad(data, name, "Välj en CSV-fil")


class Proton(Base):
    def read(self, text):
        with patch.object(fr, "_pdf_text", return_value=text):
            return fr.parse(b"%PDF-", "x.pdf")

    def check(self, rows):
        self.assertEqual(
            [(r["kind"], r["date"], r["qty"]) for r in rows],
            [
                ("out", "2024-05-04", D("0.01")),
                ("in", "2024-05-02", D("0.025")),
                ("in", "2024-05-02", D("0.005")),
            ],
        )
        for r in rows:
            self.assertEqual(
                (set(r), r["wallet"], r["fee"], r["sek"], r["txid"]),
                (KEYS, "Proton", None, None, ""),
            )

    def test_rows(self):
        self.check(self.read(PROTON))

    def test_table_continues_on_next_page(self):
        head = next(line for line in PROTON.splitlines() if "Transaction type" in line)
        self.check(
            self.read(
                PROTON.replace(
                    " May 2, 2024", f"Proton Wallet\n\f{head}\n May 2, 2024", 1
                )
            )
        )

    def test_changed_content_stops_the_file(self):
        last = PROTON[PROTON.rindex(" May 2") : PROTON.rindex("(300.00 SEK)") + 12]
        for old, new in (
            ("Proton Wallet", "Other Wallet"),
            ("Account statement", "Receipt"),
            ("3 transactions", "4 transactions"),
            ("3 transactions found", ""),
            ("Date  ", "Day   "),
            (last, ""),
            ("Sent    ", "Swapped "),
            ("May 4", "May 1"),
            ("May 4", "May 32"),
            ("0.01000000", "0.01000001"),
            ("(600.00 SEK)", ""),
            ("0.02000000 BTC     ", "0.03000000 BTC     "),
            ("Primary BTC balance", "Savings balance"),
            ("(300.00 SEK)   (300.00 SEK)", "(300.00 SEK)   (300.00 SEK)\nNote"),
        ):
            with self.subTest(old=old, new=new):
                self.assertIn(old, PROTON)
                with self.assertRaisesRegex(ValueError, "Proton"):
                    self.read(PROTON.replace(old, new))

    def test_partial_history_is_refused(self):
        text = PROTON[: PROTON.rindex(" May 2")] + "Proton Wallet"
        with self.assertRaisesRegex(ValueError, "hela historiken"):
            self.read(text.replace("3 transactions", "2 transactions"))

    @skipUnless(
        shutil.which("pdftotext") and shutil.which("prlimit"), "pdftotext saknas"
    )
    def test_real_pdf(self):
        self.check(fr.parse(pdf(PROTON), "x.pdf"))
        self.bad(pdf("Something else"), "x.pdf", "känns inte igen")
        self.bad(b"%PDF-1.4 broken", "x.pdf", "kunde inte läsas")

    def test_busy(self):
        with documents.LIMIT:
            self.bad(b"%PDF-", "x.pdf", "En annan fil")
