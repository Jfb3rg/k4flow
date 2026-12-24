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

from . import backups, discovery, prices, wallets, reconcile, wallet_history
from .ledger import ASSETS

TZ = ZoneInfo("Europe/Stockholm")
KINDS = {
    "opening": "Startsaldo",
    "in": "Inkommande",
    "out": "Utgående",
    "transfer": "Möjlig egen flytt",
    "unknown": "Oklar transaktion",
    "fee": "Avgift",
}
# Preserve the observed direction. Both ignored states are excluded from pending
# work, but a confirmed own transfer is distinct from a dismissed observation.
OWN_TRANSFER = 2
LOCK = threading.Lock()
WAKE = threading.Event()
INTERVAL = max(60, int(os.getenv("SYNC_SECONDS", "600")))


def schema(db):
    wallets.schema(db)
    wallet_history.schema(db)
    db.execute("""CREATE TABLE IF NOT EXISTS watches (
        asset TEXT PRIMARY KEY, addresses TEXT, success INTEGER, failed INTEGER DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS inbox (
        asset TEXT, txid TEXT, timestamp INTEGER, atoms INTEGER, fee INTEGER, kind TEXT,
        stale INTEGER DEFAULT 0, conflict INTEGER DEFAULT 0, event INTEGER UNIQUE, ignored INTEGER DEFAULT 0, PRIMARY KEY(asset,txid))""")

    # A zero net total can still conceal a transfer between two watched accounts.
    # The empty account marker is emitted only when no individual SOL balance moved.
    db.execute("""CREATE TEMP VIEW IF NOT EXISTS inbox_status AS
        SELECT i.rowid AS entry_id, i.*,
            (i.asset='SOL' AND i.kind='unknown' AND i.atoms=0 AND i.fee=0
             AND NOT i.stale AND NOT i.conflict AND i.event IS NULL AND NOT i.ignored
             AND i.txid!='' AND NOT EXISTS (
                 SELECT 1 FROM evidence e WHERE e.asset=i.asset AND e.txid=i.txid)
             AND EXISTS (SELECT 1 FROM wallet_moves m WHERE m.asset=i.asset
                 AND m.txid=i.txid AND m.account='' AND m.delta=0)
             AND NOT EXISTS (SELECT 1 FROM wallet_moves m WHERE m.asset=i.asset
                 AND m.txid=i.txid AND m.delta!=0)) AS network_only
        FROM inbox i""")


def addresses(asset, raw):
    values = set(raw.replace(",", " ").split())
    if len(values) > 40:
        raise ValueError("Ange högst 40 adresser.")
    normalized = set()
    for value in values:
        if asset == "BTC" and (
            value.startswith(("xpub", "ypub", "zpub")) or ":" in value
        ):
            if len(value.split(":")[-1]) < 100 and value.split(":")[-1].startswith(("xpub", "ypub", "zpub")):
                raise ValueError("Kontonyckeln är för kort. Klistra in hela den publika nyckeln i K4Flow.")
            normalized.add(discovery.normalize(value))
            continue
        normalized.add(value)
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
            raise ValueError(
                "Kontrollera adressformat och nätverk. Endast publika adresser stöds."
            ) from None
    return normalized


def configure(db, asset, raw, names=None):
    values = addresses(asset, raw)
    previous = db.execute(
        "SELECT addresses FROM watches WHERE asset=?", (asset,)
    ).fetchone()
    unchanged = previous and values == set(previous[0].split())
    if unchanged and names is None:
        return
    if not LOCK.acquire(False):
        raise ValueError("Synk pågår. Försök igen om en stund.")
    try:
        # A new ownership set changes net amounts. Require review of existing links.
        with db:
            if names is not None:
                if set(names) != values:
                    raise ValueError("Kontrollera kontolistan.")
                before = wallets.labels(db, asset)
                db.executemany("""INSERT INTO wallets(asset,spec,name) VALUES(?,?,?)
                                 ON CONFLICT(asset,spec) DO UPDATE SET name=excluded.name""",
                               [(asset, spec, name) for spec, name in names.items() if name])
                if unchanged:
                    # A split/merge can change whether addresses overlap across groups.
                    if any((before.get(a) == before.get(b)) != (names[a] == names[b])
                           for a in values for b in values) or set(before) != {s for s in names if names[s]}:
                        db.execute("UPDATE wallets SET atoms=NULL,observed=NULL WHERE asset=?", (asset,))
                    return
            db.execute("DELETE FROM wallet_moves WHERE asset=?", (asset,))
            for spec in set(wallets.labels(db, asset)) - values:
                db.execute("DELETE FROM wallets WHERE asset=? AND spec=?", (asset, spec))
            db.execute("UPDATE wallets SET atoms=NULL,observed=NULL WHERE asset=?", (asset,))
            db.execute(
                "INSERT OR REPLACE INTO watches(asset,addresses) VALUES (?,?)",
                (asset, " ".join(sorted(values))),
            )
            db.execute(
                """UPDATE inbox SET stale=1 WHERE asset=? AND NOT EXISTS
                       (SELECT 1 FROM evidence WHERE asset=inbox.asset AND txid=inbox.txid)""",
                (asset,),
            )
    finally:
        LOCK.release()


def sync(connect):
    from . import chains

    if not LOCK.acquire(False):
        return
    try:
        with closing(connect()) as db:
            for watch in db.execute(
                "SELECT * FROM watches WHERE addresses!=''"
            ).fetchall():
                if backups.RESETTING.is_set():
                    return
                asset = watch["asset"]
                try:
                    known = set()
                    if watch["success"]:
                        known = {
                            r[0]
                            for r in db.execute(
                                "SELECT txid FROM inbox WHERE asset=? AND NOT EXISTS (SELECT 1 FROM evidence WHERE asset=inbox.asset AND txid=inbox.txid)",
                                (asset,),
                            )
                        }
                    fetch = chains.btc if asset == "BTC" else chains.sol
                    explicit = set(watch["addresses"].split())
                    named = wallets.labels(db, asset)
                    members = {s: {s} for s in explicit}
                    stats = {}
                    if asset == "BTC":
                        specs = {v for v in explicit if ":" in v}
                        if specs:
                            base = os.getenv("BTC_API") or "https://mempool.space/api"
                            gap = int(os.getenv("BTC_GAP", "20"))
                            if named:
                                for spec in specs:
                                    members[spec] = discovery.discover({spec}, base, gap, stats)
                                explicit = set().union(*members.values())
                            else:
                                explicit = (explicit - specs) | discovery.discover(specs, base, gap)
                            known.clear()
                    changes, unchanged = {}, set()
                    track = asset == "SOL" or (bool(named) and named.keys() == members.keys())
                    if track:
                        if asset == "BTC":
                            # BTC already downloads the complete pages, including known txs.
                            known.clear()
                        else:
                            # Named wallets need full address history. For unnamed wallets
                            # recheck old ambiguous zero rows, not every known transaction.
                            if named.keys() == members.keys():
                                known.clear()
                            else:
                                known.difference_update(r[0] for r in db.execute(
                                    """SELECT txid FROM inbox WHERE asset='SOL'
                                       AND kind='unknown' AND atoms=0 AND fee=0"""))
                            known.update(r[0] for r in db.execute(
                                "SELECT DISTINCT txid FROM wallet_moves WHERE asset=? AND txid!=''", (asset,)))
                        options = {"unchanged": unchanged} if asset == "SOL" else {}
                        records = list(fetch(explicit, known, changes=changes, **options))
                    else:
                        records = list(fetch(explicit, known))
                    if backups.RESETTING.is_set():
                        return
                    with db:
                        arriving = set()
                        for item in records:
                            if backups.RESETTING.is_set():
                                db.rollback()
                                return
                            if not db.execute("SELECT 1 FROM inbox WHERE asset=? AND txid=?",
                                              (asset, item["txid"])).fetchone():
                                arriving.add(item["txid"])
                            if item["kind"] not in KINDS or item["fee"] < 0:
                                raise ValueError()
                            datetime.fromtimestamp(item["timestamp"], TZ)
                            # Keep independently imported evidence linked if the chain arrives later.
                            if item["kind"] in ("in", "out"):
                                matches = db.execute(
                                    """SELECT txid FROM inbox WHERE asset=? AND txid LIKE 'fil-%'
                                    AND atoms=? AND fee=? AND kind=? AND abs(timestamp-?)<=259200
                                    AND NOT EXISTS (SELECT 1 FROM inbox WHERE asset=? AND txid=?)""",
                                    (
                                        asset,
                                        item["atoms"],
                                        item["fee"],
                                        item["kind"],
                                        item["timestamp"],
                                        asset,
                                        item["txid"],
                                    ),
                                ).fetchall()
                                if (
                                    len(matches) == 1
                                    and sum(
                                        t["atoms"] == item["atoms"]
                                        and abs(t["timestamp"] - item["timestamp"])
                                        <= 259200
                                        for t in records
                                    )
                                    == 1
                                ):
                                    for table in ("evidence", "inbox", "receipts"):
                                        db.execute(
                                            f"UPDATE {table} SET txid=? WHERE asset=? AND txid=?",
                                            (item["txid"], asset, matches[0][0]),
                                        )
                                    db.execute(
                                        "UPDATE inbox SET timestamp=? WHERE asset=? AND txid=?",
                                        (item["timestamp"], asset, item["txid"]),
                                    )
                            db.execute(
                                "UPDATE inbox SET stale=0 WHERE asset=? AND txid=?",
                                (asset, item["txid"]),
                            )
                            db.execute(
                                """INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind)
                                VALUES (:asset,:txid,:timestamp,:atoms,:fee,:kind)
                                ON CONFLICT(asset,txid) DO UPDATE SET
                                timestamp=excluded.timestamp, atoms=excluded.atoms,
                                fee=excluded.fee, kind=excluded.kind,
                                ignored=0, conflict=(inbox.event IS NOT NULL)
                                WHERE inbox.atoms!=excluded.atoms OR inbox.fee!=excluded.fee
                                OR inbox.kind!=excluded.kind OR inbox.timestamp!=excluded.timestamp""",
                                dict(item, asset=asset),
                            )
                        if track:
                            wallet_history.store(db, asset, members, records, changes, known, unchanged)
                            db.execute("UPDATE wallets SET atoms=NULL,observed=NULL WHERE asset=?", (asset,))
                        else:
                            db.execute("DELETE FROM wallet_moves WHERE asset=?", (asset,))
                        if arriving:
                            reconcile.link_history(db, asset, arriving)
                        db.execute(
                            "UPDATE watches SET success=?,failed=0 WHERE asset=?",
                            (int(time.time()), asset),
                        )
                    if named and not backups.RESETTING.is_set():
                        try:
                            with db:
                                wallets.update(db, asset, members, stats)
                        except Exception:
                            if backups.RESETTING.is_set():
                                return
                            with db:
                                db.execute("UPDATE wallets SET atoms=NULL,observed=NULL WHERE asset=?", (asset,))
                except Exception:
                    if backups.RESETTING.is_set():
                        return
                    # Do not log request URLs, which may contain personal addresses.
                    with db:
                        db.execute(
                            "UPDATE watches SET failed=1 WHERE asset=?", (asset,)
                        )
    finally:
        LOCK.release()


def start(connect, path):
    from . import alerts

    def loop():
        while True:
            WAKE.clear()
            try:
                with backups.WORKER:
                    if not backups.RESETTING.is_set():
                        sync(connect)
                    with closing(connect()) as db:
                        if not backups.RESETTING.is_set():
                            alerts.notify(db)
                        if not backups.RESETTING.is_set() and os.getenv("MARKET_PRICES", "1") == "1":
                            prices.fill(db)
            except Exception:
                print("Synk kunde inte starta. Kontrollera datavolymen.", flush=True)
            WAKE.wait(INTERVAL)

    backups.start_timer(connect, path)
    threading.Thread(target=loop, name="chain-watch", daemon=True).start()


def unresolved(i):
    return bool(i["conflict"] or (i["stale"] and i["event"])
                or (not i["stale"] and not i["ignored"] and not i["event"]))


def view(db, asset):
    config = db.execute("SELECT * FROM watches WHERE asset=?", (asset,)).fetchone()
    items, network = [], []
    for row in db.execute(
        """SELECT i.*, e.sek AS booked_sek, e.source AS booked_source, e.kind AS booked_kind FROM inbox_status i
        LEFT JOIN events e ON i.event=e.id AND e.cancelled=0 WHERE i.asset=?
        ORDER BY i.stale,i.ignored,i.event IS NOT NULL,i.timestamp DESC,i.txid""",
        (asset,),
    ):
        if row["network_only"]:
            network.append(dict(txid=row["txid"], time=datetime.fromtimestamp(
                row["timestamp"], TZ).strftime("%Y-%m-%d %H:%M")))
            continue
        item = dict(row)
        for key in ("atoms", "fee"):
            item[key + "_units"] = Decimal(row[key]).scaleb(-ASSETS[asset])
        item["time"] = datetime.fromtimestamp(row["timestamp"], TZ).strftime(
            "%Y-%m-%d %H:%M"
        )
        item["label"] = KINDS[row["kind"]]
        item["proposal"] = prices.suggest(db, item)
        item["imported"] = db.execute(
            "SELECT * FROM evidence WHERE asset=? AND txid=?", (asset, item["txid"])
        ).fetchone()
        evidence = item["imported"]
        item["trade_day"] = datetime.fromtimestamp(
            evidence["timestamp"] if evidence else row["timestamp"], TZ
        ).date().isoformat()
        item["own"] = row["ignored"] == OWN_TRANSFER or item["booked_kind"] == "Egen flytt"
        if item["own"]:
            item["label"] = "Egen överföring"
            item["proposal"] = None
        elif row["kind"] in ("in", "out"):
            trade = "Köp" if row["kind"] == "in" else "Sälj"
            if evidence and evidence["source"] in ("MoonPay", "Ramp"):
                item["label"] = trade + " · " + evidence["source"]
            elif item["booked_kind"]:
                item["label"] = item["booked_kind"]
        items.append(item)
    first = (
        [
            discovery.first(v)
            for v in config["addresses"].split()
            if asset == "BTC" and (":" in v)
        ]
        if config
        else []
    )
    return dict(
        first=first,
        addresses=config["addresses"].split() if config else [],
        last=datetime.fromtimestamp(config["success"], TZ).strftime("%Y-%m-%d %H:%M")
        if config and config["success"]
        else None,
        failed=config and config["failed"],
        busy=LOCK.locked(),
        items=items, network=network,
        count=sum(unresolved(i) for i in items),
        interval=INTERVAL,
        custom=bool(os.getenv(asset + "_API" if asset == "BTC" else "SOL_RPC")),
    )
