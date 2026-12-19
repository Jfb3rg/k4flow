from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from app import web, watch

BTC = "1BitcoinEaterAddressDontSendf59kuE"
TX = dict(txid="f"*64, timestamp=1717754400, atoms=10000000, fee=0, kind="in")


class WatchTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for key, value in [('DB', Path(tmp.name)/'journal.sqlite'), ('PASSWORD', 'example')]:
            p = patch.object(web, key, value)
            p.start()
            self.addCleanup(p.stop)
        self.client = web.app.test_client()
        self.auth = ('k4flow', 'example')
        self.url = '/?asset=BTC&year=2024'
        self.post(inbox='1',save_addresses='1',addresses=BTC)

    def post(self, **fields):
        self.assertEqual(self.client.get(self.url, auth=self.auth).status_code,200)
        with self.client.session_transaction() as s:
            fields["token"] = s["token"]
        return self.client.post(self.url,data=fields,auth=self.auth)

    def sync(self, *items):
        with patch("app.chains.btc",return_value=items):
            watch.sync(web.connect)

    def test_address(self):
        self.assertEqual(watch.addresses('BTC',BTC+" "+BTC),{BTC})
        for asset, invalid in [('BTC',BTC[:-1]+'1'), ('SOL','a'*88),('BTC','xprv123')]:
            with self.assertRaises(ValueError):
                watch.addresses(asset, invalid)

    def test_book_once(self):
        self.sync(TX,TX)
        self.sync(TX)
        with closing(web.connect()) as db:
            self.assertEqual(watch.view(db,'BTC')['count'],1)
            self.assertEqual(web.rows(db,'BTC'),[])
        fields = dict(txid=TX["txid"],kind='Köp',currency='SEK',original='300')
        self.assertEqual(self.post(**fields).status_code,303)
        self.assertEqual(self.post(**fields).status_code,200)
        with closing(web.connect()) as db:
            rows=web.rows(db,'BTC')
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0]['atoms'],TX['atoms'])
            self.assertEqual(watch.view(db,'BTC')['count'],0)
        self.post(cancel='1')
        with closing(web.connect()) as db:
            self.assertEqual(watch.view(db,'BTC')['count'],1)

    def test_match(self):
        self.post(kind='Köp',currency='SEK',original='500',units='0.1',stamp='2024-06-07T12:00')
        self.sync(TX)
        self.assertEqual(self.post(txid=TX["txid"],kind="Köp",original="500",currency="SEK").status_code,200)
        self.assertEqual(self.post(inbox='1',link='1',txid=TX['txid']).status_code,303)
        with closing(web.connect()) as db:
            self.assertEqual(len(web.rows(db,'BTC')),1)
            self.assertEqual(watch.view(db,'BTC')['count'],0)

    def test_rollback_and_ignore(self):
        self.sync(TX,dict(TX,kind="bad",txid="b"*64))
        with closing(web.connect()) as db:
            self.assertTrue(watch.view(db,'BTC')['failed'])
            self.assertEqual(watch.view(db,'BTC')['count'],0)
        self.sync(dict(TX,fee=5,kind="out",atoms=-100))
        self.assertEqual(self.post(txid=TX['txid'],kind='Sälj',original='123',currency='SEK').status_code,200)
        self.post(inbox='1', ignore=TX['txid'])
        self.sync(dict(TX,fee=5,kind="out",atoms=-100))
        with closing(web.connect()) as db:
            self.assertEqual(watch.view(db,'BTC')['count'],0)
            self.assertEqual(web.rows(db,'BTC'),[])

    def test_change_watch_and_restore(self):
        self.sync(TX)
        self.post(inbox='1',save_addresses='1',addresses='')
        self.assertEqual(self.post(txid=TX["txid"],kind='Köp',currency='SEK',original='300').status_code,200)
        with closing(web.connect()) as db:
            self.assertEqual(web.rows(db,'BTC'),[])
            self.assertEqual(watch.view(db,'BTC')['count'],0)
        self.post(inbox='1',save_addresses='1',addresses=BTC)
        self.sync(TX)
        with closing(web.connect()) as db:
            self.assertEqual(watch.view(db,'BTC')['count'],1)

    def test_changed_ownership_preserves_link(self):
        self.sync(TX)
        self.post(txid=TX['txid'],kind='Köp',currency='SEK',original='300')
        self.sync(dict(TX,atoms=20000000))
        self.post(inbox='1',unlink=TX['txid'])
        with closing(web.connect()) as db:
            item=watch.view(db,'BTC')['items'][0]
            self.assertTrue(item['conflict'])
            self.assertEqual(item['event'],1)
            self.assertEqual(len(web.rows(db,'BTC')),1)
