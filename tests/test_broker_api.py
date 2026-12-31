from contextlib import closing
from datetime import date
from decimal import Decimal
import json
import os
from unittest import TestCase
from unittest.mock import patch

from app import broker_api as api, web
from tests import test_archive, test_journal

STAMP = "2025-01-03T08:03:00Z"


def firi(**extra):
    return dict(dict(id="1223", market="BTCNOK", side="bid", price="800000", cost="80",
                     amount="0.0001", date=STAMP), **extra)


def operation():
    trade = dict(trade_id="deal-1", fee=dict(value="1.50", currency_id="eur"))
    common = dict(status="BOOKED_BALANCE_CHANGED", credited_at=STAMP, wallet_type="MAIN", trade=trade)
    return dict(transactions=[
        dict(common, flow="OUTGOING", asset_amount=dict(value="100", currency_id="eur")),
        dict(common, flow="INCOMING", asset_amount=dict(value="0.002", asset_id="bitcoin"))])


class Broker(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post
    send = test_archive.Archive.send
    get = test_archive.Archive.get

    def fetch(self):
        with patch("app.broker_api.request", return_value=[firi()]):
            response = self.send("/borskop", action="fetch", service="Firi")
        self.assertEqual(response.status_code, 200)
        with self.client.session_transaction() as state:
            return response.text, state["broker_preview"]

    def test_inbox_and_duplicate(self):
        html, key = self.fetch()
        self.assertIn('data-fx="NOK"', html)
        self.assertIn("Lägg i inkorgen", html)
        response = self.send("/borskop", service="Firi", apply=key, row="0")
        self.assertEqual(response.status_code,303,response.text)
        self.assertIn("#post-",response.location)
        self.assertIn('<option selected>NOK', self.get(response.location).text)
        self.assertEqual(self.send("/borskop",service="Firi",apply=key,row="0").status_code,409)
        self.assertIn("Redan inläst",self.fetch()[0])
        with closing(web.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM inbox").fetchone()[0],1)
            self.assertEqual(tuple(db.execute("SELECT original,currency FROM evidence").fetchone()),("80","NOK"))

    def test_changed_and_manually_booked(self):
        _, key = self.fetch()
        self.post("Köp","0.0001","79","2025-01-03T09:03")
        self.assertIn("Underlaget har ändrats",self.send("/borskop",service="Firi",apply=key,row="0").text)
        self.assertIn("Möjlig dubblett",self.fetch()[0])
        with closing(web.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM inbox").fetchone()[0],0)

    def test_bitpanda(self):
        pending = operation()
        pending["transactions"][0]["status"] = "BOOKED_BALANCE_UNCHANGED"
        data = [dict(data=[dict(id="bitcoin",symbol="BTC",type="CRYPTO")]), dict(data=[]),
                dict(data=[dict(id="eur",symbol="EUR")]),dict(data=[operation(),pending],has_next_page=True)]
        with patch("app.broker_api.request",side_effect=data) as get:
            rows, skipped, more = api.fetch("Bitpanda")
        self.assertEqual(get.call_args.args[1],"/v1/operations")
        self.assertEqual((len(rows),skipped,more),(1,1,True))
        self.assertEqual((rows[0]["atoms"],rows[0]["original"],rows[0]["fiat_charge"]),(200000,"100","1.5"))

    def test_bitpanda_full_withdrawal(self):
        trade = operation()
        leg = dict(status="BOOKED_BALANCE_CHANGED", credited_at=STAMP, wallet_type="MAIN",
                   flow="OUTGOING", asset_amount=dict(value="0.00199", asset_id="bitcoin"),
                   fee_amount=dict(value="0.00001", asset_id="bitcoin"))
        withdrawal = dict(operation_type="withdrawal", transactions=[leg])
        data = [dict(data=[dict(id="bitcoin",symbol="BTC",type="cryptocoin")]), dict(data=[]),
                dict(data=[dict(id="eur",symbol="SEK")]),dict(data=[withdrawal,trade])]
        with patch("app.broker_api.request",side_effect=data) as get:
            records, _, _ = api.fetch("Bitpanda")
        self.assertNotIn("type",get.call_args_list[0].args[2])
        self.assertEqual(records[0]["withdrawal"]["fee"],1000)
        with closing(web.connect()) as db:
            rows = api.preview(db, records)
            self.assertFalse(rows[0]["incoming_match"])
            api.confirm(db, records, 0, api.imports.digest(rows))
            records[0].pop("withdrawal")
            self.assertEqual(api.preview(db,records)[0]["status"],"Redan inläst")
        for extra in ([withdrawal,withdrawal], [dict(withdrawal,transactions=[])],
                      [dict(withdrawal,transactions=[dict(leg,status="REJECTED")])]):
            api.withdrawal_hints(extra, {"bitcoin":"BTC"}, records)
            self.assertNotIn("withdrawal",records[0])

    def test_unrelated(self):
        data=[firi(side="ask"), firi(price="0"), firi(date="2025-01-01"), firi(cost="0.5"),
              firi(market="ETHNOK"),firi(amount_currency="SOL"),firi(amount="-1"),firi(side="buy")]
        with patch("app.broker_api.request",return_value=data):
            rows, skipped, more = api.fetch("Firi")
        self.assertEqual((len(rows),skipped,more),(1,7,False))

    @patch.dict(os.environ, FIRI_API_KEY="test-access-only")
    @patch("app.broker_api.HTTPSConnection")
    def test_no_redirect_or_secret(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 302
        html = self.send("/borskop",service="Firi",action="fetch").text
        self.assertIn("HTTP 302",html)
        self.assertNotIn("test-access-only",html)
        connect.assert_called_once()
        self.assertEqual(connect.call_args.args,("api.firi.com",))
        method, path = connect.return_value.request.call_args.args
        self.assertEqual((method,path),("GET","/v2/history/orders?count=100"))
        response.status = 200
        response.read.return_value = json.dumps([firi()]).encode()
        self.assertIn("80 NOK",self.send("/borskop",service="Firi",action="fetch").text)

    def test_nordic_purchase(self):
        with patch("app.rates.observations",return_value={date(2025,1,3):Decimal("0.97")}):
            resp=self.post("Köp","0.0001","80","2025-01-03T09:03",currency="NOK")
        self.assertEqual(resp.status_code,303)
        with closing(web.connect()) as db:
            self.assertEqual(Decimal(db.execute("SELECT sek FROM events").fetchone()[0]),Decimal("77.60"))

    @patch.dict(os.environ, NBX_ACCOUNT_ID="account", NBX_KEY_ID="key", NBX_SECRET="ZmFrZQ==",
                NBX_PASSPHRASE="test-phrase")
    @patch("app.broker_api.HTTPSConnection")
    def test_nbx(self, connect):
        order = nbx_order()
        partial = dict(order, quantity="0.5")
        overnight = dict(order, fills=[order["fills"][0], dict(order["fills"][1], createdAt="2025-01-03T23:10:00Z")])
        data = [order, partial, overnight, dict(order, side="SELL"), dict(order, events={}), dict(order, fills=[])]
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.read.side_effect = [b'{"token":"temporary"}', json.dumps(data).encode()]
        self.assertIn("handelsbehörighet", self.send("/borskop", service="NBX", action="fetch").text)
        connect.assert_not_called()
        html = self.send("/borskop", service="NBX", action="fetch", nbx_ack="1").text
        self.assertIn("5 andra", html)
        self.assertIn("250 kr", html)
        self.assertNotIn("data-fx=", html)
        for value in ("test-phrase", "ZmFrZQ==", "temporary"):
            self.assertNotIn(value, html)
        auth, history = connect.return_value.request.call_args_list
        self.assertEqual(auth.args, ("POST", "/accounts/account/api_keys/key/tokens"))
        self.assertEqual(history.args, ("GET", "/accounts/account/orders"))
        self.assertEqual(history.kwargs["headers"]["Authorization"], "Bearer temporary")
        self.assertEqual(connect.call_args.args, ("api.nbx.com",))
        with self.client.session_transaction() as state:
            key = state["broker_preview"]
        self.assertEqual(self.send("/borskop", service="NBX", apply=key, row="0").status_code, 303)
        with closing(web.connect()) as db:
            self.assertEqual(tuple(db.execute("SELECT original,currency FROM evidence").fetchone()), ("250","SEK"))

    @patch.dict(os.environ, NBX_ACCOUNT_ID="../bad", NBX_KEY_ID="key", NBX_SECRET="ZmFrZQ==", NBX_PASSPHRASE="a")
    @patch("app.broker_api.HTTPSConnection")
    def test_invalid_nbx_path(self, connect):
        with self.assertRaises(api.Error):
            api.fetch("NBX")
        connect.assert_not_called()


def nbx_order():
    return dict(id="order1", side="BUY", market="BTC-SEK", quantity="0.0003", events=dict(closedAt=STAMP),
                fills=[dict(price="900000", quantity="0.0001", createdAt=STAMP),
                       dict(price="800000", quantity="0.0002", createdAt=STAMP)])


@patch.dict(os.environ, BITPANDA_API_KEY="test-only")
class DepositGuard(TestCase):
    setUp = test_journal.Journal.setUp
    send = test_archive.Archive.send

    def prepare(self):
        import time
        stamp = int(time.time()) - 600
        row = api.bitpanda(operation(), {"bitcoin":"BTC"}, {"eur":"SEK"})
        row.update(timestamp=stamp, withdrawal=dict(stamp=stamp+60, sent=199000, fee=1000))
        self.txid = "a"*64
        with closing(web.connect()) as db, db:
            db.execute("INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind) VALUES('BTC',?,?,199000,0,'in')",
                       (self.txid, stamp+300))
        return [row]

    @patch("app.broker_api.fetch")
    def test_deposit_before_purchase(self, fetch):
        records = self.prepare()
        fetch.return_value = records, 1, False
        check = self.send("/borskop/kontroll",asset="BTC",txid=self.txid)
        self.assertIn("egen överföring",check.json["warnings"][api.imports.digest(self.txid)])
        response = self.send("/",kind="Köp",currency="SEK",original="100",txid=self.txid)
        self.assertIn("Möjlig egen överföring från Bitpanda", response.text)
        self.assertIn('name="separate"',response.text)
        with closing(web.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone()[0],0)
            self.assertTrue(api.preview(db, records)[0]["incoming_match"])

    @patch("app.broker_api.fetch")
    def test_already_booked_deposit(self, fetch):
        records = self.prepare()
        fetch.return_value = [], 0, False
        self.assertEqual(self.send("/",kind="Köp",currency="SEK",original="100",txid=self.txid).status_code,303)
        fetch.return_value = records, 1, False
        self.assertIn("Möjligt dubbelköp",self.send("/borskop",service="Bitpanda",action="fetch").text)
        with closing(web.connect()) as db, db:
            rows = api.preview(db,records)
            saved = api.confirm(db,records,0,api.imports.digest(rows))
        response = self.send("/",kind="Köp",currency="SEK",original="100",txid=saved["target"])
        self.assertIn("Möjligt dubbelköp",response.text)
        with closing(web.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone()[0],1)

    @patch("app.broker_api.fetch")
    def test_no_guess_on_failure_or_different_amount(self, fetch):
        records = self.prepare()
        fetch.side_effect = api.Error("offline")
        form = dict(kind="Köp",currency="SEK",original="100",txid=self.txid)
        self.assertIn("Kunde inte kontrollera Bitpanda",self.send("/",**form).text)
        fetch.side_effect = None
        records[0]["withdrawal"]["sent"] -= 1
        fetch.return_value = records, 0, False
        self.assertEqual(self.send("/",**form).status_code,303)

    def test_wallet_label_is_separate_from_source(self):
        self.prepare()
        with closing(web.connect()) as db, db:
            db.execute("INSERT INTO wallets(asset,spec,name) VALUES('BTC','demo','Testkonto')")
            db.execute("INSERT INTO wallet_moves VALUES('BTC',?,?,0,199000)",
                       (self.txid, web.wallets.field('demo')))
            self.assertEqual(web.watch.view(db,'BTC')['items'][0]['wallet_name'],'Testkonto')
            db.execute("UPDATE wallet_moves SET delta=1")
            self.assertFalse(web.watch.view(db,'BTC')['items'][0]['wallet_name'])
