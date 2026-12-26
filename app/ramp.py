"""Completed Ramp Network receipts in Swedish kronor."""

import re
from datetime import datetime
from decimal import Decimal

from . import archive, charges, edits, verification, years
from .imports import TZ

INVALID = "Välj Ramps slutkvitto med Transaction completed, Summary, avgift, kurs och mottaget antal BTC i samma bild."
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()


def receipt(text):
    text = "\n".join(" ".join(line.lower().split()) for line in text.splitlines())
    if (
        "you buy" in text
        and "processing fee" in text
        and "network fee" in text
        and "saving" in text
        and "next transaction" in text
        and "btc value" in text
    ) or ("buy bitcoin" in text and "quote refreshes" in text):
        raise ValueError(INVALID)
    if not re.search(r"\bramp (?:swaps|network)\b", text):
        return None
    if not re.search(r"^(?:buy|bought) .+ btc$", text, re.M):
        return None
    if re.search(r"^total .*(?:eur|usd|€|\$)", text, re.M):
        return None
    if not (
        "transaction completed" in text
        or "service provider ramp" in text
        or "in progress" in text
        or "on hold" in text
    ):
        return None
    if (
        text.count("transaction completed") != 1
        or "ramp swaps" not in text
        or re.search(
            r"\b(?:pending|in progress|cancell?ed|on hold|failed|refunded|rejected|declined|reverted|quote refreshes)\b",
            text,
        )
    ):
        raise ValueError(INVALID)

    def one(pattern):
        found = re.findall("^" + pattern + "$", text, re.M)
        if len(found) != 1:
            raise ValueError(INVALID)
        return found[0]

    def cash(pattern):
        return Decimal(
            one(pattern + r"([0-9]{1,9}(?: [0-9]{3}){0,2}[.,][0-9]{2}) (?:kr|sek)")
            .replace(" ", "")
            .replace(",", ".")
        )

    if (
        len(re.findall(r"^(?:fees|total|amount|bought|completed|rate) ", text, re.M))
        != 6
    ):
        raise ValueError(INVALID)
    units = one(r"bought ([0-9]{1,5}[.,][0-9]{1,8}) btc").replace(",", ".")
    total = cash("total ")
    rate = cash(r"rate 1 ?btc [≈=~] ?")
    # OCR often garbles the struck-through price. Prefer the longest valid final amount.
    fee = cash(r"fees (?:[^0-9\n]{0,12}promo (?:[^\n]{1,32}? )??)?")
    if (
        Decimal(units) <= 0
        or total != cash("for ")
        or not 0 <= fee < total
        or Decimal(units)
        != Decimal(one(r"amount ([0-9]{1,5}[.,][0-9]{1,8}) btc").replace(",", "."))
        or abs(Decimal(units) * rate + fee - total) > Decimal("0.02")
    ):
        raise ValueError(
            "Ramps antal, kurs, avgift och total stämmer inte ihop. Kontrollera slutkvittot."
        )
    day, month, year, hour, minute = one(
        r"completed (\d{1,2}) ([a-z]{3})\.? (\d{4}) (\d{1,2}):(\d{2})"
    )
    try:
        when = datetime(
            int(year), MONTHS.index(month) + 1, int(day), int(hour), int(minute)
        )
    except ValueError:
        raise ValueError(INVALID) from None
    return dict(
        ramp=True,
        asset="BTC",
        kind="Köp",
        units=units,
        stamp=when.isoformat(),
        value=str(total),
        fee=str(fee) if fee else "",
        currency="SEK",
    )


def match(db, row, key):
    when = datetime.fromisoformat(row["stamp"])
    atoms = int(Decimal(row["units"]) * 10**8)
    # Search a wider window than the automatic match to catch date-only imports.
    candidates = [
        r
        for r in db.execute(
            """SELECT * FROM events WHERE asset='BTC' AND kind='Köp' AND NOT cancelled
           AND atoms=?""",
            (atoms,),
        )
        if (len(r["stamp"]) == 7 and r["stamp"] == row["stamp"][:7])
        or (
            len(r["stamp"]) > 7
            and abs((datetime.fromisoformat(r["stamp"]).date() - when.date()).days) <= 1
        )
    ]
    linked = {i for i, docs in archive.linked(db).items() if key and key in docs}
    if not candidates and not linked:
        timestamp = when.replace(tzinfo=TZ).timestamp()
        if db.execute(
            """SELECT 1 FROM events WHERE asset='BTC' AND kind='Köp' AND NOT cancelled
            AND ((atoms=? AND abs(unixepoch(instant)-?)<=259200)
            OR (currency='SEK' AND CAST(original AS NUMERIC)=CAST(? AS NUMERIC)
                AND abs(unixepoch(instant)-?)<=3600))""",
            (
                atoms,
                timestamp,
                row["value"],
                timestamp,
            ),
        ).fetchone():
            raise ValueError(
                "Möjlig dubblett. Kontrollera antal och tid mot köpet i journalen."
            )
        return None
    if not row["fee"]:
        raise ValueError(
            "Köpet finns redan och kvittot visar noll i avgift. Koppla originalet direkt i journalen."
        )
    if len(candidates) != 1 or linked - {r["id"] for r in candidates}:
        raise ValueError(
            "Flera möjliga köp eller annan dokumentkoppling. Kontrollera journalen innan du fortsätter."
        )
    r = candidates[0]
    event = r["id"]
    if (
        len(r["stamp"]) < 16
        or abs((datetime.fromisoformat(r["stamp"]) - when).total_seconds()) > 3600
        or r["currency"] != "SEK"
        or Decimal(r["original"]) != Decimal(row["value"])
        or Decimal(r["sek"]) != Decimal(row["value"])
        or r["fee_atoms"]
        or r["legacy"]
        or "uppskattning" in r["source"]
        or db.execute(
            """SELECT 1 FROM inbox i LEFT JOIN evidence e USING(asset,txid)
                      WHERE i.event=? AND (i.kind!='in' OR i.atoms!=? OR i.fee>0
                      OR (e.source IS NOT NULL AND e.original!=''))""",
            (event, atoms),
        ).fetchone()
        or db.execute(
            "SELECT 1 FROM inbox WHERE event=? AND (conflict OR stale OR ignored)",
            (event,),
        ).fetchone()
        or db.execute("SELECT 1 FROM swaps WHERE purchase=?", (event,)).fetchone()
        or db.execute("SELECT 1 FROM revx_links WHERE event=?", (event,)).fetchone()
    ):
        raise ValueError(
            "Ett köp med samma BTC-antal finns redan. Kontrollera tid, belopp och källa i journalen."
        )
    if (
        charges.IMPORTED.search(r["source"])
        or db.execute("SELECT 1 FROM cash_charges WHERE event=?", (event,)).fetchone()
    ):
        raise ValueError(
            "Köpet har redan en avgift. Kontrollera den i journalen. Inget har lagts till."
        )
    if any(
        m["done"] or m["filed"]
        for y, m in years.states(db, datetime.now(TZ).year).items()
        if y >= int(r["stamp"][:4])
    ):
        raise ValueError(
            "Kontrollera klarmarkerade eller inlämnade år innan du redigerar köpet."
        )
    return dict(
        event=event, stamp=r["stamp"], snapshot=verification.states(db)[event]["key"]
    )


def apply(db, preview):
    row, key, target = preview["row"], preview["key"], preview["target"]
    if match(db, row, key) != target:
        raise ValueError(verification.STALE)
    event = target["event"]
    before = edits.states(db, "BTC")
    if key:
        if archive.info(db, key)["applied"]:
            raise ValueError("Kvittot har redan importerats.")
        archive.read(db, key)
        archive.manage(db, key, dict(action="link", event=str(event)))
        # Linking is not an import. Keep the receipt readable after undo.
    charges.save(
        db,
        event,
        dict(cash_charge=row["fee"], currency="SEK", charge_category="Handelsavgift"),
        "Köp",
        Decimal(row["value"]),
        before[event]["source"],
    )
    edits.save_log(db, "BTC", "edit", before, edits.states(db, "BTC"))
