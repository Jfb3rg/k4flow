from contextlib import closing
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from app import backups, inspection, web
from tests import test_archive, test_viewer


class Inspection(TestCase):
    setUp = test_viewer.Viewer.setUp
    post = test_viewer.Viewer.post
    add = test_viewer.Viewer.add
    send = test_archive.Archive.send
    get = test_archive.Archive.get
    receipt = dict(status="Slutförd",provider="MoonPay", role="Köp", asset="BTC", sek="100", units="1",
                   stamp="2024-06-07 12:00", fee_sek="10", refs=["a"*64])

    def test_duplicates(self):
        files = {str(i): dict(self.receipt, key=str(i), refs=[ref*64]) for i,ref in enumerate("aab")}
        groups = list(inspection.groups(files))
        self.assertEqual([[f["key"] for f in g["files"]] for g in groups], [["0","1"]])

    def test_chain(self):
        self.post("Köp","1","100")
        keys = [self.add(str(i)+".csv",str(i).encode(),1) for i in range(3)]
        top = self.add("bank.csv",b"topup")
        with closing(web.connect()) as db, db:
            db.execute("INSERT INTO cash_charges VALUES(1,'Handelsavgift','10','SEK')")
            for k in keys:
                inspection.save(db,k,self.receipt,[])
            inspection.save(db,keys[-1],dict(self.receipt,fee_sek="11"),[])
            inspection.save(db,top,dict(role="Påfyllning",stamp="2024-06-07 11:50",sek="100"),[])
        html = self.get("/granskning?year=2024").text
        self.assertIn("Samma belopp inom 30 minuter",html)
        self.assertEqual(html.count("Kvitto 10 SEK"),1)
        self.assertIn("Avvikelse",html)
        self.post("Köp","1","100")
        other = self.add("other.csv",b"other",2)
        with closing(web.connect()) as db, db:
            inspection.save(db,other,dict(self.receipt,refs=[]),[])
        self.assertNotIn("Samma belopp inom 30 minuter",self.get("/granskning?year=2024").text)

    def test_analysis_and_restore(self):
        self.post("Köp","1","100")
        key = self.add("test.png",Path("app/static/ikon.png").read_bytes(),1)
        with patch("app.documents.extract",return_value="MoonPay\nprivate@example.org"):
            for _ in range(2):
                response = self.send("/arkiv/tolka",digest=key,analyze="1")
                self.assertEqual(response.status_code,200)
        with closing(web.connect()) as db:
            self.assertNotIn("example.org",db.execute("SELECT payload FROM doc_facts").fetchone()[0])
            self.assertEqual(db.execute("SELECT count(*) FROM review_log WHERE digest=?",(key,)).fetchone()[0],1)
            name = backups.create(db,web.DB)
            with db:
                db.execute("DELETE FROM doc_facts")
                db.execute("DELETE FROM review_log")
            backups.restore(db,web.DB,name)
            self.assertTrue(inspection.observations(db)[key]["analyzed"])
            self.assertTrue(inspection.history(db,0)[0])
            self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone()[0],1)

    def test_declined_and_pending(self):
        self.post("Köp","1","100")
        original = self.add("pay.csv",b"pay",1)
        declined = self.add("no.csv",b"no")
        waiting = self.add("pending.csv",b"pending",1)
        with closing(web.connect()) as db, db:
            inspection.save(db,original,self.receipt,[])
            inspection.save(db,declined,dict(self.receipt,status="Avvisad"),[])
            inspection.save(db,waiting,dict(self.receipt,status="Pågår",fee_sek="5"),[])
        page = self.get("/granskning?year=2024").text
        self.assertNotIn("Möjlig koppling",page)
        self.assertNotIn("Kvitto 5 SEK",page)
        self.assertIn("Köp · Pågår",page)

    def test_upload_to_selected_event(self):
        self.post("Köp","1","100")
        with Path("app/static/ikon.png").open("rb") as f:
            saved = self.send("/arkiv?event=1", action="upload",event="1",original=(f,"demo.png"))
        html = self.get(saved.location).text
        self.assertIn('data-year="2024"',html)
        self.assertIn("data-auto",html)

    def test_network_timeline(self):
        self.post("Köp","1","100")
        with closing(web.connect()) as db, db:
            db.execute("INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind,event) VALUES(?,?,?,?,?,?,?)",
                       ("BTC","b"*64,1717754400,100000000,0,"in",1))
        self.assertIn("BTC · Mottaget · bbbbbbbbbb",self.get("/granskning?year=2024").text)
        with closing(web.connect()) as db, db:
            db.execute("UPDATE inbox SET stale=1")
        self.assertNotIn("BTC · Mottaget",self.get("/granskning?year=2024").text)

    def test_included_fee_after_verification(self):
        from app import verification
        self.post("Köp","1","100")
        key = self.add("fee.csv",b"fee",1)
        with closing(web.connect()) as db, db:
            inspection.save(db,key,dict(self.receipt,fee_sek="0"),[])
            portfolio = {"BTC":web.k4_view(web.report(web.rows(db,"BTC"),2024))}
            def card():
                return inspection.build(db,2024,portfolio)["cards"][0]
            self.assertFalse(card()["comparisons"])
            inspection.save(db,key,self.receipt,[])
            verification.apply(db,1,dict(action="verify",checked="yes",snapshot=verification.states(db)[1]["key"]))
            self.assertFalse(card()["attention"])
            db.execute("INSERT INTO cash_charges VALUES(1,'Handelsavgift','11','SEK')")
            verification.apply(db,1,dict(action="verify",checked="yes",snapshot=verification.states(db)[1]["key"]))
            self.assertTrue(card()["attention"])
            self.assertEqual(card()["comparisons"][0]["status"],"Avvikelse")

    def test_manual_queue(self):
        key = self.add("photo.png",Path("app/static/ikon.png").read_bytes())
        with patch("app.documents.extract",side_effect=web.documents.Unreadable()):
            self.assertEqual(self.send("/arkiv/tolka",digest=key,analyze="1").status_code,400)
        html = self.get("/granskning?year=2024").text
        self.assertIn("Kontrollera manuellt · 1",html)
        self.assertIn('data-queue=""',html)
        with patch("app.documents.extract",return_value="MoonPay"):
            self.assertEqual(self.send("/arkiv/tolka",digest=key,analyze="1").status_code,200)
        self.assertNotIn("Kontrollera manuellt · 1",self.get("/granskning?year=2024").text)

    def test_selected_originals_and_numbers(self):
        self.post("Köp","1","100")
        self.add("data.csv",b"data",1)
        self.add("annan.png",Path("app/static/ikon.png").read_bytes())
        page = self.get("/?year=2024&asset=BTC").text
        self.assertIn('class="journal-number">#1',page)
        self.assertIn("Ingen bild eller PDF",page)
        linked = self.get("/arkiv?event=1").text
        self.assertIn("data.csv",linked)
        self.assertNotIn("annan.png",linked)
        self.assertNotIn('value="link"',linked)
        self.assertIn("Inga bilder är kopplade",linked)
        pick = self.get("/arkiv?event=1&pick=1").text
        self.assertIn("annan.png",pick)
        self.assertNotIn("data.csv",pick)
        self.assertIn("Koppla till 2024-06-07",pick)
        self.assertIn("100 kr · #1",pick)
        self.assertIn("data-thumb=",pick)

    def test_receipt_form_and_return_to_same_review(self):
        from app import verification
        self.post("Köp","1","100")
        self.post("Köp","2","200")
        with closing(web.connect()) as db:
            snapshot = verification.states(db)[1]["key"]
        for url in ("/?year=2024&asset=BTC", "/granskning?year=2024"):
            page = self.get(url).text
            self.assertEqual(page.count("Ladda upp bilder eller PDF"), 2)
            self.assertIn('name="snapshot" value="'+snapshot+'"',page)
        path = "/arkiv?event=1&via=review"
        pick = self.get(path+"&pick=1").text
        self.assertIn('/granskning?year=2024#post-1">← Tillbaka',pick)
        self.assertIn('name="via" value="review"',pick)
        with Path("app/static/ikon.png").open("rb") as f:
            saved = self.send(path,action="upload",journal="review",event="1",
                              snapshot=snapshot,original=(f,"kvitto.png"))
        self.assertEqual(saved.location,"/granskning?year=2024#post-1")
        html = self.get(saved.location).text
        self.assertIn("kvitto.png",html)
        self.assertIn("Bilder och PDF-kvitton · 1",html)
        self.assertNotIn("kvitto.png",self.get("/arkiv?event=2").text)
