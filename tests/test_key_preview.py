from contextlib import closing
from unittest import TestCase
from unittest.mock import patch

from app import discovery, watch, web
from tests import test_watch
from tests.test_discovery import FIRST, NET, XPUB86, ZPUB84, synthetic

SECOND = synthetic(NET["zpub"])
LIST = "\n".join((XPUB86, ZPUB84, SECOND))
CHOICES = dict(confirm_keys="1", format_0="86", format_1="84", format_2="84")


class KeyCheck(TestCase):
    setUp = test_watch.WatchTest.setUp
    post = test_watch.WatchTest.post

    def send(self, raw=LIST, **fields):
        return self.post(inbox="1", save_addresses="1", addresses=raw, **fields)

    def saved(self):
        with closing(web.connect()) as db:
            return set(watch.view(db, "BTC")["addresses"])

    def test_multiple(self):
        with patch("app.discovery._used", side_effect=AssertionError):
            preview = self.send().text
            self.assertIn("Kontrollera BTC-konton · 3", preview)
            self.assertIn(FIRST[86][0], preview)
            self.assertIn(FIRST[84][0], preview)
            self.assertIn(discovery.first(SECOND), preview)
            self.assertEqual(preview.count('type="radio"'), 8)
            self.assertEqual(self.saved(), {test_watch.BTC})
            self.assertEqual(self.send(**CHOICES).status_code, 303)
            self.assertEqual(self.saved(), {"86:" + XPUB86, "84:" + ZPUB84, "84:" + SECOND})

    def test_unchecked_or_modified(self):
        self.assertEqual(self.send(**CHOICES).status_code, 200)
        self.assertEqual(self.send(**dict(CHOICES, format_1="44")).status_code, 200)
        self.assertEqual(self.send(raw=SECOND, **CHOICES).status_code, 200)
        self.assertEqual(self.send(raw="", recheck="1").status_code, 200)
        self.assertEqual(self.saved(), {test_watch.BTC})

    def test_busy_keeps_choices(self):
        self.send()
        with watch.LOCK:
            page = self.send(**CHOICES).text
        self.assertIn("Synk pågår", page)
        self.assertIn('value="86" checked', page)
        self.assertEqual(self.saved(), {test_watch.BTC})
        self.assertEqual(self.send(**CHOICES).status_code, 303)

    def test_short_or_private_not_echoed(self):
        for value in ["xpub12345678", synthetic(NET["xprv"], private=True)]:
            reply = self.send(raw=value)
            self.assertNotIn(value, reply.text)
            self.assertEqual(self.saved(), {test_watch.BTC})

    def test_exodus_mixed_accounts(self):
        from tests.test_discovery import XPUB44, reversion
        taproot = reversion(XPUB86, NET["zpub"])
        raw = "\n".join((XPUB44, ZPUB84, taproot))
        result = self.send(raw)
        for purpose in (44, 84, 86):
            self.assertIn(FIRST[purpose][0], result.text)
        self.assertEqual(self.send(raw, confirm_keys="1", format_0="44",
                                   format_1="84", format_2="86").status_code, 303)
        self.assertEqual(self.saved(), {"44:"+XPUB44, "84:"+ZPUB84, "86:"+XPUB86})
        self.assertEqual(discovery.first("86:"+taproot), FIRST[86][0])
        self.assertEqual(discovery.normalize(ZPUB84), "84:"+ZPUB84)
