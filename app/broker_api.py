"""Read-only, user-triggered purchase history. Never persist API responses or credentials."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http.client import HTTPSConnection, HTTPException
import json
import os
import re
import time
from urllib.parse import urlencode

from . import imports, readers
from .ledger import ASSETS, money

SERVICES = {
    "Bitpanda": ("api.public.bitpanda.com", "x-api-key", "BITPANDA_API_KEY"),
    "Firi": ("api.firi.com", "firi-access-key", "FIRI_API_KEY"),
}
CURRENCIES = ("SEK", "EUR", "USD", "NOK", "DKK")
LIMIT = 100


class Error(Exception):
    pass


def configured():
    return {name: bool(os.getenv(var, "").strip()) for name, (_, _, var) in SERVICES.items()}


def request(service, path, query, deadline):
    host, header, var = SERVICES[service]
    key = os.getenv(var, "").strip()
    if not re.fullmatch(r"[!-~]{1,2048}", key):
        raise Error("Kontrollera API-nyckeln i Unraid.")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise Error("Hämtningen tog för lång tid. Försök igen.")
    conn = HTTPSConnection(host, timeout=min(6, remaining))
    try:
        # Fixed origin, no redirects and no response bodies in errors.
        conn.request("GET", path + ("?" + urlencode(query) if query else ""),
                     headers={header: key, "Accept": "application/json", "User-Agent": "K4Flow"})
        response = conn.getresponse()
        if response.status in (401, 403):
            raise Error("Åtkomst nekad. Kontrollera nyckeln och läsbehörigheten.")
        if response.status == 429:
            raise Error("För många anrop. Vänta en stund och försök igen.")
        if response.status != 200:
            raise Error(f"Tjänsten svarade med HTTP {response.status}. Försök igen senare.")
        data = response.read(4_000_001)
        if len(data) > 4_000_000:
            raise Error("Svaret är för stort för att läsas säkert.")
        return json.loads(data, parse_float=Decimal)
    finally:
        conn.close()


def number(value):
    if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,18})?", str(value)):
        raise ValueError()
    return Decimal(value)


def purchase(service, ref, date, coin, units, currency, total, fee=None):
    if (coin not in ASSETS or currency not in CURRENCIES or not 0 < total < 10**12
            or not re.fullmatch(r"[\w.-]{1,160}", str(ref or ""), re.ASCII)):
        raise ValueError()
    moment = datetime.fromisoformat(date.replace("Z", "+00:00"))
    if moment.tzinfo is None or moment > datetime.now(timezone.utc):
        raise ValueError()
    atoms = readers.atoms_of(number(units), coin)
    row = readers.entry(service, coin, readers.when(moment), "Köp", atoms,
                        original=readers.text_of(money(total)), currency=currency, ref=str(ref))
    row["review"] = True
    if not row["original"]:
        raise ValueError()
    if fee and 0 < fee < total:
        row["fiat_charge"] = readers.text_of(fee)
    return row


def firi(item):
    if item["side"].lower() not in ("buy", "bid"):
        return
    pair = re.fullmatch(r"(BTC|SOL)[-_/]?(NOK|DKK|EUR|SEK|USD)", item["market"].upper())
    if not pair:
        return
    coin, currency = pair.groups()
    if (item.get("amount_currency") or coin) != coin or (item.get("price_currency") or currency) != currency:
        raise ValueError()
    amount = number(item["amount"])
    price = number(item["price"])
    cost = number(item["cost"])
    # The API does not explicitly identify a separate fee. Never add cost twice.
    if (item.get("cost_currency") or currency) != currency or not price or not cost:
        raise ValueError()
    if abs(cost - price * amount) > max(Decimal(".01"), price * amount * Decimal(".05")):
        raise ValueError()
    return purchase("Firi", item["id"], item["date"], coin, amount, currency, cost)


def bitpanda(item, assets, fiat):
    legs = [t for t in item["transactions"] if t["status"] == "BOOKED_BALANCE_CHANGED"]
    if len(legs) != 2 or any(t.get("compensates") or t["wallet_type"] != "MAIN" for t in legs):
        return
    sides = {t["flow"]: t for t in legs}
    if set(sides) != {"INCOMING", "OUTGOING"}:
        return
    incoming, outgoing = sides["INCOMING"], sides["OUTGOING"]
    qty, cash = incoming["asset_amount"], outgoing["asset_amount"]
    coin = assets.get(qty.get("asset_id") or incoming.get("asset_id"))
    currency_id = cash.get("currency_id") or outgoing.get("currency_id")
    currency = fiat.get(currency_id)
    if not coin or not currency:
        return
    trade = incoming.get("trade") or outgoing.get("trade") or {}
    ref = trade.get("trade_id")
    if not ref or any((t.get("trade") or {}).get("trade_id", ref) != ref for t in legs):
        return
    fee = trade.get("fee") or {}
    charge = number(fee["value"]) if fee.get("currency_id") == currency_id else None
    return purchase("Bitpanda", ref, incoming["credited_at"], coin, qty["value"],
                    currency, number(str(cash["value"]).removeprefix("-")), charge)


def fetch(service):
    deadline = time.monotonic() + 20

    def get(path, **params):
        return request(service, path, params, deadline)

    try:
        if service == "Firi":
            items = get("/v2/history/orders", count=LIMIT)
            parse = firi
            more = len(items) >= LIMIT
        elif service == "Bitpanda":
            assets = {}
            for coin in ASSETS:
                for asset in get("/v1/assets", symbol=coin, type="CRYPTO")["data"]:
                    if asset["symbol"] == coin and asset["type"].upper() == "CRYPTO":
                        assets[asset["id"]] = coin
            fiat = {c["id"]: c["symbol"] for c in get("/v1/currencies")["data"] if c["symbol"] in CURRENCIES}
            if not assets or not fiat:
                raise Error("Kunde inte identifiera Bitpandas tillgångar eller valutor.")
            start = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
            page = get("/v1/operations", **{"from": start, "page_size": LIMIT})
            items = page["data"]
            more = bool(page.get("has_next_page"))
            def parse(item):
                return bitpanda(item, assets, fiat)
        else:
            raise Error("Okänd tjänst.")
        if not isinstance(items, list):
            raise ValueError()
        records = {}
        skipped = 0
        for item in items:
            try:
                row = parse(item)
            except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError, OverflowError):
                row = None
            if row is None:
                skipped += 1
                continue
            if row["ref"] in records and records[row["ref"]] != row:
                raise Error("Samma referens har olika uppgifter. Kontrollera historiken hos tjänsten.")
            records[row["ref"]] = row
        return sorted(records.values(), key=lambda r: r["timestamp"], reverse=True), skipped, more
    except (OSError, HTTPException):
        raise Error("Kunde inte nå tjänsten. Kontrollera nätverket och försök igen.") from None
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RecursionError):
        raise Error("Oväntat API-svar. Inga köp har importerats.") from None


def preview(db, records):
    result = imports.preview(db, records)
    for row in result:
        # Never attach to a wallet transfer on quantity and time alone.
        if row["status"] == "Kopplas":
            row["status"] = "Kontrollera liknande post i inkorgen"
        if row["status"] == "Ny" and db.execute(
                """SELECT 1 FROM events WHERE NOT cancelled AND asset=? AND kind='Köp'
                   AND atoms=? AND substr(stamp,1,10)=?""",
                (row["asset"], row["atoms"], row["when"][:10])).fetchone():
            row["status"] = "Möjlig dubblett"
    return result


def confirm(db, records, index, signature):
    current = preview(db, records)
    if imports.digest(current) != signature or not 0 <= index < len(current) or current[index]["status"] != "Ny":
        raise Error("Underlaget har ändrats eller köpet finns redan. Hämta på nytt.")
    saved, = imports.preview(db, [records[index]], True)
    if saved["status"] != "Ny" or saved["target"] != current[index]["target"]:
        raise Error("Kontrollera liknande poster i inkorgen innan du fortsätter.")
    return saved
