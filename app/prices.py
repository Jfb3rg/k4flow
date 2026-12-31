"""Historical suggestions only. Do not send wallet, quantity or transaction IDs."""

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from http.client import HTTPException
from zoneinfo import ZoneInfo

from .backups import RESETTING
from .ledger import ASSETS, money
from .network import read_json, urlopen
from .rates import observations, quote

BATCH = 50  # price lookups per round
RESERVED = 10  # of these for the journal, even when the inbox alone fills the round
FIRST = 1230768000  # 2009-01-01 UTC, the earliest date accepted in the journal
LIMIT = 10**9  # SEK per unit. Anything above is a broken answer, not a price.
FAILURES = (OSError, HTTPException, ValueError, TypeError, KeyError, IndexError, ArithmeticError)


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS price_retry (
        asset TEXT, minute INTEGER, retry INTEGER, PRIMARY KEY(asset,minute))""")
    db.execute("""CREATE TABLE IF NOT EXISTS quotes (
        asset TEXT, minute INTEGER, price TEXT, source TEXT,
        fetched INTEGER DEFAULT (unixepoch()), PRIMARY KEY(asset,minute))""")


def valid(price):
    price = Decimal(price)
    if not price.is_finite() or not 0 < price < LIMIT:
        raise ValueError()
    return price


def reference_fx(day):
    """Indicative crypto prices only. Never change settlement FX for a trade."""
    try:
        return quote("EUR", day)
    except ValueError:
        data = observations("EUR", day.year)
        observed = max(d for d in data if day - timedelta(days=7) <= d <= day)
        return data[observed], observed


def market(asset, minute):
    if asset not in ASSETS:
        raise ValueError()
    utc = datetime.fromtimestamp(minute * 60, timezone.utc)
    local_day = utc.astimezone(ZoneInfo("Europe/Stockholm")).date()
    try:
        # Last completed one-minute candle. Never use a later close.
        start = (minute - 1) * 60000
        url = f"https://api.binance.com/api/v3/klines?symbol={asset}EUR&interval=1m&startTime={start}&limit=1"
        with urlopen(url, timeout=5) as response:
            row = read_json(response)[0]
        if row[0] != start or not start <= row[6] < minute * 60000:
            raise ValueError()
        eur = Decimal(row[4])
        fx, day = reference_fx(local_day)
        if not eur.is_finite() or eur <= 0:
            raise ValueError()
        return (
            valid(eur * fx),
            f"Binance · minut {(utc - timedelta(minutes=1)):%Y-%m-%d %H:%M} UTC · {eur} EUR × Riksbanken {day} ({fx})",
        )
    except FAILURES:
        coin = {"BTC": "bitcoin", "SOL": "solana"}[asset]
        url = f"https://api.coingecko.com/api/v3/coins/{coin}/history?date={utc:%d-%m-%Y}&localization=false"
        with urlopen(url, timeout=5) as response:
            data = read_json(response, parse_float=Decimal)
        price = valid(data["market_data"]["current_price"]["sek"])
        return price, f"CoinGecko · dagsvärde {utc.date()} UTC"


def pending(db):
    """Minutes without a price: inbox first, but never so many that the journal starves."""
    # Untried minutes come first, then the retry that has waited longest.
    due = """LEFT JOIN quotes q USING(asset,minute) LEFT JOIN price_retry r USING(asset,minute)
        WHERE q.price IS NULL AND (r.retry IS NULL OR r.retry<=unixepoch())
        ORDER BY r.retry IS NOT NULL, r.retry, minute DESC LIMIT ?"""
    inbox = [tuple(row) for row in db.execute(f"""SELECT asset,minute FROM (
        SELECT DISTINCT asset, timestamp/60 AS minute FROM inbox_status
        WHERE NOT network_only AND event IS NULL AND NOT ignored AND NOT stale) {due}""", (BATCH,))]
    # A linked inbox row does not matter here: the trade time is the event's own.
    # Month-only rows (YYYY-MM) have no trade time to look up.
    journal = [tuple(row) for row in db.execute(f"""SELECT asset,minute FROM (
        SELECT DISTINCT asset, unixepoch(instant)/60 AS minute FROM events
        WHERE NOT cancelled AND (kind IN ('Köp','Sälj') OR (kind IN ('Egen flytt','Avgift') AND fee_atoms>0)) AND length(stamp)>7
        AND asset IN ({",".join("?" * len(ASSETS))})
        AND unixepoch(instant) BETWEEN ? AND unixepoch()) {due}""", (*ASSETS, FIRST, BATCH))]
    jobs = inbox[:BATCH - min(RESERVED, len(journal))]
    return jobs + [job for job in journal if job not in jobs][:BATCH - len(jobs)]


def fill(db, jobs=None):
    if jobs is None:
        jobs = pending(db)
    for asset, minute in jobs:
        if RESETTING.is_set():
            return
        try:
            price, source = market(asset, minute)
        except FAILURES:
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO price_retry VALUES(?,?,unixepoch()+1800)",
                    (asset, minute),
                )
            continue
        with db:
            db.execute(
                "DELETE FROM price_retry WHERE asset=? AND minute=?", (asset, minute)
            )
            db.execute(
                "INSERT OR IGNORE INTO quotes(asset,minute,price,source) VALUES(?,?,?,?)",
                (asset, minute, str(price), source),
            )


def suggest(db, item):
    row = db.execute(
        "SELECT price,source FROM quotes WHERE asset=? AND minute=?",
        (item["asset"], item["timestamp"] // 60),
    ).fetchone()
    if not row:
        return None
    scale = Decimal(row[0]).scaleb(-ASSETS[item["asset"]])
    return dict(
        total=money(abs(item["atoms"] + item["fee"]) * scale),
        fee=(item["fee"] * scale).quantize(Decimal("0.0000000001")),
        source=row[1],
        price=row[0],
    )


def traded(row):
    """Units that the SEK amount refers to."""
    legacy = json.loads(row["legacy"]) if row["legacy"] else {}
    precision = legacy.get("precision") or {}
    scale = -ASSETS[row["asset"]]
    units = Decimal(precision["atoms"]) if "atoms" in precision else Decimal(row["atoms"]).scaleb(scale)
    if row["kind"] in ("Egen flytt", "Avgift"):
        return Decimal(row["fee_atoms"]).scaleb(scale)
    if legacy and row["kind"] == "Sälj":
        # One proceeds figure for sold units and fee, as in ledger.report.
        units += Decimal(precision["fee"]) if "fee" in precision else Decimal(row["fee_atoms"] or 0).scaleb(scale)
    return units


def comparisons(db, asset, year):
    """Booked SEK against the cached market price, by event id. Never fetches or writes."""
    found = {}
    cursor = db.execute("""SELECT e.id, e.asset, e.stamp, e.kind, e.atoms, e.fee_atoms, e.sek, e.legacy,
            q.price, q.source, q.fetched
        FROM events e LEFT JOIN quotes q ON q.asset=e.asset AND q.minute=unixepoch(e.instant)/60
        WHERE e.asset=? AND NOT e.cancelled AND (e.kind IN ('Köp','Sälj')
            OR (e.kind IN ('Egen flytt','Avgift') AND e.fee_atoms>0)) AND substr(e.stamp,1,4)=?""",
        (asset, str(year)))
    names = [column[0] for column in cursor.description]
    with localcontext() as ctx:
        ctx.prec = 48
        for values in cursor:
            row = dict(zip(names, values))
            if len(row["stamp"]) <= 7:
                found[row["id"]] = dict(status="month")
                continue
            try:
                price = valid(row["price"])
                total = traded(row) * price
                percent = (Decimal(row["sek"]) - total) * 100 / total
                if total <= 0 or not percent.is_finite():
                    raise ValueError()
            except (ValueError, TypeError, ArithmeticError):
                found[row["id"]] = dict(status="missing")
                continue
            found[row["id"]] = dict(status="ok", price=price, total=total, percent=percent,
                                    warning=abs(percent) >= 10, source=row["source"], fetched=row["fetched"])
    return found
