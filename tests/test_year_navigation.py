from contextlib import closing
from decimal import Decimal
from unittest import TestCase
from app import diagnostics, web, watch
from tests import test_journal


class Navigation(TestCase):
    setUp = test_journal.Journal.setUp
    post = test_journal.Journal.post

    def get(self, path, auth=None):
        return self.client.get(path, auth=auth or self.auth)

    def send(self, path, **values):
        self.get(path)
        with self.client.session_transaction() as s:
            values["token"] = s["token"]
        return self.client.post(path, data=values, auth=self.auth)

    def test_change_username(self):
        for name, repeat in [("ab","ac"),("a:b","a:b"),("",""),("x"*49,"x"*49)]:
            self.assertEqual(self.send("/kopior",login_name=name,repeat_name=repeat).status_code,200)
            self.assertEqual(self.get("/").status_code,200)
        self.assertEqual(self.send("/kopior",login_name="Demo.7",repeat_name="Demo.7").status_code,303)
        self.assertEqual(self.get("/").status_code,401)
        self.assertEqual(self.get("/",("Demo.7","wrong")).status_code,401)
        self.assertEqual(self.get("/",("Demo.7","example")).status_code,200)
        web.DB.with_name(".login-name").unlink()
        self.assertEqual(self.get("/").status_code,200)

    def test_year_to_inbox_and_back(self):
        with closing(web.connect()) as db, db:
            for year in (2024,2025,2026):
                db.execute("""INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind)
                  VALUES('BTC',?,unixepoch(?),123,0,'in')""",(f"id-{year}",f"{year}-01-01"))
        self.assertIn("/matchning?asset=BTC&year=2025",self.get("/?year=2025").text)
        self.assertIn("/matchning?asset=BTC&year=2025",self.get("/avstamning?year=2025").text)
        url = "/?asset=BTC&year=2025&scope=year"
        self.assertIn(url+"#watch", self.get("/matchning?asset=BTC&year=2025").text)
        self.assertIn(url+"#watch\">BTC · 1", self.get("/oversikt?year=2025").text)
        view = self.get(url).text
        self.assertIn("id-2025",view)
        self.assertNotIn("id-2026",view)
        self.assertNotIn("id-2024",view)
        response = self.send(url, inbox="1",ignore="id-2025")
        self.assertEqual(response.location,url+"#watch")
        self.assertIn(url+"#watch\">BTC · 0",self.get("/oversikt?year=2025").text)

    def test_prior_journal_and_reviewed_receipts(self):
        for n in range(1,10):
            self.post("Köp","1","100",stamp=f"2024-01-0{n}T12:00")
        with closing(web.connect()) as db, db:
            moves = []
            for n in range(1,4):
                day = f"2025-02-0{n}"
                key = "test"+str(n)
                db.execute("""INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind,ignored)
                    VALUES('BTC',?,unixepoch(?),300000000,0,'in',?)""",(key,day,watch.OWN_TRANSFER))
                moves.append((day,key,Decimal(3)))
            data = diagnostics.analyze(db,"BTC",2025,web.rows(db,"BTC"),moves)
            self.assertEqual(data["outside_count"],9)
            self.assertEqual(sum(p["own_count"] for p in data["changes"]),3)
            self.assertEqual(data["diff"],0)
            self.assertIsNone(data["current"])
            self.assertNotIn("Ingen motsvarande",str(data["changes"]))
            for p in data["changes"][-3:]:
                self.assertTrue(p["only_own"])
                self.assertEqual("Redan granskad" in str(p["hints"]), bool(p["diff"]))
                self.assertNotIn("saknar koppling",str(p["hints"]))

    def test_bad_username_file(self):
        web.DB.with_name(".login-name").write_bytes(b"\xff")
        self.assertEqual(self.get("/").status_code,503)

    def test_mixed_day_keeps_open_question(self):
        with closing(web.connect()) as db, db:
            db.execute("""INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind,ignored)
                VALUES('BTC','a',unixepoch('2025-01-01'),100000000,0,'in',2)""")
            result = diagnostics.analyze(db,"BTC",2025,[],[("2025-01-01",key,Decimal(1)) for key in ("a","b")])
            self.assertFalse(result["current"]["only_own"])
            self.assertIn("saknar koppling",str(result["current"]["hints"]))
