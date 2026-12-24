"""Local wallet labels. Only the public addresses are sent to the configured nodes."""
import hashlib
import os
import time
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo
from urllib.parse import quote

from . import chains, discovery
from .ledger import ASSETS


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS wallets (
        asset TEXT, spec TEXT, name TEXT, atoms INTEGER, observed INTEGER,
        PRIMARY KEY(asset,spec))""")


def field(spec):
    return "wallet_" + hashlib.sha256(spec.encode()).hexdigest()


def labels(db, asset):
    return dict(db.execute("SELECT spec,name FROM wallets WHERE asset=?", (asset,)))


def save(db, asset, form):
    row = db.execute("SELECT addresses FROM watches WHERE asset=?", (asset,)).fetchone()
    entries = row[0].split() if row else []
    if not entries or {field(s) for s in entries} != {k for k in form if k.startswith("wallet_")}:
        raise ValueError("Bevakningen har ändrats. Ladda om sidan.")
    for spec in entries:
        name = form[field(spec)].strip()
        if len(name) > 40 or any(not c.isprintable() for c in name):
            raise ValueError("Använd högst 40 synliga tecken per plånboksnamn.")
        if name:
            db.execute("""INSERT INTO wallets(asset,spec,name) VALUES(?,?,?)
                ON CONFLICT(asset,spec) DO UPDATE SET name=excluded.name""", (asset,spec,name))
        else:
            db.execute("DELETE FROM wallets WHERE asset=? AND spec=?", (asset, spec))


def fields(db, asset, specs):
    names = labels(db, asset)
    return [dict(key=field(s), label=s[:13]+"…"+s[-6:], name=names.get(s, ""),
                 first=discovery.first(s) if ":" in s else s) for s in specs]


def groups(db, asset):
    result = {}
    for row in db.execute("SELECT * FROM wallets WHERE asset=? ORDER BY name", (asset,)):
        group = result.setdefault(row["name"], dict(name=row["name"], balance=Decimal(0),
                                                     observed=None, count=0))
        group["count"] += 1
        if row["atoms"] is None or group["balance"] is None:
            group.update(balance=None, observed=None)
        else:
            group["balance"] += Decimal(row["atoms"]).scaleb(-ASSETS[asset])
            group["observed"] = datetime.fromtimestamp(row["observed"], ZoneInfo("Europe/Stockholm")).strftime("%Y-%m-%d %H:%M")
    return list(result.values())


def update(db, asset, members, stats, active=None):
    names = labels(db, asset)
    if not names:
        return
    owners = {}
    clashes = set()
    for spec, addresses in members.items():
        for address in addresses:
            if address in owners and owners[address] != names.get(spec):
                clashes.update((owners[address], names.get(spec)))
            owners[address] = names.get(spec)
    seen = set()
    updates = []
    for spec, name in sorted(names.items()):
        addresses = members[spec] - seen
        seen.update(addresses)
        if active is not None and spec not in active:
            continue
        if name in clashes:
            balance = None
        elif asset == "BTC":
            balance = 0
            base = os.getenv("BTC_API", "https://mempool.space/api").rstrip("/")
            for address in addresses:
                amounts = stats.get(address)
                if amounts is None:
                    amounts = chains._fetch(f"{base}/address/{quote(address, safe='')}")["chain_stats"]
                balance += amounts["funded_txo_sum"] - amounts["spent_txo_sum"]
        else:
            url = os.getenv("SOL_RPC", "https://api.mainnet-beta.solana.com")
            balance = chains._rpc(url, "getBalance", [spec, {"commitment":"finalized"}])["value"]
        if balance is not None and (type(balance) is not int or not 0 <= balance < 2**63):
            raise ValueError("Ogiltigt saldo.")
        updates.append((balance, int(time.time()), asset, spec))
    # Do not keep SQLite write locks during network I/O or publish an old grouping.
    db.execute("BEGIN IMMEDIATE")
    if labels(db, asset) == names:
        db.executemany("UPDATE wallets SET atoms=?, observed=? WHERE asset=? AND spec=?", updates)
