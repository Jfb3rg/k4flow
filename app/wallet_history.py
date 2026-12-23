"""Rebuildable per-account net movements, independent of imported inbox evidence."""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from . import wallets
from .ledger import ASSETS

TZ = ZoneInfo("Europe/Stockholm")


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS wallet_moves(
        asset TEXT, txid TEXT, account TEXT, timestamp INTEGER, delta INTEGER,
        PRIMARY KEY(asset,txid,account))""")


def store(db, asset, members, records, changes, known, unchanged=()):
    # Same assignment as wallets.update: count a shared address once, even
    # when a single address is also covered by a named account key.
    owner = {}
    for spec in sorted(members):
        key = wallets.field(spec)
        for address in members[spec]:
            owner.setdefault(address, key)
    if not known:
        db.execute("DELETE FROM wallet_moves WHERE asset=?", (asset,))
    for row in records:
        txid = row["txid"]
        deltas = changes.get(txid)
        if deltas is None or not deltas.keys() <= owner.keys() or sum(deltas.values()) != row["atoms"]:
            db.execute("DELETE FROM wallet_moves WHERE asset=?", (asset,))
            return
        by_account = defaultdict(int)
        for address, delta in deltas.items():
            by_account[owner[address]] += delta
        db.execute("DELETE FROM wallet_moves WHERE asset=? AND txid=?", (asset, txid))
        db.executemany("INSERT INTO wallet_moves VALUES(?,?,?,?,?)",
                       [(asset, txid, key, row["timestamp"], n) for key,n in by_account.items()])
    # Finalized signatures with no native SOL change still cost an RPC call.
    db.executemany("INSERT OR REPLACE INTO wallet_moves VALUES(?, ?, '', 0, 0)",
                   [(asset, txid) for txid in unchanged])
    # Marker distinguishes an observed empty history from a pre-upgrade database.
    db.execute("INSERT OR REPLACE INTO wallet_moves VALUES(?, '', '', 0, 0)", (asset,))


def load(db, asset, year):
    accounts = {wallets.field(r["spec"]): r for r in db.execute(
        "SELECT * FROM wallets WHERE asset=?", (asset,))}
    names = {r["name"] for r in accounts.values()}
    totals, opening, closing = defaultdict(int), defaultdict(int), defaultdict(int)
    movements = defaultdict(int)
    daily = defaultdict(int)
    seen = False
    for key, stamp, delta, txid in db.execute(
            "SELECT account,timestamp,delta,txid FROM wallet_moves WHERE asset=?", (asset,)):
        if not txid:
            seen = True
            continue
        if not key:
            continue
        if key not in accounts:
            return None
        name = accounts[key]["name"]
        totals[key] += delta
        day = datetime.fromtimestamp(stamp, TZ).date()
        daily[day, key] += delta
        if day.year < year:
            opening[name] += delta
        if day.year <= year:
            closing[name] += delta
            movements[day.isoformat(), txid] += delta
    if not seen or any(totals[k] != r["atoms"] for k, r in accounts.items()):
        return None
    running = defaultdict(int)
    for (day, key), delta in sorted(daily.items()):
        running[key] += delta
        if running[key] < 0:
            return None
    scale = -ASSETS[asset]
    groups = [dict(name=name, opening=Decimal(opening[name]).scaleb(scale),
                   total=Decimal(closing[name]).scaleb(scale)) for name in sorted(names)]
    return groups, [(day, txid, Decimal(n).scaleb(scale)) for (day, txid), n in movements.items()]
