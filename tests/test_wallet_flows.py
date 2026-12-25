from contextlib import closing
from datetime import date
from decimal import Decimal as D
from io import BytesIO
import re
from unittest import TestCase
from unittest.mock import patch

from app import backups, flows, web
from tests import test_journal
from tests.test_flow_readers import safello, srow, sout, TX


class Flows(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post
    path = "/floden?year=2024"

    def page(self):
        return self.client.get(self.path, auth=self.auth).text

    def send(self, action, **kw):
        html = self.page()
        token = re.search('name="token" value="([^"]+)"', html)[1]
        return self.client.post(
            self.path, auth=self.auth, data=dict(token=token, action=action, **kw)
        )

    def upload(self, raw=None, replace=""):
        html = self.page()
        key = re.search('name="sources" value="([^"]+)"', html)[1]
        return self.send(
            "upload",
            sources=key,
            files=(BytesIO(raw or safello(sout(), srow())), "file.csv"),
            replace=replace,
        )

    def plan(self):
        with closing(web.connect()) as db:
            return flows.analyse(db, [], 2024)

    def seed(self):
        self.post("Köp", "0.01", "400", stamp="2024-01-01T10:00")
        self.post("Köp", "0.001", "1", stamp="2024-12-01T00:00")
        self.upload()
        with closing(web.connect()) as db, db:
            db.execute(
                "UPDATE events SET stamp='2024-01',legacy=json_object('test',1) WHERE id=1"
            )
            db.execute(
                "UPDATE events SET kind='Justering',legacy=json_object('test',1),sek='0',original='0' WHERE id=2"
            )
            db.execute(
                "INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind,ignored) VALUES('BTC',?,1704114000,900000,0,'in',2)",
                (TX,),
            )
            p = flows.analyse(db, [], 2024)
            self.assertTrue(p["ready"])
            return dict(
                revision=p["revision"],
                operation="split",
                **{"fee_" + str(p["fees"][0]["key"]): "20"},
            )

    def test_import_idempotent(self):
        self.assertEqual(self.upload().status_code, 303)
        self.upload()
        self.assertEqual(len(self.plan()["files"]["Safello"]), 2)
        self.upload(safello(srow()))
        self.assertIn("Bekräfta ersättning", self.page())
        self.upload(b"bad file", replace="yes")
        with closing(web.connect()) as db:
            self.assertEqual(len(flows.load(db)["Safello"]), 2)
            self.assertFalse(web.rows(db, "BTC"))
            name = backups.create(db, web.DB)
            with db:
                db.execute("DELETE FROM flow_files")
            backups.restore(db, web.DB, name)
            self.assertEqual(len(flows.load(db)["Safello"]), 2)
            backups.reset(db, web.DB, True)
            self.assertFalse(flows.load(db))

    def test_split_preview_undo(self):
        form = self.seed()
        page = self.send("review", **form)
        self.assertIn("K4 och saldo", page.text)
        self.assertIn("400", page.text)
        with closing(web.connect()) as db:
            self.assertEqual(len(web.rows(db, "BTC")), 2)
        self.send("review", confirm="yes", checked="yes", **form)
        self.assertIn("Journalen uppdaterades", self.page())
        self.assertFalse(self.plan()["ready"])
        with closing(web.connect()) as db:
            result = web.report(web.rows(db, "BTC"), 2024)
            self.assertEqual(result["qty"], D(".009"))
            self.assertEqual(result["fees"], D(".001"))
            self.assertEqual(result["result"], D("-20"))
            web.edits.undo(
                db,
                "BTC",
                web.edits.states(db, "BTC"),
                db.execute("select max(id) from revisions").fetchone()[0],
            )
            self.assertEqual(web.report(web.rows(db, "BTC"), 2024)["fees"], 0)

    def test_stale(self):
        form = self.seed()
        self.send("review", **form)
        with closing(web.connect()) as db, db:
            db.execute("UPDATE events SET sek='401' WHERE id=1")
        self.send("review", confirm="yes", checked="yes", **form)
        self.assertIn("Underlaget har ändrats", self.page())
        self.assertTrue(self.plan()["ready"])

    def test_sale_conflict(self):
        self.seed()
        with closing(web.connect()) as db, db:
            db.execute(
                "UPDATE events SET kind='Sälj',atoms=900000,fee_atoms=100000,stamp='2024-01-02 12:00',instant='2024-01-02T11:00:00+00:00' WHERE id=1"
            )
        self.assertFalse(self.plan()["ready"])

    def test_ambiguous(self):
        rows = [
            dict(
                key=n,
                wallet=w,
                kind="out" if n == 0 else "in",
                day=date(2024, 1, 1),
                fee=None,
                peer=None,
                qty=D("1"),
                txid=TX if n != 3 else "",
            )
            for n, w in enumerate(["QuickBit", "Exodus", "Exodus", "Proton"])
        ]
        flows.pair(rows)
        self.assertTrue(all(not r["peer"] for r in rows))

    def test_purchase(self):
        self.upload()
        p = self.plan()
        form = dict(
            operation="purchase",
            revision=p["revision"],
            key=str(p["buys"][0]["key"]),
            paid="4400",
        )
        self.assertIn("K4 och saldo", self.send("review", **form).text)
        self.send("review", confirm="yes", checked="yes", **form)
        p = self.plan()
        self.assertEqual(D(p["buys"][0]["hit"]["sek"]), 4400)
        form["revision"] = p["revision"]
        self.send("review", **form)
        with closing(web.connect()) as db:
            self.assertEqual(len(web.rows(db, "BTC")), 1)

    def test_suggest(self):
        rows = [dict(date="2024-01-01", difference=D("0.001"))]
        with (
            closing(web.connect()) as db,
            patch("app.dashboard.enabled", return_value=True),
            patch("app.prices.market", return_value=(D(500000), "Test")),
        ):
            self.assertEqual(flows.fetch_prices(db, rows), 0)
            self.assertEqual(rows[0]["fee_sek"], 500)
            self.assertTrue(rows[0]["estimate"])
