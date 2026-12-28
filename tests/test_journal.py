from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from app import web
from app.rates import quote


class Journal(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for key, value in [('DB', Path(tmp.name)/'journal.sqlite'), ('PASSWORD', 'example')]:
            p = patch.object(web, key, value)
            p.start()
            self.addCleanup(p.stop)
        self.client = web.app.test_client()
        self.auth = ('k4flow', 'example')

    def post(self, kind, units, price, stamp='2024-06-07T12:00', asset='BTC', **extra):
        url = '/?asset='+asset
        self.assertEqual(self.client.get(url, auth=self.auth).status_code, 200)
        with self.client.session_transaction() as s:
            token = s['token']
        data = dict(token=token, kind=kind, units=units, original=price, stamp=stamp, currency='SEK')
        data.update(extra)
        return self.client.post(url, data=data, auth=self.auth)

    def report(self, asset='BTC', year=2024):
        db = web.connect()
        try:
            return web.report(web.rows(db, asset), year)
        finally:
            db.close()

    def test_auth(self):
        self.assertEqual(self.client.get('/').status_code, 401)
        self.assertEqual(self.client.post('/',auth=self.auth).status_code, 403)

    def test_average(self):
        for kind, q, v in [('Köp','1','100000'),('Köp','1','200000'),('Sälj','0,5','90000')]:
            self.assertEqual(self.post(kind,q,v).status_code,303)
        r=self.report()
        self.assertEqual((r['gain'], r['qty'], r['cost']), (15000,Decimal('1.5'),225000))
        self.assertEqual(self.report('SOL')['qty'],0)
        self.assertEqual(self.report(year=2025)['opening'], Decimal('1.5'))

    def test_guard(self):
        self.post('Startsaldo','1','1000')
        self.assertEqual(self.post('Startsaldo','2','1000').status_code,200)
        self.post('Sälj','1','800')
        self.post('Köp','1','500',cancel='1')
        self.assertEqual(self.report()['loss'],200)
        self.assertEqual(len(self.report()['entries']),2)
        self.post('Sälj','1','800')
        self.assertEqual(self.report()['qty'],0)

    def test_actual(self):
        with patch('app.web.quote',side_effect=AssertionError):
            self.post('Köp','0.000000001','100',asset='SOL',currency='USD',verified='1049')
        self.assertEqual(self.report('SOL')['cost'],1049)
        self.assertEqual(self.report('SOL')['qty'],Decimal('1e-9'))

    @patch.dict("app.rates.CACHE", clear=True)
    def test_weekend(self):
        for currency, rate, expected in [('USD','10.35',1035),('EUR','11.20',1120)]:
            data=('[{"date":"2024-06-07","value":'+rate+'}]').encode()
            with patch('app.rates.urlopen',return_value=BytesIO(data)):
                self.post('Köp','1','100','2024-06-08T11:00',currency=currency)
            self.assertEqual(Decimal(self.report()['entries'][0]['sek']),expected)
            with patch('app.rates.urlopen',return_value=BytesIO(data)), self.assertRaises(ValueError):
                quote(currency,date(2024,6,10))

    @patch.dict("app.rates.CACHE", clear=True)
    def test_euro_purchase_on_new_years_day(self):
        data = b'[{"date":"2023-12-29","value":11.20},{"date":"2024-01-02","value":11.45}]'
        with patch("app.rates.urlopen", return_value=BytesIO(data)):
            self.post("Köp", "1", "100", "2024-01-01T10:00", currency="EUR")
        entry = self.report()["entries"][0]
        self.assertEqual(entry["observed"], "2023-12-29")
        self.assertEqual(Decimal(entry["sek"]), 1120)
        with patch("app.web.quote", side_effect=AssertionError):
            self.post("Köp", "1", "100", "2024-01-01T11:00", currency="EUR", verified="1137")
        self.assertEqual(self.report()["cost"], 2257)

    def test_year(self):
        self.post('Köp','2','2000','2023-12-30T12:00',asset='SOL')
        self.post('Sälj','1','1500','2023-12-31T23:59',asset='SOL')
        self.post('Sälj','1','400','2024-01-01T00:30',asset='SOL')
        self.assertEqual(self.report('SOL',2023)['result'],500)
        self.assertEqual(self.report('SOL')['result'],-600)
        self.assertTrue(self.report('SOL')['entries'][0]['instant'].startswith('2023-12-31'))
