from contextlib import closing
from io import BytesIO
from unittest import TestCase

from app import archive, backups, charges, exchanges, verification, web, years
from tests import test_annual_checks, test_archive, test_journal


class Verification(TestCase):
    setUp = test_journal.Journal.setUp
    send = test_archive.Archive.send
    post = test_journal.Journal.post
    report = test_journal.Journal.report
    sql = test_annual_checks.AnnualChecks.sql
    inbox = test_annual_checks.AnnualChecks.inbox
    build = test_annual_checks.AnnualChecks.build

    def state(self, event=1):
        with closing(web.connect()) as db:
            return verification.states(db)[event]

    def verify(self, event=1, **extra):
        data = {
            "snapshot": self.state(event)["key"],
            "action": "verify",
            "checked": "yes",
        }
        return self.send(f"/granska-post/{event}", **{**data, **extra})

    def test_free(self):
        for kind in verification.RECEIPTS:
            self.assertEqual(
                self.post(
                    kind,
                    "0.003",
                    "0",
                    asset="SOL",
                    stamp=f"2024-06-0{verification.RECEIPTS.index(kind) + 1}T12:00",
                ).status_code,
                303,
            )
        self.assertEqual(str(self.report("SOL")["qty"]), "0.006000000")
        self.assertTrue(self.build(asset="SOL")["Omkostnadsbelopp"]["attention"])
        self.verify()
        self.assertFalse(self.state()["verified"])
        for n, k in enumerate(verification.RECEIPTS, 1):
            self.verify(n, purpose=k)
            self.assertEqual(self.state(n)["purpose"], k)
        self.assertFalse(self.build(asset="SOL")["Omkostnadsbelopp"]["attention"])
        self.verify(action="undo")
        self.assertTrue(self.build(asset="SOL")["Omkostnadsbelopp"]["attention"])
        self.assertEqual(self.report("SOL")["cost"], 0)

    def test_inbox(self):
        self.inbox("a" * 64)
        self.assertEqual(
            self.post("Aktiveringsbelopp", "", "0", txid="a" * 64).status_code, 303
        )
        self.assertTrue(self.state()["free"])
        self.verify(purpose="Aktiveringsbelopp")
        self.assertTrue(self.state()["verified"])
        self.sql("UPDATE inbox SET conflict=1")
        self.assertTrue(self.state()["stale"])
        self.verify(purpose="Aktiveringsbelopp")
        self.assertTrue(self.build()["Underlag/inkorg"]["attention"])
        self.assertFalse(self.state()["verified"])

    def test_reject_paid(self):
        self.assertNotEqual(self.post("Aktiveringsbelopp", "2", "25").status_code, 303)
        self.assertEqual(self.report()["qty"], 0)

    def test_stale(self):
        self.post("Köp", "1", "120")
        self.post("Köp", "2", "150")
        self.sql("UPDATE events SET legacy=json_object('test',1)")
        before = self.report()
        with closing(web.connect()) as db:
            mark = years.states(db, 2024)[2024]["fingerprint"]
        for n in (1, 2):
            self.verify(n)
        self.assertEqual(before, self.report())
        with closing(web.connect()) as db:
            self.assertEqual(years.states(db, 2024)[2024]["fingerprint"], mark)
        self.assertFalse(self.build()["Omkostnadsbelopp"]["attention"])
        old = self.state()["key"]
        self.sql("UPDATE events SET sek='130' WHERE id=1")
        self.verify(snapshot=old)
        self.assertTrue(self.state()["stale"])
        self.assertTrue(self.state(2)["verified"])
        self.assertTrue(self.build()["Omkostnadsbelopp"]["attention"])

    def test_receipt_backup(self):
        self.post("Köp", "1", "100")
        self.verify()
        response = self.send(
            "/arkiv",
            event="1",
            journal="yes",
            snapshot=self.state()["key"],
            action="upload",
            original=(BytesIO(b"%PDF-1.6"), "demo.pdf"),
        )
        self.assertIn("affar-1", response.location)
        self.assertIn(
            "Granska igen", self.client.get(response.location, auth=self.auth).text
        )
        self.assertTrue(self.state()["stale"])
        self.verify()
        self.assertTrue(self.state()["verified"])
        with closing(web.connect()) as db:
            name = backups.create(db, web.DB)
            with db:
                archive.manage(
                    db,
                    next(iter(archive.linked(db)[1])),
                    {"action": "unlink", "event": "1"},
                )
            self.assertTrue(self.state()["stale"])
            backups.restore(db, web.DB, name)
            self.assertTrue(self.state()["verified"])
            backups.reset(db, web.DB, True)
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM event_checks").fetchone()[0], 0
            )

    def test_bundled_fee(self):
        self.post("Köp", "1", "100")
        self.post("Sälj", "0.1", "20", stamp="2024-07-01T10:00")
        self.sql(
            "UPDATE events SET fee_atoms=10,legacy=json_object('test',1) WHERE id=2"
        )
        before = self.report()
        with closing(web.connect()) as db:
            line = charges.annual(db, {"BTC": before})["lines"][0]
            self.assertTrue(exchanges.review(db, 2024))
        self.send(
            "/bekrafta-avgift?year=2024",
            action="verify",
            confirm="yes",
            snapshot=line["snapshot"],
        )
        with closing(web.connect()) as db:
            self.assertFalse(exchanges.review(db, 2024))
        self.assertFalse(self.build()["Avgifter"]["attention"])
        self.assertEqual(before, self.report())
        self.sql("UPDATE events SET fee_atoms=12 WHERE id=2")
        self.assertTrue(self.build()["Avgifter"]["attention"])

    def test_estimate(self):
        self.post("Köp", "1", "100")
        self.post(
            "Egen flytt", "", "", fee="0.001", fee_value="4", stamp="2024-07-01T10:00"
        )
        self.sql("UPDATE events SET source='Test · uppskattning' WHERE id=2")
        with closing(web.connect()) as db:
            line = charges.annual(db, {"BTC": self.report()})["lines"][0]
        self.verify(2)
        self.assertTrue(self.build()["Omkostnadsbelopp"]["attention"])
        self.send(
            "/bekrafta-avgift?year=2024",
            action="verify",
            confirm="yes",
            snapshot=line["snapshot"],
        )
        self.assertFalse(self.build()["Omkostnadsbelopp"]["attention"])
        self.assertFalse(self.build()["Avgifter"]["attention"])
        self.sql("UPDATE events SET fee_value='5' WHERE id=2")
        self.assertTrue(self.build()["Avgifter"]["attention"])

    def test_restore_before_checks(self):
        import sqlite3

        self.post("Köp", "1", "150")
        with closing(web.connect()) as db, closing(sqlite3.connect(":memory:")) as copy:
            copy.row_factory = sqlite3.Row
            db.backup(copy)
            archive.snapshot(db, copy)
            copy.execute("PRAGMA user_version=2")
            copy.execute("DROP TABLE fee_reviews")
            copy.execute("DROP TABLE event_checks")
            self.verify()
            self.assertTrue(self.state()["verified"])
            backups.validate(copy, db)
            backups.install(db, copy, trial=True)
            self.assertFalse(self.state()["verified"])

    def test_invalid_upload_and_wrong_snapshot(self):
        self.post("Köp", "1", "150")
        self.verify()
        for key, payload in [("bad", b"%PDF-1.6"), (self.state()["key"], b"bad")]:
            result = self.send(
                "/arkiv",
                event="1",
                journal="yes",
                snapshot=key,
                action="upload",
                original=(BytesIO(payload), "demo.pdf"),
            )
            self.assertNotEqual(result.status_code, 303)
            self.assertTrue(self.state()["verified"])
        with closing(web.connect()) as db:
            self.assertFalse(archive.linked(db))

    def test_missing_original(self):
        self.post("Köp", "1", "150")
        with closing(web.connect()) as db, db:
            key, _ = archive.save(db, "demo.pdf", b"%PDF-1.6")
            archive.link(db, key, "event", "1")
            db.execute("DELETE FROM vault.files")
        self.verify()
        self.assertFalse(self.state()["verified"])

    def test_fee_changed_by_original(self):
        self.post("Köp", "1", "150", cash_charge="2", charge_category="Handelsavgift")
        with closing(web.connect()) as db:
            line = charges.annual(db, {"BTC": self.report()})["lines"][0]
            self.send(
                "/bekrafta-avgift?year=2024",
                action="verify",
                confirm="yes",
                snapshot=line["snapshot"],
            )
            self.assertEqual(
                charges.annual(db, {"BTC": self.report()})["lines"][0]["status"],
                charges.CONFIRMED,
            )
            with db:
                key, _ = archive.save(db, "demo.pdf", b"%PDF-1.6")
                archive.link(db, key, "event", "1")
            self.assertNotEqual(
                charges.annual(db, {"BTC": self.report()})["lines"][0]["status"],
                charges.CONFIRMED,
            )

    def test_only_fee_checked(self):
        self.post("Köp", "1", "150", cash_charge="2", charge_category="Handelsavgift")
        with closing(web.connect()) as db:
            line = charges.annual(db, {"BTC": self.report()})["lines"][0]
            self.send(
                "/bekrafta-avgift?year=2024",
                action="verify",
                confirm="yes",
                snapshot=line["snapshot"],
            )
            name = backups.create(db, web.DB)
            backups.restore(db, web.DB, name)
            self.sql("UPDATE cash_charges SET amount='4'")
            self.assertTrue(
                charges.annual(db, {"BTC": self.report()})["lines"][0]["changed"]
            )
            self.assertIn(
                "Granska avgift igen",
                self.client.get("/?asset=BTC&year=2024", auth=self.auth).text,
            )
            self.assertTrue(self.build()["Avgifter"]["attention"])

    def test_zero_formats(self):
        for v in ("0", "0,0", "0.0", "0.00", "0,00", ""):
            self.assertTrue(verification.zero(v))
        for v in ("1", "-1", "0,01", "0.1", "0e0"):
            self.assertFalse(verification.zero(v))
