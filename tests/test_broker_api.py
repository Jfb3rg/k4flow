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
