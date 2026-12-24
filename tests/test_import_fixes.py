"""Regressionstester för importgranskningen (H2, H3, M2, M3, L1). Endast syntetiska data."""

from contextlib import closing
from io import BytesIO
from unittest import TestCase

from app import archive, dropfolder, imports, legacy, readers, web
from tests import test_dropfolder, test_journal
from tests.test_readers import EXODUS, HEX_A, HEX_B, SIG, csv, exodus, krypto_sheet, xlsx

TABLE = "Datum;Typ;Antal BTC;Belopp SEK"
SWAP = exodus(
    "2024-01-02T10:00:00Z", "exchange", "-100", "USDT", "-0.001", "SOL", inn="1.5", incur="SOL", order="ord1"
)
FEE_ONLY = exodus("2024-01-05T10:00:00Z", "withdrawal", "-25", "USDCSOL", "-0.000005", "SOL", order="ord2")


def k4(*rows):
    return xlsx(lambda book: krypto_sheet(book, "BTC", list(rows)))


def btcd(*rows):
    def build(book):
        sheet = book.create_sheet("Journal")
        sheet.append(["Id", "Tid", "Satoshi", "Avgift sat", "Typ", "Öre", "Avgift öre"])
        for row in rows:
            sheet.append(row)

    return xlsx(build)


def before_upgrade(rows):
    """Records as 0.22.0 read them, when the fee shared its reference with the trade."""
    return [dict(r, ref=r["ref"].removesuffix(readers.FEE_REF)) for r in rows]


class Base(TestCase):
    setUp = test_journal.Journal.setUp

    def preview(self, records, save=False):
        if isinstance(records, bytes):
            records = readers.parse(records, "fil.csv")
        with closing(web.connect()) as db, db:
            return imports.preview(db, records, save)

    def states(self, records, save=False):
        return [r["status"] for r in self.preview(records, save)]

    def count(self, table):
        with closing(web.connect()) as db:
            return db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    def send(self, path, **values):
        self.client.get("/", auth=self.auth)
        with self.client.session_transaction() as state:
            values["token"] = state["token"]
        return self.client.post(path, auth=self.auth, data=values)

    def upload(self, data, batch=False):
        """Import through the web flow, which previews three times before saving."""
        page = self.send("/import", file=(BytesIO(data), "fil.xlsx" if data[:2] == b"PK" else "fil.csv"))
        self.assertIn("Bekräfta import", page.text)
        with self.client.session_transaction() as state:
            key = state["preview"]
        return self.send("/import", apply=key, batch="on" if batch else "")


class ReviewAfterHistory(Base):
    """H2: the journal lookup must survive a file read after Krypto-K4 history."""

    def history(self, *rows):
        with closing(web.connect()) as db, db:
            legacy.apply(legacy.plan(db, readers.parse(k4(*rows), "k4.xlsx")), db, True)

    def test_review_row_after_history(self):
        self.history(dict(A="2023-02-01", C="Köp", E=1, F=500))
        (row,) = self.preview(btcd(["x1", "2024-05-01 10:00", -100000, 0, "", 50000, 0]))
        self.assertEqual((row["status"], row["eligible"]), ("Ny", False))

    def test_booked_trade_is_still_found(self):
        self.history(
            dict(A="2023-02-01", C="Köp", E=1, F=500), dict(A="2024-05-01", C="Sälj", G=0.001, I=500)
        )
        rows = readers.parse(
            btcd(
                ["x1", "2024-05-01 10:00", -100000, 0, "", 50000, 0],
                ["x2", "2024-05-01 10:00", -200000, 0, "", 50000, 0],
                ["x3", "2024-05-01 10:00", -100000, 0, "", 60000, 0],
            ),
            "j.xlsx",
        )
        self.assertEqual(self.states(rows), ["Möjlig dubblett", "Ny", "Ny"])

    def test_page_after_history(self):
        self.history(dict(A="2023-02-01", C="Köp", E=1, F=500))
        self.assertEqual(
            self.upload(btcd(["x1", "2024-05-01 10:00", -100000, 0, "", 50000, 0])).status_code, 303
        )
        self.assertEqual(self.count("inbox"), 1)


class AmbiguousAmounts(Base):
    """H3: 10,000 is either ten or ten thousand."""

    def read(self, amount, qty="0.01", head=TABLE):
        (row,) = readers.parse(f"{head}\n2024-01-02 10:00;Köp;{qty};{amount}\n".encode(), "fil.csv")
        return row

    def test_ambiguous_money_is_refused(self):
        for raw in ("10,000", "25.000", "1,234", "999.999", " 10,000 ", "+10,000", "-10,000", "−25.000"):
            with self.subTest(raw):
                with self.assertRaises(ValueError) as caught:
                    self.read(raw)
                self.assertIn("tvetydigt", str(caught.exception))
                self.assertIn("Rad 2", str(caught.exception))

    def test_clear_money_is_kept(self):
        for raw, expected in {
            "10000": "10000",
            "10 000": "10000",
            "10\u00a0000,00": "10000",
            "10,000.00": "10000",
            "25.000,50": "25000.5",
            "1,234,567": "1234567",
            "1.234.567": "1234567",
            "10,00": "10",
            "10,5": "10.5",
            "0,125": "0.125",
            "1234,567": "1234.567",
            "12,3456": "12.3456",
        }.items():
            with self.subTest(raw):
                self.assertEqual(self.read(raw)["original"], expected)

    def test_quantities_are_kept(self):
        for raw, atoms in {
            "1,250": 125_000_000,
            "10.000": 1_000_000_000,
            "0,125": 12_500_000,
            "0,00012345": 12_345,
        }.items():
            with self.subTest(raw):
                self.assertEqual(self.read("4000", raw)["atoms"], atoms)
        head = "Datum;Typ;Antal SOL;Belopp SEK"
        self.assertEqual(self.read("4000", "1,250", head)["atoms"], 1_250_000_000)

    def test_whole_units_cannot_have_three_decimals(self):
        head = "Datum;Typ;Antal sats;Belopp SEK"
        with self.assertRaisesRegex(ValueError, "tvetydigt"):
            self.read("4000", "25,000", head)
        self.assertEqual(self.read("4000", "25000", head)["atoms"], 25_000)
        with self.assertRaisesRegex(ValueError, "tvetydigt"):
            readers.parse(btcd(["x", "2024-05-01 10:00", 100000, 0, "Köp", "50,000", 0]), "j.xlsx")

    def test_excel_text_and_numbers(self):
        with self.assertRaisesRegex(ValueError, "tvetydigt"):
            readers.parse(k4(dict(A="2024-01-05", C="Köp", E=0.1, F="10,000")), "k.xlsx")
        (row,) = readers.parse(k4(dict(A="2024-01-05", C="Köp", E="1,250", F=10.125)), "k.xlsx")
        self.assertEqual((row["atoms"], row["original"]), (125_000_000, "10.125"))

    def test_machine_formats_keep_decimal_point(self):
        self.assertEqual(readers.money_of("25.000", True), 25)
        with self.assertRaises(ValueError):
            readers.money_of("25,000", True)

    def test_refused_file_saves_nothing(self):
        data = f"{TABLE}\n2024-01-01;Köp;0,01;4000\n2024-01-02;Köp;0,02;10,000\n".encode()
        self.assertIn("tvetydigt", self.send("/import", file=(BytesIO(data), "fil.csv")).text)
        self.assertEqual(self.count("inbox"), 0)


class ExodusOrders(Base):
    """M2: the trade and its fee share ORDERID but are two events."""

    def movements(self):
        with closing(web.connect()) as db:
            return sorted(tuple(r) for r in db.execute("SELECT kind,atoms,fee FROM inbox"))

    def test_both_are_saved_once(self):
        data = csv(EXODUS, SWAP)
        self.assertEqual(self.upload(data).status_code, 303)
        expected = [("fee", -1_000_000, 1_000_000), ("in", 1_500_000_000, 0)]
        self.assertEqual(self.movements(), expected)
        self.assertEqual(self.states(data, True), ["Redan inläst"] * 2)
        self.assertEqual(self.movements(), expected)

    def test_overlapping_export(self):
        self.states(csv(EXODUS, SWAP), True)
        later = csv(EXODUS, SWAP, FEE_ONLY, SWAP.replace("2024-01-02", "2024-02-02").replace("ord1", "ord3"))
        self.assertEqual(self.states(later, True), ["Redan inläst"] * 2 + ["Ny"] * 3)
        self.assertEqual(self.count("inbox"), 5)

    def test_separate_lines_in_any_order(self):
        buy = exodus("2024-01-02T10:00:00Z", "deposit", inn="1.5", incur="SOL", intx=SIG, order="ord2")
        for lines in ((FEE_ONLY, buy), (buy, FEE_ONLY)):
            self.assertEqual(self.states(csv(EXODUS, *lines)), ["Ny", "Ny"])
        self.states(csv(EXODUS, FEE_ONLY), True)
        self.assertEqual(self.states(csv(EXODUS, buy, FEE_ONLY)), ["Ny", "Redan inläst"])

    def test_changed_fee_and_repeated_order_conflict(self):
        data = csv(EXODUS, SWAP)
        self.states(data, True)
        self.assertEqual(self.states(data.replace(b"-0.001", b"-0.002")), ["Redan inläst", "Konflikt"])
        self.assertEqual(self.states(data.replace(b"1.5", b"1.6")), ["Konflikt", "Redan inläst"])

    def test_upgrade_adds_only_the_missing_fee(self):
        rows = readers.parse(csv(EXODUS, SWAP), "e.csv")
        self.assertEqual(self.states(before_upgrade(rows), True), ["Ny", "Konflikt"])
        self.assertEqual(self.states(rows, True), ["Redan inläst", "Ny"])
        self.assertEqual(self.states(rows, True), ["Redan inläst"] * 2)
        self.assertEqual(self.count("inbox"), 2)

    def test_upgrade_recognizes_saved_fee(self):
        rows = readers.parse(csv(EXODUS, FEE_ONLY), "e.csv")
        self.assertEqual(self.states(before_upgrade(rows), True), ["Ny"])
        self.assertEqual(self.states(rows, True), ["Redan inläst"])
        self.assertEqual(self.states([dict(rows[0], atoms=6000)], True), ["Konflikt"])
        self.assertEqual(self.count("inbox"), 1)

    def test_no_order_reference(self):
        data = csv(EXODUS, SWAP.replace("ord1", ""))
        self.assertEqual([r["ref"] for r in readers.parse(data, "e.csv")], ["", ""])
        self.assertEqual(self.states(data, True), ["Ny", "Ny"])
        self.assertEqual(self.states(data), ["Redan inläst"] * 2)

    def test_same_transaction_is_not_split(self):
        # The network reports one net movement for a transaction, so this needs a decision.
        data = csv(
            EXODUS,
            exodus(
                "2024-01-02T10:00:00Z",
                "exchange",
                "-100",
                "USDT",
                "-0.001",
                "SOL",
                SIG,
                "1.5",
                "SOL",
                SIG,
                "ord1",
            ),
        )
        self.assertEqual(self.states(data), ["Ny", "Konflikt"])


class ExodusFolder(TestCase):
    setUp = test_dropfolder.DropFolder.setUp
    twice = test_dropfolder.DropFolder.twice
    inbox = test_dropfolder.DropFolder.inbox

    def test_folder_import_and_overlap(self):
        (self.folder / "a.csv").write_bytes(csv(EXODUS, SWAP))
        self.twice()
        self.assertEqual(dropfolder.view(self.db, self.path)["latest"]["status"], "imported")
        self.assertEqual(self.inbox(), 2)
        (self.folder / "b.csv").write_bytes(csv(EXODUS, SWAP, FEE_ONLY))
        self.twice()
        self.assertEqual(self.inbox(), 3)


class EqualTradesInBatch(Base):
    """M3: equal quantities in one file are not automatically the same trade."""

    def book(self, *lines, head=TABLE):
        return self.upload("\n".join((head,) + lines).encode(), batch=True)

    def assert_stopped(self, response, text):
        self.assertEqual(response.status_code, 200)
        self.assertIn(text, response.text)

    def test_other_day_or_amount(self):
        response = self.book(
            "2024-01-02 10:00;Köp;0.01;4000",
            "2024-01-03 10:00;Köp;0.01;4000",
            "2024-01-03 10:00;Köp;0.01;4100",
        )
        self.assertEqual(response.status_code, 303)
        with closing(web.connect()) as db:
            self.assertEqual(
                [(r["stamp"][:10], r["sek"]) for r in web.rows(db, "BTC")],
                [("2024-01-02", "4000"), ("2024-01-03", "4000"), ("2024-01-03", "4100")],
            )
            self.assertEqual(db.execute("SELECT count(DISTINCT event) FROM inbox").fetchone()[0], 3)

    def test_equal_sales(self):
        response = self.book("2024-01-01;Köp;1;4000", "2024-01-02;Sälj;0.01;50", "2024-01-03;Sälj;0.01;50")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.count("events"), 3)

    def test_reimport_books_nothing(self):
        lines = "2024-01-02;Köp;0.01;4000", "2024-01-03;Köp;0.01;4100"
        self.assertEqual(self.book(*lines).status_code, 303)
        self.assertEqual(self.states("\n".join((TABLE,) + lines).encode()), ["Redan inläst"] * 2)
        with closing(web.connect()) as db, db:
            imports.book_verified(
                db, imports.preview(db, readers.parse("\n".join((TABLE,) + lines).encode(), "fil.csv"), True)
            )
        self.assertEqual(self.count("events"), 2)

    def test_same_day_and_amount_stops_everything(self):
        head = "Id;" + TABLE
        for other in ("2024-01-02 10:00", "2024-01-02 15:00", "2024-01-02"):
            with self.subTest(other):
                self.assert_stopped(
                    self.book("1;2024-01-02 10:00;Köp;0.01;4000", f"2;{other};Köp;0.01;4000", head=head),
                    "samma datum, antal och belopp",
                )
                self.assertEqual((self.count("events"), self.count("inbox")), (0, 0))

    def test_identical_rows_without_reference(self):
        rows = f"{TABLE}\n2024-01-02;Köp;0.01;4000\n2024-01-02;Köp;0.01;4000\n".encode()
        self.assertEqual(
            [(r["status"], r["eligible"]) for r in self.preview(rows)], [("Ny", True), ("Konflikt", False)]
        )

    def test_network_ids_prove_separate_trades(self):
        head = TABLE + ";Txid"
        self.assert_stopped(
            self.book(f"2024-01-02;Köp;0.01;4000;{HEX_A}", "2024-01-02;Köp;0.01;4000;", head=head),
            "samma datum, antal och belopp",
        )
        response = self.book(
            f"2024-01-02;Köp;0.01;4000;{HEX_A}", f"2024-01-02;Köp;0.01;4000;{HEX_B}", head=head
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.count("events"), 2)

    def test_journal_overlap_still_stops(self):
        self.assertEqual(self.post("Köp", "0.01", "4000", "2024-01-02T10:00").status_code, 303)
        self.assert_stopped(
            self.book("2024-01-03;Köp;0.01;4100", "2024-01-09;Köp;0.01;4200"),
            "Möjlig överlappning med journalen",
        )
        self.assertEqual(self.count("events"), 1)

    def test_repeated_opening_balance_still_stops(self):
        self.assert_stopped(
            self.book("2024-01-02;Startsaldo;0.01;4000", "2024-01-03;Startsaldo;0.01;4100"),
            "Möjlig överlappning med journalen",
        )

    post = test_journal.Journal.post


class MovedReviewRow(Base):
    """L1: a review row is the same evidence after the worksheet has been edited."""

    MONTH = dict(A="2023-02", C="Köp", E=0.5, F=500)
    OTHER = dict(A="2023-01-05", C="Köp", E=1, F=10)

    def open(self):
        with closing(web.connect()) as db:
            return imports.incomplete(db, "BTC")

    def test_moved_month_keeps_document_link(self):
        self.states(k4(self.MONTH), True)
        (item,) = self.open()
        with closing(web.connect()) as db, db:
            raw = k4(self.OTHER, self.MONTH)
            key, _ = archive.save(db, "demo.xlsx", raw)
            records = readers.parse(raw, "demo.xlsx")
            applied = imports.preview(db, records, True)
            archive.record_import(db, key, records, applied)
            ref = db.execute(
                "SELECT ref FROM original_links WHERE digest=? AND kind='incomplete'", (key,)
            ).fetchone()
            self.assertEqual(ref[0], str(item["id"]))

    def test_moved_month(self):
        self.assertEqual(self.upload(k4(self.MONTH)).status_code, 303)
        self.assertEqual(self.upload(k4(self.OTHER, self.MONTH)).status_code, 303)
        self.assertEqual(len(self.open()), 1)
        self.assertEqual(self.count("inbox"), 1)

    def test_handled_row_stays_handled(self):
        self.states(k4(self.MONTH), True)
        (item,) = self.open()
        self.assertEqual(self.send("/", inbox="1", resolve=item["id"], day="2023-02-10").status_code, 303)
        self.assertEqual(self.states(k4(self.OTHER, self.MONTH), True), ["Ny", "Redan inläst"])
        self.assertFalse(self.open())

    def test_equal_rows_are_counted(self):
        self.assertEqual(self.states(k4(self.MONTH, self.MONTH), True), ["Behöver granskas"] * 2)
        self.assertEqual(
            self.states(k4(self.OTHER, self.MONTH, self.MONTH), True), ["Ny"] + ["Redan inläst"] * 2
        )
        self.assertEqual(
            self.states(k4(self.MONTH, self.MONTH, self.MONTH), True).count("Behöver granskas"), 1
        )
        self.assertEqual(len(self.open()), 3)

    def test_new_equal_row_above_saved_row(self):
        self.states(k4(self.OTHER, self.MONTH), True)
        self.assertEqual(self.states(k4(self.MONTH, self.MONTH)), ["Behöver granskas", "Redan inläst"])

    def test_changed_content_needs_review(self):
        self.states(k4(self.MONTH), True)
        for change in (dict(F=501), dict(E=0.4), dict(A="2023-03"), dict(C="Mottaget")):
            with self.subTest(change):
                self.assertEqual(
                    self.states(k4(self.OTHER, dict(self.MONTH, **change)))[1], "Behöver granskas"
                )

    def test_corrected_precision_row_moves(self):
        row = dict(A="2024-04", C="Sälj", G=0.123456789, H=0.000000019, I=300)
        self.states(k4(row), True)
        (item,) = self.open()
        self.assertEqual(
            self.send(
                "/", inbox="1", resolve=item["id"], correct_atoms="0.12345678", correct_fee="0.00000002"
            ).status_code,
            303,
        )
        self.assertEqual(self.states(k4(row)), ["Redan inläst"])
        self.assertEqual(self.states(k4(self.OTHER, row), True), ["Ny", "Redan inläst"])
        self.assertEqual(len(self.open()), 1)

    def test_moved_adjustment_and_fraction(self):
        rows = [
            dict(A="2024-01-05", C="Justering", G=0.1),
            dict(A="2024-01-06", C="Köp", E="0,012345678", F=100),
        ]
        self.assertEqual(self.states(k4(*rows), True), ["Behöver granskas"] * 2)
        self.assertEqual(self.states(k4(self.OTHER, *rows)), ["Ny"] + ["Redan inläst"] * 2)
