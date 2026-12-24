"""Per-wallet controls and temporary checkpoints for the background worker."""

from contextvars import ContextVar
from datetime import datetime
import hashlib
import json
import os
import time
from zoneinfo import ZoneInfo
from . import wallets, backups

current = ContextVar("sync_job", default=None)
progress = {}
TEMP = ("sync_sources", "sync_cache", "sync_pending", "sync_seen", "sync_accounts", "sync_status")


def schema(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS sync_sources(
        asset TEXT, txid TEXT, account TEXT, PRIMARY KEY(asset,txid,account))"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS sync_control(
        asset TEXT, account TEXT, paused INTEGER DEFAULT 0, queued INTEGER DEFAULT 0,
        PRIMARY KEY(asset,account))"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS sync_cache(
        asset TEXT, key TEXT, saved INTEGER, payload TEXT, PRIMARY KEY(asset,key))"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS sync_pending(
        asset TEXT, account TEXT, txid TEXT, PRIMARY KEY(asset,account,txid))"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS sync_seen(
        asset TEXT, txid TEXT, stamp INTEGER, failed INTEGER, missing INTEGER,
        PRIMARY KEY(asset,txid))"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS sync_accounts(
        asset TEXT, account TEXT, members TEXT, stamp INTEGER, used INTEGER,
        PRIMARY KEY(asset,account))"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS sync_status(
        asset TEXT PRIMARY KEY, message TEXT)"""
    )


def clear(db, asset, retained):
    # Keep only movements whose sources all belong to retained paused accounts.
    db.execute(
        """DELETE FROM sync_sources WHERE asset=? AND txid IN (
        SELECT s.txid FROM sync_sources s LEFT JOIN sync_control c USING(asset,account)
        WHERE s.asset=? AND coalesce(c.paused,0)=0)""",
        (asset, asset),
    )
    for table in (*TEMP, "wallet_moves"):
        if table == "sync_sources":
            continue
        if table in ("wallet_moves", "sync_seen"):
            db.execute(
                f"""DELETE FROM {table} WHERE asset=? AND txid NOT IN
                (SELECT txid FROM sync_sources WHERE asset=?)""",
                (asset, asset),
            )
            continue
        if table == "sync_accounts":
            for (key,) in db.execute("SELECT account FROM sync_accounts WHERE asset=?", (asset,)).fetchall():
                if key not in retained:
                    db.execute("DELETE FROM sync_accounts WHERE asset=? AND account=?", (asset, key))
            continue
        db.execute(f"DELETE FROM {table} WHERE asset=?", (asset,))


def controls(db, asset):
    return {r["account"]: r for r in db.execute("SELECT * FROM sync_control WHERE asset=?", (asset,))}


def change(db, asset, data, action, target):
    group = next((name for spec, name in data.items() if wallets.field(spec) == target), None)
    if group is None or action not in ("pause", "resume", "sync"):
        raise ValueError("Välj en plånbok.")
    keys = [wallets.field(s) for s, n in data.items() if n == group]
    with db:
        db.execute("BEGIN IMMEDIATE")
        state = controls(db, asset)
        if action == "sync" and any(k in state and state[k]["paused"] for k in keys):
            raise ValueError("Återuppta plånboken först.")
        db.executemany(
            "INSERT OR REPLACE INTO sync_control VALUES(?,?,?,?)",
            [(asset, k, int(action == "pause"), int(action != "pause")) for k in keys],
        )
        if action == "pause":
            db.executemany("DELETE FROM sync_pending WHERE asset=? AND account=?", [(asset, k) for k in keys])
    return "Pausad. Tidigare uppgifter finns kvar." if action == "pause" else "Synk köad för plånboken."


def view(db, asset):
    state = controls(db, asset)
    accounts = {}
    for key, row in state.items():
        accounts[key] = dict(paused=bool(row["paused"]), queued=bool(row["queued"]))
    for r in db.execute("SELECT * FROM sync_accounts WHERE asset=?", (asset,)):
        accounts.setdefault(r["account"], {}).update(
            used=r["used"],
            last=datetime.fromtimestamp(r["stamp"], ZoneInfo("Europe/Stockholm")).strftime("%Y-%m-%d %H:%M"),
        )
    status = db.execute("SELECT message FROM sync_status WHERE asset=?", (asset,)).fetchone()
    pending = [
        r[0]
        for r in db.execute("SELECT DISTINCT txid FROM sync_pending WHERE asset=? ORDER BY txid", (asset,))
    ]
    default = "https://mempool.space/api" if asset == "BTC" else "https://api.mainnet-beta.solana.com"
    env = "BTC_API" if asset == "BTC" else "SOL_RPC"
    return dict(
        accounts=accounts,
        message=status[0] if status else "",
        running=progress.get(asset, ""),
        pending=pending,
        cached=db.execute(
            "SELECT count(*) FROM sync_cache WHERE asset=? AND saved>?", (asset, time.time() - 1800)
        ).fetchone()[0],
        node=env,
        custom=(os.getenv(env) or default).rstrip("/") != default,
    )


class Stopped(Exception):
    pass


class Job:
    def __init__(self, db, asset, specs, manual):
        self.db, self.asset = db, asset
        self.keys = {s: wallets.field(s) for s in specs}
        self.count = self.reused = 0
        self.phase = "Startar"
        self.checkpoint = True
        self.owned = {}
        self.incomplete_ownership = False
        self.warnings = []
        with db:
            db.execute("BEGIN IMMEDIATE")
            state = controls(db, asset)
            self.active = {
                s
                for s, k in self.keys.items()
                if (not manual and (k not in state or not state[k]["paused"]))
                or (manual and k in state and state[k]["queued"] and not state[k]["paused"])
            }
            self.partial = self.active != specs
            db.execute("DELETE FROM sync_cache WHERE asset=? AND saved<=?", (asset, time.time() - 1800))
            db.execute("UPDATE sync_control SET queued=0 WHERE asset=? AND queued=1", (asset,))

    def check(self):
        if backups.RESETTING.is_set():
            raise Stopped()
        state = controls(self.db, self.asset)
        if any(self.keys[s] in state and state[self.keys[s]]["paused"] for s in self.active):
            raise Stopped()

    def request(self, url, body, read):
        self.check()
        self.count += 1
        progress[self.asset] = f"{self.phase} · {self.count} nodfrågor · {self.reused} återanvända"
        if not self.checkpoint:
            return read()
        # Hash includes endpoint and request. Never persist URLs, credentials or keys.
        key = hashlib.sha256(json.dumps([url, body], sort_keys=True).encode()).hexdigest()
        row = self.db.execute(
            "SELECT payload FROM sync_cache WHERE asset=? AND key=? AND saved>?",
            (self.asset, key, time.time() - 1800),
        ).fetchone()
        if row:
            self.reused += 1
            return json.loads(row[0])
        value = read()
        if isinstance(value, (list, dict)) and (
            body is None or isinstance(value, dict) and value.get("result") is not None
        ):
            payload = json.dumps(value, separators=(",", ":"))
            if len(payload) <= 2000000:
                with self.db:
                    self.db.execute(
                        "INSERT OR REPLACE INTO sync_cache VALUES(?,?,?,?)",
                        (self.asset, key, int(time.time()), payload),
                    )
        return value

    def previous(self, spec, gap):
        from . import discovery

        row = self.db.execute(
            "SELECT members FROM sync_accounts WHERE asset=? AND account=?", (self.asset, self.keys[spec])
        ).fetchone()
        self.incomplete_ownership = True
        self.warnings.append("Övriga BTC-konton kontrolleras lokalt. Synka alla innan du bedömer uttag.")
        self.owned[spec] = set(json.loads(row[0])) if row else set()
        self.owned[spec].update(discovery.local_window(spec, gap))
        return set()

    def safe_records(self, records):
        # Unscanned addresses can be on either side of an apparent payment.
        # Only fully recognized internal transfers are unambiguous in this case.
        if not self.incomplete_ownership:
            return records
        safe = [r for r in records if r["kind"] == "transfer"]
        if len(safe) != len(records):
            self.warnings.append(
                "Vissa rörelser väntar på full BTC-synk för att undvika felaktiga köp eller uttag."
            )
        return safe

    def observe(self, chains, members, records):
        self.checkpoint = False
        self.phase = "Kontrollerar bekräftelser"
        self.check()
        # A healthy Solana RPC can still prune old signatures. Only recheck recent history.
        cutoff = int(time.time()) - 86400 if self.asset == "SOL" else 0
        args = [self.asset, cutoff]
        scope = ""
        if self.partial:
            keys = [self.keys[s] for s in self.active]
            scope = (
                """ AND EXISTS (SELECT 1 FROM sync_sources s WHERE s.asset=t.asset AND s.txid=t.txid
                       AND s.account IN ("""
                + ",".join("?" for _ in keys)
                + "))"
            )
            args.extend(keys)
        query = "SELECT txid,missing FROM sync_seen t WHERE asset=? AND (stamp>=? OR missing=1)" + scope
        recent = [r[0] for r in self.db.execute(query + " ORDER BY stamp DESC, txid LIMIT 12", args)]
        recent.extend(t for t, _ in self.db.execute(query + " AND missing=1", args) if t not in recent)
        if self.reused:
            latest = sorted(records, key=lambda item: item["timestamp"], reverse=True)[:12]
            recent.extend(r["txid"] for r in latest if r["timestamp"] >= cutoff and r["txid"] not in recent)
        self.missing = None
        if recent:
            try:
                self.missing = chains.recheck(self.asset, recent)
            except chains.ChainError:
                self.warnings.append("Tidigare bekräftelser kunde inte kontrolleras.")
        self.recent = recent
        self.pending = {}
        self.phase = "Letar efter väntande transaktioner"
        for s in self.active:
            try:
                self.pending[s] = chains.pending(self.asset, members[s]) if members[s] else []
            except chains.ChainError:
                self.warnings.append("Noden kunde inte visa alla väntande transaktioner.")
        self.check()

    def publish(self, members, records, changes):
        db, asset = self.db, self.asset
        self.check()
        now = int(time.time())
        for s in self.active:
            key = self.keys[s]
            # Only a completed gap scan can classify an account as apparently unused.
            used = bool(members[s]) if ":" in s else None
            db.execute(
                "INSERT OR REPLACE INTO sync_accounts VALUES(?,?,?,?,?)",
                (asset, key, json.dumps(sorted(self.owned.get(s, members[s]))), now, used),
            )
            db.execute("DELETE FROM sync_pending WHERE asset=? AND account=?", (asset, key))
            db.executemany(
                "INSERT OR IGNORE INTO sync_pending VALUES(?,?,?)",
                [(asset, key, t) for t in self.pending.get(s, [])],
            )
        owners = {}
        for spec, addresses in members.items():
            for addr in self.owned.get(spec, addresses):
                owners.setdefault(addr, set()).add(self.keys[spec])
        for r in records:
            txid = r["txid"]
            db.execute("DELETE FROM sync_sources WHERE asset=? AND txid=?", (asset, txid))
            for addr in changes.get(txid, {}):
                db.executemany(
                    "INSERT OR IGNORE INTO sync_sources VALUES(?,?,?)",
                    [(asset, txid, k) for k in owners.get(addr, ())],
                )
            db.execute(
                "INSERT OR REPLACE INTO sync_seen VALUES(?,?,?,?,0)",
                (asset, r["txid"], r["timestamp"], int(bool(r.get("failed")))),
            )
        if self.missing is not None:
            for t in self.recent:
                missing = int(t in self.missing)
                db.execute("UPDATE sync_seen SET missing=? WHERE asset=? AND txid=?", (missing, asset, t))
                db.execute("UPDATE inbox SET stale=? WHERE asset=? AND txid=?", (missing, asset, t))
                if missing:
                    db.execute("DELETE FROM wallet_moves WHERE asset=? AND txid=?", (asset, t))
        db.execute(
            """DELETE FROM sync_pending WHERE asset=? AND txid IN
            (SELECT txid FROM sync_seen WHERE asset=? AND missing=0)""",
            (asset, asset),
        )
        if db.execute("SELECT 1 FROM sync_seen WHERE asset=? AND missing=1", (asset,)).fetchone():
            self.warnings.append("Tidigare bekräftelse saknas. Kontrollera inkorgen.")
        db.execute("DELETE FROM sync_cache WHERE asset=?", (asset,))
        self.status(" ".join(dict.fromkeys(self.warnings)))

    def status(self, message):
        self.db.execute("INSERT OR REPLACE INTO sync_status VALUES(?,?)", (self.asset, message))
