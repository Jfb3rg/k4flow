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

from . import syncstate, backups, discovery, prices, wallets, reconcile, revx_links, wallet_history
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
    syncstate.schema(db)
    wallets.schema(db)
    wallet_history.schema(db)
    revx_links.schema(db)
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
    from .privacy import check
    check(raw, wallet=True)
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


def configure(db, asset, raw, names=None, replaced=None):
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
                paused = {key for key, r in syncstate.controls(db,asset).items() if r["paused"]}
                paused_names={names[s] for s in values if wallets.field(s) in paused and names[s]}
                if replaced and wallets.field(replaced) in paused:
                    paused_names.update(names[s] for s in values-set(before) if names[s])
                for s in values:
                    if names[s] in paused_names:
                        db.execute("INSERT OR REPLACE INTO sync_control VALUES(?,?,1,0)",(asset,wallets.field(s)))
                db.executemany("""INSERT INTO wallets(asset,spec,name) VALUES(?,?,?)
                                 ON CONFLICT(asset,spec) DO UPDATE SET name=excluded.name""",
                               [(asset, spec, name) for spec, name in names.items() if name])
                if unchanged:
                    # A split/merge can change whether addresses overlap across groups.
                    if any((before.get(a) == before.get(b)) != (names[a] == names[b])
                           for a in values for b in values) or set(before) != {s for s in names if names[s]}:
                        db.execute("UPDATE wallets SET atoms=NULL,observed=NULL WHERE asset=?", (asset,))
                    return
            retained = {wallets.field(s) for s in values}
            for old in syncstate.controls(db,asset):
                if old not in retained:
                    db.execute("DELETE FROM sync_control WHERE asset=? AND account=?",(asset,old))
            syncstate.clear(db,asset,retained)
            for spec in set(wallets.labels(db, asset)) - values:
                db.execute("DELETE FROM wallets WHERE asset=? AND spec=?", (asset, spec))
            paused_keys={k for k,r in syncstate.controls(db,asset).items() if r["paused"]}
            db.executemany("UPDATE wallets SET atoms=NULL,observed=NULL WHERE asset=? AND spec=?",
                           [(asset,s) for s in values if wallets.field(s) not in paused_keys])
            db.execute(
                "INSERT OR REPLACE INTO watches(asset,addresses) VALUES (?,?)",
                (asset, " ".join(sorted(values))),
            )
            db.execute(
                """UPDATE inbox SET stale=1 WHERE asset=? AND NOT EXISTS
                       (SELECT 1 FROM sync_sources s WHERE s.asset=inbox.asset AND s.txid=inbox.txid)
                       AND NOT EXISTS (SELECT 1 FROM evidence WHERE asset=inbox.asset AND txid=inbox.txid)""",
                (asset,),
            )
    finally:
        LOCK.release()


def sync(connect, live=False, manual=False):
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
                specs_all=set(watch["addresses"].split())
                job=syncstate.Job(db,asset,specs_all,manual)
                if not job.active:
                    continue
                context=syncstate.current.set(job)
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
                            job.phase="Söker använda BTC-adresser"
                            job.checkpoint=False
                            if named or live or job.partial:
                                for spec in sorted(specs):
                                    if spec not in job.active:
                                        members[spec]=job.previous(spec,gap)
                                    elif live:
                                        job.owned[spec]=set()
                                        members[spec]=discovery.discover({spec},base,gap,stats,owned=job.owned[spec])
                                    else:
                                        members[spec]=discovery.discover({spec},base,gap,stats)
                                explicit = set().union(*members.values())
                            else:
                                explicit = (explicit - specs) | discovery.discover(specs, base, gap)
                            known.clear()
                    job.checkpoint=True
                    job.phase="Hämtar historik"
                    options = {}
                    if job.partial or job.owned:
                        options["scope"]=set().union(*(members[s] for s in job.active))
                    if live:
                        known.difference_update(r[0] for r in db.execute(
                            "SELECT txid FROM inbox WHERE asset=? AND txid NOT IN (SELECT txid FROM sync_seen WHERE asset=?)",(asset,asset)))
                    ownership={s:job.owned.get(s,member) for s,member in members.items()}
                    if job.owned:
                        explicit=set().union(*ownership.values())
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
                        if asset=="SOL":
                            options["unchanged"]=unchanged
                            if live:
                                options["include_failed"]=True
                                known.difference_update(r[0] for r in db.execute(
                                    "SELECT txid FROM inbox WHERE asset='SOL' AND kind IN ('fee','unknown') AND txid NOT IN (SELECT txid FROM sync_seen WHERE asset='SOL')"))
                        records = list(fetch(explicit, known, changes=changes, **options))
                    else:
                        if live:
                            options["changes"]=changes
                        records = list(fetch(explicit, known, **options))
                    records=job.safe_records(records)
                    if live:
                        job.observe(chains,members,records)
                    job.checkpoint=False
                    job.check()
                    if backups.RESETTING.is_set():
                        return
                    with db:
                        db.execute("BEGIN IMMEDIATE")
                        job.check()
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
                            wallet_history.store(db, asset, ownership, records, changes, known or job.partial, unchanged)
                        elif not job.partial:
                            db.execute("DELETE FROM wallet_moves WHERE asset=?", (asset,))
                        db.executemany("UPDATE wallets SET atoms=NULL,observed=NULL WHERE asset=? AND spec=?",
                                       [(asset,s) for s in job.active])
                        if live:
                            job.publish(members,records,changes)
                        if arriving:
                            reconcile.link_history(db, asset, arriving)
                        if not manual:
                            db.execute("UPDATE watches SET failed=0 WHERE asset=?",(asset,))
                        if not job.partial:
                            db.execute("UPDATE watches SET success=?,failed=0 WHERE asset=?", (int(time.time()),asset))
                    if named and not backups.RESETTING.is_set():
                        try:
                            with db:
                                job.phase="Hämtar saldon"
                                wallets.update(db, asset, members, stats, job.active)
                        except syncstate.Stopped:
                            raise
                        except Exception:
                            if backups.RESETTING.is_set():
                                return
                            with db:
                                job.status(" ".join(getattr(job,"warnings",[]) + ["Historiken är hämtad men saldot kunde inte uppdateras."]))
                except syncstate.Stopped:
                    if backups.RESETTING.is_set():
                        return
                    with db:
                        job.status("Synk avbruten vid paus. Återuppta för att fortsätta.")
                except Exception as exc:
                    if backups.RESETTING.is_set():
                        return
                    # Do not log request URLs, which may contain personal addresses.
                    with db:
                        db.execute("UPDATE watches SET failed=1 WHERE asset=?", (asset,))
                        if isinstance(exc,chains.ChainError) and exc.status==429:
                            job.status("Noden begränsar antalet frågor. Nytt försök sker automatiskt.")
                        else:
                            job.status("Synk avbruten. Kontrollera noden och försök igen.")
                finally:
                    syncstate.current.reset(context)
                    syncstate.progress.pop(asset,None)
    finally:
        LOCK.release()


def start(connect, path):
    from . import alerts

    def loop():
        due = time.monotonic()
        while True:
            WAKE.clear()
            try:
                with backups.WORKER:
                    if not backups.RESETTING.is_set():
                        with closing(connect()) as db:
                            manual=bool(db.execute("SELECT 1 FROM sync_control WHERE queued=1").fetchone())
                        sync(connect,live=True,manual=manual)
                        if not manual:
                            due = time.monotonic() + INTERVAL
                    with closing(connect()) as db:
                        if not backups.RESETTING.is_set():
                            alerts.notify(db)
                        if not backups.RESETTING.is_set() and os.getenv("MARKET_PRICES", "1") == "1":
                            prices.fill(db)
            except Exception:
                print("Synk kunde inte starta. Kontrollera datavolymen.", flush=True)
                due = time.monotonic() + INTERVAL
            WAKE.wait(max(0,due-time.monotonic()))

    backups.start_timer(connect, path)
    threading.Thread(target=loop, name="chain-watch", daemon=True).start()


def unresolved(i):
    return bool(i["conflict"] or (i["stale"] and i["event"])
                or (not i["stale"] and not i["ignored"] and not i["event"]))


def view(db, asset):
    config = db.execute("SELECT * FROM watches WHERE asset=?", (asset,)).fetchone()
    items, network = [], []
    names = {wallets.field(spec): name for spec, name in wallets.labels(db, asset).items()}
    accounts = {}
    if names:
        for txid, account, delta in db.execute(
            "SELECT txid,account,delta FROM wallet_moves WHERE asset=? AND delta!=0", (asset,)
        ):
            accounts.setdefault(txid, []).append((names.get(account), delta))
    signals={r["txid"]:r for r in db.execute("SELECT * FROM sync_seen WHERE asset=? AND (failed OR missing)",(asset,))}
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
        signal=signals.get(row["txid"])
        moves = accounts.get(row["txid"], [])
        labels = {name for name, _ in moves}
        item["wallet_name"] = ""
        if (len(labels) == 1 and not row["stale"] and not row["conflict"]
                and sum(n for _, n in moves) == row["atoms"]):
            item["wallet_name"] = labels.pop() or ""
        item["lost"]=bool(signal and signal["missing"])
        item["unsuccessful"]=bool(signal and signal["failed"])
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
        busy=asset in syncstate.progress,
        sync=syncstate.view(db,asset),
        items=items, network=network,
        count=sum(unresolved(i) for i in items),
        interval=INTERVAL,
        custom=bool(os.getenv(asset + "_API" if asset == "BTC" else "SOL_RPC")),
    )
