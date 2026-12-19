from contextlib import closing
from decimal import Decimal
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from openpyxl import load_workbook

from app import imports, prices, watch, web
from tests import test_watch
from tests.test_discovery import FIRST, ZPUB84
from tests.test_watch import BTC, TX


class Underlag(TestCase):
    setUp = test_watch.WatchTest.setUp
    post = test_watch.WatchTest.post
    sync = test_watch.WatchTest.sync

    def test_xpub_never_sent(self):
        r = self.post(inbox="1", save_addresses="1", addresses=ZPUB84)
        self.assertIn(FIRST[84][0], r.text)
        self.assertEqual(
            self.post(inbox="1", save_addresses="1", addresses=ZPUB84, confirm_keys="1", format_0="84").status_code, 303
        )
        with (
            patch("app.discovery.discover", return_value={BTC}),
            patch("app.chains.btc", return_value=[]) as btc,
        ):
            watch.sync(web.connect)
            self.assertEqual(btc.call_args.args[0], {BTC})

    def test_sale_and_move(self):
        self.post(
            kind="Köp",
            units="1",
            original="10000",
            currency="SEK",
            stamp="2024-01-01T10:00",
        )
        self.sync(dict(TX, atoms=-11000000, fee=1000000, kind="out"))
        r = self.post(
            txid=TX["txid"],
            kind="Sälj",
            currency="SEK",
            original="1200",
            fee_value="80",
        )
        self.assertEqual(r.status_code, 303)
        self.post(
            kind="Egen flytt",
            stamp="2024-06-08T10:00",
            fee="0,01",
            currency="SEK",
            fee_value="110",
        )
        with closing(web.connect()) as db:
            d = web.report(web.rows(db, "BTC"), 2024)
            self.assertEqual(d["qty"], Decimal(".88"))
            self.assertEqual(d["cost"], 8800)
            self.assertEqual(d["gain"], 130)
            self.assertEqual(d["loss"], 20)
            self.assertEqual(d["result"], 110)
        auto = web.DB.with_name("K4Flow-utkast.xlsx")
        self.assertTrue(auto.exists())
        for data in [
            auto.read_bytes(),
            self.client.get("/utkast.xlsx", auth=self.auth).data,
        ]:
            wb = load_workbook(BytesIO(data))
            self.assertEqual(wb["K4-utkast"]["G2"].value, 110)
            self.assertEqual(wb["BTC"]["J4"].value, 0.88)
            wb.close()

    def test_quote(self):
        first = (TX["timestamp"] // 60 - 1) * 60000
        price = BytesIO(f'[[{first},0,0,0,"60000",0,{first + 59999}]]'.encode())
        self.sync(TX)
        with (
            closing(web.connect()) as db,
            patch("app.prices.urlopen", return_value=price) as get,
            patch("app.prices.quote", return_value=(Decimal("11.2"), "2024-06-07")),
        ):
            prices.fill(db)
            prices.fill(db)
            get.assert_called_once()
            self.assertEqual(prices.suggest(db, dict(TX, asset="BTC"))["total"], 67200)
            self.assertEqual(web.rows(db, "BTC"), [])

    def test_fallback(self):
        with patch(
            "app.prices.urlopen",
            side_effect=[
                OSError(),
                BytesIO(b'{"market_data":{"current_price":{"sek":500}}}'),
            ],
        ):
            price, source = prices.market("SOL", 12345678)
            self.assertEqual(price, 500)
            self.assertIn("CoinGecko", source)

    def test_import_first(self):
        row = dict(
            source="Ramp",
            asset="BTC",
            timestamp=TX["timestamp"] - 300,
            atoms=TX["atoms"],
            kind="Köp",
            fee=0,
            original="123",
            currency="USD",
            ref="ABC",
            txid="",
        )
        with closing(web.connect()) as db, db:
            self.assertEqual(imports.preview(db, [row], True)[0]["status"], "Ny")
            self.assertEqual(
                imports.preview(db, [row], True)[0]["status"], "Redan inläst"
            )
        self.sync(TX)
        with closing(web.connect()) as db:
            items = watch.view(db, "BTC")["items"]
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["imported"]["original"], "123")
            self.assertEqual(items[0]["txid"], TX["txid"])

    def test_chain_first(self):
        self.sync(TX)
        evidence = dict(
            source="Ramp",
            asset="BTC",
            timestamp=TX["timestamp"] - 300,
            atoms=TX["atoms"],
            kind="Köp",
            fee=0,
            original="123",
            currency="USD",
            ref="ABC",
            txid="",
        )
        with closing(web.connect()) as db, db:
            self.assertEqual(
                imports.preview(db, [evidence], True)[0]["status"], "Kopplas"
            )
            self.assertEqual(
                imports.preview(db, [dict(evidence, original="999")], True)[0][
                    "status"
                ],
                "Konflikt",
            )
        self.assertEqual(
            self.post(
                txid=TX["txid"],
                kind="Köp",
                currency="USD",
                original="123",
                verified="1250",
            ).status_code,
            303,
        )
        with closing(web.connect()) as db:
            self.assertEqual(len(watch.view(db, "BTC")["items"]), 1)
            self.assertEqual(web.rows(db, "BTC")[0]["sek"], "1250")

    def test_sub_cent_sol(self):
        self.url = "/?asset=SOL&year=2024"
        self.post(
            kind="Köp",
            asset="SOL",
            original="1000",
            currency="SEK",
            units="1",
            stamp="2024-01-01T10:00",
        )
        self.post(
            kind="Avgift",
            asset="SOL",
            fee="0,000005",
            fee_value="0,00342",
            currency="SEK",
            stamp="2024-01-02T10:00",
        )
        with closing(web.connect()) as db:
            self.assertEqual(
                web.report(web.rows(db, "SOL"), 2024)["qty"], Decimal("0.999995")
            )

    def test_batch_rollback(self):
        rows = [
            dict(
                asset="BTC",
                source="Excel",
                timestamp=TX["timestamp"] + i * 60,
                atoms=n,
                fee=0,
                kind=k,
                original="100",
                currency="SEK",
                ref=str(i),
                txid="",
            )
            for i, (n, k) in enumerate([(10, "Köp"), (30, "Sälj")])
        ]
        with closing(web.connect()) as db:
            with self.assertRaises(ValueError), db:
                imports.book_verified(db, imports.preview(db, rows, True))
                web.report(web.rows(db, "BTC"), 2024)
            self.assertEqual(web.rows(db, "BTC"), [])
            self.assertEqual(watch.view(db, "BTC")["items"], [])

    def test_import_ui(self):
        csv = b"""id,operation,baseCurrency,baseCurrencyAmount,createdAt,quoteCurrency,quoteCurrencyAmount,feeAmount,extraFeeAmount,networkFeeAmount,status
demo-1,buy,SEK,20000,2024-06-07T10:00:00Z,BTC,0.04,0,0,0,completed
demo-2,buy,SEK,32000,2024-06-13T10:00:00Z,BTC,0.06,0,0,0,completed
"""
        for i in range(2):
            self.client.get(self.url, auth=self.auth)
            with self.client.session_transaction() as s:
                token = s["token"]
            response = self.client.post(
                "/import",
                auth=self.auth,
                data={"file": (BytesIO(csv), "data.csv"), "token": token},
            )
            self.assertIn("Bekräfta import", response.text)
            with closing(web.connect()) as db:
                self.assertEqual(len(web.rows(db, "BTC")), i * 2)
            with self.client.session_transaction() as s:
                key = s["preview"]
            response = self.client.post(
                "/import",
                auth=self.auth,
                data={"token": token, "apply": key, "batch": "on"},
            )
            self.assertEqual(response.status_code, 303)
            with closing(web.connect()) as db:
                r = web.report(web.rows(db, "BTC"), 2024)
                self.assertEqual(r["cost"], 52000)
                self.assertEqual(r["qty"], Decimal("0.1"))

    def test_journal_workbook_web(self):
        from openpyxl import Workbook

        wb = Workbook()
        wb.active.title = "Journal"
        wb.active.append(
            ["Id", "Tid", "Antal BTC", "Avgift BTC", "Typ", "Öre", "Avgift öre"]
        )
        wb.active.append(
            ["manuell-123", "2024-06-07T10:00:00", 0.04, 0, "Köp", 2000000, 0]
        )
        b = BytesIO()
        wb.save(b)
        wb.close()
        self.client.get(self.url, auth=self.auth)
        with self.client.session_transaction() as s:
            token = s["token"]
        response = self.client.post(
            "/import",
            auth=self.auth,
            data={"file": (BytesIO(b.getvalue()), "journal.xlsx"), "token": token},
        )
        self.assertIn("BTC-Declaration", response.text)
        self.assertIn("20 000 SEK", response.text)
        with closing(web.connect()) as db:
            self.assertEqual(watch.view(db, "BTC")["count"], 0)

    def test_quote_unavailable_never_booked(self):
        self.sync(TX)
        with (
            closing(web.connect()) as db,
            patch("app.prices.market", side_effect=OSError()) as get,
        ):
            prices.fill(db)
            prices.fill(db)
            get.assert_called_once()
            self.assertIsNone(prices.suggest(db, dict(TX, asset="BTC")))
            self.assertEqual(web.rows(db, "BTC"), [])

    def test_withdrawal_is_not_mass_booked(self):
        from app.readers import parse

        data = "Datum;Typ;Antal BTC;Belopp SEK\n2024-06-07;Uttag;0,2;1234".encode()
        with closing(web.connect()) as db:
            row = imports.preview(db, parse(data, "test.csv"))[0]
            self.assertFalse(row["eligible"])
            self.assertTrue(row["review"])
