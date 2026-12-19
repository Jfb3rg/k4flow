"""Imports are evidence. Journal entries require a separate confirmation."""

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from .ledger import ASSETS

TZ = ZoneInfo("Europe/Stockholm")
KINDS = {
    "Köp": "in",
    "Sälj": "out",
    "Startsaldo": "opening",
    "Avgift": "fee",
    "Egen flytt": "transfer",
    "Okänd": "unknown",
}


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS evidence (
        asset TEXT, txid TEXT, source TEXT, original TEXT, currency TEXT, timestamp INTEGER,
        PRIMARY KEY(asset,txid))""")
    db.execute("""CREATE TABLE IF NOT EXISTS receipts (
        fingerprint TEXT PRIMARY KEY, digest TEXT, asset TEXT, txid TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS previews (
        id TEXT PRIMARY KEY, created INTEGER DEFAULT (unixepoch()), payload TEXT)""")


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, default=str).encode()
    ).hexdigest()


def preview(db, records, save=False):
    if not records or len(records) > 5000:
        raise ValueError("Välj en fil med 1–5 000 händelser.")
    results = []
    writes = []
    seen = set()
    reserved = set()
    for r in records:
        asset, stamp, fee = r["asset"], int(r["timestamp"]), int(r["fee"])
        kind = KINDS[r["kind"]]
        qty = int(r["atoms"])
        if asset not in ASSETS or not 0 <= qty < 2**63 or not 0 <= fee < 2**63 - qty:
            raise ValueError("Kontrollera valuta, antal och avgifter.")
        if kind == "in" and fee:
            raise ValueError(
                "Inkommande belopp med separat avgift behöver granskas före import."
            )
        net = {"out": -qty - fee, "transfer": -fee, "fee": -(fee or qty)}.get(kind, qty)
        if kind == "fee":
            fee = abs(net)
        when = datetime.fromtimestamp(stamp, TZ)
        if not 2009 <= when.year <= datetime.now(TZ).year:
            raise ValueError("Kontrollera datum i filen.")
        key = digest([r["source"], asset, r["ref"] or r["txid"] or digest(r)])
        checksum = digest(r)
        old = db.execute(
            "SELECT digest FROM receipts WHERE fingerprint=?", (key,)
        ).fetchone()
        status = "Ny"
        inferred_fee = False
        txid = r["txid"] or "fil-" + key
        if key in seen:
            status = "Konflikt"
        elif old:
            status = "Redan inläst" if old[0] == checksum else "Konflikt"
        else:
            hit = db.execute(
                "SELECT * FROM inbox WHERE asset=? AND txid=?", (asset, txid)
            ).fetchone()
            if hit is None and kind in ("in", "out"):
                matches = db.execute(
                    """SELECT * FROM inbox WHERE asset=? AND atoms=? AND fee=?
                   AND kind=? AND abs(timestamp-?)<=259200 AND stale=0""",
                    (asset, net, fee, kind, stamp),
                ).fetchall()
                if len(matches) == 1 and (
                    not r["txid"] or matches[0]["txid"].startswith("fil-")
                ):
                    hit = matches[0]
                    txid = hit["txid"]
                elif matches:
                    status = "Konflikt"
            if hit:
                # The chain may include a fee omitted by the wallet export.
                # Require the same explicit transaction ID and matching net movement.
                if (r["txid"] and hit["txid"] == r["txid"] and hit["kind"] == kind
                        and kind in ("out", "transfer") and not fee and hit["fee"] > 0
                        and hit["atoms"] + hit["fee"] == net):
                    fee, net = hit["fee"], hit["atoms"]
                    inferred_fee = True
                info = db.execute(
                    "SELECT * FROM evidence WHERE asset=? AND txid=?", (asset, txid)
                ).fetchone()
                if (
                    hit["atoms"] != net
                    or hit["fee"] != fee
                    or hit["kind"] != kind
                    or hit["stale"]
                    or hit["ignored"]
                    or hit["event"]
                    or (info and info["original"] and r["original"])
                ):
                    status = "Konflikt"
                else:
                    status = "Kopplas"
            if (asset, txid) in reserved:
                status = "Konflikt"
            reserved.add((asset, txid))
        seen.add(key)
        eligible = bool(
            status in ("Ny", "Kopplas")
            and not r.get("review")
            and r["source"] != "Exodus"
            and r["currency"] == "SEK"
            and r["original"]
            and Decimal(r["original"]) > 0
            and not fee
            and kind in ("in", "out", "opening")
            and qty > 0
        )
        results.append(
            dict(
                r,
                eligible=eligible,
                fee=fee,
                inferred_fee=inferred_fee,
                status=status,
                when=when.strftime("%Y-%m-%d %H:%M"),
                units=Decimal(qty).scaleb(-ASSETS[asset]),
                target=txid,
            )
        )
        if save and status in ("Ny", "Kopplas"):
            writes.append(
                (r, results[-1], asset, txid, key, checksum, stamp, net, fee, kind)
            )
    for r, result, asset, txid, key, checksum, stamp, net, fee, kind in writes:
        status = result["status"]
        if status == "Kopplas" and r["txid"] and txid.startswith("fil-"):
            for table in ("evidence", "inbox", "receipts"):
                db.execute(
                    f"UPDATE {table} SET txid=? WHERE asset=? AND txid=?",
                    (r["txid"], asset, txid),
                )
            txid = r["txid"]
            result["target"] = txid
        if status == "Ny":
            db.execute(
                """INSERT INTO inbox(asset,txid,timestamp,atoms,fee,kind)
                  VALUES(?,?,?,?,?,?)""",
                (asset, txid, stamp, net, fee, kind),
            )
        db.execute("INSERT INTO receipts VALUES(?,?,?,?)", (key, checksum, asset, txid))
        db.execute(
            """INSERT INTO evidence VALUES(?,?,?,?,?,?)
                ON CONFLICT(asset,txid) DO UPDATE SET original=excluded.original,
                currency=excluded.currency,source=excluded.source,timestamp=excluded.timestamp
                WHERE evidence.original='' AND excluded.original!=''""",
            (
                asset,
                txid,
                r["source"],
                str(r["original"] or ""),
                r["currency"],
                stamp,
            ),
        )
    return results


def book_verified(db, preview):
    """Explicit batch confirmation for priced SEK rows without a separate fee."""
    import secrets
    from datetime import timezone

    from .ledger import amount

    for r in sorted(preview, key=lambda x: x["timestamp"]):
        if not r["eligible"]:
            continue
        txid = r["target"]
        asset = r["asset"]
        instant = datetime.fromtimestamp(r["timestamp"], timezone.utc)
        local = instant.astimezone(TZ)
        if instant > datetime.now(timezone.utc):
            raise ValueError("En händelse ligger i framtiden. Kontrollera filen.")
        if db.execute(
            """SELECT 1 FROM events WHERE asset=? AND cancelled=0 AND
               ((kind=? AND atoms=? AND abs(unixepoch(instant)-?)<=259200)
                OR (kind='Startsaldo' AND instant>=?))""",
            (asset, r["kind"], r["atoms"], r["timestamp"], instant.isoformat()),
        ).fetchone():
            raise ValueError(
                "Möjlig överlappning med journalen. Bekräfta via inkorgen i stället."
            )
        sek = str(amount(str(r["original"]), 2))
        event = db.execute(
            """INSERT INTO events
            (token,asset,stamp,kind,instant,atoms,original,currency,rate,observed,sek,verified,source)
            VALUES(?,?,?,?,?,?,?,'SEK','1',?,?,1,?)""",
            (
                secrets.token_hex(24),
                asset,
                local.strftime("%Y-%m-%d %H:%M"),
                r["kind"],
                instant.isoformat(),
                r["atoms"],
                sek,
                local.date().isoformat(),
                sek,
                r["source"],
            ),
        )
        if (
            db.execute(
                """UPDATE inbox SET event=? WHERE asset=? AND txid=? AND event IS NULL
              AND ignored=0 AND stale=0 AND conflict=0""",
                (event.lastrowid, asset, txid),
            ).rowcount
            != 1
        ):
            raise ValueError("Kopplingen ändrades. Läs in filen igen.")
