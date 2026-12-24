"""Indicative month-end SEK values. Cache only public prices in memory."""
import calendar
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.request import urlopen

from .dashboard import TZ, enabled
from .ledger import ASSETS, money

CACHE = {}
LOCK = threading.Lock()
POOL = ThreadPoolExecutor(max_workers=5)


def fetch(url):
    try:
        with urlopen(url, timeout=5) as response:
            data = json.load(response, parse_float=Decimal)
        return data if isinstance(data, list) else []
    except (OSError, ValueError, ArithmeticError):
        return []


def positive(raw):
    try:
        value = Decimal(str(raw))
        if value.is_finite() and 0 < value < 10**12:
            return value
    except ArithmeticError:
        pass
    return None


def load(year):
    start = int(datetime(year, 1, 1, tzinfo=TZ).timestamp()-7200)*1000
    fx = POOL.submit(fetch, "https://api.riksbank.se/swea/v1/Observations/"
                     f"SEKEURPMI/{year}-01-01/{year}-12-31")
    candles = {(coin, offset): POOL.submit(fetch,
               f"https://api.binance.com/api/v3/klines?symbol={coin}EUR&interval=1M"
               f"&startTime={start}&limit=12&timeZone={offset}")
               for coin in ASSETS for offset in (1, 2)}
    rates = {}
    for row in fx.result():
        if isinstance(row, dict) and isinstance(row.get("date"), str):
            value = positive(row.get("value"))
            if value and value < 1000:
                rates[row["date"]] = value
    closes = {}
    for (coin, offset), task in candles.items():
        for row in task.result():
            if isinstance(row, list) and len(row) >= 7 and type(row[6]) is int:
                closes[coin, offset, row[6]] = positive(row[4])
    result = {}
    for month in range(1, 13):
        end = date(year, month, calendar.monthrange(year, month)[1])
        midnight = datetime.combine(end+timedelta(days=1), datetime.min.time(), TZ)
        if midnight > datetime.now(TZ):
            break
        offset = int(midnight.utcoffset().total_seconds()/3600)
        stamp = int(midnight.timestamp())*1000-1
        fxday = next((end-timedelta(days=i) for i in range(8)
                      if (end-timedelta(days=i)).isoformat() in rates), None)
        if fxday:
            for coin in ASSETS:
                price = closes.get((coin, offset, stamp))
                if price:
                    result[coin, month] = (price*rates[fxday.isoformat()], fxday)
    return result


def prices(year):
    if not enabled():
        return {}
    now = datetime.now(TZ)
    key = (now.year, now.month)
    with LOCK:
        valid, period, data = CACHE.get(year, (0, None, {}))
        if period == key and time.monotonic() < valid:
            return data
        data = load(year)
        expected = 2*(12 if year < now.year else now.month-1)
        CACHE[year] = (time.monotonic()+(3600 if len(data)==expected else 300), key, data)
        return data


def chart(charts, quotes):
    values = []
    balances = {c["key"]: c["bars"] for c in charts}
    for index, bar in enumerate(balances["BTC"]):
        total = Decimal(0)
        day = None
        for coin in ASSETS:
            qty = balances[coin][index]["value"]
            if not qty:
                continue
            if (coin, index+1) not in quotes:
                total = None
                break
            price, day = quotes[coin, index+1]
            total += qty*price
        value = money(total) if total is not None else None
        cost = bar.get("cost")
        values.append(dict(month=bar["month"], value=value, day=day, invested=bar.get("invested"), cost=cost,
                           unrealized=value-cost if value is not None and cost is not None else None))
    peak = max((x["value"] or 0 for x in values), default=0) or 1
    # One scale for all three series, so their heights can be compared.
    shared = max((x[k] or 0 for x in values for k in ("value", "invested", "cost")), default=0) or 1
    for row in values:
        row["height"] = float((row["value"] or 0)*100/peak)
        for key, name in (("value", "compare_height"), ("invested", "invested_height"), ("cost", "cost_height")):
            row[name] = float((row[key] or 0)*100/shared)
    return values
