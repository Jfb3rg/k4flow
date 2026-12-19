"""Chronological, pooled average cost for a single asset."""
import re
from decimal import Decimal as D, ROUND_HALF_UP, localcontext

ASSETS = {"BTC": 8, "SOL": 9}


def amount(raw, places):
    raw = raw.strip().replace(",", ".")
    if not re.fullmatch(r"[0-9]{1,12}([.][0-9]{1," + str(places) + "})?", raw) or D(raw) <= 0:
        raise ValueError(f"Ange ett positivt tal med högst {places} decimaler.")
    return D(raw)


def money(value):
    return value.quantize(D(".01"), rounding=ROUND_HALF_UP)


def report(rows, year):
    """Rows are ordered by instant, then insertion order. Never round unit cost."""
    zero = D(0)
    totals = dict.fromkeys(("opening", "bought", "sold", "price", "basis", "gain", "loss"), zero)
    qty = cost = zero
    entries = []
    with localcontext() as ctx:
        ctx.prec = 48
        for index, row in enumerate(rows):
            when = int(row["stamp"][:4])
            if when > year:
                break
            units, sek = D(row["atoms"]).scaleb(-ASSETS[row["asset"]]), D(row["sek"])
            kind = row["kind"]
            change = None
            if kind == "Startsaldo":
                if index:
                    raise ValueError("Startsaldot måste vara första posten och får bara anges en gång.")
                qty, cost = units, sek
                totals["opening"] = qty
            elif kind == "Köp":
                qty += units
                cost += sek
                if when == year:
                    totals["bought"] += units
            elif kind == "Sälj":
                if units > qty:
                    raise ValueError(f"Otillräckligt saldo vid försäljningen {row['stamp']}.")
                basis = cost if units == qty else cost * units / qty
                qty -= units
                cost -= basis
                change = sek - basis
                if when == year:
                    totals["sold"] += units
                    totals["price"] += sek
                    totals["basis"] += basis
                    totals["gain" if change >= 0 else "loss"] += abs(change)
            else:
                raise ValueError("Okänd händelse.")
            if when < year:
                totals["opening"] = qty
            else:
                entries.append(dict(row, change=change, units=units))
        return dict(totals, qty=qty, cost=cost, average=cost/qty if qty else zero,
                    result=totals["gain"]-totals["loss"], entries=entries[::-1])
