import json
import re
from contextlib import closing
from decimal import Decimal
from unittest import TestCase

from app import revx_sync, web
from tests import test_revx as mock


class Review(TestCase):
    setUp = mock.Integration.setUp
    path = "/revolut"
    page = mock.Integration.page
    send = mock.Integration.send
    wait = mock.Integration.wait
    connect = mock.Integration.connect
    post = mock.Integration.post

    def form(self, uid, choice, **values):
        html = self.page()
        block = html.split('name="uid" value="' + uid + '"')[1]
        data = {
            name: re.search('name="' + name + '" value="([^"]+)"', source)[1]
            for name, source in [
                ("version", html),
                ("token", html),
                ("snapshot", block),
            ]
        }
        return dict(data, uid=uid, choice=choice, action="review", **values)

    def submit(self, data, confirm=False):
        if confirm:
            data = dict(data, confirm="yes", checked="yes")
        return self.client.post(self.path, auth=self.auth, data=data)

    def confirm(self, data):
        page = self.submit(data)
        self.assertIn("Bekräfta och spara", page.text)
        self.assertEqual(self.submit(data, True).status_code, 303)
        with self.client.session_transaction() as s:
            self.assertFalse(s.get("rev_error"), s.get("rev_error"))
        return page.text

    def test_decisions(self):
        self.connect()
        for choice in ["unknown", "gift"]:
            self.confirm(self.form(mock.OUT, choice))
            self.assertIn("2 behöver granskas", self.page())
        self.confirm(self.form(mock.OUT, "own", wallet="Test Wallet"))
        revx_sync.clear(web.DB)
        self.assertIn("Egen överföring · Test Wallet", self.page())
        self.path = "/revolut?filter=review"
        self.assertNotIn("0,0099 BTC", self.page())
        self.path = "/revolut?filter=done"
        self.assertIn("0,0099 BTC", self.page())
        self.path = "/revolut"
        revx_sync.state(web.DB)["cache"]["items"][mock.OUT]["quantity"] = Decimal(
            ".0098"
        )
        self.assertIn("Uppgifterna har ändrats", self.page())
        self.confirm(self.form(mock.OUT, "unlink"))
        with closing(web.connect()) as db:
            self.assertFalse(web.rows(db, "BTC"))

    def test_existing_sale(self):
        self.post("Köp", "0.01", "500")
        self.post(
            "Sälj",
            "0.0099",
            "600",
            stamp="2024-06-07T12:05",
            fee="0.0001",
            fee_value="4",
            sale_basis="before",
        )
        with closing(web.connect()) as db, db:
            db.execute("UPDATE events SET stamp='2024-06' WHERE id=2")
        self.connect()
        self.assertIn("Antal och avgift stämmer exakt", self.page())
        data = self.form(mock.OUT, "sale", event="2")
        self.confirm(data)
        self.assertIn("2 klara", self.page())
        self.assertEqual(self.submit(data, True).status_code, 403)
        with closing(web.connect()) as db, db:
            self.assertEqual(len(web.rows(db, "BTC")), 2)
            db.execute("UPDATE events SET sek='601' WHERE id=2")
        self.assertIn("Uppgifterna har ändrats", self.page())
        self.submit(
            self.form(
                mock.OUT,
                "sale",
                event="new",
                sek="600",
                network="0.0001",
                fee_value="4",
            )
        )
        self.assertIn("redan en möjlig försäljning", self.page())

    def test_new_payment(self):
        self.post("Köp", "0.01", "500")
        self.connect()
        data = self.form(
            mock.OUT, "payment", event="new", sek="600", network="0.0001", fee_value="4"
        )
        self.submit(data, True)
        with closing(web.connect()) as db:
            self.assertEqual(len(web.rows(db, "BTC")), 1)
        self.assertIn("Utgående saldo", self.confirm(data))
        with closing(web.connect()) as db:
            self.assertEqual(len(web.rows(db, "BTC")), 2)
            self.assertEqual(
                db.execute("SELECT tag FROM event_notes").fetchone()[0], "Betalning"
            )
            self.assertEqual(web.report(web.rows(db, "BTC"), 2024)["qty"], 0)
        self.assertIn("2 klara", self.page())

    def test_pair(self):
        self.post("Köp", "0.01", "500")
        self.post("Köp", "0.0001", "1", stamp="2024-06-30T00:00")
        with closing(web.connect()) as db, db:
            for key, kind, units in [
                (1, "Köp", "0.009999994"),
                (2, "Justering", "0.000099994"),
            ]:
                db.execute(
                    "UPDATE events SET atoms=NULL,kind=?,legacy=?,stamp='2024-06' WHERE id=?",
                    (kind, json.dumps({"precision": {"atoms": units}}), key),
                )
        self.connect()
        self.assertIn("0,000000006 BTC", self.page())
        data = self.form(mock.UID, "correct", event="1")
        self.submit(data)
        self.assertIn("Kontrollera saldojusteringen", self.page())
        self.confirm(dict(data, paired="2", adjusted="0,0001"))
        with closing(web.connect()) as db:
            self.assertEqual(
                [x["atoms"] for x in web.rows(db, "BTC")], [1000000, 10000]
            )
            self.assertEqual(
                len(
                    json.loads(
                        db.execute("SELECT payload FROM revisions").fetchone()[0]
                    )
                ),
                2,
            )

    def test_near_sale_and_unlink(self):
        self.post("Köp", "0.02", "500", stamp="2024-06-01T10:00")
        self.post(
            "Sälj",
            "0.0099",
            "600",
            stamp="2024-06-06T12:05",
            fee="0.0001",
            fee_value="4",
            sale_basis="before",
        )
        self.connect()
        self.submit(
            self.form(
                mock.OUT,
                "sale",
                event="new",
                sek="600",
                network="0.0001",
                fee_value="4",
            )
        )
        self.assertIn("redan en möjlig försäljning", self.page())
        self.confirm(self.form(mock.OUT, "sale", event="2"))
        self.submit(self.form(mock.OUT, "own", wallet="Demo"))
        self.assertIn("ta bort bekräftelsen först", self.page())
        with closing(web.connect()) as db, db:
            db.execute(
                "INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind) VALUES ('BTC',?,?,990000,0,'in')",
                (mock.TX.upper(), mock.STAMP // 1000 + 300),
            )
        self.assertIn("Uppgifterna har ändrats", self.page())

    def test_recheck(self):
        self.connect()
        self.confirm(self.form(mock.OUT, "own", wallet="Example"))
        self.api.reset_mock()
        self.api.side_effect = lambda endpoint, **args: dict(
            mock.SEND, status="reverted"
        )
        self.send("recheck", uid=mock.OUT)
        self.wait()
        self.assertEqual(
            [x.args[0] for x in self.api.call_args_list], ["transactions/" + mock.OUT]
        )
        self.assertIn("Uppgifterna har ändrats", self.page())

    def test_keep_and_stale_preview(self):
        self.post("Köp", "0.0099", "500")
        self.connect()
        data = self.form(mock.UID, "correct", event="1")
        self.assertIn("Utgående saldo", self.submit(data).text)
        with closing(web.connect()) as db, db:
            db.execute("UPDATE events SET atoms=991000")
        self.submit(data, True)
        self.assertIn("Underlaget har ändrats", self.page())
        self.confirm(self.form(mock.UID, "keep", event="1"))
        with closing(web.connect()) as db:
            self.assertEqual(web.rows(db, "BTC")[0]["atoms"], 991000)

    def test_cancel_filtered_preview(self):
        self.connect()
        self.path = "/revolut?filter=review"
        data = self.form(mock.OUT, "own", wallet="Demo")
        page = self.submit(data)
        self.assertIn('form="cancel-review">Avbryt', page.text)
        signature = re.search('name="preview" value="([^"]+)"', page.text)[1]
        response = self.submit(dict(action="cancel_review", token=data["token"], preview=signature))
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, self.path + "#history")
        self.assertIn("Inget sparades", self.page())
        self.submit(data, True)
        with closing(web.connect()) as db:
            self.assertFalse(db.execute("SELECT * FROM revx_links").fetchall())
            self.assertFalse(web.rows(db, "BTC"))
