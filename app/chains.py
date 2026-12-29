"""Läser bekräftade BTC- och SOL-transaktioner för egna publika adresser.

Varje rad: txid, timestamp (unix s), atoms (signerad nettoförändring för alla
egna adresser, inklusive avgift), fee (avgift betald av oss, annars 0) och
kind ('in', 'out', 'transfer', 'unknown', 'fee'). Misslyckade SOL-transaktioner
har dessutom failed=True. Adresser och nod-URL:er loggas aldrig och ingår aldrig
i felmeddelanden.
"""
import json
import logging
from email.utils import parsedate_to_datetime
from http.client import HTTPException
import time
import os
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request
from .network import urlopen, read_json

from .backups import RESETTING

log = logging.getLogger(__name__)

SOL_PENDING = 100  # senaste signaturer per adress som granskas i pending()
SOL_STATUSES = 256  # högsta antal signaturer per getSignatureStatuses
BTC_TIP_AGE = 6 * 3600  # äldre senaste block tyder på en nod som inte är synkad


class ChainError(Exception):
    def __init__(self, message, *, status=None, retry_after=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def _retry_after(headers):
    value = (headers or {}).get("Retry-After")
    if not value:
        return None
    try:
        if value.isdecimal():
            return max(1, int(value))
        return max(1, int(parsedate_to_datetime(value).timestamp() - time.time()) + 1)
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _fetch(url, body=None, tries=4):
    from .syncstate import current
    job = current.get()
    if job is not None:
        return job.request(url, body, lambda: _network(url, body, tries, job))
    return _network(url, body, tries, None)


def _network(url, body, tries, job):
    data = None if body is None else json.dumps(body).encode()
    req = Request(url, data=data, headers={"Content-Type": "application/json", "User-Agent": "k4flow"})
    for attempt in range(tries):
        if job is not None:
            job.check()
        if RESETTING.is_set():
            raise ChainError("Synk pausad för rensning.")
        status = delay = None
        try:
            with urlopen(req, timeout=20) as response:
                return read_json(response, limit=16_000_000)
        except HTTPError as exc:
            status, delay = exc.code, _retry_after(exc.headers)
            reason, retry = f"HTTP {exc.code}", exc.code == 429 or exc.code >= 500
        except (URLError, OSError, ValueError, HTTPException) as exc:
            reason, retry = type(exc).__name__, True
        if not retry or attempt == tries - 1:
            raise ChainError(f"Kedjeanrop misslyckades ({reason})", status=status, retry_after=delay) from None
        log.warning("Kedjeanrop misslyckades (%s), försök %d av %d", reason, attempt + 1, tries)
        RESETTING.wait(2 ** attempt)


def _btc_norm(address):
    return address.lower() if address.lower().startswith(("bc1", "tb1")) else address


def btc(addresses, known, changes=None, scope=None):
    base = (os.environ.get("BTC_API") or "https://mempool.space/api").rstrip("/")
    mine, seen = {_btc_norm(a) for a in addresses if a}, set(known)
    for address in sorted(mine if scope is None else mine.intersection(scope)):
        last = None
        while True:
            url = f"{base}/address/{quote(address, safe='')}/txs/chain" + (f"/{quote(last, safe='')}" if last else "")
            page = _fetch(url)
            if not page:
                break
            for tx in page:
                if tx["txid"] not in seen and tx.get("status", {}).get("confirmed"):
                    seen.add(tx["txid"])
                    yield _btc_row(tx, mine, changes=changes)
            if page[-1]["txid"] == last:
                raise ChainError("BTC-paginering står still")
            last = page[-1]["txid"]


def _btc_row(tx, mine, changes=None):
    ours = lambda o: _btc_norm(o.get("scriptpubkey_address") or "") in mine
    inputs = [v.get("prevout") or {} for v in tx["vin"]]
    outputs = [o for o in tx["vout"] if o.get("value")]
    own_in = [p for p in inputs if ours(p)]
    atoms = sum(o["value"] for o in outputs if ours(o)) - sum(p["value"] for p in own_in)
    if changes is not None:
        per = {}
        for sign, items in ((1, outputs), (-1, own_in)):
            for o in items:
                key = _btc_norm(o.get("scriptpubkey_address") or "")
                if key in mine:
                    per[key] = per.get(key, 0) + sign * int(o["value"])
        changes[tx["txid"]] = {k: v for k, v in per.items() if v}
    fee = 0
    if not own_in:
        kind = "in" if atoms > 0 else "unknown"
    elif len(own_in) < len(inputs):
        kind = "unknown"  # blandade inputs: avgift och avsändare går inte att fördela
    else:
        fee = int(tx["fee"])
        kind = "transfer" if all(map(ours, outputs)) else "out"
    return dict(txid=tx["txid"], timestamp=int(tx["status"]["block_time"]), atoms=atoms, fee=fee, kind=kind)


def _rpc(url, method, params, **options):
    reply = _fetch(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, **options)
    if not isinstance(reply, dict) or "error" in reply or "result" not in reply:
        error = reply.get("error") if isinstance(reply, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        raise ChainError(f"Solana RPC-fel ({code})")
    return reply["result"]


def sol(addresses, known, changes=None, unchanged=None, scope=None, include_failed=False):
    url = os.environ.get("SOL_RPC") or "https://api.mainnet-beta.solana.com"
    mine, seen = {a for a in addresses if a}, set(known)
    for address in sorted(mine if scope is None else mine.intersection(scope)):
        before = None
        while True:
            opts = {"limit": 1000, "commitment": "finalized", **({"before": before} if before else {})}
            page = _rpc(url, "getSignaturesForAddress", [address, opts])
            if not page:
                break
            for entry in page:
                sig = entry["signature"]
                if sig in seen or entry.get("confirmationStatus", "finalized") != "finalized":
                    continue
                seen.add(sig)
                tx = _rpc(url, "getTransaction", [sig, {"encoding": "json", "commitment": "finalized",
                                                        "maxSupportedTransactionVersion": 0}])
                if not tx or tx.get("blockTime") is None:
                    raise ChainError("Finaliserad SOL-transaktion saknas eller saknar tid")
                row = _sol_row(sig, tx, mine, changes=changes)
                if unchanged is not None and (not row or not row["atoms"] and changes is not None and not changes.get(sig)):
                    unchanged.add(sig)
                if row:
                    if not include_failed:
                        row.pop("failed", None)
                    yield row
            if page[-1]["signature"] == before:
                raise ChainError("SOL-paginering står still")
            before = page[-1]["signature"]


def _sol_row(sig, tx, mine, changes=None):
    meta, loaded = tx["meta"], tx["meta"].get("loadedAddresses") or {}
    keys = tx["transaction"]["message"]["accountKeys"] + loaded.get("writable", []) + loaded.get("readonly", [])
    if len(keys) != len(meta["preBalances"]) or len(keys) != len(meta["postBalances"]):
        raise ChainError("Ofullständiga SOL-saldon")
    deltas = {k: post - pre for k, pre, post in zip(keys, meta["preBalances"], meta["postBalances"]) if k in mine}
    atoms = sum(deltas.values())
    fee = int(meta["fee"]) if keys[0] in mine else 0
    tokens = lambda side: sorted((b["accountIndex"], b["mint"], b["uiTokenAmount"]["amount"])
                                 for b in meta.get(side) or [] if b.get("owner") in mine)
    token_moved = tokens("preTokenBalances") != tokens("postTokenBalances")
    # A sponsor can pay the network fee on a transfer between two watched accounts.
    internal = not atoms and not fee and any(deltas.values()) and all(
        post - pre == (-int(meta["fee"]) if i == 0 else 0)
        for i, (key, pre, post) in enumerate(zip(keys, meta["preBalances"], meta["postBalances"]))
        if key not in mine
    )
    if not (atoms or fee or token_moved or any(deltas.values())):
        return None  # ingen effekt för oss, t.ex. skräptransaktion
    if changes is not None:
        changes[sig] = {k: int(v) for k, v in deltas.items() if v}  # råa deltan, före avgiftsjustering
    if fee:
        deltas[keys[0]] += fee
    if meta.get("err") is not None:
        kind = "fee" if fee and atoms == -fee else "unknown"
    elif token_moved:
        kind = "unknown"  # SPL-token hanteras inte automatiskt
    elif internal:
        kind = "transfer"
    elif not fee:
        kind = "in" if atoms > 0 else "unknown"
    elif atoms == -fee:
        kind = "transfer" if any(deltas.values()) else "fee"
    else:
        kind = "out" if atoms < -fee else "unknown"
    row = dict(txid=sig, timestamp=int(tx["blockTime"]), atoms=atoms, fee=fee, kind=kind)
    if meta.get("err") is not None:
        row["failed"] = True
    return row


def pending(asset, addresses):
    """Väntande txid för visning: BTC i mempool, SOL bekräftade men ej finaliserade.

    Ett försök och en sida per adress, utan loggning. Resultatet kan vara
    ofullständigt och ska inte bokföras. Kastar ChainError om ett anrop misslyckas.
    Kontonycklar (xpub m.m.) måste vara härledda till adresser, precis som för btc().
    """
    if asset not in ("BTC", "SOL"):
        raise ValueError("Okänd tillgång")
    found = {}
    if asset == "BTC":
        base = (os.environ.get("BTC_API") or "https://mempool.space/api").rstrip("/")
        for address in sorted({_btc_norm(a) for a in addresses if a}):
            page = _fetch(f"{base}/address/{quote(address, safe='')}/txs/mempool", tries=1)
            for tx in _entries(page, "txid"):
                status = tx.get("status")
                if not (isinstance(status, dict) and status.get("confirmed")):
                    found[tx["txid"]] = None
    else:
        url = os.environ.get("SOL_RPC") or "https://api.mainnet-beta.solana.com"
        for address in sorted({a for a in addresses if a}):
            page = _rpc(url, "getSignaturesForAddress",
                        [address, {"limit": SOL_PENDING, "commitment": "confirmed"}], tries=1)
            for entry in _entries(page, "signature"):
                if entry.get("confirmationStatus") == "confirmed":
                    found[entry["signature"]] = None
    return list(found)


def _entries(page, key):
    if not isinstance(page, list) or not all(isinstance(e, dict) and isinstance(e.get(key), str) for e in page):
        raise ChainError("Ogiltigt svar från nod")
    return page


def recheck(asset, txids):
    """Mängden av tidigare bekräftade txid som noden nu säkert saknar eller inte har bekräftat.

    Avsedd för nyligen bekräftade transaktioner; en SOL-nod med kort historik kan
    sakna äldre. Lokala id ('fil-…') hoppas över. Kastar ChainError, utan delresultat,
    om något svar uteblir eller är otillförlitligt.
    """
    if asset not in ("BTC", "SOL"):
        raise ValueError("Okänd tillgång")
    ids = sorted({t for t in txids if t and not t.startswith("fil-")})
    return _recheck_btc(ids) if asset == "BTC" else _recheck_sol(ids)


def _recheck_btc(ids):
    base = (os.environ.get("BTC_API") or "https://mempool.space/api").rstrip("/")
    gone = set()
    for txid in ids:
        try:
            status = _fetch(f"{base}/tx/{quote(txid, safe='')}/status")
        except ChainError as exc:
            if exc.status != 404:
                raise
            gone.add(txid)
            continue
        confirmed = status.get("confirmed") if isinstance(status, dict) else None
        if not isinstance(confirmed, bool):
            raise ChainError("Ogiltigt svar från BTC-nod")
        if not confirmed:
            gone.add(txid)
    if gone:
        # Fel sökväg ger också 404, och en osynkad nod saknar nya block.
        blocks = _fetch(f"{base}/blocks")
        stamps = [b.get("timestamp") for b in blocks if isinstance(b, dict)] if isinstance(blocks, list) else []
        stamps = [t for t in stamps if type(t) is int]
        if not stamps or time.time() - max(stamps) > BTC_TIP_AGE:
            raise ChainError("BTC-noden är inte synkad")
    return gone


def _recheck_sol(ids):
    url = os.environ.get("SOL_RPC") or "https://api.mainnet-beta.solana.com"
    gone = set()
    for start in range(0, len(ids), SOL_STATUSES):
        batch = ids[start:start + SOL_STATUSES]
        reply = _rpc(url, "getSignatureStatuses", [batch, {"searchTransactionHistory": True}])
        values = reply.get("value") if isinstance(reply, dict) else None
        if not isinstance(values, list) or len(values) != len(batch):
            raise ChainError("Ogiltigt svar från Solana RPC")
        for sig, value in zip(batch, values):
            if value is None:
                gone.add(sig)
                continue
            level = value.get("confirmationStatus") if isinstance(value, dict) else None
            if level not in ("processed", "confirmed", "finalized"):
                raise ChainError("Ogiltigt svar från Solana RPC")
            if level != "finalized":
                gone.add(sig)
    # En nod som ligger efter svarar med fel och kan sakna nya transaktioner.
    if gone and _rpc(url, "getHealth", []) != "ok":
        raise ChainError("Solana-noden är inte synkad")
    return gone
