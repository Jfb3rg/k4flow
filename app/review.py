"""Non-destructive checks on the selected year and unresolved inbox rows."""
from collections import defaultdict
import json
from . import verification
from .overlap import prior
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Stockholm")


def checks(db, year, portfolio, *, marks=None):
    if marks is None:
        marks=verification.states(db)
    fees=verification.checked_fees(db,marks,"Flyttavgift")
    issues = []
    for asset, totals in portfolio.items():
        links=dict(db.execute("""SELECT event,txid FROM inbox
            WHERE asset=? AND event IS NOT NULL AND NOT stale AND NOT conflict""",(asset,)))
        seen = {}
        for row in totals["entries"]:
            key = (row["instant"], row["kind"], row["atoms"], row["fee_atoms"], Decimal(row["sek"]))
            ref=json.loads(row["legacy"]).get("txid") if row.get("legacy") else None
            txid=ref or links.get(row["id"])
            if candidates := prior(seen,key,txid,row["id"]):
                issues.append((asset, f"Möjlig dubblett · journalpost {candidates[0]} och {row['id']}", False))
            if row["kind"] in ("Köp", "Startsaldo") and Decimal(row["sek"]) <= 0:
                issues.append((asset, f"Inköpsvärde saknas · journalpost {row['id']}", False))
            state=marks.get(row["id"],{})
            if state.get("stale"):
                issues.append((asset, f"Ändrat underlag · journalpost {row['id']}",False))
            if "uppskattning" in row["source"] and not (
                row["id"] in fees if row["kind"]=="Egen flytt" else state.get("verified")
            ):
                issues.append((asset, f"Uppskattat belopp · journalpost {row['id']}", False))
        for note in db.execute("""SELECT e.stamp,n.tag,e.id FROM event_notes n JOIN events e ON e.id=n.event
                WHERE NOT e.cancelled AND e.asset=? AND substr(e.stamp,1,4)=?
                AND n.tag IN ('Gåva mottagen','Gåva skickad','Okänd')""",(asset,str(year))):
            if marks.get(note["id"],{}).get("verified"):
                continue
            issues.append((asset, f"{note['stamp']} · {note['tag']} · granska beräkningen",False))
        historical = [r for r in totals["entries"] if r.get("legacy")]
        if historical:
            from . import past
            pending=any(not r["reviewed"] for r in past.reviews(db,asset,year).values())
            if pending or any(r["kind"]!="Justering" and not marks.get(r["id"],{}).get("verified") for r in historical):
                issues.append((asset, "Krypto-K4 · kontrollera historikens datum, belopp" + (" och justeringar" if pending else ""), False))
        for code, ids in groups(db, asset, year).items():
            issues.append((asset, f"{LABELS[code]} · {len(ids)}", code))
        if db.execute("SELECT 1 FROM watches WHERE asset=? AND failed=1", (asset,)).fetchone():
            issues.append((asset, "Synkfel · historiken kan vara ofullständig", True))
    return issues


LABELS = {
    "link": "Kontrollera tidigare koppling",
    "missing": "Inkommande utan inköpsvärde · köp eller egen överföring?",
    "type": "Oklar transaktionstyp",
    "fee": "Granska flytt eller nätverksavgift",
    "pending": "Obekräftat underlag",
    "incomplete": "Ofullständiga importrader · alla år",
}


def groups(db, asset, year):
    result = defaultdict(set)
    for row in db.execute("""SELECT i.*, e.original, e.timestamp AS trade_time FROM inbox_status i
        LEFT JOIN evidence e ON e.asset=i.asset AND e.txid=i.txid
        WHERE i.asset=? AND NOT i.network_only AND (i.conflict OR (i.stale AND i.event IS NOT NULL)
        OR (NOT i.stale AND NOT i.ignored AND i.event IS NULL))""", (asset,)):
        if datetime.fromtimestamp(row["trade_time"] or row["timestamp"], TZ).year > year:
            continue
        if row["conflict"] or row["stale"]:
            code = "link"
        elif row["kind"] in ("in", "opening") and not row["original"]:
            code = "missing"
        elif row["kind"] == "unknown":
            code = "type"
        elif row["kind"] in ("transfer", "fee"):
            code = "fee"
        else:
            code = "pending"
        result[code].add(row["txid"])
    return result
