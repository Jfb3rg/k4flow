from contextlib import closing
from unittest import TestCase
import re

from app import backups, web, years
from tests import test_watch


class YearMarks(TestCase):
    setUp = test_watch.WatchTest.setUp
    post = test_watch.WatchTest.post
    sync = test_watch.WatchTest.sync

    def mark(self, year, action="mark", snapshot=None):
        page = self.client.get(f"/oversikt?year={year}", auth=self.auth).text
        def value(key):
            return re.search(f'name="{key}" value="([^"]+)"', page)[1]
        response = self.client.post(f"/arsstatus?year={year}", auth=self.auth,
            data=dict(action=action, token=value("token"), snapshot=snapshot or value("snapshot")))
        self.assertEqual(response.status_code, 303)
        return self.client.get(response.location, auth=self.auth).text

    def test_year_boundaries_and_reopening(self):
        for year in (2023, 2024, 2025):
            self.assertIn("✓ Klarmarkerat", self.mark(year))
        self.sync(test_watch.TX)
        with closing(web.connect()) as db:
            state = years.states(db, 2025)
            self.assertTrue(state[2023]["done"])
            self.assertFalse(state[2024]["done"])
            self.assertFalse(state[2025]["done"])
        self.assertIn("Granska igen", self.client.get(self.url, auth=self.auth).text)
        self.assertIn("Öppna 2024 igen", self.mark(2024))
        self.assertIn("Klarmarkera 2024", self.mark(2024, "open"))

    def test_stale_form_and_earlier_purchase(self):
        self.assertIn("Underlaget har ändrats", self.mark(2024, snapshot="old"))
        self.mark(2024)
        self.post(kind="Köp", units="0.5", original="300", currency="SEK", stamp="2023-01-01T10:00")
        self.assertIn("Granska igen", self.client.get(self.url, auth=self.auth).text)
        with closing(web.connect()) as db:
            self.assertEqual(len(web.rows(db, "BTC")), 1)

    def test_backup_reset_restore(self):
        self.mark(2024)
        with closing(web.connect()) as db:
            backups.reset(db, web.DB, False)
            self.assertFalse(years.states(db, 2024)[2024]["date"])
            backups.restore(db, web.DB, backups.listing(web.DB)[0]["name"])
            self.assertTrue(years.states(db, 2024)[2024]["done"])

    def test_edit_unfinished_import_then_reopen(self):
        with closing(web.connect()) as db, db:
            db.execute("""INSERT INTO incomplete VALUES('x','SOL','{"month":"2024-01"}',0)""")
        self.mark(2024)
        with closing(web.connect()) as db, db:
            db.execute("""UPDATE incomplete SET payload='{"month":"2024-01","atoms":2}'""")
            self.assertFalse(years.states(db, 2024)[2024]["done"])
        self.assertIn("Klarmarkera 2024", self.mark(2024, "open", "old"))
        with closing(web.connect()) as db:
            self.assertIsNone(years.states(db, 2024)[2024]["date"])
