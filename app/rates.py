from datetime import date, timedelta
from decimal import Decimal
import json
from urllib.request import urlopen


def quote(currency, day):
    if currency == "SEK":
        return Decimal(1), day
    if currency not in ("EUR", "USD"):
        raise ValueError("Välj SEK, USD eller EUR.")
    start = day - timedelta(days=10)
    url = f"https://api.riksbank.se/swea/v1/Observations/SEK{currency}PMI/{start}/{day}"
    try:
        with urlopen(url, timeout=6) as response:
            data = json.load(response, parse_float=Decimal)
        observed, rate = max((date.fromisoformat(x["date"]), Decimal(x["value"]))
                             for x in data if x.get("value") and start <= date.fromisoformat(x["date"]) <= day)
        if not rate.is_finite() or not 0 < rate < 1000:
            raise ValueError()
        expected = day - timedelta(days=max(0, day.weekday()-4))
        if observed != expected:
            raise ValueError()
        return rate, observed
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, AttributeError) as exc:
        raise ValueError("Kurs saknas. Försök igen eller ange det faktiska SEK-beloppet.") from exc
