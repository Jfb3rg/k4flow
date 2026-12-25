"""User notes about former accounts. Never create ledger or network movements here."""

from datetime import datetime
import re
from .imports import digest
from .ledger import ASSETS
from .wallet_history import TZ

STALE = "Underlaget har ändrats. Ladda om sidan och kontrollera uppgifterna."


def schema(db):
    db.execute("CREATE TABLE IF NOT EXISTS fee_confirmations(snapshot TEXT PRIMARY KEY NOT NULL)")
    db.execute(
        """CREATE TABLE IF NOT EXISTS past_accounts(
        id INTEGER PRIMARY KEY,asset TEXT NOT NULL,name TEXT NOT NULL,
        emptied INTEGER, destination TEXT NOT NULL, UNIQUE(asset,name))"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS adjustment_reviews(
        event INTEGER PRIMARY KEY, snapshot TEXT NOT NULL, reviewed TEXT NOT NULL)"""
    )


def clean(name):
    if (
        not isinstance(name, str)
        or len(name) > 40
        or not name
        or not name.isprintable()
        or name.strip() != name
    ):
        raise ValueError("Ange ett namn med 1–40 synliga tecken.")
    return name


def validate(db):
    for (key,) in db.execute("SELECT snapshot FROM fee_confirmations"):
        if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{64}", key):
            raise ValueError("Ogiltig avgiftsbekräftelse.")
    seen = set()
    for asset, name, year, dest in db.execute("SELECT asset,name,emptied,destination FROM past_accounts"):
        key = asset, clean(name).casefold()
        if asset not in ASSETS or key in seen or (dest != "" and clean(dest).casefold() == key[1]):
            raise ValueError("Kontrollera tidigare konton.")
        if year is not None and (type(year) != int or not 2009 <= year <= datetime.now(TZ).year):
            raise ValueError("Kontrollera året då kontot tömdes.")
        seen.add(key)
    for event, snapshot, stamp in db.execute("SELECT * FROM adjustment_reviews"):
        if (
            event < 1
            or not isinstance(snapshot, str)
            or not re.fullmatch("[a-f0-9]{64}", snapshot)
            or not isinstance(stamp, str)
        ):
            raise ValueError("Ogiltig granskning.")
        datetime.strptime(stamp, "%Y-%m-%d %H:%M")


def accounts(db, asset):
    return [dict(r) for r in db.execute("SELECT * FROM past_accounts WHERE asset=? ORDER BY id", (asset,))]


def change(db, asset, form):
    rows = accounts(db, asset)
    if form.get("snapshot") != digest(rows):
        raise ValueError(STALE)
    target = form.get("target", "")
    if target and target not in {str(r["id"]) for r in rows}:
        raise ValueError(STALE)
    if form.get("action") == "past_remove":
        if not target or form.get("confirm") != "yes":
            raise ValueError("Bekräfta borttagningen av anteckningen.")
        db.execute("DELETE FROM past_accounts WHERE asset=? AND id=?", (asset, target))
        return "Anteckningen togs bort. Journal och bevakningar är oförändrade."
    name = clean(form.get("name", "").strip())
    dest = form.get("destination", "").strip()
    if dest and clean(dest).casefold() == name.casefold():
        raise ValueError("Ange en annan mottagande plånbok.")
    raw = form.get("emptied", "")
    if raw and raw not in {str(y) for y in range(2009, datetime.now(TZ).year + 1)}:
        raise ValueError("Välj året då kontot tömdes.")
    if any(r["name"].casefold() == name.casefold() and str(r["id"]) != target for r in rows):
        raise ValueError("Kontot finns redan. Välj Ändra.")
    values = (name, int(raw) if raw else None, dest, asset)
    if target:
        db.execute(
            "UPDATE past_accounts SET name=?,emptied=?,destination=? WHERE asset=? AND id=?",
            (*values, target),
        )
    else:
        db.execute("INSERT INTO past_accounts(name,emptied,destination,asset) VALUES(?,?,?,?)", values)
    return "Sparat utan adress eller synk. Journalen är oförändrad."


def reviews(db, asset, year):
    # Exclude volatile sync status and unrelated years. A changed journal or account
    # explanation invalidates approval without changing filed-year fingerprints.
    if not db.execute(
        "SELECT 1 FROM events WHERE asset=? AND NOT cancelled AND kind='Justering' AND substr(stamp,1,4)=? LIMIT 1",
        (asset, str(year)),
    ).fetchone():
        return {}
    events = [
        tuple(r)
        for r in db.execute(
            """SELECT e.id,e.kind,e.stamp,e.atoms,e.fee_atoms,e.legacy,e.source,e.sek,e.original,
        e.fee_value,e.currency,c.amount,c.category,c.currency
        FROM events e LEFT JOIN cash_charges c ON e.id=c.event WHERE e.asset=? AND NOT e.cancelled
        AND substr(e.stamp,1,4)<=? ORDER BY e.id""",
            (asset, str(year)),
        )
    ]
    ids = [r[0] for r in events if r[1] == "Justering" and r[2][:4] == str(year)]
    if not ids:
        return {}
    relevant = sorted(
        (r["name"], r["emptied"], r["destination"])
        for r in accounts(db, asset)
        if r["emptied"] and r["emptied"] <= year
    )
    fingerprint = digest([asset, year, events, relevant])
    saved = {
        r[0]: r[1]
        for r in db.execute("SELECT event,reviewed FROM adjustment_reviews WHERE snapshot=?", (fingerprint,))
    }
    return {i: dict(snapshot=fingerprint, reviewed=saved.get(i)) for i in ids}


def mark(db, year, form):
    asset = form.get("asset")
    if asset not in ASSETS:
        raise ValueError(STALE)
    state = reviews(db, asset, year)
    event = next((i for i in state if str(i) == form.get("event")), None)
    if (
        not event
        or state[event]["snapshot"] != form.get("snapshot")
        or (state[event]["reviewed"] or "") != form.get("previous")
    ):
        raise ValueError(STALE)
    if form["action"] == "reopen_adjustment":
        db.execute("DELETE FROM adjustment_reviews WHERE event=?", (event,))
        return "Justeringen kan granskas igen."
    if form.get("confirm") != "yes":
        raise ValueError("Bekräfta att du har granskat justeringen.")
    db.execute(
        "INSERT OR REPLACE INTO adjustment_reviews VALUES(?,?,?)",
        (event, state[event]["snapshot"], datetime.now(TZ).strftime("%Y-%m-%d %H:%M")),
    )
    return "Granskad som saldojustering. Ingen avgift har lagts till."


def comparison(data, analysis):
    adjusted = data["adjusted"]
    before = data["qty"] + adjusted
    if analysis.get("error"):
        return dict(before=before, error=analysis["error"])
    return dict(before=before, gap=before - analysis["total"], **analysis)
