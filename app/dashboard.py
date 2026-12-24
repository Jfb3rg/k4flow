"""Read-only portfolio views. Spot prices never enter the journal."""
import json
import os
import threading
import time
from datetime import datetime
from decimal import Decimal
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from .ledger import ASSETS, money, report

TZ = ZoneInfo("Europe/Stockholm")
IDS = {"BTC": "bitcoin", "SOL": "solana"}
URL = ("https://api.coingecko.com/api/v3/simple/price?"
       "ids=bitcoin,solana&vs_currencies=sek&include_last_updated_at=true")
LOCK = threading.Lock()
CACHE = {}
MONTHS = "Jan Feb Mar Apr Maj Jun Jul Aug Sep Okt Nov Dec".split()


def enabled():
    return os.getenv("MARKET_PRICES", "1") == "1"


def spot():
    if not enabled():
        return {}
    with LOCK:
        now = int(time.time())
        if now >= CACHE.get("next", 0):
            try:
                with urlopen(URL, timeout=5) as response:
                    data = json.load(response, parse_float=Decimal)
                prices = {}
                for asset, coin in IDS.items():
                    row = data[coin]
                    value, stamp = row["sek"], row["last_updated_at"]
                    if type(value) not in (int, Decimal) or type(stamp) is not int:
                        raise ValueError()
                    if not 0 < value < 10**12 or not now-900 <= stamp <= now+60:
                        raise ValueError()
                    prices[asset] = (Decimal(value), stamp)
                CACHE.update(prices=prices, next=now+300)
            except (OSError, ValueError, TypeError, KeyError, ArithmeticError):
                CACHE["next"] = now+60
        now = int(time.time())
        return {k: v for k, v in CACHE.get("prices", {}).items() if now-900 < v[1] <= now+60}


def valuation(portfolio, prices):
    values = {}
    total = Decimal(0)
    cost = sum(d["cost"] for d in portfolio.values())
    for coin, data in portfolio.items():
        qty = data["qty"]
        price, stamp = prices.get(coin, (None, None))
        value = qty * price if price is not None else (None if qty else Decimal(0))
        values[coin] = dict(qty=qty, price=price, value=value,
                            time=datetime.fromtimestamp(stamp, TZ).strftime("%H:%M") if stamp else None,
                            change=value-data["cost"] if value is not None else None)
        if value is None:
            total = None
        elif total is not None:
            total += value
    for row in values.values():
        row["share"] = row["value"]*100/total if total else None
    ttl = min((stamp + 900 - time.time() for _, stamp in prices.values()), default=300)
    return dict(coins=values, total=total, cost=cost,
                percent=(total-cost)*100/cost if total is not None and cost else None,
                ttl=max(1, int(ttl)),
                change=total-cost if total is not None else None)


def series(history, portfolio, year, months):
    # Carry balances across quiet months. Monthly results reset each month.
    start = {c: report(history[c], year-1) for c in ASSETS}
    balances = {c: d["qty"] for c, d in start.items()}
    costs = {c: d["cost"] for c, d in start.items()}
    events = [[] for _ in range(12)]
    for coin, data in portfolio.items():
        for row in reversed(data["entries"]):
            events[int(row["stamp"][5:7])-1].append((coin, row))
    # Gross purchases never shrink on sales, unlike the remaining cost.
    purchases = [(row["stamp"][:7], Decimal(row["sek"]))
                 for c in ASSETS for row in history[c] if row["kind"] == "Köp"]
    points = []
    for month, (label, rows) in enumerate(zip(MONTHS[:months], events), 1):
        result = Decimal(0)
        invested = sum((sek for period, sek in purchases if period <= f"{year}-{month:02}"), Decimal(0))
        for coin, row in rows:
            balances[coin] = row["balance"]
            costs[coin] = row["remaining"]
            result += row["change"] or 0
        points.append(dict(month=label, cost=money(sum(costs.values())),
                           result=money(result), invested=money(invested), **balances))
    charts = []
    for key, title, unit in (("cost", "Omkostnad", "kr"), ("result", "Resultat", "kr"),
                             ("BTC", "BTC", "BTC"), ("SOL", "SOL", "SOL")):
        high = max(max(p[key] for p in points), 0)
        low = min(min(p[key] for p in points), 0)
        span = high-low or 1
        bars = [dict(p, value=p[key], height=float(abs(p[key])*100/span),
                     bottom=float((min(p[key], 0)-low)*100/span)) for p in points]
        charts.append(dict(key=key, title=title, unit=unit, bars=bars,
                           zero=float(-low*100/span), high=high, low=low))
    return charts
