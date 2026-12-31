"""Read-only, user-triggered purchase history. Never persist API responses or credentials."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http.client import HTTPSConnection, HTTPException
import base64
import hmac
import json
import os
import re
import time
from urllib.parse import urlencode

from . import imports, readers
from .ledger import ASSETS, money

KEY_SERVICES = {
    "Bitpanda": ("api.public.bitpanda.com", "x-api-key", "BITPANDA_API_KEY"),
    "Firi": ("api.firi.com", "firi-access-key", "FIRI_API_KEY"),
}
NBX_VARS = ("NBX_ACCOUNT_ID", "NBX_KEY_ID", "NBX_SECRET", "NBX_PASSPHRASE")
SERVICES = (*KEY_SERVICES, "NBX")
CURRENCIES = ("SEK", "EUR", "USD", "NOK", "DKK")
LIMIT = 100


class Error(Exception):
    pass


def configured():
    ready = {name: bool(os.getenv(var, "").strip()) for name, (_, _, var) in KEY_SERVICES.items()}
    ready["NBX"] = all(os.getenv(var, "").strip() for var in NBX_VARS)
    return ready


def request(service, path, query, deadline):
    host, header, var = KEY_SERVICES[service]
    key = os.getenv(var, "").strip()
    if not re.fullmatch(r"[!-~]{1,2048}", key):
        raise Error("Kontrollera API-nyckeln i Unraid.")
    return _json(host, "GET", path + ("?" + urlencode(query) if query else ""), {header: key}, deadline)


def _json(host, method, path, headers, deadline, body=None):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise Error("Hämtningen tog för lång tid. Försök igen.")
    conn = HTTPSConnection(host, timeout=min(6, remaining))
    try:
        # Fixed origin, no redirects and no response bodies in errors.
        conn.request(method, path, body=body,
                     headers={**headers, "Accept": "application/json", "User-Agent": "K4Flow"})
        response = conn.getresponse()
        if response.status in (401, 403):
            raise Error("Åtkomst nekad. Kontrollera nyckeln och läsbehörigheten.")
        if response.status == 429:
            raise Error("För många anrop. Vänta en stund och försök igen.")
        if response.status != 200 and not (method == "POST" and response.status == 201):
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


def withdrawal_hints(items, assets, records):
    """Show only unique full withdrawals. Never book or link by amount."""
    candidates = []
    for item in items:
        try:
            if item.get("operation_type") != "withdrawal":
                continue
            leg, = item["transactions"]
            if (leg["status"] != "BOOKED_BALANCE_CHANGED" or leg["wallet_type"] != "MAIN"
                    or leg["flow"] != "OUTGOING" or leg.get("compensates")):
                continue
            amount, fee = leg["asset_amount"], leg["fee_amount"]
            coin = assets[amount["asset_id"]]
            if fee["asset_id"] != amount["asset_id"]:
                continue
            sent = readers.atoms_of(number(amount["value"]), coin)
            cost = readers.atoms_of(number(fee["value"]), coin)
            when = datetime.fromisoformat(leg["credited_at"].replace("Z", "+00:00"))
            if not when.tzinfo or when > datetime.now(timezone.utc) or sent <= 0 or cost < 0:
                continue
            stamp = int(when.timestamp())
            matches = [r for r in records if r["asset"] == coin and r["atoms"] == sent + cost
                       and 0 <= stamp - r["timestamp"] <= 86400]
            if len(matches) == 1:
                candidates.append((matches[0], dict(sent=sent, fee=cost, stamp=stamp)))
        except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError, OverflowError):
            continue
    for row, hint in candidates:
        if sum(other is row for other, _ in candidates) == 1:
            row["withdrawal"] = hint


def nbx_orders(deadline):
    account, key, secret, phrase = (os.getenv(var, "") for var in NBX_VARS)
    if (not all(re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", v) for v in (account, key))
            or not re.fullmatch(r"[!-9;-~]{1,512}", phrase) or not secret):
        raise Error("Kontrollera NBX-inställningarna i Unraid.")
    try:
        signing_key = base64.b64decode(secret, validate=True)
    except ValueError:
        raise Error("Kontrollera NBX_SECRET i Unraid.") from None
    host = "api.nbx.com"
    path = f"/accounts/{account}/api_keys/{key}/tokens"
    body = b'{"expiresIn": 1}'
    stamp = str(time.time_ns() // 1_000_000)
    message = (stamp + "POST" + path).encode() + body
    signature = base64.b64encode(hmac.digest(signing_key, message, "sha256")).decode()
    headers = {"Authorization": f"NBX-HMAC-SHA256 {phrase}:{signature}",
               "X-NBX-TIMESTAMP": stamp, "Content-Type": "application/json"}
    token = _json(host, "POST", path, headers, deadline, body)["token"]
    if not re.fullmatch(r"[!-~]{1,8192}", token):
        raise ValueError()
    return _json(host, "GET", f"/accounts/{account}/orders", {"Authorization": "Bearer " + token}, deadline)


def nbx(item):
    if item["side"] != "BUY" or not item["events"].get("closedAt") or item["events"].get("rejectedAt"):
        return
    pair = re.fullmatch(r"(BTC|SOL)[-_/]?(SEK|NOK|DKK|EUR|USD)", item["market"])
    if not pair or not item["fills"]:
        return
    coin, currency = pair.groups()
    units = total = Decimal(0)
    moments = []
    for fill in item["fills"]:
        qty, price = number(fill["quantity"]), number(fill["price"])
        moment = datetime.fromisoformat(fill["createdAt"].replace("Z", "+00:00"))
        if not qty or not price or not moment.tzinfo or moment > datetime.now(timezone.utc):
            return
        moments.append(moment)
        units += qty
        total += qty * price
    # Never use the limit price, guess the fee currency or merge different trading days.
    if units != number(item["quantity"]) or len({m.astimezone(readers.TZ).date() for m in moments}) != 1:
        return
    return purchase("NBX", item["id"], min(moments).isoformat(), coin, units, currency, total)


def fetch(service):
    deadline = time.monotonic() + 20

    def get(path, **params):
        return request(service, path, params, deadline)

    try:
        if service == "NBX":
            items = nbx_orders(deadline)
            parse = nbx
            more = True  # NBX can truncate the returned history.
        elif service == "Firi":
            items = get("/v2/history/orders", count=LIMIT)
            parse = firi
            more = len(items) >= LIMIT
        elif service == "Bitpanda":
            assets = {}
            for coin in ASSETS:
                for asset in get("/v1/assets", symbol=coin)["data"]:
                    if asset["symbol"] == coin and asset["type"].lower() in ("cryptocoin", "crypto"):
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
        if service == "Bitpanda":
            withdrawal_hints(items, assets, records.values())
        return sorted(records.values(), key=lambda r: r["timestamp"], reverse=True), skipped, more
    except (OSError, HTTPException):
        raise Error("Kunde inte nå tjänsten. Kontrollera nätverket och försök igen.") from None
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RecursionError):
        raise Error("Oväntat API-svar. Inga köp har importerats.") from None


def purchase_only(record):
    # A later withdrawal must never change a purchase fingerprint.
    return {k: v for k, v in record.items() if k != "withdrawal"}


def preview(db, records):
    result = imports.preview(db, [purchase_only(r) for r in records])
    for row, record in zip(result, records, strict=True):
        if record.get("withdrawal"):
            hint = row["withdrawal"] = record["withdrawal"]
            row["sent_units"] = Decimal(hint["sent"]).scaleb(-ASSETS[row["asset"]])
            row["withdrawal_fee"] = Decimal(hint["fee"]).scaleb(-ASSETS[row["asset"]])
            hits = [h for h in deposit_hits(db, row) if h["txid"] != row["target"]]
            row["incoming_match"] = len(hits) == 1 and not hits[0]["event"]
            booked = next((h for h in hits if h["kind"] == "Köp"), None)
            if booked:
                row["booked_warning"] = booked_warning(booked)
                row["booked_event"] = booked["event"]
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
    saved, = imports.preview(db, [purchase_only(records[index])], True)
    if saved["status"] != "Ny" or saved["target"] != current[index]["target"]:
        raise Error("Kontrollera liknande poster i inkorgen innan du fortsätter.")
    return saved


def recent_deposit(item):
    return (item["kind"] == "in" and not item["ignored"] and not item["stale"]
            and not item["conflict"] and not item["event"] and not item["fee"]
            and item["timestamp"] >= time.time() - 30 * 86400)


def deposit_hits(db, row):
    hint = row["withdrawal"]
    return db.execute(
        """SELECT i.txid,i.event,e.stamp,e.kind FROM inbox i LEFT JOIN events e ON i.event=e.id
           WHERE i.asset=? AND i.atoms=? AND i.kind='in' AND i.fee=0
           AND i.timestamp BETWEEN ? AND ? AND NOT i.stale AND NOT i.conflict
           AND NOT i.ignored AND i.txid NOT LIKE 'fil-%' AND (e.id IS NULL OR NOT e.cancelled)""",
        (row["asset"], hint["sent"], hint["stamp"], hint["stamp"] + 86400)
    ).fetchall()


def deposit_warnings(db, records):
    """Compare both sides without treating a matching amount as proof of ownership."""
    warnings = {}
    for row in records:
        if not row.get("withdrawal"):
            continue
        hits = deposit_hits(db, row)
        for hit in hits:
            if not hit["event"]:
                warnings[hit["txid"]] = (
                    "Möjlig egen överföring från Bitpanda. Antalet stämmer med ett uttag efter "
                    "köpet på " + row["original"].replace(".", ",") + " " + row["currency"]
                    + ". Om du skickade till din egen plånbok ska bara köpet hos Bitpanda bokföras som köp."
                )
        booked = [hit for hit in hits if hit["kind"] == "Köp"]
        if booked:
            key = imports.digest(["Bitpanda", row["asset"], row["ref"]])
            existing = db.execute("SELECT txid FROM receipts WHERE fingerprint=?", (key,)).fetchone()
            target = existing[0] if existing else "fil-" + key
            other = next((h for h in booked if h["txid"] != target), None)
            if other:
                warnings[target] = booked_warning(other)
    return warnings


def booked_warning(hit):
    return (f'Möjligt dubbelköp. Insättningen {hit["stamp"]} (#{hit["event"]}) är redan bokförd som köp. '
            'Kontrollera om den är en egen överföring från Bitpanda.')


def booked_pairs(db, asset, year):
    """Offline warning only. A matching price and nearby time are not proof."""
    return list(db.execute(
        """SELECT b.id AS purchase,b.stamp AS bought,d.id AS deposit,d.stamp AS deposited,b.sek
           FROM events b JOIN events d ON b.asset=d.asset AND d.kind='Köp'
           JOIN inbox i ON i.event=d.id AND i.asset=d.asset AND i.kind='in'
           WHERE b.asset=? AND b.kind='Köp' AND b.source LIKE 'Bitpanda%' AND d.source='Kedja'
           AND NOT b.cancelled AND NOT d.cancelled AND NOT i.stale AND NOT i.conflict
           AND (substr(b.stamp,1,4)=? OR substr(d.stamp,1,4)=?)
           AND CAST(b.sek AS NUMERIC)=CAST(d.sek AS NUMERIC)
           AND i.timestamp BETWEEN unixepoch(b.instant) AND unixepoch(b.instant)+86400
           AND d.atoms=i.atoms AND d.atoms BETWEEN b.atoms*0.9 AND b.atoms""",
        (asset, str(year), str(year))
    ))
