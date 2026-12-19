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
            self.assertEqual(preview.count('type="radio"'), 11)
            self.assertEqual(preview.count('value="skip"'), 3)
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

    def probe(self, **params):
        with self.client.session_transaction() as state:
            data = dict(token=state["token"], addresses=LIST, index=0, purpose=86, step=0)
        data.update(params)
        return self.client.post("/btc/identifiera", data=data, auth=self.auth)

    def test_identification_uses_only_public_addresses(self):
        from tests.test_discovery import stats
        self.send(identify="1")
        with patch.dict("os.environ", BTC_API="http://node.invalid/"), patch(
                "app.chains._fetch", side_effect=[stats(1), stats(0, 1), stats()]) as node:
            self.assertEqual(self.probe().json, {"state": "confirmed"})
            self.assertEqual(self.probe(index=1, purpose=84, step=1).json, {"state": "pending"})
            self.assertEqual(self.probe(index=2, step=39).json, {"state": "empty"})
        self.assertEqual(node.call_args_list[0].args, ("http://node.invalid/address/" + FIRST[86][0],))
        self.assertEqual(node.call_args_list[1].args, ("http://node.invalid/address/" + FIRST[84][1],))
        for key in LIST.split():
            self.assertNotIn(key, str(node.call_args_list))
        self.assertEqual(self.saved(), {test_watch.BTC})
        self.assertEqual(self.send(**CHOICES).status_code, 303)

    def test_probe_rejects_stale_preview_and_invalid_options(self):
        self.send()
        with patch("app.chains._fetch") as node:
            self.assertEqual(self.probe(addresses=SECOND).status_code, 409)
            self.assertEqual(self.probe(token="-").status_code, 403)
            for args in (dict(index=-1), dict(index=3), dict(purpose=45), dict(step=-1),
                         dict(step=40), dict(index=1, purpose=44)):
                self.assertEqual(self.probe(**args).status_code, 400)
            node.assert_not_called()

    def test_lookup_failure_never_looks_like_empty_history(self):
        self.send()
        with patch("app.chains._fetch", return_value={"chain_stats": {}}):
            response = self.probe()
            self.assertEqual(response.status_code, 503)
            self.assertNotIn(XPUB86, response.text)
        self.assertEqual(self.saved(), {test_watch.BTC})

    def test_explicit_format_kept_on_preview(self):
        self.assertIn('value="86" checked', self.send("86:" + XPUB86).text)

    def test_rate_limit_is_distinct_from_unavailable_node(self):
        from urllib.error import HTTPError
        self.send()
        for code, expected in [(429, 429), (502, 502), (403, 502)]:
            err = HTTPError("https://private.invalid", code, "hidden", {"Retry-After": "9"}, None)
            with patch("app.chains.urlopen", side_effect=err):
                reply = self.probe()
            self.assertEqual(reply.status_code, expected)
            self.assertEqual(reply.headers["Retry-After"], "9")
            self.assertIn(str(code), reply.json["error"])
            self.assertNotIn("private", reply.text)
            self.assertEqual(bool(reply.json.get("permanent")), code == 403)

    def test_receiving_address_local_match(self):
        from tests.test_discovery import reversion
        raw = "\n".join((test_watch.BTC, ZPUB84, reversion(XPUB86, NET["zpub"])))
        self.send(raw)
        with patch("app.chains._fetch", side_effect=AssertionError):
            for index, purpose in ((1, 84), (2, 86)):
                _, key = discovery._parse(raw.split()[index])
                for pos in (0, 19, 20):
                    addr = discovery._address(purpose, key.child(0), pos)
                    result = self.probe(addresses=raw, receiving=addr)
                    self.assertEqual(result.json["matches"], [] if pos == 20 else [
                        dict(index=index, purpose=purpose, position=pos)])
            self.assertEqual(self.probe(addresses=raw, receiving=FIRST[44][0]).json["matches"], [])
            self.assertEqual(self.probe(addresses=raw, receiving=XPUB86).status_code, 400)
            self.assertEqual(self.probe(receiving=FIRST[86][0]).status_code, 409)
        self.assertEqual(self.saved(), {test_watch.BTC})

    def test_skip_preserves_address_and_only_saves_selected_account(self):
        raw = "\n".join((test_watch.BTC, XPUB86, ZPUB84, SECOND))
        self.send(raw)
        choices = dict(confirm_keys="1", format_1="skip", format_2="84", format_3="skip")
        with watch.LOCK:
            page = self.send(raw, **choices).text
            self.assertEqual(page.count('value="skip" checked'), 2)
            self.assertIn('value="84" checked', page)
        self.assertEqual(self.send(raw, **choices).status_code, 303)
        self.assertEqual(self.saved(), {test_watch.BTC, "84:" + ZPUB84})

    def test_skip_all_cannot_clear_watch(self):
        self.send()
        response = self.send(confirm_keys="1", format_0="skip", format_1="skip", format_2="skip")
        self.assertIn("Välj minst ett konto", response.text)
        self.assertEqual(self.saved(), {test_watch.BTC})

    def test_skip_requires_confirmation_to_remove_prior_watch(self):
        from app.imports import digest
        self.send()
        fields = dict(confirm_keys="1", format_0="skip", format_1="84", format_2="skip")
        page = self.send(**fields).text
        self.assertIn('name="remove_previous"', page)
        self.assertEqual(self.saved(), {test_watch.BTC})
        self.assertEqual(self.send(remove_previous=digest([test_watch.BTC]), **fields).status_code, 303)
        self.assertEqual(self.saved(), {"84:" + ZPUB84})

    def test_changed_list_requires_new_preview_after_skip(self):
        self.send()
        result = self.send(raw="\n".join((SECOND, XPUB86, ZPUB84)), confirm_keys="1",
                           format_0="skip", format_1="84", format_2="skip")
        self.assertIn("Kontrollera BTC-konton", result.text)
        self.assertEqual(self.saved(), {test_watch.BTC})
