from contextlib import closing
from unittest import TestCase
from unittest.mock import patch

from app import backups, web
from tests import test_backups


class Destinations(TestCase):
    setUp = test_backups.Backups.setUp
    request_copy = test_backups.Backups.request_copy
    post = test_backups.Backups.post

    def test_move_and_return(self):
        external = web.DB.parent / "separate"
        external.mkdir()
        with patch.object(backups, "EXTERNAL", external):
            self.request_copy(create="1")
            local = backups.listing(web.DB)[0]["name"]
            self.assertEqual(self.request_copy(destination="external").status_code, 303)
            self.assertEqual(backups.listing(web.DB), [])
            self.assertEqual(self.client.get("/kopior/" + local, auth=self.auth).status_code, 404)
            self.post("Köp", "1", "500")
            with closing(web.connect()) as db:
                manual = backups.create(db, web.DB)
                auto = backups.create(db, web.DB, "auto")
                backups.restore(db, web.DB, manual)
            self.assertTrue((external / manual).is_file())
            self.assertTrue((external / auto).is_file())
            self.assertIn("skydd", {r["kind"] for r in backups.listing(web.DB)})
            self.request_copy(destination="local")
            self.assertEqual([r["name"] for r in backups.listing(web.DB)], [local])
            self.assertTrue((external / manual).is_file())

    def test_lost_mount(self):
        external = web.DB.parent / "missing"
        with patch.object(backups, "EXTERNAL", external):
            self.assertIn("Kan inte skriva", self.request_copy(destination="external").text)
            self.assertFalse(backups.external_selected(web.DB))
            external.mkdir()
            self.request_copy(destination="external")
            external.rmdir()
            with closing(web.connect()) as db, self.assertRaises(OSError):
                backups.create(db, web.DB)
            self.assertFalse(external.exists())
            self.assertFalse((web.DB.parent / "backups").exists() and list((web.DB.parent / "backups").iterdir()))
            self.assertIn("kan inte läsas", self.client.get("/kopior", auth=self.auth).text)
            self.assertEqual(self.request_copy(destination="local").status_code, 303)

    def test_reject_path_and_read_only(self):
        self.assertIn("giltig backupplats", self.request_copy(destination="../").text)
        with patch.object(backups, "EXTERNAL", web.DB.parent), patch(
            "app.backups.tempfile.TemporaryFile", side_effect=PermissionError
        ):
            self.assertIn("Kan inte skriva", self.request_copy(destination="external").text)
        self.assertFalse(backups.external_selected(web.DB))

    def test_backup_warning(self):
        with patch.object(backups, "AUTO_ERROR", True):
            self.assertIn("Automatisk säkerhetskopiering misslyckades", self.client.get("/", auth=self.auth).text)
