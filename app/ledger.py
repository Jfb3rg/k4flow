"""Chronological, pooled average cost for a single asset."""

import re
import json
from decimal import ROUND_HALF_UP, localcontext
from decimal import Decimal as D

ASSETS = {"BTC": 8, "SOL": 9}


def amount(raw, places):
    raw = raw.strip().replace(",", ".")
    if (
        not re.fullmatch(r"[0-9]{1,12}([.][0-9]{1," + str(places) + "})?", raw)
        or D(raw) <= 0
    ):
        raise ValueError(f"Ange ett positivt tal med högst {places} decimaler.")
    return D(raw)


def money(value):
    return value.quantize(D(".01"), rounding=ROUND_HALF_UP)


def report(rows, year, *, timeline=None):
    """Rows are ordered by instant, then insertion order. Never round unit cost."""
    zero = D(0)
    totals = dict.fromkeys(
        ("opening", "adjusted", "bought", "sold", "fees", "price", "basis", "gain", "loss"), zero
    )
    qty = cost = zero
    entries = []
    with localcontext() as ctx:
        ctx.prec = 48
        for index, row in enumerate(rows):
            when = int(row["stamp"][:4])
            if when > year:
                break
            legacy = json.loads(row["legacy"]) if dict(row).get("legacy") else {}
            precision = legacy.get("precision", {})
            units = D(precision["atoms"]) if "atoms" in precision else D(row["atoms"]).scaleb(-ASSETS[row["asset"]])
            sek = D(row["sek"])
            kind = row["kind"]
            change = None
            fee = D(dict(row).get("fee_atoms") or 0).scaleb(-ASSETS[row["asset"]])
            if "fee" in precision:
                fee = D(precision["fee"])
            fee_value = D(dict(row).get("fee_value") or 0)
            details = []
            if kind == "Startsaldo":
                if index:
                    raise ValueError(
                        "Startsaldot måste vara första posten och får bara anges en gång."
                    )
                qty, cost = units, sek
                totals["opening"] = qty
            elif legacy and kind == "Justering":
                if units > qty or units <= 0:
                    raise ValueError(f"Otillräckligt saldo vid {row['stamp']}.")
                cost -= cost if units == qty else cost * units / qty
                qty -= units
                if when == year:
                    totals["adjusted"] += units
            elif kind == "Köp" or (legacy and kind == "Mottaget"):
                qty += units
                cost += sek
                if when == year:
                    totals["bought"] += units
            elif kind not in ("Sälj", "Avgift", "Egen flytt"):
                raise ValueError("Okänd händelse.")
            if legacy and kind in ("Sälj", "Avgift"):
                # The original worksheet uses one proceeds figure for G + H.
                details.append((kind, units + fee, sek))
            elif kind == "Sälj":
                if fee_value > sek:
                    raise ValueError("Kontrollera avgiften och försäljningspriset.")
                details.append(("Sälj", units, sek - fee_value))
            if fee and not legacy:
                details.append(("Avgift", fee, fee_value))
            parts = []
            for label, volume, proceeds in details:
                if volume > qty:
                    raise ValueError(f"Otillräckligt saldo vid {row['stamp']}.")
                basis = cost if volume == qty else cost * volume / qty
                qty -= volume
                cost -= basis
                value = proceeds - basis
                change = (change or zero) + value
                parts.append(
                    dict(
                        label=label,
                        units=volume,
                        price=proceeds,
                        basis=basis,
                        result=value,
                    )
                )
                if when == year:
                    totals["sold" if label == "Sälj" else "fees"] += volume
                    if legacy and label == "Sälj":
                        totals["sold"] -= fee
                        totals["fees"] += fee
                    totals["price"] += proceeds
                    totals["basis"] += basis
                    totals["gain" if value >= 0 else "loss"] += abs(value)
            if timeline is not None:
                timeline.append((row, qty, fee, units))
            if when < year:
                totals["opening"] = qty
            else:
                entries.append(
                    dict(
                        row,
                        change=change,
                        units=units,
                        fee=fee,
                        parts=parts,
                        balance=qty,
                        remaining=cost,
                    )
                )
        return dict(
            totals,
            qty=qty,
            cost=cost,
            average=cost / qty if qty else zero,
            result=totals["gain"] - totals["loss"],
            entries=entries[::-1],
        )


def k4_groups(data):
    """Same separate proceeds and cost totals for Excel and the K4 PDF."""
    groups = []
    with localcontext() as ctx:
        ctx.prec = 48
        for group, sign in [("Vinst", 1), ("Förlust", -1), ("Noll", 0)]:
            parts = [p for row in data["entries"] for p in row["parts"]
                     if (p["result"] > 0) - (p["result"] < 0) == sign]
            if parts:
                qty, price, basis, result = [sum(p[field] for p in parts)
                                            for field in ("units", "price", "basis", "result")]
                groups.append((group, qty, money(price), money(basis),
                       max(money(result), 0), max(-money(result), 0)))
    return groups
