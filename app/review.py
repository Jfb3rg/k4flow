"""Non-destructive checks on the selected year and unresolved inbox rows."""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Stockholm")


def checks(db, year, portfolio):
    issues = []
    for asset, totals in portfolio.items():
        seen = {}
        for row in totals["entries"]:
            key = (row["instant"], row["kind"], row["atoms"], row["fee_atoms"], Decimal(row["sek"]))
            if key in seen:
                issues.append((asset, f"Möjlig dubblett · journalpost {seen[key]} och {row['id']}", False))
            seen[key] = row["id"]
            if row["kind"] in ("Köp", "Startsaldo") and Decimal(row["sek"]) <= 0:
                issues.append((asset, f"Inköpsvärde saknas · journalpost {row['id']}", False))
            if "uppskattning" in row["source"]:
                issues.append((asset, f"Uppskattat belopp · journalpost {row['id']}", False))
        counts = defaultdict(int)
        for row in db.execute("""SELECT i.*, e.original, e.timestamp AS trade_time FROM inbox i
            LEFT JOIN evidence e ON e.asset=i.asset AND e.txid=i.txid
            WHERE i.asset=? AND (i.conflict OR (i.stale AND i.event IS NOT NULL)
            OR (NOT i.stale AND NOT i.ignored AND i.event IS NULL))""", (asset,)):
            if datetime.fromtimestamp(row["trade_time"] or row["timestamp"], TZ).year > year:
                continue
            if row["conflict"] or row["stale"]:
                counts["Kontrollera tidigare koppling"] += 1
            elif row["kind"] in ("in", "opening") and not row["original"]:
                counts["Inkommande utan inköpsvärde · kontrollera om det var ett köp"] += 1
            elif row["kind"] == "unknown":
                counts["Oklar transaktionstyp"] += 1
            elif row["kind"] in ("transfer", "fee"):
                counts["Granska flytt eller nätverksavgift"] += 1
            else:
                counts["Obekräftat underlag"] += 1
        issues.extend((asset, f"{label} · {count}", True) for label, count in counts.items())
        if db.execute("SELECT 1 FROM watches WHERE asset=? AND failed=1", (asset,)).fetchone():
            issues.append((asset, "Synkfel · historiken kan vara ofullständig", True))
    return issues
