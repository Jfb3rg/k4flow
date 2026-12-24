"""Personal review marks. A changed opening balance affects later years too."""

import json
from collections import defaultdict
from datetime import datetime
from .imports import digest, TZ
from . import declarations


RULES = "review-v1"


def states(db, current, capture=None):
    changes = defaultdict(list)
    sections = defaultdict(list)

    def collect(year, section, row, include=True):
        changes[year].append(row)
        if capture is not None and include:
            sections[year, section].append(row)

    informational = defaultdict(set)
    for row in db.execute(
        """SELECT id,asset,stamp,kind,instant,atoms,original,currency,rate,
                           observed,sek,verified,fee_atoms,fee_value,source,legacy
                           FROM events WHERE cancelled=0 ORDER BY id"""
    ):
        collect(int(row["stamp"][:4]), "Journal", tuple(row))
    for row in db.execute("""SELECT e.stamp,f.event,f.settlement FROM fx_checks f
        JOIN events e ON e.id=f.event WHERE NOT e.cancelled ORDER BY f.event"""):
        collect(int(row["stamp"][:4]), "Journal", tuple(row))
    for row in db.execute("""SELECT e.stamp,s.sale,s.purchase FROM swaps s
        JOIN events e ON e.id=s.sale ORDER BY s.sale"""):
        collect(int(row["stamp"][:4]), "Journal", tuple(row))
    for row in db.execute(
        """SELECT i.asset,i.txid,i.timestamp,i.atoms,i.fee,i.kind,
            i.stale,i.conflict,i.event,i.ignored,e.timestamp AS trade_time, e.original, e.currency, e.source, i.network_only
            FROM inbox_status i LEFT JOIN evidence e USING(asset,txid) ORDER BY i.asset,i.txid"""
    ):
        stamp = min(row["timestamp"], row["trade_time"] or row["timestamp"])
        year = datetime.fromtimestamp(stamp, TZ).year
        if row["network_only"]:
            informational[year].add(len(changes[year]))
        collect(year, "Inkorg", tuple(row)[:-1], not row["network_only"])
    for key, payload in db.execute("SELECT id,payload FROM incomplete WHERE done=0 ORDER BY id"):
        row = json.loads(payload)
        year = (
            int(row["month"][:4]) if row.get("month") else datetime.fromtimestamp(row["timestamp"], TZ).year
        )
        collect(year, "Ofullständiga importer", (key, payload))
    for row in db.execute(
        """SELECT e.stamp,c.* FROM cash_charges c JOIN events e ON e.id=c.event
                             WHERE NOT e.cancelled ORDER BY c.event"""
    ):
        collect(int(row["stamp"][:4]), "Avgifter", tuple(row))
    for row in db.execute(
        """SELECT e.stamp,n.event,n.tag FROM event_notes n JOIN events e ON e.id=n.event
                             WHERE NOT e.cancelled AND n.tag IN ('Gåva mottagen','Gåva skickad','Okänd') ORDER BY n.event"""
    ):
        collect(int(row["stamp"][:4]), "Klassificeringar", tuple(row))
    saved = {r["year"]: r for r in db.execute("SELECT * FROM year_marks")}
    result = {}
    fingerprint = previous = RULES
    for year in range(2009, current + 1):
        # Accept unchanged pre-0.14.2 marks that included informational events.
        old = changes[year]
        filtered = (
            [r for n, r in enumerate(old) if n not in informational[year]] if informational[year] else old
        )
        same = previous == fingerprint and filtered is old
        fingerprint = digest([fingerprint, year, filtered])
        previous = fingerprint if same else digest([previous, year, old])
        mark = saved.get(year)
        result[year] = dict(
            fingerprint=fingerprint,
            date=mark["marked"] if mark else None,
            done=bool(mark and mark["fingerprint"] in (fingerprint, previous)),
        )
    if capture is not None:
        for (y, label), rows in sections.items():
            capture[f"{y} · {label}"] = [len(rows), digest(rows)]
    declarations.annotate(db, result)
    return result


def update(db, year, form):
    db.execute("BEGIN IMMEDIATE")
    state = states(db, year)[year]
    if form.get("revision") is not None and form["revision"] != str(state["revision"]):
        raise ValueError("Årsstatusen har ändrats. Granska igen.")
    if form.get("action") == "mark":
        if form.get("snapshot") != state["fingerprint"]:
            raise ValueError("Underlaget har ändrats. Granska året igen innan du klarmarkerar.")
        db.execute(
            "INSERT OR REPLACE INTO year_marks VALUES(?,?,?)",
            (year, state["fingerprint"], datetime.now(TZ).strftime("%Y-%m-%d %H:%M")),
        )
    elif form.get("action") == "open":
        db.execute("DELETE FROM year_marks WHERE year=?", (year,))
    else:
        raise ValueError("Välj år och försök igen.")
    declarations.record(db, year, form["action"], state["fingerprint"])
