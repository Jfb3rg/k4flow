"""Indicative Swedish capital tax, assuming no other capital items."""
from decimal import Decimal as D, localcontext

from .ledger import ASSETS, money

RATE = D("0.30")
DEDUCTIBLE = D("0.70")
LIMIT = D("100000")
EXCESS_RATE = D("0.21")
TOTAL = "BTC + SOL"


def estimate(gain, loss):
    """Both inputs are positive magnitudes. Round only amounts for presentation."""
    with localcontext() as ctx:
        ctx.prec = 48
        deductible = loss * DEDUCTIBLE
        base = gain - deductible
        tax = max(base, 0) * RATE
        deficit = max(-base, 0)
        reduction = min(deficit, LIMIT) * RATE + max(deficit - LIMIT, 0) * EXCESS_RATE
        values = dict(gain=gain, loss=loss, result=gain - loss, deductible=deductible,
                      base=base, tax=tax, reduction=reduction, after=gain - loss - tax + reduction)
        return {key: money(value) or D(0) for key, value in values.items()}


def overview(portfolio):
    with localcontext() as ctx:
        ctx.prec = 48
        result = {}
        for coin in ASSETS:
            row = portfolio.get(coin, {"gain": D(0), "loss": D(0)})
            result[coin] = estimate(row["gain"], row["loss"])
        result[TOTAL] = estimate(sum(row["gain"] for row in portfolio.values()),
                                 sum(row["loss"] for row in portfolio.values()))
        return result
