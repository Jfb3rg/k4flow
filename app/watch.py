"""Public address monitoring. No chain observation writes to the ledger."""
import os
import threading
import time
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo
import base58
from embit.script import address_to_scriptpubkey

from .ledger import ASSETS

TZ = ZoneInfo("Europe/Stockholm")
KINDS = {"in": "Inkommande", "out": "Utgående", "transfer": "Möjlig egen flytt",
         "unknown": "Oklar transaktion", "fee": "Avgift"}
LOCK = threading.Lock()
WAKE = threading.Event()
INTERVAL = max(60, int(os.getenv("SYNC_SECONDS", "600")))


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS watches (
        asset TEXT PRIMARY KEY, addresses TEXT, success INTEGER, failed INTEGER DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS inbox (
        asset TEXT, txid TEXT, timestamp INTEGER, atoms INTEGER, fee INTEGER, kind TEXT,
        stale INTEGER DEFAULT 0, conflict INTEGER DEFAULT 0, event INTEGER UNIQUE, ignored INTEGER DEFAULT 0, PRIMARY KEY(asset,txid))""")


def addresses(asset, raw):
    values = set(raw.replace(',', ' ').split())
    if len(values) > 40:
        raise ValueError("Ange högst 40 adresser.")
    for value in values:
        try:
            if len(value) > 90:
                raise ValueError()
            if asset == "BTC":
                valid = value == address_to_scriptpubkey(value).address()
            else:
                valid = len(value) <= 44 and len(base58.b58decode(value)) == 32
            if not valid:
                raise ValueError()
        except Exception:
            raise ValueError("Kontrollera adressformat och nätverk. Endast publika adresser stöds.") from None
    return values


def configure(db, asset, raw):
    values = addresses(asset, raw)
    previous = db.execute("SELECT addresses FROM watches WHERE asset=?", (asset,)).fetchone()
    if previous and values == set(previous[0].split()):
        return
    if not LOCK.acquire(False):
        raise ValueError("Synk pågår. Försök igen om en stund.")
    try:
        # A new ownership set changes net amounts. Require review of existing links.
        with db:
            db.execute("INSERT OR REPLACE INTO watches(asset,addresses) VALUES (?,?)",
                       (asset, " ".join(sorted(values))))
            db.execute("UPDATE inbox SET stale=1 WHERE asset=?", (asset,))
    finally:
        LOCK.release()


def sync(connect):
    from . import chains
    if not LOCK.acquire(False):
        return
    try:
        with closing(connect()) as db:
            for watch in db.execute("SELECT * FROM watches WHERE addresses!=''").fetchall():
                asset = watch["asset"]
                try:
                    known = set()
                    if watch["success"]:
                        known = {r[0] for r in db.execute("SELECT txid FROM inbox WHERE asset=?", (asset,))}
                    fetch = chains.btc if asset == "BTC" else chains.sol
                    records = list(fetch(set(watch["addresses"].split()), known))
                    with db:
                        for item in records:
                            if item["kind"] not in KINDS or item["fee"] < 0:
                                raise ValueError()
                            datetime.fromtimestamp(item["timestamp"], TZ)
                            db.execute("UPDATE inbox SET stale=0 WHERE asset=? AND txid=?", (asset,item["txid"]))
                            db.execute("""INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind)
                                VALUES (:asset,:txid,:timestamp,:atoms,:fee,:kind)
                                ON CONFLICT(asset,txid) DO UPDATE SET
                                timestamp=excluded.timestamp, atoms=excluded.atoms,
                                fee=excluded.fee, kind=excluded.kind,
                                ignored=0, conflict=(inbox.event IS NOT NULL)
                                WHERE inbox.atoms!=excluded.atoms OR inbox.fee!=excluded.fee
                                OR inbox.kind!=excluded.kind OR inbox.timestamp!=excluded.timestamp""",
                                dict(item, asset=asset))
                        db.execute("UPDATE watches SET success=?,failed=0 WHERE asset=?",
                                   (int(time.time()),asset))
                except Exception:
                    # Do not log request URLs, which may contain personal addresses.
                    with db:
                        db.execute("UPDATE watches SET failed=1 WHERE asset=?", (asset,))
    finally:
        LOCK.release()


def start(connect):
    def loop():
        while True:
            WAKE.clear()
            try:
                sync(connect)
            except Exception:
                print("Synk kunde inte starta. Kontrollera datavolymen.", flush=True)
            WAKE.wait(INTERVAL)
    threading.Thread(target=loop, name="chain-watch", daemon=True).start()


def view(db, asset):
    config = db.execute("SELECT * FROM watches WHERE asset=?", (asset,)).fetchone()
    items = []
    for row in db.execute("""SELECT * FROM inbox WHERE asset=?
        ORDER BY stale,ignored,event IS NOT NULL,timestamp DESC,txid""", (asset,)):
        item = dict(row)
        for key in ("atoms","fee"):
            item[key+"_units"] = Decimal(row[key]).scaleb(-ASSETS[asset])
        item["time"] = datetime.fromtimestamp(row["timestamp"], TZ).strftime("%Y-%m-%d %H:%M")
        item["label"] = KINDS[row["kind"]]
        items.append(item)
    return dict(addresses=config["addresses"].split() if config else [],
                last=datetime.fromtimestamp(config["success"], TZ).strftime("%Y-%m-%d %H:%M")
                if config and config["success"] else None,
                failed=config and config["failed"], busy=LOCK.locked(), items=items,
                count=sum(i["conflict"] or (i["stale"] and bool(i["event"])) or
                          (not i["stale"] and not i["ignored"] and not i["event"]) for i in items),
                interval=INTERVAL, custom=bool(os.getenv(asset+"_API" if asset=="BTC" else "SOL_RPC")))
