from unittest import TestCase
from unittest.mock import patch

from embit import base58
from embit.bip32 import HDKey
from embit.ec import PrivateKey
from embit.networks import NETWORKS

from app import chains, discovery

# Publika BIP44/49/84/86-testvektorer (mnemonic "abandon ... about", konto 0).
XPUB44 = "xpub6BosfCnifzxcFwrSzQiqu2DBVTshkCXacvNsWGYJVVhhawA7d4R5WSWGFNbi8Aw6ZRc1brxMyWMzG3DSSSSoekkudhUd9yLb6qx39T9nMdj"
YPUB49 = "ypub6Ww3ibxVfGzLrAH1PNcjyAWenMTbbAosGNB6VvmSEgytSER9azLDWCxoJwW7Ke7icmizBMXrzBx9979FfaHxHcrArf3zbeJJJUZPf663zsP"
ZPUB84 = "zpub6rFR7y4Q2AijBEqTUquhVz398htDFrtymD9xYYfG1m4wAcvPhXNfE3EfH1r1ADqtfSdVCToUG868RvUUkgDKf31mGDtKsAYz2oz2AGutZYs"
XPUB86 = "xpub6BgBgsespWvERF3LHQu6CnqdvfEvtMcQjYrcRzx53QJjSxarj2afYWcLteoGVky7D3UKDP9QyrLprQ3VCECoY49yfdDEHGCtMMj92pReUsQ"
FIRST = {
    44: ("1LqBGSKuX5yYUonjxT5qGfpUsXKYYWeabA", "1J3J6EvPrv8q6AC3VCjWV45Uf3nssNMRtH"),
    49: ("37VucYSaXLCAsxYyAPfbSi9eh4iEcbShgf", "34K56kSjgUCUSD8GTtuF7c9Zzwokbs6uZ7"),
    84: ("bc1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyu", "bc1q8c6fshw2dlwun7ekn9qwf37cu2rn755upcp6el"),
    86: ("bc1p5cyxnuxmeuwuvkwfem96lqzszd02n6xdcjrs20cac6yqjjwudpxqkedrcr",
         "bc1p3qkhfews2uk44qtvauqyr2ttdsw7svhkl9nkm9s9c3x4ax5h60wqwruhk7"),
}
BASE = "https://esplora.invalid/api"
NET = NETWORKS["main"]


def reversion(key, version):
    return base58.encode_check(version + base58.decode_check(key)[4:])


def synthetic(version, depth=3, child=0x80000000, private=False):
    secret = PrivateKey(b"\x11" * 32)
    key = HDKey(secret if private else secret.get_public_key(), b"\x22" * 32,
                version=version, depth=depth, child_number=child, fingerprint=b"\x33" * 4)
    return key.to_base58()


def stats(chain=0, mempool=0):
    return {"chain_stats": {"tx_count": chain}, "mempool_stats": {"tx_count": mempool}}


class Esplora:
    """Syntetisk Esplora: (purpose, kedja, index) -> antal transaktioner."""

    def __init__(self, spec, used, mempool=()):
        purpose, key = discovery._parse(spec)
        self.addr = {(c, i): discovery._address(purpose, key.child(c), i)
                     for c in (0, 1) for i in range(120)}
        self.used = {self.addr[k] for k in used}
        self.mempool = {self.addr[k] for k in mempool}
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        address = url.rsplit("/", 1)[1]
        return stats(int(address in self.used), int(address in self.mempool))


class NormalizeTest(TestCase):
    def test_vectors(self):
        cases = [(XPUB44, "44:" + XPUB44), (YPUB49, "49:" + YPUB49), (ZPUB84, "84:" + ZPUB84),
                 ("86:" + XPUB86, "86:" + XPUB86), (" 84:" + ZPUB84 + "\n", "84:" + ZPUB84),
                 ("84:" + reversion(ZPUB84, NET["xpub"]), "84:" + ZPUB84),
                 ("49:" + reversion(YPUB49, NET["xpub"]), "49:" + YPUB49)]
        for value, expected in cases:
            self.assertEqual(discovery.normalize(value), expected)
            self.assertEqual(discovery.normalize(expected), expected)

    def test_first(self):
        specs = {44: XPUB44, 49: YPUB49, 84: ZPUB84, 86: "86:" + XPUB86}
        for purpose, spec in specs.items():
            self.assertEqual(discovery.first(spec), FIRST[purpose][0])
        self.assertEqual(discovery.first("86:" + XPUB86), FIRST[86][0])
        self.assertNotEqual(discovery.first(XPUB86), FIRST[86][0])  # utan prefix: BIP44

    def test_reject(self):
        bad_checksum = ZPUB84[:-1] + ("a" if ZPUB84[-1] != "a" else "b")
        invalid = [
            "", "84:", FIRST[84][0], "x" * 500, bad_checksum, ZPUB84 + ZPUB84,
            "44:" + ZPUB84, "84:" + YPUB49, "49:" + ZPUB84, "85:" + XPUB44, "084:" + XPUB44,
            "86:" + ZPUB84, "84 :" + ZPUB84,
            synthetic(NET["xprv"], private=True), synthetic(NET["yprv"], private=True),
            synthetic(NET["zprv"], private=True), "84:" + synthetic(NET["zprv"], private=True),
            synthetic(NETWORKS["test"]["xpub"]), synthetic(NETWORKS["test"]["zpub"]),
            synthetic(NET["Zprv"], private=True),
            synthetic(NET["Zpub"]), synthetic(NET["Ypub"]),
            synthetic(NET["xpub"], depth=0, child=0), synthetic(NET["zpub"], depth=4),
            synthetic(NET["zpub"], child=0), None, 84,
        ]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError) as caught:
                discovery.normalize(value)
            text = str(caught.exception)
            self.assertIsNone(caught.exception.__cause__)
            self.assertTrue(caught.exception.__suppress_context__)
            if isinstance(value, str) and len(value) > 20:
                self.assertNotIn(value.strip()[-20:], text)
            with self.assertRaises(ValueError):
                discovery.first(value)

    def test_valid_synthetic(self):
        spec = synthetic(NET["zpub"])
        self.assertEqual(discovery.normalize(spec), "84:" + spec)


class DiscoverTest(TestCase):
    def setUp(self):
        guard = patch("app.chains.urlopen", side_effect=AssertionError("nätanrop i test"))
        guard.start()
        self.addCleanup(guard.stop)

    def run_fake(self, fake, specs, base=BASE, gap=20):
        with patch("app.chains._fetch", side_effect=fake):
            return discovery.discover(specs, base, gap)

    def test_gap(self):
        fake = Esplora(ZPUB84, used={(0, 0), (0, 20), (0, 41), (1, 2)})
        found = self.run_fake(fake, {ZPUB84})
        self.assertEqual(found, {fake.addr[0, 0], fake.addr[0, 20], fake.addr[1, 2]})
        self.assertEqual(len(fake.urls), 41 + 23)  # 0..40 och 0..22
        self.assertIn(FIRST[84][0], found)
        self.assertIn(FIRST[84][1], fake.urls[41])

    def test_empty_and_small_gap(self):
        fake = Esplora(XPUB44, used={(0, 1)})
        self.assertEqual(self.run_fake(fake, {XPUB44}, gap=1), set())
        self.assertEqual(len(fake.urls), 2)
        fake = Esplora(XPUB44, used={(0, 1)})
        self.assertEqual(self.run_fake(fake, {XPUB44}, gap=2), {fake.addr[0, 1]})

    def test_mempool_counts(self):
        fake = Esplora("86:" + XPUB86, used=(), mempool={(1, 0)})
        self.assertEqual(self.run_fake(fake, {"86:" + XPUB86}), {FIRST[86][1]})

    def test_union_and_dedup(self):
        fake44 = Esplora(XPUB44, used={(0, 0)})
        fake84 = Esplora(ZPUB84, used={(1, 0)})
        calls = []

        def fake(url):
            calls.append(url)
            address = url.rsplit("/", 1)[1]
            return stats(int(address in fake44.used | fake84.used))

        specs = {XPUB44, "44:" + XPUB44, ZPUB84, "84:" + reversion(ZPUB84, NET["xpub"])}
        found = self.run_fake(fake, specs, base=BASE + "/")
        self.assertEqual(found, {FIRST[44][0], FIRST[84][1]})
        self.assertEqual(len(calls), len(set(calls)))  # varje konto söks en gång
        self.assertEqual(len(calls), 2 * (21 + 20))

    def test_only_addresses_sent(self):
        keys = [XPUB44, YPUB49, ZPUB84, XPUB86, reversion(ZPUB84, NET["xpub"])]
        fakes = [Esplora(s, used={(0, 0)}) for s in (XPUB44, YPUB49, ZPUB84, "86:" + XPUB86)]
        known = {a for f in fakes for a in f.addr.values()}
        urls = []

        def fake(url):
            urls.append(url)
            return stats()

        self.run_fake(fake, {XPUB44, YPUB49, ZPUB84, "86:" + XPUB86})
        self.assertEqual(len(urls), 4 * 40)
        for url in urls:
            prefix, address = url.rsplit("/", 1)
            self.assertEqual(prefix, BASE + "/address")
            self.assertIn(address, known)
            for key in keys:
                self.assertNotIn(key[4:24], url)
                self.assertNotIn("pub", url.lower())

    def test_invalid_input(self):
        for base in ("", "ftp://x", "https://", "https://a b", "https://x?q=1", None):
            with self.assertRaises(ValueError):
                self.run_fake(Esplora(ZPUB84, ()), {ZPUB84}, base=base)
        for gap in (0, -1, 1001, 2.0, True, "20"):
            with self.assertRaises(ValueError):
                self.run_fake(Esplora(ZPUB84, ()), {ZPUB84}, gap=gap)
        private = synthetic(NET["zprv"], private=True)
        fake = Esplora(ZPUB84, ())
        with self.assertRaises(ValueError) as caught:
            self.run_fake(fake, {ZPUB84, private})
        self.assertEqual(fake.urls, [])  # ingen sökning innan alla specifikationer validerats
        self.assertNotIn(private[-20:], str(caught.exception))
        self.assertEqual(self.run_fake(fake, set()), set())

    def test_errors_hide_key_and_url(self):
        def down(url):
            raise chains.ChainError("Kedjeanrop misslyckades (HTTP 503)")

        for reply in ([], {"chain_stats": {}}, stats(-1), stats("1"), {"chain_stats": {"tx_count": True},
                      "mempool_stats": {"tx_count": 0}}, None):
            with self.subTest(reply=reply), self.assertRaises(chains.ChainError) as caught:
                self.run_fake(lambda url, r=reply: r, {ZPUB84})
            self.assertIsNone(caught.exception.__cause__)
            for secret in (ZPUB84[4:24], "esplora.invalid", "bc1q"):
                self.assertNotIn(secret, str(caught.exception))
        with self.assertRaises(chains.ChainError) as caught:
            self.run_fake(down, {ZPUB84})
        self.assertNotIn(ZPUB84[4:24], str(caught.exception))

    def test_runaway_limit(self):
        with patch.object(discovery, "MAX_INDEX", 30), self.assertRaises(chains.ChainError):
            self.run_fake(lambda url: stats(1), {ZPUB84})

    def test_real_fetch_url_shape(self):
        seen = []

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, *a):
                return b'{"chain_stats":{"tx_count":0},"mempool_stats":{"tx_count":0}}'

        def opener(req, timeout):
            seen.append(req.full_url)
            return Response()

        with patch("app.chains.urlopen", side_effect=opener):
            self.assertEqual(discovery.discover({ZPUB84}, BASE, gap=1), set())
        self.assertEqual(seen, [f"{BASE}/address/{FIRST[84][0]}", f"{BASE}/address/{FIRST[84][1]}"])
