"""Optional opening import of a Krypto-K4 worksheet in its original order."""
import json
import secrets
from datetime import datetime, timezone

from . import overlap, reconcile
from .imports import TZ, worksheet_key
from .ledger import ASSETS, report


def plan(db, records):
    if not records or not all(r["source"] == "Krypto-K4" for r in records):
        return None
    try:
        return prepare(db, records)
    except ValueError as exc:
        return {"error": str(exc)}


def check_transfer(db,r):
    if r["kind"] != "Sälj":
        return
    month=r.get("month")
    stamp=int(datetime.strptime(month,"%Y-%m").replace(tzinfo=TZ).timestamp()) if month else r["timestamp"]
    precision=r.get("precision",{})
    units=overlap.comparison_units(r["asset"],r["atoms"],precision,"atoms")
    fee=overlap.comparison_units(r["asset"],r["fee"],precision,"fee")
    if any(overlap.movement(db,r["asset"],"Sälj",units,fee,stamp,r["txid"],month=month)):
        raise ValueError(f"{r['line']} kan redan vara registrerad som egen flytt. Kontrollera inkorgen först.")


def prepare(db, records):
    now = datetime.now(TZ)
    seen, previous, rows, duplicates, ids = {}, {}, {}, [], set()
    for r in records:
        asset = r["asset"]
        if asset not in rows:
            if db.execute("""SELECT 1 FROM events WHERE asset=? AND cancelled=0
                    UNION ALL SELECT 1 FROM incomplete WHERE asset=? AND done=0
                    UNION ALL SELECT 1 FROM receipts WHERE asset=? LIMIT 1""",
                    (asset, asset, asset)).fetchone():
                raise ValueError(f"{asset} har redan journalposter eller importunderlag. Kontrollera överlappning i inkorgen.")
            rows[asset] = []
        month = r.get("month")
        if month:
            # Sort before timed entries in this month. No invented timestamp is
            # displayed or used for price lookup or transaction matching.
            stamp = month
            order = datetime.strptime(month, "%Y-%m").replace(tzinfo=TZ)
        else:
            order = datetime.fromtimestamp(r["timestamp"], TZ)
            stamp = order.strftime("%Y-%m-%d %H:%M")
        instant = order.astimezone(timezone.utc).isoformat()
        if order > now or instant < previous.get(asset, ""):
            raise ValueError(f"{r['line']} ligger i framtiden eller i fel tidsordning.")
        previous[asset] = instant
        if r["kind"] in ("Köp", "Sälj", "Avgift") and not r["original"]:
            raise ValueError(f"{r['line']} saknar SEK-belopp.")
        if r["txid"]:
            key = asset, r["txid"]
            existing = db.execute("SELECT * FROM inbox WHERE asset=? AND txid=?", key).fetchone()
            shape = reconcile.movement(dict(kind="Mottaget" if r["kind"] == "Okänd" else r["kind"],
                                             atoms=r["atoms"], fee_atoms=r["fee"]))
            if key in ids or (existing and (existing["event"] or existing["conflict"]
                    or existing["stale"] or existing["ignored"]
                    or datetime.fromtimestamp(existing["timestamp"], TZ).date() != order.date()
                    or month or shape != (existing["kind"], existing["atoms"], existing["fee"]))):
                raise ValueError(f"{r['line']} har ett transaktions-ID som redan förekommer.")
            ids.add(key)
        check_transfer(db,r)
        fingerprint = worksheet_key(r)
        if fingerprint in seen:
            duplicates.append((seen[fingerprint], r["line"]))
        seen[fingerprint] = r["line"]
        kind = "Mottaget" if r["kind"] == "Okänd" else r["kind"]
        rows[asset].append(dict(asset=asset, instant=instant, stamp=stamp, kind=kind,
            atoms=r["atoms"], fee_atoms=r["fee"], sek=r["original"] or "0",
            source="Krypto-K4 · " + r["line"], legacy=json.dumps(r)))
    balances = {}
    for asset, entries in rows.items():
        balances[asset] = report(entries, now.year)["qty"]
        if balances[asset].scaleb(ASSETS[asset]) % 1:
            raise ValueError(f"Slutsaldot för {asset} har för många decimaler.")
    return dict(rows=rows, balances=balances, duplicates=duplicates)


def apply(plan, db, confirm):
    if not plan or plan.get("error"):
        raise ValueError("Samlad import är inte tillgänglig. Läs in filen igen.")
    if plan["duplicates"] and not confirm:
        raise ValueError("Bekräfta först att de identiska raderna ska räknas var för sig.")
    for entries in plan["rows"].values():
        for row in entries:
            check_transfer(db,json.loads(row["legacy"]))
    for entries in plan["rows"].values():
        for row in entries:
            db.execute("""INSERT INTO events
                (token,asset,stamp,kind,instant,atoms,original,currency,rate,observed,
                 sek,verified,fee_atoms,source,legacy)
                VALUES(:token,:asset,:stamp,:kind,:instant,:atoms,:sek,'SEK','1','',
                       :sek,0,:fee_atoms,:source,:legacy)""",
                dict(row, token=secrets.token_hex(24)))
        reconcile.link_history(db, entries[0]["asset"])
