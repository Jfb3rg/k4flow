"""Review saved evidence against the journal. Links never edit booked amounts."""
import json
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from .imports import digest
from .ledger import ASSETS
from .overlap import prior
from .reconcile import TZ, transfer_hints

WINDOW = 3 * 86400


def nearby(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["kind"], row["qty"]].append(row)
    index = {}
    for key, group in groups.items():
        group.sort(key=lambda r: r["timestamp"])
        index[key] = ([r["timestamp"] for r in group], group)

    def lookup(row):
        times, group = index.get((row["kind"], row["qty"]), ([], []))
        t = row["timestamp"]
        start, stop = bisect_left(times, t - WINDOW), bisect_right(times, t + WINDOW)
        return stop - start, group[start] if start < stop else None
    return lookup


def chain_id(row):
    ref = row["ref"] or (None if row.get("uncertain") else row["linked"])
    return ref if ref and not ref.startswith("fil-") else None


def duplicates(rows):
    previous = {}
    for row in sorted(rows, key=lambda r: r["timestamp"]):
        if not row["original"] or not row["qty"] or len(row["time"]) == 7:
            continue
        key = row["kind"], row["qty"], row["currency"], Decimal(row["original"])
        candidates=prior(previous,key,chain_id(row),row)
        if candidates:
            other=max(candidates,key=lambda r:r["timestamp"])
            if row["timestamp"] - other["timestamp"] <= WINDOW:
                yield other,row



def scan(db, asset):
    scale = -ASSETS[asset]
    trades = []
    for r in db.execute("""SELECT e.*,unixepoch(instant) AS timestamp,i.txid AS linked, (i.stale OR i.conflict) AS uncertain
            FROM events e LEFT JOIN inbox i ON i.event=e.id WHERE e.asset=?
            AND NOT cancelled AND e.kind IN ('Köp','Sälj','Mottaget') ORDER BY e.id""", (asset,)):
        if not r["atoms"]:
            continue
        ref = json.loads(r["legacy"]).get("txid") if r["legacy"] else None
        trades.append(dict(r, booking=r["kind"], time=r["stamp"], qty=r["atoms"], ref=ref,
                           units=Decimal(r["atoms"]).scaleb(scale),
                           kind="in" if r["kind"] in ("Köp","Mottaget") else "out"))
    items = []
    for r in db.execute("""SELECT i.*,e.source,e.original,e.currency,e.timestamp AS trade_time
            FROM inbox i LEFT JOIN evidence e USING(asset,txid)
            WHERE i.asset=? AND i.kind IN ('in','out') AND NOT i.stale
            ORDER BY i.timestamp DESC,i.txid""", (asset,)):
        qty = r["atoms"] if r["kind"] == "in" else -r["atoms"] - r["fee"]
        items.append(dict(r, imported=r if r["source"] else None, qty=qty,
                          units=Decimal(qty).scaleb(scale),
                          time=datetime.fromtimestamp(r["timestamp"], TZ).strftime("%Y-%m-%d %H:%M")))
    transfer_hints(items)
    journal, inbox = nearby(trades), nearby(items)
    ready, review = [], []
    for i in items:
        if i["event"] or i["ignored"] or i["conflict"]:
            continue
        count, e = journal(i)
        if i.get("other_time") or i.get("origin"):
            reason = "Möjlig egen flytt"
        elif not count:
            continue
        elif count > 1 or inbox(e)[0] != 1 or e["linked"]:
            reason = "Flera liknande händelser eller redan kopplad"
        elif e["ref"] and e["ref"] != i["txid"]:
            reason = "Transaktions-ID stämmer inte"
        elif i["fee"] != e["fee_atoms"]:
            reason = "Olika nätverksavgifter"
        elif len(e["stamp"]) == 7 or (i["trade_time"] is not None and
                abs(i["trade_time"] - e["timestamp"]) > WINDOW):
            reason = "Kontrollera datumet"
        elif i["original"] and (i["currency"] != e["currency"] or
                                 Decimal(i["original"]) != Decimal(e["original"])):
            reason = "Olika belopp eller valutor"
        elif not i["original"] and not e["ref"]:
            reason = "Samma antal men belopp och gemensamt transaktions-ID saknas"
        else:
            reason = "Samma transaktions-ID" if e["ref"] else "Samma belopp och valuta"
            key = digest([dict(e), {k:v for k,v in i.items() if k != "imported"}])
            ready.append((key, i, e, reason))
            continue
        review.append((i, reason))
    return dict(ready=ready, review=review, duplicates=list(duplicates(trades)))


def apply(db, asset, keys):
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    pairs = {key: (e["id"], asset, i["txid"]) for key, i, e, _ in scan(db, asset)["ready"]}
    if not keys:
        raise ValueError("Välj minst en koppling.")
    if len(set(keys)) != len(keys) or not set(keys).issubset(pairs):
        raise ValueError("Förslagen har ändrats. Inget sparades. Granska igen.")
    updated = db.executemany(
        "UPDATE inbox SET event=? WHERE asset=? AND txid=? AND event IS NULL",
        [pairs[k] for k in keys])
    if updated.rowcount != len(keys):
        raise ValueError("Kopplingen ändrades. Inget sparades. Granska igen.")
