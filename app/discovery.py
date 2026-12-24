"""Watch-only BTC-kontonycklar (xpub/ypub/zpub) till publika adresser.

Endast publika mainnet-kontonycklar på djup 3 (m/purpose'/0'/account') accepteras.
Privata nycklar, testnet och multisig-versioner (Ypub/Zpub) avvisas. Nycklar skickas
aldrig till nätverket och ingår aldrig i felmeddelanden eller loggar; endast härledda
adresser skickas till Esplora.

Specifikation: "<purpose>:<nyckel>" där purpose är 44 (P2PKH), 49 (P2SH-P2WPKH),
84 (P2WPKH) eller 86 (P2TR). Utan prefix väljs typ efter version: xpub=44, ypub=49,
zpub=84. Taproot väljs med 86: för xpub eller zpub. Kanonisk form använder SLIP-132-version
efter typ (44/86 xpub, 49 ypub, 84 zpub), så likvärdiga inmatningar blir identiska.
"""
import re
from urllib.parse import quote

from embit import base58, script
from embit.bip32 import HDKey
from embit.networks import NETWORKS

from . import chains

NET = NETWORKS["main"]
VERSIONS = {NET["xpub"]: "xpub", NET["ypub"]: "ypub", NET["zpub"]: "zpub"}
PRIVATE = {NET["xprv"], NET["yprv"], NET["zprv"]}
DEFAULT = {"xpub": 44, "ypub": 49, "zpub": 84}
ALLOWED = {"xpub": {44, 49, 84, 86}, "ypub": {49}, "zpub": {84, 86}}
CANONICAL = {44: "xpub", 49: "ypub", 84: "zpub", 86: "xpub"}
SCRIPTS = {
    44: script.p2pkh,
    49: lambda key: script.p2sh(script.p2wpkh(key)),
    84: script.p2wpkh,
    86: script.p2tr,
}
SYNTAX = re.compile(r"(?:(\d{2}):)?([1-9A-HJ-NP-Za-km-z]{100,120})")
HARDENED = 0x80000000
MAX_INDEX = 5000
MESSAGE = ("Ange en publik BTC-kontonyckel (xpub, ypub eller zpub för mainnet), "
           "eventuellt med typ 44:, 49:, 84: eller 86:. Privata nycklar stöds inte.")


def _parse(value):
    """Returnerar (purpose, publik HDKey). Felmeddelanden innehåller aldrig indata."""
    try:
        match = SYNTAX.fullmatch(value.strip()) if isinstance(value, str) and len(value) <= 130 else None
        if not match:
            raise ValueError()
        raw = base58.decode_check(match.group(2))
        if len(raw) != 78:
            raise ValueError()
        version = raw[:4]
        if version in PRIVATE or version not in VERSIONS:
            raise ValueError()
        kind = VERSIONS[version]
        purpose = int(match.group(1)) if match.group(1) else DEFAULT[kind]
        if purpose not in ALLOWED[kind]:
            raise ValueError()
        key = HDKey.from_base58(match.group(2))
        if key.is_private or key.depth != 3 or key.child_number < HARDENED:
            raise ValueError()
        return purpose, key
    except Exception:
        raise ValueError(MESSAGE) from None


def normalize(value: str) -> str:
    purpose, key = _parse(value)
    return f"{purpose}:{key.to_base58(version=NET[CANONICAL[purpose]])}"


def _address(purpose, branch, index):
    return SCRIPTS[purpose](branch.child(index).key).address(NET)


def first(spec: str) -> str:
    purpose, key = _parse(spec)
    return _address(purpose, key.child(0), 0)


def _counts(base, address, stats=None, **options):
    from .syncstate import Stopped
    try:
        reply = chains._fetch(f"{base}/address/{quote(address, safe='')}", **options)
        counts = [reply[part]["tx_count"] for part in ("chain_stats", "mempool_stats")]
        if not all(isinstance(c, int) and not isinstance(c, bool) and c >= 0 for c in counts):
            raise ValueError()
    except (chains.ChainError, Stopped):
        raise
    except Exception:
        raise chains.ChainError("Ogiltigt svar från BTC-nod") from None
    if stats is not None and sum(counts):
        stats[address] = reply["chain_stats"]
    return counts


def _used(base, address, stats=None):
    return sum(_counts(base, address, stats)) > 0


def probe(value, purpose, step, base):
    """Bound each read-only request to one locally derived address."""
    if not 0 <= step < 40 or purpose not in formats(value):
        raise ValueError("Ogiltigt söksteg.")
    if not re.fullmatch(r"https?://[^\s?#]+", base.strip()):
        raise ValueError("Ogiltig BTC-nod.")
    _, key = _parse(value)
    # First two receiving and change addresses, then alternate up to 20 each.
    address = _address(purpose, key.child(step % 2), step // 2)
    confirmed, pending = _counts(base.strip().rstrip("/"), address, tries=1)
    return "confirmed" if confirmed else "pending" if pending else "empty"


def formats(value):
    key = value.split(":")[-1]
    return (44, 49, 84, 86) if key.startswith("xpub") else (84, 86) if key.startswith("zpub") else (49,)


def local_window(spec, gap):
    """Recognize a new or paused account's first receive and change addresses offline."""
    if not 1 <= gap <= 1000:
        raise ValueError("Ogiltigt gap.")
    purpose, key = _parse(spec)
    return {_address(purpose, branch, i) for branch in (key.child(0),key.child(1)) for i in range(gap)}


def discover(specs: set[str], base: str, gap: int = 20, stats=None, owned=None) -> set[str]:
    """Söker mottagnings- (0) och växelkedjan (1) tills `gap` oanvända adresser i rad.

    Returnerar använda adresser (bekräftade eller i mempool). Endast adresser skickas.
    """
    if not isinstance(gap, int) or isinstance(gap, bool) or not 1 <= gap <= 1000:
        raise ValueError("Ogiltigt gap.")
    if not isinstance(base, str) or not re.fullmatch(r"https?://[^\s?#]+", base.strip()):
        raise ValueError("Ogiltig BTC-nod.")
    base = base.strip().rstrip("/")
    canonical = sorted({normalize(spec) for spec in specs})
    found = set()
    for purpose, key in map(_parse, canonical):
        for chain in (0, 1):
            branch, index, unused = key.child(chain), 0, 0
            while unused < gap:
                if index >= MAX_INDEX:
                    raise chains.ChainError("För många adresser i BTC-konto")
                address = _address(purpose, branch, index)
                if owned is not None:
                    owned.add(address)
                if _used(base, address, stats):
                    found.add(address)
                    unused = 0
                else:
                    unused += 1
                index += 1
    return found


def preview(raw):
    """Call after validating the entire BTC list. Keep the user's input order."""
    cards = []
    for index, value in enumerate(raw.replace(",", " ").split()):
        key = value.split(":")[-1]
        if not key.startswith(("xpub", "ypub", "zpub")):
            continue
        purpose, _ = _parse(value)
        cards.append(dict(
            selected=str(purpose) if ":" in value else None,
            index=index, label=key[:10] + "…" + key[-5:],
            options={str(n): first(f"{n}:{key}") for n in formats(value)},
        ))
    return cards


def match_receiving(entries, address):
    """Match a public receiving address locally, including unused accounts."""
    prefix = "bc1q" if address.startswith("bc1q") else "bc1p" if address.startswith("bc1p") else address[:1]
    purpose = {"1": 44, "3": 49, "bc1q": 84, "bc1p": 86}.get(prefix)
    matches = []
    if not purpose:
        return matches
    for index, value in enumerate(entries):
        if not SYNTAX.fullmatch(value) or purpose not in formats(value):
            continue
        _, key = _parse(value)
        branch = key.child(0)
        for pos in range(20):
            if _address(purpose, branch, pos) == address:
                matches.append(dict(index=index, purpose=purpose, position=pos))
                break
    return matches
