"""Historical suggestions only. Do not send wallet, quantity or transaction IDs."""

import json
from datetime import datetime, timezone
from decimal import Decimal
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from .backups import RESETTING
from .ledger import ASSETS, money
from .rates import quote


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS price_retry (
        asset TEXT, minute INTEGER, retry INTEGER, PRIMARY KEY(asset,minute))""")
    db.execute("""CREATE TABLE IF NOT EXISTS quotes (
        asset TEXT, minute INTEGER, price TEXT, source TEXT,
        fetched INTEGER DEFAULT (unixepoch()), PRIMARY KEY(asset,minute))""")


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
            row = json.load(response)[0]
        if row[0] != start or not start <= row[6] < minute * 60000:
            raise ValueError()
        eur = Decimal(row[4])
        fx, day = quote("EUR", local_day)
        if not eur.is_finite() or eur <= 0:
            raise ValueError()
        return (
            eur * fx,
            f"Binance · {utc:%Y-%m-%d %H:%M} UTC · {eur} EUR × Riksbanken {day} ({fx})",
        )
    except (OSError, ValueError, TypeError, KeyError, IndexError, ArithmeticError):
        coin = {"BTC": "bitcoin", "SOL": "solana"}[asset]
        url = f"https://api.coingecko.com/api/v3/coins/{coin}/history?date={utc:%d-%m-%Y}&localization=false"
        with urlopen(url, timeout=5) as response:
            data = json.load(response, parse_float=Decimal)
        price = Decimal(data["market_data"]["current_price"]["sek"])
        if not price.is_finite() or price <= 0:
            raise ValueError()
        return price, f"CoinGecko · dagsvärde {utc.date()} UTC"


def fill(db):
    jobs = db.execute("""SELECT DISTINCT i.asset, i.timestamp/60 AS minute FROM inbox_status i
        LEFT JOIN quotes q ON q.asset=i.asset AND q.minute=i.timestamp/60
        LEFT JOIN price_retry r ON r.asset=i.asset AND r.minute=i.timestamp/60
        WHERE NOT i.network_only AND (r.retry IS NULL OR r.retry<=unixepoch()) AND q.price IS NULL AND i.event IS NULL AND NOT i.ignored AND NOT i.stale
        ORDER BY r.retry IS NOT NULL, minute DESC LIMIT 50""").fetchall()
    for asset, minute in jobs:
        if RESETTING.is_set():
            return
        try:
            price, source = market(asset, minute)
        except (OSError, ValueError, TypeError, KeyError, ArithmeticError):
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
