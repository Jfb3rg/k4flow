"""Read-only comparisons against the pooled journal, never a posting."""
from decimal import Decimal
import time

from .ledger import ASSETS


def watched(db, asset, groups, journal, interval):
    watch = db.execute("SELECT * FROM watches WHERE asset=?", (asset,)).fetchone()
    if not watch or not watch["addresses"]:
        return None
    if db.execute("SELECT 1 FROM sync_control WHERE asset=? AND paused",(asset,)).fetchone():
        return dict(error="Pausad bevakning. Återuppta alla plånböcker för att jämföra saldon.")
    if watch["failed"]:
        return dict(error="Synken misslyckades. Väntar på ny kontroll.")
    specs = set(watch["addresses"].split())
    observed = dict(db.execute("SELECT spec,observed FROM wallets WHERE asset=?", (asset,)))
    if specs != observed.keys():
        return dict(error="Namnge alla bevakade adresser och konton för automatisk saldoavstämning.")
    if not watch["success"] or not groups or any(g["balance"] is None for g in groups):
        return dict(error="Inväntar saldo för alla plånböcker. Kontrollera överlappande adresser om det dröjer.")
    if any(not t or t < watch["success"] or time.time() - t > 2 * interval for t in observed.values()):
        return dict(error="Inväntar färska saldon från nätverket.")
    total = sum(g["balance"] for g in groups)
    return dict(total=total, journal=journal, diff=total-journal)


def exodus(records):
    if not records or any(r["source"] != "Exodus" for r in records):
        raise ValueError("Välj en CSV-fil med hela historiken från Exodus.")
    results = {}
    for asset, digits in ASSETS.items():
        items = sorted((r for r in records if r["asset"] == asset), key=lambda r: r["timestamp"])
        if not items:
            continue
        seen = set()
        received = sent = fees = 0
        warning = None
        for row in items:
            key = row["txid"], row["kind"]
            if not row["txid"] or key in seen:
                warning = "Transaktions-ID saknas eller återkommer. Kontrollera att filen är komplett och utan dubbletter."
                break
            seen.add(key)
            if row["kind"] == "Köp":
                received += row["atoms"]
            elif row["kind"] == "Sälj":
                sent += row["atoms"]
            else:
                fees += row["atoms"]
            fees += row["fee"]
            if received < sent + fees:
                warning = "Saldot blev negativt. Välj hela historiken från första insättningen."
                break
        if warning:
            results[asset] = dict(error=warning)
        else:
            results[asset] = {k: Decimal(v).scaleb(-digits) for k, v in
                              dict(received=received, sent=sent, fees=fees,
                                   total=received-sent-fees).items()}
    return results


def exodus_history(db, asset, records):
    """Compare by network identity, including already reviewed or ignored rows."""
    counts = dict(booked=0, own=0, open=0, different=0, missing=0)
    known = {row["txid"]: row for row in db.execute("SELECT * FROM inbox WHERE asset=?", (asset,))}
    for row in records:
        if row["asset"] != asset:
            continue
        item = known.get(row["txid"])
        fee = row["atoms"] if row["kind"] == "Avgift" else row["fee"]
        net = {"Köp": row["atoms"], "Sälj": -row["atoms"] - fee, "Avgift": -fee}[row["kind"]]
        if not item:
            status = "missing"
        elif item["stale"] or item["conflict"] or item["atoms"] != net or item["fee"] != fee:
            status = "different"
        elif item["ignored"] == 2:
            status = "own"
        elif item["event"]:
            status = "booked"
        else:
            status = "open"
        counts[status] += 1
    return counts
