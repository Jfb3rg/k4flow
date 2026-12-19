"""Importläsare med syntetiska filer. Inga nätanrop och inga riktiga konton."""
from datetime import datetime, timezone
from decimal import Decimal
from io import BytesIO
from unittest import TestCase, skipUnless
import zipfile
from zoneinfo import ZoneInfo

from app.readers import number, parse

try:
    from openpyxl import Workbook
except ImportError:
    Workbook = None

TZ = ZoneInfo("Europe/Stockholm")
HEX_A, HEX_B, HEX_C = "a" * 64, "b" * 64, "c" * 64
SIG = "5h" + "x" * 86
KEYS = {"source", "asset", "timestamp", "kind", "atoms", "fee", "original", "currency", "txid", "ref"}


def utc(*args):
    return int(datetime(*args, tzinfo=timezone.utc).timestamp())


def local(*args):
    return int(datetime(*args, tzinfo=TZ).timestamp())


def csv(*lines):
    return ("\n".join(lines) + "\n").encode()


def xlsx(build):
    book = Workbook()
    book.remove(book.active)
    build(book)
    out = BytesIO()
    book.save(out)
    return out.getvalue()


class Base(TestCase):
    def read(self, data, name="fil.csv"):
        rows = parse(data, name)
        for row in rows:
            if row["source"] == "Krypto-K4":
                self.assertRegex(row["line"], r"^Blad (BTC|SOL), rad [0-9]+$")
            self.assertEqual(set(row)-{"review", "line"}, KEYS)
            if "review" in row:
                self.assertIs(row["review"],True)
                self.assertEqual(row["kind"],"Sälj")
            self.assertIn(row["asset"], ("BTC", "SOL"))
            self.assertIn(row["kind"], ("Köp", "Sälj", "Startsaldo", "Avgift", "Egen flytt", "Okänd"))
            self.assertIn(row["currency"], ("SEK", "USD", "EUR"))
            for key in ("timestamp", "atoms", "fee"):
                self.assertIs(type(row[key]), int)
            self.assertGreater(row["atoms"], 0)
            self.assertGreaterEqual(row["fee"], 0)
            for key in ("source", "original", "txid", "ref"):
                self.assertIsInstance(row[key], str)
            if row["original"]:
                self.assertGreater(Decimal(row["original"]), 0)
        return rows

    def fails(self, data, text, name="fil.csv"):
        with self.assertRaises(ValueError) as caught:
            parse(data, name)
        self.assertIn(text, str(caught.exception))
        return str(caught.exception)

    def pick(self, row, *keys):
        return tuple(row[k] for k in keys)


EXODUS = ("DATE,TYPE,FROMPORTFOLIO,TOPORTFOLIO,OUTAMOUNT,OUTCURRENCY,FEEAMOUNT,FEECURRENCY,TOADDRESS,"
          "OUTTXID,OUTTXURL,INAMOUNT,INCURRENCY,INTXID,INTXURL,ORDERID,PERSONALNOTE")


def exodus(date, typ, out="", outcur="", fee="", feecur="", outtx="", inn="", incur="", intx="", order=""):
    return ",".join([date, typ, "", "", out, outcur, fee, feecur, "", outtx, "", inn, incur, intx, "", order, ""])


class Exodus(Base):
    def test_directions_fees_and_exchange(self):
        rows = self.read(csv(
            EXODUS,
            exodus("2024-03-01T10:00:00.000Z", "deposit", inn="0.015", incur="BTC", intx=HEX_A.upper()),
            exodus("2024-03-02T10:00:00Z", "withdrawal", "-0.01", "BTC", "-0.00002", "BTC", HEX_B),
            exodus("2024-03-03T10:00:00Z", "withdrawal", "0", "BTC", "-0.00001", "BTC", HEX_C),
            exodus("2024-03-04T10:00:00Z", "exchange", "-0.001", "BTC", "-0.00001", "BTC", HEX_A,
                   "1.5", "SOL", SIG, "ord-1"),
            exodus("2024-03-05T10:00:00Z", "withdrawal", "-25", "USDCSOL", "-0.000005", "SOL", SIG),
            exodus("Fri Mar 01 2024 11:00:00 GMT+0100 (Central European Standard Time)", "deposit",
                   inn="2", incur="SOL"),
        ))
        got = [self.pick(r, "asset", "kind", "atoms", "fee", "original", "txid", "ref") for r in rows]
        self.assertEqual(got, [
            ("BTC", "Köp", 1_500_000, 0, "", HEX_A, ""),
            ("BTC", "Sälj", 1_000_000, 2000, "", HEX_B, ""),
            ("BTC", "Avgift", 1000, 0, "", HEX_C, ""),
            ("BTC", "Sälj", 100_000, 1000, "", HEX_A, "ord-1"),
            ("SOL", "Köp", 1_500_000_000, 0, "", SIG, "ord-1"),
            ("SOL", "Avgift", 5000, 0, "", SIG, ""),
            ("SOL", "Köp", 2_000_000_000, 0, "", "", ""),
        ])
        self.assertEqual(rows[0]["timestamp"], utc(2024, 3, 1, 10))
        self.assertEqual(rows[-1]["timestamp"], utc(2024, 3, 1, 10))
        self.assertEqual({r["source"] for r in rows}, {"Exodus"})

    def test_rejects_unknown_or_incomplete(self):
        cases = [
            (exodus("2024-03-01T10:00:00Z", "deposit", inn="1", incur="ETH"), "ETH"),
            (exodus("2024-03-01 10:00:00", "deposit", inn="1", incur="BTC"), "tidszon saknas"),
            (exodus("2024-03-01T10:00:00Z", "stake", inn="1", incur="SOL"), "typen 'stake' är okänd"),
            (exodus("2024-03-01T10:00:00Z", "deposit", fee="0.1", feecur="BTC", inn="1", incur="BTC"),
             "insättning med avgift"),
            (exodus("2024-03-01T10:00:00Z", "withdrawal", "-1", "BTC", "-0.1", "ETH"), "avgift i 'ETH'"),
            (exodus("2024-03-01T10:00:00Z", "withdrawal", "-0.123456789", "BTC"), "fler än 8 decimaler"),
            (exodus("2024-03-01T10:00:00Z", "deposit", inn="1", incur="BTC", intx="inte-ett-id"),
             "transaktions-ID"),
            (exodus("", "deposit", inn="1", incur="BTC"), "datum saknas"),
        ]
        for line, text in cases:
            with self.subTest(text):
                message = self.fails(csv(EXODUS, line), text)
                self.assertTrue(message.startswith("Exodus rad 2:"), message)


MOONPAY = ("id,createdAt,updatedAt,status,operation,baseCurrency,baseCurrencyAmount,quoteCurrency,"
           "quoteCurrencyAmount,feeAmount,extraFeeAmount,networkFeeAmount,cryptoTransactionId")


class MoonPay(Base):
    FILE = csv(
        MOONPAY,
        f"mp-1,2024-01-10T09:00:00.000Z,x,completed,buy,sek,1000,btc,0.0025,39.9,10,5.1,{HEX_A}",
        "mp-2,2024-01-11T09:00:00Z,x,completed,buy,usd,100,sol,1.25,3.99,,0.01,",
        "mp-3,2024-01-11T09:00:00Z,x,completed,buy,eur,90,btc,0.0025,3.5,0,0,",
        "mp-4,2024-01-12T09:00:00Z,x,completed,sell,btc,0.001,sek,450.25,5,0,0,",
    )

    def test_three_currencies_fees_and_sell(self):
        rows = self.read(self.FILE)
        got = [self.pick(r, "asset", "kind", "atoms", "fee", "original", "currency", "ref") for r in rows]
        self.assertEqual(got, [
            ("BTC", "Köp", 250_000, 0, "1055", "SEK", "mp-1"),
            ("SOL", "Köp", 1_250_000_000, 0, "104", "USD", "mp-2"),
            ("BTC", "Köp", 250_000, 0, "93.5", "EUR", "mp-3"),
            ("BTC", "Sälj", 100_000, 0, "450.25", "SEK", "mp-4"),
        ])
        self.assertEqual(rows[0]["txid"], HEX_A)
        self.assertEqual(rows[0]["timestamp"], utc(2024, 1, 10, 9))

    def test_reading_twice_is_identical(self):
        self.assertEqual(self.read(self.FILE), self.read(self.FILE))

    def test_human_headers(self):
        rows = self.read(csv(
            "Id;Created At;Status;Base Currency;Base Currency Amount;Quote Currency;Quote Currency Amount;Fee Amount",
            "mp-9;2024-01-10T09:00:00Z;Completed;SEK;500;BTC;0.001;20",
        ))
        self.assertEqual(self.pick(rows[0], "kind", "atoms", "original"), ("Köp", 100_000, "520"))

    def test_rejects(self):
        cases = [
            ("mp-5,2024-01-10T09:00:00Z,x,failed,buy,sek,1000,btc,0.0025,0,0,0,", "status 'failed'"),
            ("mp-5,2024-01-10T09:00:00Z,x,completed,buy,sek,1000,eth,0.1,0,0,0,", "valutaparet"),
            ("mp-5,2024-01-10T09:00:00Z,x,completed,buy,nok,1000,btc,0.1,0,0,0,", "valutaparet"),
            ("mp-5,2024-01-10T09:00:00Z,x,completed,sell,sek,1000,btc,0.1,0,0,0,", "operation"),
            ("mp-5,2024-01-10T09:00:00Z,x,completed,buy,sek,,btc,0.1,0,0,0,", "baseCurrencyAmount saknas"),
            ("mp-5,2024-01-10T09:00:00Z,x,completed,buy,sek,1000,btc,,0,0,0,", "kryptobeloppet saknas"),
            ("mp-5,2024-01-10T09:00:00Z,x,completed,buy,sek,1 000,btc,0.1,0,0,0,", "inget giltigt tal"),
        ]
        for line, text in cases:
            with self.subTest(text):
                self.fails(csv(MOONPAY, line), text)


RAMP = "ID,Date,Transaction Type,Status,Source Amount,Source Asset,Destination Amount,Destination Asset"


class Ramp(Base):
    FILE = csv(
        RAMP,
        "r-1,2024-05-02T08:00:00Z,BUY,COMPLETED,1100,SEK,0.0015,BTC_BTC",
        "r-2,2024-05-03,BUY,RELEASED,95.5,EUR,0.6,SOLANA_SOL",
        "r-3,2024-05-04T08:00:00+02:00,ONRAMP,COMPLETED,100,USD,0.0016,BTC",
        "r-4,2024-05-05T08:00:00Z,SELL,COMPLETED,0.001,BTC_BTC,700.5,SEK",
    )

    def test_three_currencies(self):
        rows = self.read(self.FILE)
        got = [self.pick(r, "asset", "kind", "atoms", "original", "currency", "ref", "timestamp") for r in rows]
        self.assertEqual(got, [
            ("BTC", "Köp", 150_000, "1100", "SEK", "r-1", utc(2024, 5, 2, 8)),
            ("SOL", "Köp", 600_000_000, "95.5", "EUR", "r-2", local(2024, 5, 3, 12)),
            ("BTC", "Köp", 160_000, "100", "USD", "r-3", utc(2024, 5, 4, 6)),
            ("BTC", "Sälj", 100_000, "700.5", "SEK", "r-4", utc(2024, 5, 5, 8)),
        ])
        self.assertEqual(self.read(self.FILE), rows)

    def test_rejects(self):
        cases = [
            ("r-5,2024-05-02T08:00:00Z,BUY,PENDING,1100,SEK,0.0015,BTC", "status 'PENDING'"),
            ("r-5,2024-05-02 08:00:00,BUY,COMPLETED,1100,SEK,0.0015,BTC", "tidszon saknas"),
            ("r-5,2024-05-02T08:00:00Z,BUY,COMPLETED,0.1,BTC,1100,SEK", "stöds inte för typen"),
            ("r-5,2024-05-02T08:00:00Z,SWAP,COMPLETED,1100,SEK,0.0015,BTC", "typen 'SWAP' är okänd"),
            ("r-5,2024-05-02T08:00:00Z,BUY,COMPLETED,1100,SEK,0.0015,ETH_ETH", "stöds inte"),
            ("r-5,2024-05,BUY,COMPLETED,1100,SEK,0.0015,BTC", "saknar dag"),
        ]
        for line, text in cases:
            with self.subTest(text):
                self.assertTrue(self.fails(csv(RAMP, line), text).startswith("Ramp rad 2:"))


class Table(Base):
    def test_swedish_csv(self):
        rows = self.read(csv(
            "Datum;Typ;Antal BTC;Avgift BTC;Belopp SEK;Txid;Kommentar",
            "2024-06-07 12:00;Köp;0,0015;;1 049,50;;fritext",
            f"2024-06-08 13:00;Sälj;-0,001;0,00001;800;{HEX_B};",
            "2024-06-09;Avgift;;0,00002;;;",
            "2024-06-10 09:00;Uttag;0,002;;;;",
            "2024-06-11 09:00;Mottaget;0,003;;;;",
            "2024-06-12 09:00;Egen flytt;0,004;0,00001;;;",
            ";;;;;;",
        ))
        got = [self.pick(r, "kind", "atoms", "fee", "original", "currency", "txid") for r in rows]
        self.assertEqual(got, [
            ("Köp", 150_000, 0, "1049.5", "SEK", ""),
            ("Sälj", 100_000, 1000, "800", "SEK", HEX_B),
            ("Avgift", 2000, 0, "", "SEK", ""),
            ("Sälj", 200_000, 0, "", "SEK", ""),
            ("Okänd", 300_000, 0, "", "SEK", ""),
            ("Egen flytt", 400_000, 1000, "", "SEK", ""),
        ])
        self.assertTrue(rows[3]["review"])
        self.assertEqual(rows[0]["timestamp"], local(2024, 6, 7, 12))
        self.assertEqual(rows[2]["timestamp"], local(2024, 6, 9, 12))
        self.assertEqual({r["source"] for r in rows}, {"Tabell"})

    def test_asset_and_currency_columns(self):
        rows = self.read(csv(
            "Date,Type,Asset,Amount,Total,Currency,Order ID",
            "2024-12-31T23:30:00Z,buy,SOL,1.000000001,\"1,234.50\",usd,A-1",
            "2025-01-01 00:30,sell,Bitcoin,0.5,10000,EUR,A-2",
        ))
        self.assertEqual([self.pick(r, "asset", "atoms", "original", "currency", "ref") for r in rows], [
            ("SOL", 1_000_000_001, "1234.5", "USD", "A-1"),
            ("BTC", 50_000_000, "10000", "EUR", "A-2"),
        ])
        self.assertEqual(rows[0]["timestamp"], rows[1]["timestamp"])
        self.assertEqual(datetime.fromtimestamp(rows[0]["timestamp"], TZ).year, 2025)

    def test_valuta_column_with_assets_and_sats(self):
        rows = self.read(csv("Tid,Valuta,Satoshi,Köpbelopp SEK", "2024-02-01 10:00,BTC,12345,99"), "x.txt")
        self.assertEqual(self.pick(rows[0], "asset", "atoms", "kind", "original"), ("BTC", 12345, "Okänd", "99"))

    def test_rejects(self):
        cases = [
            (("Datum,Antal BTC,Belopp", "2024-01-01 10:00,1,100"), "valuta saknas"),
            (("Datum,Antal BTC,Avgift", "2024-01-01 10:00,1,0.1"), "avgiftens valuta"),
            (("Datum,Antal BTC,Avgift SEK", "2024-01-01 10:00,1,5"), "avgift i fiatvaluta"),
            (("Datum,Typ,Antal BTC", "2024-01-01 10:00,Staking,1"), "händelsetypen 'Staking' är okänd"),
            (("Datum,Typ,Antal BTC", "2024-01,Köp,1"), "saknar dag"),
            (("Datum,Typ,Antal BTC", "2024-01-01 10:00,Köp,-1"), "köp med utgående"),
            (("Datum,Antal BTC", "2024-01-01 10:00,0.123456789"), "fler än 8 decimaler"),
            (("Datum,Antal BTC,Avgift SOL", "2024-01-01 10:00,1,0"), "blandar BTC och SOL"),
            (("Datum,Antal", "2024-01-01 10:00,1"), "tillgång saknas"),
            (("Datum,Antal BTC", "2024-10-27 02:30,1"), "tvetydigt"),
            (("Datum,Antal BTC", "2024-03-31 02:30,1"), "tvetydigt"),
            (("Datum,Antal BTC", "Summa,1"), "kan inte tolkas"),
            (("Datum,Antal BTC", "2008-12-31 10:00,1"), "utanför"),
            (("Datum,Antal BTC", "2024-01-01 10:00,"), "antal saknas"),
            (("Datum,Typ,Antal BTC,Köpbelopp SEK", "2024-01-01 10:00,Sälj,1,5"), "kan inte anges"),
            (("Datum,Antal BTC,Valuta,Belopp USD", "2024-01-01 10:00,1,SEK,5"), "stämmer inte"),
            (("Datum,Tid,Antal BTC", "2024-01-01,10:00,1"), "flera kolumner"),
            (("Datum;Antal BTC;Txid", "2024-01-01 10:00;1;xyz"), "transaktions-ID"),
            (("Namn,Värde", "a,1"), "Okänt format"),
        ]
        for lines, text in cases:
            with self.subTest(text):
                self.fails(csv(*lines), text)

    def test_row_number_in_message(self):
        message = self.fails(csv("Datum,Antal BTC", "2024-01-01 10:00,1", "2024-01-02 10:00,x"), "inget")
        self.assertTrue(message.startswith("Rad 3:"), message)

    def test_unknown_files(self):
        self.fails(b"", "tom")
        self.fails(b"  \n", "tom")
        self.fails(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 100, ".xls", "gammal.xls")
        self.fails(b"%PDF-1.7 ...", "Filtypen")
        self.fails(b"bara text utan tabell", "Okänt format")
        self.fails(b"a,b\n\"oavslutad", "CSV-filen")
        archive = BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("annat.txt", "x")
        self.fails(archive.getvalue(), "ingen Excel-arbetsbok", "fil.xlsx")

    def test_number_formats(self):
        for raw, expected in [("1 049,50", "1049.50"), ("1.234,5", "1234.5"), ("1,234.5", "1234.5"),
                              ("0,00012", "0.00012"), ("1.234.567", "1234567"), ("−5", "-5"), (2.5, "2.5")]:
            self.assertEqual(number(raw), Decimal(expected))
        for raw in ("1,2,3", "1.2.3", "12,34.5", "abc", "1e5", True):
            with self.subTest(raw), self.assertRaises(ValueError):
                number(raw)
        self.assertEqual(number("1e-8", strict=True), Decimal("1e-8"))
        with self.assertRaises(ValueError):
            number("1,5", strict=True)


KRYPTO_HEAD = ["Datum", "År", "Typ", "Beskrivning", "Köpt/mottaget {a}", "Köpbelopp SEK (inkl. avgifter)",
               "Sålt/skickat {a}", "Nätverksavgift {a}", "Försäljningspris SEK", "Avyttrat {a} totalt",
               "Innehav {a} efter", "Omkostnadsbelopp totalt efter", "Omkostnadsbelopp för avyttrat",
               "Vinst/förlust SEK", "Snitt omk./{a} efter", "Källa / notering"]


def krypto_sheet(book, asset, rows, blank=3):
    ws = book.create_sheet(asset)
    ws["A1"] = f"{asset} – genomsnittsmetoden (export från krypto-k4)"
    for c, h in enumerate(KRYPTO_HEAD, 1):
        ws.cell(4, c, h.format(a=asset))
    for n in range(len(rows) + blank):
        r = 5 + n
        if n < len(rows):
            for col, value in rows[n].items():
                ws[f"{col}{r}"] = value
        ws[f"B{r}"] = f'=IF(A{r}="","",YEAR(A{r}))'
        ws[f"J{r}"] = f"=N(G{r})+N(H{r})"
    end = 5 + len(rows) + blank + 1
    ws[f"D{end}"], ws[f"K{end}"] = f"Kontroll: {asset} kvar enligt uträkningen", f"=K{end - 2}"
    ws[f"D{end + 1}"], ws[f"K{end + 1}"] = "Saldo i plånboken (fyll i)", 0.5


@skipUnless(Workbook, "openpyxl saknas")
class KryptoK4(Base):
    def test_export_layout(self):
        def build(book):
            book.create_sheet("K4")["A1"] = "Bilaga K4 avsnitt D – kryptovalutor"
            krypto_sheet(book, "BTC", [
                dict(A=datetime(2024, 1, 5, 10), C="Köp", D="Ingående", E=0.01, F=4000.5),
                dict(A=datetime(2024, 2, 5, 11, 30), C="Sälj", G=0.004, H=0.00001, I=2000,
                     P=f"Exodus · {HEX_C}"),
                dict(A=datetime(2024, 3, 5, 12), C="Avgift", H=0.00002, I=10),
                dict(A="2024-04-05", C="Mottaget", E=0.001, F=0),
            ])
            krypto_sheet(book, "SOL", [dict(A=datetime(2024, 1, 6, 9), C="Köp", E=2.5, F=3000)])
        rows = self.read(xlsx(build), "Krypto.xlsx")
        got = [self.pick(r, "asset", "kind", "atoms", "fee", "original", "txid", "timestamp") for r in rows]
        self.assertEqual(got, [
            ("BTC", "Köp", 1_000_000, 0, "4000.5", "", local(2024, 1, 5, 10)),
            ("BTC", "Sälj", 400_000, 1000, "2000", HEX_C, local(2024, 2, 5, 11, 30)),
            ("BTC", "Avgift", 2000, 0, "10", "", local(2024, 3, 5, 12)),
            ("BTC", "Okänd", 100_000, 0, "", "", local(2024, 4, 5, 12)),
            ("SOL", "Köp", 2_500_000_000, 0, "3000", "", local(2024, 1, 6, 9)),
        ])
        self.assertEqual({r["source"] for r in rows}, {"Krypto-K4"})

    def test_rejects_incomplete_rows(self):
        cases = [
            (dict(A=datetime(2024, 1, 5), E=0.01), "typ saknas"),
            (dict(A=datetime(2024, 1, 5), C="Justering", G=0.01, I=5), "justering kräver"),
            (dict(A=datetime(2024, 1, 5), C="Köp", E=0.01, I=5), "kolumn G–I"),
            (dict(A=datetime(2024, 1, 5), C="Byte", E=0.01), "typen 'Byte'"),
            (dict(C="Köp", E=0.01, F=100), "datum saknas"),
        ]
        for row, text in cases:
            with self.subTest(text):
                data = xlsx(lambda book: krypto_sheet(book, "BTC", [dict(A=datetime(2024, 1, 1), C="Köp", E=1, F=1), row]))
                message = self.fails(data, text, "k.xlsx")
                self.assertTrue(message.startswith("Krypto-K4, blad btc, rad 6:"), message)


@skipUnless(Workbook, "openpyxl saknas")
class BtcDeclaration(Base):
    def journal(self, rows, head=("Id", "Tid", "Antal BTC", "Avgift BTC", "Typ", "Öre", "Avgift öre")):
        def build(book):
            book.create_sheet("Översikt")["A1"] = "Inkomstår"
            ws = book.create_sheet("Journal")
            ws.append(list(head))
            for row in rows:
                ws.append(list(row))
        return xlsx(build)

    def test_journal(self):
        rows = self.read(self.journal([
            ("start", "2023-12-31T23:59:00", 0.5, 0, "Startsaldo", 10_000_000, 0),
            (HEX_A, "2024-02-01T10:00:00", 0.01, 0, "Köp", 450_050, 0),
            ("pay-1", "2024-03-01T10:00:00", -0.002, 0.00001, "Betalning/sälj", 150_000, 500),
            ("move-1", "2024-03-02T10:00:00", 0, 0.00002, "Egen flytt", 0, 1200),
            ("wallet-1-Exodus", "2024-03-03T10:00:00", 0.1, 0, "Egen flytt", 0, 0),
            ("gift-1", "2024-03-04T10:00:00", 0.003, 0, "Mottaget", 0, 0),
            ("open-1", "2024-03-05T10:00:00", -0.004, 0, "", 0, 0),
            (None, None, None, None, None, None, None),
        ]), "BTC-Declaration.xlsx")
        got = [self.pick(r, "kind", "atoms", "fee", "original", "txid", "ref") for r in rows]
        self.assertEqual(got, [
            ("Startsaldo", 50_000_000, 0, "100000", "", "start"),
            ("Köp", 1_000_000, 0, "4500.5", HEX_A, HEX_A),
            ("Sälj", 200_000, 1000, "1500", "", "pay-1"),
            ("Avgift", 2000, 0, "12", "", "move-1"),
            ("Egen flytt", 10_000_000, 0, "", "", "wallet-1-Exodus"),
            ("Okänd", 300_000, 0, "", "", "gift-1"),
            ("Sälj", 400_000, 0, "", "", "open-1"),
        ])
        self.assertEqual(rows[0]["timestamp"], local(2023, 12, 31, 23, 59))

    def test_journal_sol_and_sats(self):
        rows = self.read(self.journal([("k", "2024-02-01T10:00:00", 1.5, 0, "Köp", 100, 0)],
                                      ("Id", "Tid", "Antal SOL", "Avgift SOL", "Typ", "Öre", "Avgift öre")), "a.xlsx")
        self.assertEqual(self.pick(rows[0], "asset", "atoms", "original"), ("SOL", 1_500_000_000, "1"))
        rows = self.read(self.journal([("k", "2024-02-01T10:00:00", 1234, 0, "Köp", 100, 0)],
                                      ("Id", "Tid", "Satoshi", "Avgift sat", "Typ", "Öre", "Avgift öre")), "a.xlsx")
        self.assertEqual(self.pick(rows[0], "asset", "atoms"), ("BTC", 1234))

    def test_journal_rejects(self):
        cases = [
            (("k", "2024-02", 0.01, 0, "Köp", 100, 0), "saknar dag"),
            (("k", "2024-02-01T10:00:00", 0.01, 0, "Köp", 0, 0), "köp kräver"),
            (("k", "2024-02-01T10:00:00", 0.01, 0, "Betalning/sälj", 100, 0), "negativt antal"),
            (("k", "2024-02-01T10:00:00", -0.01, 0, "Justering", 0, 0), "Registrera den manuellt"),
            (("k", "2024-02-01T10:00:00", 0.01, 0, "Byte", 100, 0), "typen 'Byte'"),
            (("k", "2024-02-01T10:00:00", 0.01, 0, "Köp", 10.5, 0), "decimaler"),
        ]
        for row, text in cases:
            with self.subTest(text):
                message = self.fails(self.journal([row]), text, "a.xlsx")
                self.assertTrue(message.startswith("BTC-Declaration, blad journal, rad 2:"), message)
        self.fails(self.journal([], ("Id", "Tid", "Antal ETH", "Avgift ETH", "Typ", "Öre", "Avgift öre")),
                   "'ETH' stöds inte", "a.xlsx")
        self.fails(self.journal([], ("Id", "Tid", "Antal BTC", "Avgift BTC", "Typ", "SEK", "Avgift SEK")),
                   "Avgift öre", "a.xlsx")

    def test_year_sheets_and_wallet(self):
        def build(book):
            ws = book.create_sheet("2024")
            for c, h in enumerate(["Datum", "Wallet", "Typ", "Köp BTC", "Avyttrat BTC", "Köp SEK",
                                   "Brutto SEK", "Avgift SEK"], 1):
                ws.cell(4, c, h)
            data = [
                (datetime(2024, 1, 2, 10), "Exodus", "Köp", 0.01, None, 4000, None, None),
                (datetime(2024, 2, 2, 10), "Exodus", "Betalning", None, 0.002, None, 900, 6),
                (datetime(2024, 2, 2, 10), "Exodus", "Betalningsavgift", None, 0.00001, None, 6, None),
                (datetime(2024, 3, 2, 10), "Exodus", "Flyttavgift", None, 0.00003, None, 15, None),
                (None,) * 8,
                ("K4 D", None, None, None, None, None, None, None),
                ("skräp efter slut", None, "Okänd", 1, None, None, None, None),
            ]
            for r, row in enumerate(data, 6):
                for c, value in enumerate(row, 1):
                    ws.cell(r, c, value)
            wallet = book.create_sheet("Wallet")
            wallet.append(["2024-01-01T09:00:00", "Exodus", "Från QuickBit", 0.02])
            wallet.append(["2024-01-01T09:00:00", "Ledger", "Saldo", 1])
        rows = self.read(xlsx(build), "kontrollkopia.xlsx")
        got = [self.pick(r, "kind", "atoms", "fee", "original", "timestamp") for r in rows]
        self.assertEqual(got, [
            ("Köp", 1_000_000, 0, "4000", local(2024, 1, 2, 10)),
            ("Sälj", 200_000, 1000, "900", local(2024, 2, 2, 10)),
            ("Avgift", 3000, 0, "15", local(2024, 3, 2, 10)),
            ("Egen flytt", 2_000_000, 0, "", local(2024, 1, 1, 9)),
        ])

    def test_year_sheet_rejects_orphan_fee(self):
        def build(book):
            ws = book.create_sheet("2024")
            for c, h in enumerate(["Datum", "Wallet", "Typ", "Köp BTC", "Avyttrat BTC", "Köp SEK", "Brutto SEK"], 1):
                ws.cell(4, c, h)
            for c, value in enumerate([datetime(2024, 2, 2), "Exodus", "Betalningsavgift", None, 0.1, None, 6], 1):
                ws.cell(6, c, value)
        self.fails(xlsx(build), "matchande betalning", "a.xlsx")


@skipUnless(Workbook, "openpyxl saknas")
class GenericExcel(Base):
    def test_title_rows_and_typed_cells(self):
        def build(book):
            ws = book.create_sheet("Mina köp")
            ws["A1"] = "Kryptoköp 2024"
            ws.append([])
            ws.append(["Datum", "Typ", "Tillgång", "Antal", "Belopp", "Valuta", "Referens"])
            ws.append([datetime(2024, 7, 1, 8, 15), "Köp", "SOL", 0.1 + 0.2, 1049.4999999999998, "SEK", 12345.0])
            ws.append([datetime(2024, 7, 2, 8, 15), "Sälj", "BTC", 0.00012345, 500, "EUR", "B-2"])
        rows = self.read(xlsx(build), "egen.xlsx")
        self.assertEqual([self.pick(r, "asset", "kind", "atoms", "original", "currency", "ref") for r in rows], [
            ("SOL", "Köp", 300_000_000, "1049.5", "SEK", "12345"),
            ("BTC", "Sälj", 12345, "500", "EUR", "B-2"),
        ])
        self.assertEqual(rows[0]["timestamp"], local(2024, 7, 1, 8, 15))

    def test_formula_without_cached_value(self):
        def build(book):
            ws = book.create_sheet("BTC")
            ws.append(["Datum", "Antal BTC", "Belopp SEK"])
            ws.append([datetime(2024, 7, 1, 8), 0.1, "=100*10"])
        message = self.fails(xlsx(build), "formel utan sparat värde", "f.xlsx")
        self.assertIn("C2", message)

    def test_asset_sheets_and_ambiguous_sheets(self):
        def two(names):
            def build(book):
                for name in names:
                    ws = book.create_sheet(name)
                    ws.append(["Datum", "Antal", "Belopp SEK"])
                    ws.append([datetime(2024, 7, 1, 8), 1, 100])
            return xlsx(build)
        rows = self.read(two(["BTC", "SOL"]), "två.xlsx")
        self.assertEqual([(r["asset"], r["atoms"]) for r in rows], [("BTC", 10**8), ("SOL", 10**9)])
        self.fails(two(["Köp", "Sammanställning"]), "Flera blad", "två.xlsx")
