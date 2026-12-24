"""Läser bekräftade BTC- och SOL-transaktioner för egna publika adresser.

Varje rad: txid, timestamp (unix s), atoms (signerad nettoförändring för alla
egna adresser, inklusive avgift), fee (avgift betald av oss, annars 0) och
kind ('in', 'out', 'transfer', 'unknown', 'fee'). Adresser och nod-URL:er
loggas aldrig och ingår aldrig i felmeddelanden.
"""
import json
import logging
from email.utils import parsedate_to_datetime
import time
import os
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from .backups import RESETTING

log = logging.getLogger(__name__)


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
    data = None if body is None else json.dumps(body).encode()
    req = Request(url, data=data, headers={"Content-Type": "application/json", "User-Agent": "k4flow"})
    for attempt in range(tries):
        if RESETTING.is_set():
            raise ChainError("Synk pausad för rensning.")
        status = delay = None
        try:
            with urlopen(req, timeout=20) as response:
                return json.load(response)
        except HTTPError as exc:
            status, delay = exc.code, _retry_after(exc.headers)
            reason, retry = f"HTTP {exc.code}", exc.code == 429 or exc.code >= 500
        except (URLError, OSError, ValueError) as exc:
            reason, retry = type(exc).__name__, True
        if not retry or attempt == tries - 1:
            raise ChainError(f"Kedjeanrop misslyckades ({reason})", status=status, retry_after=delay) from None
        log.warning("Kedjeanrop misslyckades (%s), försök %d av %d", reason, attempt + 1, tries)
        RESETTING.wait(2 ** attempt)


def _btc_norm(address):
    return address.lower() if address.lower().startswith(("bc1", "tb1")) else address


def btc(addresses, known, changes=None):
    base = (os.environ.get("BTC_API") or "https://mempool.space/api").rstrip("/")
    mine, seen = {_btc_norm(a) for a in addresses if a}, set(known)
    for address in sorted(mine):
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


def _rpc(url, method, params):
    reply = _fetch(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if not isinstance(reply, dict) or "error" in reply or "result" not in reply:
        code = reply.get("error", {}).get("code") if isinstance(reply, dict) else None
        raise ChainError(f"Solana RPC-fel ({code})")
    return reply["result"]


def sol(addresses, known, changes=None, unchanged=None):
    url = os.environ.get("SOL_RPC") or "https://api.mainnet-beta.solana.com"
    mine, seen = {a for a in addresses if a}, set(known)
    for address in sorted(mine):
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
    return dict(txid=sig, timestamp=int(tx["blockTime"]), atoms=atoms, fee=fee, kind=kind)
