"""Personal checks are bound to a specific journal entry and its evidence."""

import re
import sqlite3
from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from . import archive
from .imports import TZ, digest

RECEIPTS = ("Kostnadsfri insättning", "Aktiveringsbelopp")
STALE = "Underlaget har ändrats. Läs igenom posten igen."


def zero(raw):
    return not raw.strip() or bool(re.fullmatch(r"0(?:[.,]0{1,2})?", raw.strip()))


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS fee_reviews(
        event INTEGER, slot TEXT, snapshot TEXT NOT NULL, PRIMARY KEY(event,slot))""")
    db.execute("""CREATE TABLE IF NOT EXISTS event_checks(
        event INTEGER PRIMARY KEY, snapshot TEXT NOT NULL, purpose TEXT NOT NULL,
        reviewed TEXT NOT NULL)""")


def validate(db):
    saved = {k for (k,) in db.execute("SELECT snapshot FROM fee_confirmations")}
    for event, slot, key in db.execute("SELECT * FROM fee_reviews"):
        if (
            type(event) != int
            or event < 1
            or slot not in ("cash", "coin")
            or key not in saved
        ):
            raise ValueError("Kontrollera avgiftsgranskningarna.")
    for event, key, purpose, stamp in db.execute("SELECT * FROM event_checks"):
        if (
            type(event) != int
            or event < 1
            or not isinstance(key, str)
            or not re.fullmatch("[a-f0-9]{64}", key)
            or purpose not in ("", *RECEIPTS)
            or not isinstance(stamp, str)
            or datetime.fromisoformat(stamp).isoformat() != stamp
        ):
            raise ValueError("Kontrollera journalens verifieringar.")


def states(db):
    evidence = defaultdict(list)
    for sql in (
        "SELECT event,wallet,tag,note FROM event_notes",
        "SELECT event,amount,currency,category FROM cash_charges",
        "SELECT event,settlement FROM fx_checks",
        "SELECT event,uid,fingerprint,choice,wallet,event_hash FROM revx_links WHERE event IS NOT NULL ORDER BY uid",
        """SELECT i.event,i.txid,i.timestamp,i.kind,i.atoms,i.fee,i.stale,i.conflict,
        i.ignored,e.timestamp,e.original,e.currency,e.source FROM inbox i
        LEFT JOIN evidence e USING(asset,txid) WHERE i.event IS NOT NULL ORDER BY i.asset,i.txid""",
    ):
        for event, *values in db.execute(sql):
            evidence[event].append(values)
    for sale, buy in db.execute("SELECT sale,purchase FROM swaps ORDER BY sale"):
        evidence[sale].append(["sale", buy])
        evidence[buy].append(["buy", sale])
    conflicts = {
        event
        for (event,) in db.execute(
            "SELECT event FROM inbox WHERE event IS NOT NULL AND (stale OR conflict)"
        )
    }
    docs = archive.linked(db)
    saved = {r["event"]: r for r in db.execute("SELECT * FROM event_checks")}
    result = {}
    for row in db.execute("SELECT * FROM events WHERE NOT cancelled"):
        event = row["id"]
        key = digest([dict(row), evidence[event], sorted(docs.get(event, ()))])
        old = saved.get(event)
        ok = bool(old and old["snapshot"] == key)
        result[event] = {
            "key": key,
            "verified": ok,
            "stale": bool(old and not ok),
            "purpose": old["purpose"] if ok else "",
            "date": old["reviewed"][:10] if ok else "",
            "conflict": event in conflicts,
            "free": row["kind"] == "Mottaget" and not Decimal(row["sek"]),
            "kind": row["kind"],
            "year": int(row["stamp"][:4]),
            "asset": row["asset"],
        }
    return result


def check_documents(db, event):
    try:
        for key in archive.linked(db).get(event, ()):
            archive.read(db, key)
    except (ValueError, OSError, sqlite3.Error):
        raise ValueError(archive.ERROR) from None


def apply(db, event, form):
    state = states(db).get(event)
    if (
        not state
        or state["key"] != form.get("snapshot")
        or state["kind"] == "Justering"
    ):
        raise ValueError(STALE)
    if form.get("action") == "undo":
        db.execute("DELETE FROM event_checks WHERE event=?", (event,))
        return "Verifieringen togs bort."
    if form.get("action") != "verify" or form.get("checked") != "yes":
        raise ValueError("Bekräfta att du har granskat posten.")
    if state["conflict"]:
        raise ValueError(
            "Kontrollera kopplingen i inkorgen innan du verifierar posten."
        )
    check_documents(db, event)
    purpose = form.get("purpose", "")
    if (state["free"] and purpose not in RECEIPTS) or (not state["free"] and purpose):
        raise ValueError("Välj vad den kostnadsfria insättningen avser.")
    db.execute(
        "INSERT OR REPLACE INTO event_checks VALUES(?,?,?,?)",
        (event, state["key"], purpose, datetime.now(TZ).isoformat()),
    )
    return "Posten är verifierad. Saldot och K4-beloppen är oförändrade."


def fee_key(state, category, currency):
    return digest(["fee-v2", state["key"], category, currency])


def record_fee(db, line, undo=False):
    key = line["snapshot"]
    event = line["event"]
    slot = "coin" if line["currency"] == line["asset"] else "cash"
    old = db.execute(
        "SELECT snapshot FROM fee_reviews WHERE event=? AND slot=?", (event, slot)
    ).fetchone()
    if old:
        db.execute("DELETE FROM fee_confirmations WHERE snapshot=?", (old[0],))
    if undo:
        db.execute("DELETE FROM fee_confirmations WHERE snapshot=?", (key,))
        db.execute("DELETE FROM fee_reviews WHERE event=? AND slot=?", (event, slot))
    else:
        db.execute("INSERT OR IGNORE INTO fee_confirmations VALUES(?)", (key,))
        db.execute(
            "INSERT OR REPLACE INTO fee_reviews VALUES(?,?,?)", (event, slot, key)
        )


def checked_fees(db, checks, category):
    saved = {key for (key,) in db.execute("SELECT snapshot FROM fee_confirmations")}
    return {
        i
        for i, state in checks.items()
        if fee_key(state, category, state["asset"]) in saved
    }
