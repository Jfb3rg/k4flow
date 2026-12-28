"""Public FX observations, cached separately from immutable booked rates."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from http.client import HTTPException
import json
import threading
import time
from urllib.request import urlopen
from zoneinfo import ZoneInfo

CACHE = {}
LOCK = threading.Lock()
TZ = ZoneInfo("Europe/Stockholm")


def observations(currency, year):
    key = currency, year
    with LOCK:
        expires, data = CACHE.get(key, (0, {}))
        if time.monotonic() < expires:
            return data
        today = datetime.now(TZ).date()
        start = date(year, 1, 1) - timedelta(days=10)
        end = min(today, date(year, 12, 31) + timedelta(days=10))
        url = f"https://api.riksbank.se/swea/v1/Observations/SEK{currency}PMI/{start}/{end}"
        try:
            with urlopen(url, timeout=6) as response:
                rows = json.load(response, parse_float=Decimal)
            data = {}
            for row in rows:
                if row.get("value") is None:
                    continue
                stamp = date.fromisoformat(row["date"])
                rate = Decimal(str(row["value"]))
                if not rate.is_finite() or not 0 < rate < 1000:
                    raise ValueError()
                if start <= stamp <= end:
                    data[stamp] = rate
        except (OSError, HTTPException, ValueError, TypeError, KeyError, ArithmeticError, AttributeError):
            CACHE[key] = (time.monotonic() + 60, {})
            raise
        ttl = 60 if not data else 900 if end == today else 86400
        CACHE[key] = (time.monotonic() + ttl, data)
        return data


def quote(currency, day):
    if currency == "SEK":
        return Decimal(1), day
    if currency not in ("EUR", "USD", "NOK", "DKK"):
        raise ValueError("Välj SEK, USD, EUR, NOK eller DKK.")
    try:
        data = observations(currency, day.year)
        observed = max(d for d in data if day - timedelta(days=7) <= d <= day)
        expected = day - timedelta(days=max(0, day.weekday() - 4))
        # A later publication bounds a holiday gap. Its rate is never used.
        if observed != expected and not any(day < d <= day + timedelta(days=7) for d in data):
            raise ValueError()
        return data[observed], observed
    except (OSError, HTTPException, ValueError, TypeError, KeyError, ArithmeticError, AttributeError) as exc:
        raise ValueError("Kurs saknas. Försök igen eller ange det faktiska SEK-beloppet.") from exc
