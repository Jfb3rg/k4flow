"""Revolut X read-only account API. No trading endpoints, redirects or raw server errors."""

from base64 import b64encode
from datetime import datetime
from decimal import Decimal
from http.client import HTTPSConnection
import json
import re
import time
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Stockholm")
BAD = "Revolut gav ett ofullständigt eller oväntat svar. Ingen historik har ersatts."
LIMIT = "Revolut begränsar antalet anrop. Vänta en stund och försök igen."
ASSETS = ("BTC", "SOL")
KINDS = {
    "buy": "Köp",
    "sell": "Sälj",
    "send": "Skickat",
    "receive": "Mottaget",
    "stake": "Staking",
    "un_stake": "Avslutad staking",
    "reward": "Belöning",
}
STATES = {
    "completed": "Genomförd",
    "pending": "Väntar",
    "failed": "Misslyckad",
    "reverted": "Återförd",
    "cancelled": "Avbruten",
}
IDENT = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")
DAY = 86400000


class Error(Exception):
    """Only predefined Swedish messages can reach the UI."""


def require(test):
    if not test:
        raise Error(BAD)


class Retry(Error):
    def __init__(self, milliseconds):
        super().__init__(LIMIT)
        self.seconds = (
            max(1, int(milliseconds) / 1000)
            if isinstance(milliseconds, str) and re.fullmatch("[0-9]{1,9}", milliseconds)
            else 5
        )


class Missing(Error):
    pass


class Client:
    def __init__(self, key, private):
        self.key = key
        self.private = private
        self.check = lambda: None
        self.budget = []

    def pause(self, seconds):
        while seconds > 0:
            self.check()
            delay = min(seconds, 1)
            time.sleep(delay)
            seconds -= delay

    def limit(self, cost):
        # Rolling token windows. Listing costs one per day, details cost one per request.
        while True:
            self.check()
            now = time.monotonic()
            self.budget = [(t, n) for t, n in self.budget if now - t < 60]
            for span, capacity in ((1, 100), (60, 1000)):
                recent = [(t, n) for t, n in self.budget if now - t < span]
                if sum(n for t, n in recent) + cost > capacity:
                    self.pause(span - (now - recent[0][0]) + 0.02)
                    break
            else:
                self.budget.append((now, cost))
                return

    def get(self, endpoint, **params):
        require(
            endpoint in ("balances", "transactions")
            or (endpoint.startswith("transactions/") and IDENT.fullmatch(endpoint[13:]))
        )
        for attempt in range(3):
            self.limit(30 if endpoint == "transactions" else 1)
            try:
                return self._request(endpoint, params)
            except Retry as exc:
                if attempt == 2 or exc.seconds > 65:
                    raise
                self.pause(exc.seconds)

    def _request(self, endpoint, params):
        path = "/api/1.0/" + endpoint
        query = urlencode(params)
        stamp = str(time.time_ns() // 1000000)
        signature = self.private.sign((stamp + "GET" + path + query).encode())
        headers = {
            "X-Revx-API-Key": self.key,
            "X-Revx-Timestamp": stamp,
            "X-Revx-Signature": b64encode(signature).decode(),
            "Accept": "application/json",
        }
        conn = HTTPSConnection("revx.revolut.com", timeout=12)
        try:
            conn.request("GET", path + ("?" + query if query else ""), headers=headers)
            response = conn.getresponse()
            if response.status in (401, 403):
                raise Error(
                    "Revolut nekade åtkomst. Kontrollera API-nyckeln, publik nyckel, läsbehörigheten, IP-regler och serverns klocka."
                )
            if response.status == 429:
                raise Retry(response.getheader("Retry-After"))
            if response.status == 404 and endpoint.startswith("transactions/"):
                raise Missing(BAD)
            require(response.status == 200)
            raw = response.read(4_000_001)
            require(len(raw) <= 4_000_000)
            return json.loads(raw)
        except Error:
            raise
        except Exception:
            raise Error("Kunde inte läsa Revolut. Kontrollera nätanslutningen och försök igen.") from None
        finally:
            conn.close()

    def balances(self):
        data = self.get("balances")
        require(isinstance(data, list))
        result = {}
        for item in data:
            require(isinstance(item, dict) and isinstance(item.get("currency"), str))
            coin = item["currency"]
            if coin in ASSETS:
                require(coin not in result)
                result[coin] = number(item.get("total"))
        return result


def number(raw):
    require(isinstance(raw, str) and re.fullmatch(r"[0-9]{1,20}(?:\.[0-9]{1,24})?", raw))
    return Decimal(raw)


def currency(raw):
    require(isinstance(raw, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,24}", raw))
    return raw


def transaction(row):
    require(isinstance(row, dict))
    uid = row.get("id")
    require(isinstance(uid, str) and IDENT.fullmatch(uid))
    kind, status = row.get("type"), row.get("status")
    require(kind in KINDS and status in STATES)
    stamp = row.get("created_date")
    require(type(stamp) == int and 0 < stamp < 4102444800000)
    return uid, kind, status, stamp


def normalize(row, detail):
    uid, kind, status, created = transaction(row)
    require(transaction(detail) == (uid, kind, status, created))
    stamp = detail.get("processed_date") or created
    require(type(stamp) == int and 0 < stamp < 4102444800000)
    local = datetime.fromtimestamp(stamp / 1000, TZ)
    source = detail.get("source") or {}
    dest = detail.get("destination") or {}
    primary, other = (
        (dest, source) if kind in ("buy", "receive", "send", "un_stake", "reward") else (source, dest)
    )
    coin = currency(primary.get("currency"))
    require(coin in ASSETS)
    fees = []
    differences = []
    explained = []
    for side, leg in (("source", source), ("destination", dest)):
        brief = row.get(side) or {}
        if not leg:
            require(
                not brief
                and (
                    (side == "source" and kind in ("reward", "un_stake"))
                    or (side == "destination" and kind == "stake")
                )
            )
            continue
        code = currency(leg.get("currency"))
        amount = number(leg.get("amount"))
        require(brief.get("currency") == code)
        summarized = number(brief.get("amount"))
        fee = number(leg["fee"]) if leg.get("fee") is not None else None
        if fee is not None:
            fees.append((fee, currency(leg.get("fee_currency"))))
        if amount != summarized:
            target = (
                explained
                if fee and leg["fee_currency"] == code and amount - summarized == fee
                else differences
            )
            target.append(("Från" if side == "source" else "Till", summarized, amount, code))
    value = number(other["amount"]) if kind in ("buy", "sell") else None
    fiat = other["currency"] if value is not None else ""
    txid = detail.get("crypto_transaction_hash") or ""
    require(isinstance(txid, str) and len(txid) <= 160)
    network = detail.get("network") or ""
    require(isinstance(network, str) and len(network) <= 48)
    if kind in ("send", "receive"):
        require(coin == other["currency"])
    return dict(
        id=uid,
        kind=kind,
        status=status,
        stamp=local.strftime("%Y-%m-%d %H:%M"),
        asset=coin,
        quantity=number(primary["amount"]),
        value=value,
        currency=fiat,
        fees=fees,
        txid=txid,
        network=network,
        differences=differences,
        explained=explained,
        debit=number(source["amount"]) if kind == "send" else None,
        destination=(dest.get("account") or {}).get("crypto_address", "") if kind == "send" else "",
    )


def history(client, start, stop, progress, known=None, retry=None):
    """Fetch a creation-time interval. Only request details for new or unsettled entries."""
    known = known or {}
    retry = retry or {}
    require(start <= stop)
    end = stop
    found = dict(retry)
    skipped = unsupported = 0
    seen = set()
    pages = 0
    while start < end:
        first = max(start, end - 29 * DAY)
        cursor = None
        cursors = set()
        while True:
            pages += 1
            if pages > 200:
                raise Error("För många sidor från Revolut. Hämtningen avbröts.")
            params = dict(start_date=first, end_date=end, limit=500)
            if cursor:
                params["cursor"] = cursor
            progress("Läser historik från " + datetime.fromtimestamp(first / 1000, TZ).strftime("%Y-%m-%d"))
            page = client.get("transactions", **params)
            require(isinstance(page, dict) and isinstance(page.get("data"), list))
            for row in page["data"]:
                try:
                    uid, kind, status, created = transaction(row)
                    coins = [
                        currency(row[k].get("currency")) for k in ("source", "destination") if row.get(k)
                    ]
                    require(coins)
                except (Error, TypeError, KeyError, AttributeError):
                    unsupported += 1
                    continue
                if uid in seen or created < start or created > stop:
                    continue
                seen.add(uid)
                if not set(coins).intersection(ASSETS):
                    skipped += 1
                    continue
                if uid in known and known[uid]["status"] == status and status != "pending":
                    continue
                found[uid] = row
            cursor = (page.get("metadata") or {}).get("next_cursor")
            if not cursor:
                break
            require(isinstance(cursor, str) and len(cursor) <= 4096 and cursor not in cursors)
            cursors.add(cursor)
        if first == start:
            break
        end = first + 1
    records = []
    outstanding = {}
    for n, (uid, row) in enumerate(found.items(), 1):
        progress(f"Hämtar detaljer · {n} av {len(found)}")
        try:
            detail = client.get("transactions/" + uid)
        except Missing:
            outstanding[uid] = row
            continue
        try:
            # A pending leg may settle outside the interval that first listed it.
            require(detail.get("id") == uid)
            if uid in retry or row["status"] == "pending" or row["status"] != detail.get("status"):
                require(row["type"] == detail["type"] and row["created_date"] == detail["created_date"])
                row = detail
            record = normalize(row, detail)
            if record["status"] == "pending":
                outstanding[uid] = dict(
                    id=uid, type=record["kind"], created_date=row["created_date"], status="pending"
                )
            require(isinstance(record["destination"], str) and len(record["destination"]) <= 256)
        except (Error, TypeError, KeyError, AttributeError):
            outstanding[uid] = row
            continue
        records.append(record)
    return dict(
        records=sorted(records, key=lambda r: r["stamp"], reverse=True),
        skipped=skipped,
        unsupported=unsupported,
        retry=outstanding,
    )
