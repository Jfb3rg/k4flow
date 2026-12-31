from contextlib import closing
from unittest import TestCase
from unittest.mock import patch

from app import backups, broker_api, own_moves, web
from tests import test_broker_api


class Move(TestCase):
    setUp = test_broker_api.Broker.setUp
    send = test_broker_api.Broker.send
    prepare = test_broker_api.DepositGuard.prepare

    def setup_move(self):
        rows = self.prepare()
        row = rows[0]
        with closing(web.connect()) as db, db:
            db.execute(
                "INSERT INTO wallets(asset,spec,name) VALUES('BTC','acct','Min plånbok')"
            )
            db.execute(
                "INSERT INTO wallet_moves VALUES('BTC',?,?,?,199000)",
                (self.txid, web.wallets.field("acct"), row["timestamp"] + 300),
            )
            db.execute(
                "INSERT INTO quotes(asset,minute,price,source) VALUES('BTC',?,?,?)",
                (row["withdrawal"]["stamp"] // 60, "550000", "Testkurs"),
            )
        return rows

    @patch.dict("os.environ", BITPANDA_API_KEY="test")
    @patch("app.broker_api.fetch")
    def test_one_confirmation(self, fetch):
        records = self.setup_move()
        fetch.return_value = records, 1, False
        card = self.send("/borskop/kontroll", txid=self.txid, asset="BTC").json[
            "cards"
        ][web.imports.digest(self.txid)]
        self.assertIn("Bitpanda → Min plånbok", card)
        preview = self.send("/borskop", action="fetch", service="Bitpanda")
        self.assertIn("Spara köp, flytt och avgift", preview.text)
        with closing(web.connect()) as db:
            (plan,) = own_moves.offers(db, records).values()
        form = {"move": plan["signature"], "fee_value": "5,50", "own": "yes"}
        self.assertIn(form["move"], card)
        response = self.send("/borskop/flytt", **form)
        self.assertEqual(response.status_code, 303, response.text[-800:])
        with closing(web.connect()) as db:
            rows = list(web.rows(db, "BTC"))
            self.assertEqual([r["kind"] for r in rows], ["Köp", "Egen flytt"])
            self.assertEqual(rows[1]["fee_atoms"], 1000)
            self.assertIn("uppskattning", rows[1]["source"])
            self.assertEqual(web.watch.view(db, "BTC")["count"], 0)
            self.assertEqual(str(web.report(rows, 2099)["qty"]), "0.00199000")
            self.assertEqual(
                broker_api.preview(db, records)[0]["status"], "Redan inläst"
            )
            backups.create(db, web.DB)
        self.assertEqual(self.send("/borskop/flytt", **form).status_code, 409)

    def test_existing_purchase_and_changed_wallet(self):
        records = self.setup_move()
        with closing(web.connect()) as db, db:
            rows = broker_api.preview(db, records)
            broker_api.confirm(db, records, 0, web.imports.digest(rows))
            (plan,) = own_moves.offers(db, records).values()
            db.execute("UPDATE wallets SET name='Annan'")
            with self.assertRaises(ValueError):
                own_moves.apply(
                    db,
                    records,
                    {"move": plan["signature"], "own": "yes", "fee_value": "2"},
                )
            db.execute(
                "INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind) SELECT asset,'other',timestamp,atoms,fee,kind FROM inbox WHERE txid=?",
                (self.txid,),
            )
            self.assertFalse(own_moves.offers(db, records))

    @patch.dict("os.environ", BITPANDA_API_KEY="test")
    @patch("app.broker_api.fetch")
    def test_booked_purchase_only_adds_fee(self, fetch):
        from io import BytesIO

        from openpyxl import load_workbook

        records = self.setup_move()
        fetch.return_value = records, 1, False
        with closing(web.connect()) as db, db:
            rows = broker_api.preview(db, records)
            saved = broker_api.confirm(db, records, 0, web.imports.digest(rows))
        self.assertEqual(
            self.send(
                "/", kind="Köp", currency="SEK", original="100", txid=saved["target"]
            ).status_code,
            303,
        )
        with closing(web.connect()) as db, db:
            (plan,) = own_moves.offers(db, records).values()
            self.assertTrue(plan["purchase"])
            db.execute("BEGIN IMMEDIATE")
            own_moves.apply(
                db,
                records,
                {"own": "yes", "move": plan["signature"], "fee_value": "4,91"},
            )
            book = load_workbook(BytesIO(web.excel.workbook(db)))
            self.assertIn("Bitpanda → Min plånbok", book["Egna flyttar"]["D2"].value)
            self.assertIn("0,00199000 BTC", book["Egna flyttar"]["E2"].value)
            self.assertEqual(book["Egna flyttar"]["H2"].value, "Angivet")
            self.assertEqual(len(list(web.rows(db, "BTC"))), 2)
            book.close()

    def test_route_only_affects_description(self):
        self.assertEqual(
            self.send(
                "/",
                kind="Köp",
                currency="SEK",
                original="100",
                units="1",
                stamp="2025-03-03T08:00",
            ).status_code,
            303,
        )
        self.assertEqual(
            self.send(
                "/",
                kind="Egen flytt",
                currency="SEK",
                fee="0.00001",
                fee_value="4.91",
                stamp="2025-03-04T08:00",
                move_from="A",
                move_to="B",
                move_amount="0.8",
            ).status_code,
            303,
        )
        with closing(web.connect()) as db:
            d = web.report(web.rows(db, "BTC"), 2025)
            self.assertEqual(str(d["qty"]), "0.99999000")
            self.assertIn(
                "A → B",
                next(e["source"] for e in d["entries"] if e["kind"] == "Egen flytt"),
            )

    @patch.dict("os.environ", MARKET_PRICES="1")
    def test_fetch_and_freeze_withdrawal_minute(self):
        from decimal import Decimal
        records = self.setup_move()
        with closing(web.connect()) as db, patch("app.prices.market", return_value=(Decimal(610000), "Minut")) as get:
            with db:
                db.execute("DELETE FROM quotes")
            with patch.dict("os.environ", MARKET_PRICES="0"):
                self.assertFalse(next(iter(own_moves.preview_offers(db, records).values()))["quote"])
                get.assert_not_called()
            (offer,) = own_moves.preview_offers(db, records, self.txid).values()
            self.assertEqual(Decimal(offer["quote"]), Decimal("6.10"))
            self.assertEqual(own_moves.preview_offers(db, records)[records[0]["ref"]], offer)
            get.assert_called_once_with("BTC", records[0]["withdrawal"]["stamp"] // 60)
