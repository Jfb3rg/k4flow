"""Simulated HTTPS, real Ed25519 signatures, temporary user stores only."""

import base64
from contextlib import closing
from decimal import Decimal
import re
import threading
import time
from unittest import TestCase
from unittest.mock import patch, MagicMock
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from app import revx, revx_sync, web
from tests import test_journal

UID = "01234567-aaaa-bbbb-cccc-123456789012"
OUT = "01234567-aaaa-bbbb-cccc-123456789013"
TX = "a" * 64
TEST_KEY = "7" * 64
STAMP = 1717754400000
BUY = dict(
    id=UID,
    status="completed",
    type="buy",
    created_date=STAMP,
    source=dict(currency="SEK", amount="500.00"),
    destination=dict(currency="BTC", amount="0.01"),
)
SEND = dict(
    id=OUT,
    status="completed",
    type="send",
    created_date=STAMP + 300000,
    source=dict(currency="BTC", amount="0.010", fee="0.0001", fee_currency="BTC"),
    destination=dict(currency="BTC", amount="0.0099", account=dict(crypto_address="bc1example")),
    crypto_transaction_hash=TX,
    network="BITCOIN",
)


def fake(endpoint, **params):
    if endpoint == "balances":
        return [dict(currency="BTC", total="0.1")]
    if endpoint == "transactions":
        return {"data": [BUY, SEND] if params["start_date"] <= STAMP <= params["end_date"] else []}
    if endpoint == "transactions/" + UID:
        return dict(BUY, source=dict(BUY["source"], fee="10", fee_currency="SEK"))
    if endpoint == "transactions/" + OUT:
        return SEND
    raise AssertionError(endpoint)


class Api(TestCase):
    def test_signed_read_only(self):
        private = Ed25519PrivateKey.generate()
        client = revx.Client(TEST_KEY, private)
        with patch("app.revx.HTTPSConnection") as factory:
            conn = factory.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"data":[]}'
            client.get("transactions", cursor="abc+/=")
            factory.assert_called_once_with("revx.revolut.com", timeout=12)
            args, kw = conn.request.call_args
            self.assertEqual(args, ("GET", "/api/1.0/transactions?cursor=abc%2B%2F%3D"))
            headers = kw["headers"]
            private.public_key().verify(
                base64.b64decode(headers["X-Revx-Signature"]),
                (headers["X-Revx-Timestamp"] + "GET/api/1.0/transactionscursor=abc%2B%2F%3D").encode(),
            )
            self.assertEqual(headers["X-Revx-API-Key"], TEST_KEY)
            for url in ["orders", "transactions/../orders", "https://example.org"]:
                with self.assertRaises(revx.Error):
                    client.get(url)
            for status in (301, 401, 403, 404, 500):
                response.status = status
                with self.assertRaises(revx.Error):
                    client.get("transactions/" + OUT)
            self.assertEqual(conn.request.call_count, 6)

    def test_windows_pagination_dedup(self):
        client = MagicMock()

        def page(endpoint, **params):
            data = fake(endpoint, **params)
            if endpoint == "transactions" and data["data"] and not params.get("cursor"):
                return dict(data=[BUY], metadata=dict(next_cursor="token"))
            return data

        client.get.side_effect = page
        result = revx.history(client, 1704063600000, 1735686000000, lambda label: None)
        self.assertEqual(len(result["records"]), 2)
        windows = [c.kwargs for c in client.get.call_args_list if c.args[0] == "transactions"]
        self.assertGreater(len(windows), 12)
        self.assertEqual(min(p["start_date"] for p in windows), 1704063600000)
        self.assertEqual(max(p["end_date"] for p in windows), 1735686000000)
        self.assertTrue(all(0 < p["end_date"] - p["start_date"] <= 30 * revx.DAY for p in windows))
        self.assertEqual(sum(bool(p.get("cursor")) for p in windows), 1)
        send, buy = result["records"]
        self.assertEqual(
            (send["quantity"], send["debit"], send["txid"]), (Decimal(".0099"), Decimal(".01"), TX)
        )
        self.assertEqual((buy["value"], buy["fees"]), (500, [(10, "SEK")]))

    def test_mismatch_and_missing(self):
        d = revx.normalize(BUY, dict(BUY, source=dict(BUY["source"], amount="510")))
        self.assertEqual(d["differences"], [("Från", 500, 510, "SEK")])
        self.assertEqual(d["fees"], [])
        for bad in (
            dict(BUY, id=OUT),
            dict(BUY, status="failed"),
            dict(BUY, source=dict(amount="NaN", currency="SEK")),
        ):
            with self.assertRaises(revx.Error):
                revx.normalize(BUY, bad)

    def test_invalid_page(self):
        client = MagicMock()
        for data in ({}, {"data": [], "metadata": {"next_cursor": "again"}}):
            client.get.return_value = data
            with self.assertRaises(revx.Error):
                revx.history(client, 1704063600000, 1735686000000, lambda label: None)


class Integration(TestCase):
    post = test_journal.Journal.post
    path = "/revolut?year=2024"

    def setUp(self):
        test_journal.Journal.setUp(self)
        self.addCleanup(revx_sync.clear, web.DB)
        p = patch("app.revx.Client.get", side_effect=fake)
        self.api = p.start()
        self.addCleanup(p.stop)

    def page(self):
        r = self.client.get(self.path, auth=self.auth)
        self.assertEqual(r.status_code, 200)
        return r.text

    def send(self, action, **fields):
        page = self.page()
        form = {
            name: re.search('name="' + name + '" value="([^"]*)"', page)[1] for name in ("token", "version")
        }
        r = self.client.post(self.path, auth=self.auth, data=dict(form, action=action, **fields))
        self.assertEqual(r.status_code, 303)
        self.assertNotIn(TEST_KEY, str(r.headers))

    def wait(self):
        for i in range(500):
            with revx_sync.LOCK:
                if not revx_sync.state(web.DB)["job"]:
                    return
            time.sleep(0.01)
        self.fail("background request did not complete")

    def connect(self):
        self.send("generate")
        self.assertIn("BEGIN PUBLIC KEY", self.page())
        self.send("connect", readonly="yes", api_key=TEST_KEY)
        self.wait()

    def test_global_connection_and_restart(self):
        self.connect()
        self.assertNotIn('name="year"', self.page())
        self.assertNotIn('name="first"', self.page())
        self.assertIn("500 SEK", self.page())
        windows = [c.kwargs for c in self.api.call_args_list if c.args[0] == "transactions"]
        self.assertEqual(min(p["start_date"] for p in windows), revx_sync.BEGIN)
        latest = max(p["end_date"] for p in windows)
        self.assertNotIn(TX.encode(), revx_sync.cachefile(web.DB).read_bytes())
        revx_sync.clear(web.DB)
        self.api.reset_mock()
        self.path = "/revolut?year=2021"
        self.assertIn("500 SEK", self.page())
        self.assertFalse(self.api.called)
        self.send("refresh")
        self.wait()
        self.assertEqual([c.args[0] for c in self.api.call_args_list], ["balances", "transactions"])
        self.assertEqual(self.api.call_args_list[-1].kwargs["start_date"], latest)
        self.assertIn("500 SEK", self.page())

    def test_interrupted_backfill(self):
        def stop(endpoint, **params):
            if endpoint == "transactions" and params["end_date"] < STAMP - revx_sync.WINDOW:
                raise revx.Error(revx.LIMIT)
            return fake(endpoint, **params)

        self.api.side_effect = stop
        self.connect()
        old = revx_sync.state(web.DB)["cache"]
        self.assertIsNotNone(old["backfill"])
        self.assertIn("500 SEK", self.page())
        self.api.reset_mock()
        self.api.side_effect = fake
        revx_sync.clear(web.DB)
        self.send("refresh")
        self.wait()
        ends = [c.kwargs["end_date"] for c in self.api.call_args_list if c.args[0] == "transactions"]
        self.assertEqual(ends[1], old["backfill"])
        self.assertIsNone(revx_sync.state(web.DB)["cache"]["backfill"])
        self.assertEqual(self.page().count("500 SEK"), 1)

    def test_pending_rechecked_and_new_only(self):
        def pending(endpoint, **params):
            if endpoint == "transactions/" + OUT:
                return dict(SEND, status="pending")
            return fake(endpoint, **params)

        self.api.side_effect = pending
        self.connect()
        self.assertIn("Väntar", self.page())
        self.api.reset_mock()
        self.api.side_effect = fake
        self.send("refresh")
        self.wait()
        self.assertEqual(
            [c.args[0] for c in self.api.call_args_list], ["balances", "transactions", "transactions/" + OUT]
        )
        self.assertFalse(revx_sync.state(web.DB)["cache"]["retry"])
        self.assertNotIn("Väntar", self.page())

    def test_flow(self):
        self.post("Köp", "0.01", "500")
        with closing(web.connect()) as db, db:
            db.execute(
                "INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind) VALUES ('BTC',?,?,990000,0,'in')",
                (TX, STAMP // 1000 + 300),
            )
        self.connect()
        page = self.page()
        for word in (
            "1 köp i SEK",
            "500 SEK",
            "Egen flytt",
            "Finns redan",
            "0,0099 BTC",
            "0,0001 BTC",
            "0,1 BTC",
        ):
            self.assertIn(word, page)
        self.assertNotIn(TEST_KEY, page)
        self.assertNotIn("PRIVATE KEY", page)
        with closing(web.connect()) as db:
            self.assertEqual(len(web.rows(db, "BTC")), 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM inbox").fetchone()[0], 1)
            self.assertIsNone(db.execute("SELECT event FROM inbox").fetchone()[0])
        self.assertNotIn(TEST_KEY.encode(), web.DB.read_bytes())
        path = revx_sync.vault(web.DB)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(TEST_KEY.encode(), path.read_bytes())
        with self.assertRaises(revx.Error):
            revx_sync.load(web.DB, "wrong")
        self.send("disconnect", confirm="yes")
        self.assertFalse(path.exists())
        self.assertFalse(revx_sync.cachefile(web.DB).exists())
        self.assertNotIn("500 SEK", self.page())

    def test_reset_handles_key_file_failure(self):
        from tests.test_backups import Backups

        self.send("generate")
        self.post("Köp", "0.01", "500")
        with patch.object(revx_sync, "clear", side_effect=OSError):
            resp = Backups.request_copy(self, reset="1", scope="all", confirm="RENSA")
        self.assertIn(
            "Revolut-data kunde inte rensas helt", self.client.get(resp.location, auth=self.auth).text
        )
        with closing(web.connect()) as db:
            self.assertFalse(web.rows(db, "BTC"))

    def test_other_currency_keeps_duplicate_warning(self):
        self.post("Köp", "0.01", "500")
        self.connect()
        with revx_sync.LOCK:
            rec = revx_sync.state(web.DB)["cache"]["items"][UID]
            rec["currency"] = "GBP"
        page = self.page()
        self.assertIn("Möjlig dubblett", page)
        self.assertIn("Kontrollera valutan", page)

    def test_rejected(self):
        self.send("generate")
        self.send("connect", api_key=TEST_KEY)
        self.assertFalse(self.api.called)
        self.api.side_effect = OSError(TEST_KEY)
        self.send("connect", readonly="yes", api_key=TEST_KEY)
        self.wait()
        self.assertNotIn(TEST_KEY, self.page())
        self.assertEqual(revx_sync.load(web.DB, web.PASSWORD)[0]["key"], "")

    def test_disconnect_inflight(self):
        started = threading.Event()
        end = threading.Event()

        def slow(*args, **kwargs):
            started.set()
            end.wait(3)
            return []

        self.api.side_effect = slow
        self.send("generate")
        self.send("connect", readonly="yes", api_key=TEST_KEY)
        self.assertTrue(started.wait(2))
        self.send("disconnect", confirm="yes")
        end.set()
        self.assertIn("Skapa nyckelpar", self.page())
        self.assertFalse(revx_sync.vault(web.DB).exists())

    def test_timer_and_error(self):
        self.connect()
        self.api.reset_mock()
        revx_sync.tick(web.DB, web.PASSWORD)
        self.assertFalse(self.api.called)
        self.api.side_effect = revx.Error(revx.LIMIT)
        self.send("refresh")
        self.wait()
        page = self.page()
        self.assertIn(revx.LIMIT, page)
        self.assertIn("500 SEK", page)
        self.api.side_effect = fake
        self.send("auto")
        self.wait()
        revx_sync.clear(web.DB)
        self.api.reset_mock()
        revx_sync.tick(web.DB, web.PASSWORD)
        self.wait()
        self.assertTrue(self.api.called)
        self.assertIn("500 SEK", self.page())
        self.assertIn("500 SEK", self.page())
        self.api.reset_mock()
        revx_sync.tick(web.DB, web.PASSWORD)
        self.assertFalse(self.api.called)

    def test_swap(self):
        from app import revx_match

        row = dict(BUY, source=dict(amount="3", currency="SOL"))
        record = revx.normalize(row, row)
        with closing(web.connect()) as db:
            revx_match.compare(db, [record])
        self.assertIn("3 SOL", record["swap"])
        self.assertIn("0,01 BTC", record["swap"])
        self.assertEqual(record["level"], "warn")


class Limits(TestCase):
    def test_retry_and_rate(self):
        c = revx.Client(TEST_KEY, Ed25519PrivateKey.generate())
        with patch("app.revx.HTTPSConnection") as factory, patch.object(c, "pause") as pause:
            res = factory.return_value.getresponse.return_value
            res.status = 429
            res.getheader.return_value = "1500"
            with self.assertRaises(revx.Retry):
                c.get("balances")
            self.assertEqual(pause.call_count, 2)
            pause.assert_called_with(1.5)
        c.budget = []
        clock = [0.0]
        with patch("app.revx.time.monotonic", side_effect=lambda: clock[0]), patch(
            "app.revx.time.sleep", side_effect=lambda s: clock.__setitem__(0, clock[0] + s)
        ):
            for _ in range(13):
                c.limit(30)
            self.assertGreaterEqual(clock[0], 4)
            for _ in range(21):
                c.limit(30)
            self.assertGreaterEqual(clock[0], 60)

    def test_partial(self):
        def partial(endpoint, **params):
            if endpoint == "transactions/" + OUT:
                raise revx.Missing(revx.BAD)
            payload = fake(endpoint, **params)
            if endpoint == "transactions" and payload["data"]:
                payload["data"].append(dict(BUY, type="unknown"))
            return payload

        client = MagicMock()
        client.get.side_effect = partial
        result = revx.history(client, 1704063600000, 1735686000000, lambda label: None)
        self.assertEqual((len(result["records"]), result["unsupported"] + len(result["retry"])), (1, 2))
        d = revx.normalize(
            BUY, dict(BUY, source=dict(BUY["source"], amount="510", fee="10", fee_currency="SEK"))
        )
        self.assertFalse(d["differences"])
        self.assertEqual(d["explained"], [("Från", 500, 510, "SEK")])
