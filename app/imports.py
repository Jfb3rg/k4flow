"""Imports are evidence. Journal entries require a separate confirmation."""

import hashlib
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict, deque
import json
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from . import charges, overlap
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
    db.execute("""CREATE TABLE IF NOT EXISTS incomplete (
        id TEXT PRIMARY KEY, asset TEXT, payload TEXT, done INTEGER DEFAULT 0)""")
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


def worksheet_key(row):
    return digest({k: v for k, v in row.items() if k not in ("line", "location")})


def needs_review(row):
    return bool(row["kind"] == "Justering" or row.get("month") or row.get("both") or row.get("precision"))


def saved_reviews(db, records):
    """Positions of review rows already saved, also when the worksheet row has moved.

    Each saved row accounts for one row in the file, so equal rows stay separate.
    """
    rows = {i: {k: v for k, v in raw.items() if k not in ("origin", "line")}
            for i, raw in enumerate(records) if needs_review(raw)}
    if not rows:
        return {}
    saved = {}
    for key, payload in db.execute("SELECT id,payload FROM incomplete ORDER BY rowid"):
        row = json.loads(payload)
        if row.get("previous_precision"):
            # The quantity was corrected during review. Compare with what the file said.
            row["precision"] = row.pop("previous_precision")
            row.update(dict.fromkeys(row["precision"]))
        saved[key] = worksheet_key(row)
    # Unmoved rows claim their own entry before moved rows share the rest.
    found = {}
    for i, row in rows.items():
        key=digest(row)
        if saved.pop(key,None):
            found[i]=key
    left=defaultdict(deque)
    for key, fingerprint in saved.items():
        left[fingerprint].append(key)
    for i, row in rows.items():
        key = worksheet_key(row)
        if i not in found and left[key]:
            found[i] = left[key].popleft()
    return found


def earlier_fee(db, row):
    """Receipt saved before Exodus fees got a reference of their own, if any."""
    from .readers import FEE_REF

    if row["source"] != "Exodus" or row["kind"] != "Avgift" or not row["ref"].endswith(FEE_REF):
        return None
    before = dict(row, ref=row["ref"].removesuffix(FEE_REF))
    receipt = db.execute("""SELECT r.digest,r.txid FROM receipts r JOIN inbox i ON i.asset=r.asset AND i.txid=r.txid
        WHERE r.fingerprint=? AND i.kind='fee'""", (digest([row["source"], row["asset"], before["ref"]]),)).fetchone()
    return receipt and (receipt["digest"] == digest(before), receipt["txid"])


def trade_key(row):
    """Same priced worksheet trade, irrespective of source and sheet position."""
    if (row["kind"] not in ("Köp", "Sälj") or row.get("both") or row.get("precision")
            or not row["original"] or row["currency"] != "SEK"):
        return None
    return (row["asset"], row["kind"], row.get("month") or row["timestamp"],
            row["atoms"], row["fee"], Decimal(row["original"]))


def review_units(row):
    if row["atoms"] is None:
        return Decimal(row["precision"]["atoms"])
    return Decimal(row["atoms"]).scaleb(-ASSETS[row["asset"]])


def preview(db, records, save=False):
    if not records or len(records) > 5000:
        raise ValueError("Välj en fil med 1–5 000 händelser.")
    results = []
    writes = []
    seen = set()
    reserved = set()
    imported = Counter()
    trades = {}
    booked = defaultdict(list)
    if any(row.get("review") or row["source"] in ("Revolut", "Proton Wallet", "QuickBit") for row in records):
        for e in db.execute("""SELECT e.asset,e.stamp,e.kind,e.atoms,e.currency,e.original,i.txid
            FROM events e LEFT JOIN inbox i ON e.id=i.event
            WHERE NOT e.cancelled AND e.kind IN ('Köp','Sälj')"""):
            booked[e["asset"], e["kind"], e["stamp"][:7]].append(e)
    # A fallback match must be unique from the file's side too.
    times = defaultdict(list)
    for raw in records:
        if raw.get("timestamp") and (raw["kind"] in ("Köp", "Sälj") or raw.get("direction")):
            times[raw["asset"], raw.get("direction") or KINDS[raw["kind"]], raw["atoms"], raw["fee"]].append(raw["timestamp"])
    for stamps in times.values():
        stamps.sort()
    if any(r["source"] in ("Krypto-K4", "BTC-Declaration") for r in records):
        for saved, in_journal in db.execute("""SELECT legacy,1 FROM events WHERE legacy IS NOT NULL AND cancelled=0
                                    UNION ALL SELECT payload,0 FROM incomplete WHERE done=0"""):
            previous = json.loads(saved)
            if previous["source"] in ("Krypto-K4", "BTC-Declaration"):
                if in_journal:
                    imported[worksheet_key(previous)] += 1
                if trade_key(previous):
                    trades.setdefault(trade_key(previous), set()).add(previous["source"])
    reviewed = saved_reviews(db, records)
    for position, raw in enumerate(records):
        # Keep sheet positions out of existing receipt fingerprints.
        r = raw.copy()
        origin = r.pop("origin", None)
        line = r.pop("line", None)
        cross = (r["source"] in ("Krypto-K4", "BTC-Declaration") and not r["txid"]
                 and trades.get(trade_key(r), set()) - {r["source"]})
        # Each journal entry accounts for one worksheet row, so an extra equal row stays visible.
        fingerprint = worksheet_key(r) if line else None
        known = fingerprint in imported
        booked_row = imported[fingerprint] > 0
        if booked_row:
            imported[fingerprint] -= 1
        if booked_row or cross:
            results.append(dict(r, status="Möjlig dubblett" if cross else "Redan inläst",
                                eligible=False, ref=line or r.get("location") or r["ref"],
                                units=review_units(r),
                                when=r.get("month") or datetime.fromtimestamp(r["timestamp"], TZ).strftime("%Y-%m-%d %H:%M")))
            continue
        if needs_review(r):
            key = digest(r)
            status = "Redan inläst" if position in reviewed or key in seen else "Behöver granskas"
            seen.add(key)
            if save and status == "Behöver granskas":
                db.execute("INSERT INTO incomplete(id,asset,payload) VALUES(?,?,?)",
                           (key, r["asset"], json.dumps(r)))
            results.append(dict(r, status=status, eligible=False, ref=r["location"],
                                units=review_units(r),
                                when=r.get("month") or datetime.fromtimestamp(r["timestamp"], TZ).strftime("%Y-%m-%d %H:%M")))
            continue
        asset, stamp, fee = r["asset"], int(r["timestamp"]), int(r["fee"])
        kind = r.get("direction") or KINDS[r["kind"]]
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
        earlier = None if old else earlier_fee(db, r)
        status = "Ny"
        inferred_fee = False
        txid = r["txid"] or "fil-" + key
        if key in seen:
            status = "Konflikt"
        elif old:
            status = "Redan inläst" if old[0] == checksum else "Konflikt"
        elif earlier:
            same, txid = earlier
            status = "Redan inläst" if same else "Konflikt"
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
                if r["txid"] and not any(m["txid"].startswith("fil-") for m in matches):
                    # Distinct chain IDs are separate transfers, even with identical amounts.
                    matches = []
                if len(matches) == 1:
                    candidate = matches[0]
                    stamps = times[asset, kind, qty, fee]
                    center = candidate["timestamp"]
                    if bisect_right(stamps, center+259200) - bisect_left(stamps, center-259200) == 1:
                        hit = candidate
                        txid = hit["txid"]
                    else:
                        status = "Konflikt"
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
                # The stored source may carry a note about a charge. Only the name identifies it.
                old_charge = charges.IMPORTED.search(info["source"]) if info else None
                changed_charge = (old_charge and r.get("fiat_charge") and
                                  Decimal(old_charge[1].replace(",", ".")) != Decimal(r["fiat_charge"]))
                if (info and not changed_charge and info["source"].split(" · ")[0] != r["source"]
                        and info["original"] and r["original"]
                        and info["currency"] == r["currency"]
                        and Decimal(info["original"]) == Decimal(r["original"])
                        and info["timestamp"] == stamp and hit["atoms"] == net
                        and hit["fee"] == fee and hit["kind"] == kind
                        and not hit["stale"] and not hit["conflict"] and not hit["ignored"]):
                    status = "Redan inläst"
                elif (
                    hit["atoms"] != net
                    or hit["fee"] != fee
                    or hit["kind"] != kind
                    or hit["conflict"]
                    or hit["stale"]
                    or hit["ignored"]
                    or hit["event"]
                    or (info and info["original"] and r["original"])
                ):
                    status = "Konflikt"
                else:
                    status = "Kopplas"
            targets = {(asset, txid), (asset, r["txid"] or txid)}
            if reserved & targets:
                status = "Konflikt"
            reserved.update(targets)
        if status in ("Ny", "Kopplas") and r.get("review") and r["original"]:
            for event in booked[asset, r["kind"], when.strftime("%Y-%m")]:
                if r["txid"] and event["txid"] and not event["txid"].startswith("fil-") and event["txid"] != r["txid"]:
                    continue
                if (event["currency"] == r["currency"] and Decimal(event["original"]) == Decimal(r["original"])
                        and (len(event["stamp"]) == 7 or (event["stamp"][:10] == when.date().isoformat()
                             and event["atoms"] == qty))):
                    status = "Möjlig dubblett"
                    break
        seen.add(key)
        eligible = bool(
            status in ("Ny", "Kopplas")
            and not r.get("review")
            and not known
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
                **({"line": line} if line else {}),
                eligible=eligible,
                fee=fee,
                inferred_fee=inferred_fee,
                origin=origin,
                status=status,
                when=when.strftime("%Y-%m-%d %H:%M"),
                units=Decimal(qty).scaleb(-ASSETS[asset]),
                target=txid,
            )
        )
        if overlap.import_warning(db,results[-1]):
            results[-1].update(eligible=False,overlap=True)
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
        source = "Exodus · Från " + result["origin"] if result["origin"] else r["source"]
        if r.get("fiat_charge"):
            source += " · Avgift enligt utdrag " + r["fiat_charge"].replace(".", ",") + " " + r["currency"]
        db.execute(
            """INSERT INTO evidence VALUES(?,?,?,?,?,?)
                ON CONFLICT(asset,txid) DO UPDATE SET original=excluded.original,
                currency=excluded.currency,source=excluded.source,timestamp=excluded.timestamp
                WHERE evidence.original='' AND excluded.original!=''""",
            (
                asset,
                txid,
                source,
                str(r["original"] or ""),
                r["currency"],
                stamp,
            ),
        )
    if save:
        from . import reconcile
        for coin in ASSETS:
            fresh = {r["target"] for r in results if r["asset"] == coin and r["source"] == "Exodus"
                     and r["status"] == "Ny" and r["txid"] and not r.get("origin")}
            if fresh:
                reconcile.link_history(db, coin, fresh)
    return results


def book_verified(db, preview):
    """Explicit batch confirmation for priced SEK rows without a separate fee."""
    import secrets
    from datetime import timezone

    from .ledger import amount

    if any(overlap.import_warning(db,r) for r in preview):
        raise ValueError("Möjlig överlappning med journalen eller inkorgen. Kontrollera försäljningen.")
    prior = db.execute("SELECT coalesce(max(id),0) FROM events").fetchone()[0]
    batch = defaultdict(list)
    for r in sorted(preview, key=lambda x: x["timestamp"] or 0):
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
               ((kind=? AND atoms=? AND abs(unixepoch(instant)-?)<=259200
                 AND (id<=? OR kind='Startsaldo'))
                OR (kind='Startsaldo' AND instant>=?))""",
            (asset, r["kind"], r["atoms"], r["timestamp"], prior, instant.isoformat()),
        ).fetchone():
            raise ValueError(
                "Möjlig överlappning med journalen. Bekräfta via inkorgen i stället."
            )
        sek = str(amount(str(r["original"]), 2))
        # Equal quantities in one file are separate trades if the day or the amount differs.
        # Otherwise only different chain IDs prove that they are not the same trade.
        twins = batch[asset, r["kind"], r["atoms"], local.date(), Decimal(sek)]
        if any(not r["txid"] or not other or other == r["txid"] for other in twins):
            raise ValueError(
                "Två rader i filen har samma datum, antal och belopp. Bekräfta via inkorgen i stället."
            )
        twins.append(r["txid"])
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


def month_hits(db, row):
    """Suggest observed transactions, never guess a calendar day from the month."""
    if not row.get("month") or row["kind"] not in ("Köp", "Sälj"):
        return []
    qty = row["atoms"] if row["kind"] == "Köp" else -row["atoms"]-row["fee"]
    hits = []
    for hit in db.execute("""SELECT txid,timestamp FROM inbox
            WHERE asset=? AND atoms=? AND fee=? AND kind=? AND NOT ignored AND NOT stale
            AND NOT conflict AND event IS NULL AND txid NOT LIKE 'fil-%'""",
            (row["asset"], qty, row["fee"], KINDS[row["kind"]])):
        if row["txid"] and hit["txid"] != row["txid"]:
            continue
        local = datetime.fromtimestamp(hit["timestamp"], TZ)
        if local.strftime("%Y-%m") == row["month"]:
            hits.append(dict(hit, when=local.strftime("%Y-%m-%d %H:%M")))
    return hits


def incomplete(db, asset):
    result = []
    for item in db.execute("SELECT id,payload FROM incomplete WHERE asset=? AND done=0", (asset,)):
        row = json.loads(item["payload"])
        row.update(id=item["id"], units=review_units(row),
                   when=row.get("month") or datetime.fromtimestamp(row["timestamp"], TZ).strftime("%Y-%m-%d"))
        row["hits"] = [] if row.get("precision") else month_hits(db, row)
        row["related"] = []
        if not row.get("precision") and row.get("month") and row["kind"] in ("Köp", "Sälj"):
            for other in db.execute("""SELECT id, stamp, sek FROM events
                    WHERE asset=? AND NOT cancelled AND kind=? AND atoms=? AND fee_atoms=?
                    AND substr(stamp,1,7)=?""",
                    (asset, row["kind"], row["atoms"], row["fee"], row["month"])):
                row["related"].append(f"Journalpost {other['id']} · {other['stamp']} · {other['sek']} SEK")
            signed = row["atoms"] if row["kind"] == "Köp" else -row["atoms"]-row["fee"]
            for other in db.execute("""SELECT e.* FROM evidence e JOIN inbox i
                    ON i.asset=e.asset AND i.txid=e.txid WHERE i.asset=? AND i.kind=? AND i.atoms=?
                    AND i.fee=? AND NOT i.ignored AND NOT i.stale AND i.event IS NULL""",
                    (asset, KINDS[row["kind"]], signed, row["fee"])):
                local = datetime.fromtimestamp(other["timestamp"], TZ)
                if local.strftime("%Y-%m") == row["month"]:
                    row["related"].append(f"{other['source']} · {local:%Y-%m-%d %H:%M} · {other['original']} {other['currency']}")
        result.append(row)
    return result


def resolve(db, asset, form):
    from .readers import when, atoms_of

    db.execute("BEGIN IMMEDIATE")
    saved = db.execute("SELECT payload FROM incomplete WHERE id=? AND asset=? AND done=0",
                       (form["resolve"], asset)).fetchone()
    if not saved:
        raise ValueError("Raden har redan hanterats.")
    row = json.loads(saved[0])
    if not form.get("handled"):
        if row["kind"] == "Justering":
            raise ValueError("Justeringar kan bara bokföras med samlad historikimport.")
        if row.get("precision"):
            for field in row["precision"]:
                if field not in ("atoms", "fee"):
                    raise ValueError("Felaktig importrad.")
                corrected = atoms_of(form.get("correct_" + field, ""), asset)
                if corrected is None or corrected < 0 or (field == "atoms" and not corrected):
                    raise ValueError("Kontrollera antalet och avgiften.")
                row[field] = corrected
            row["previous_precision"] = row.pop("precision")
            if row.get("month"):
                db.execute("UPDATE incomplete SET payload=? WHERE id=?",
                           (json.dumps(row), form["resolve"]))
                return
        if row.get("both") and not form.get("accept_side"):
            raise ValueError("Kontrollera vilket antal som stämmer innan du fortsätter.")
        if row.get("month"):
            if form.get("hit"):
                hit = next((h for h in month_hits(db, row) if h["txid"] == form["hit"]), None)
                if not hit:
                    raise ValueError("Matchningen ändrades. Läs in sidan igen.")
                row.update(timestamp=hit["timestamp"], txid=hit["txid"])
            else:
                day = form.get("day", "")
                if not day.startswith(row["month"] + "-") or len(day) != 10:
                    raise ValueError("Välj en dag i angiven månad eller lämna raden öppen.")
                row["timestamp"] = when(day)
            if row["timestamp"] > datetime.now(TZ).timestamp():
                raise ValueError("Datumet ligger i framtiden.")
        for key in ("month", "both", "amounts", "location", "previous_precision"):
            row.pop(key, None)
        status = preview(db, [row], True)[0]["status"]
        if status not in ("Ny", "Kopplas"):
            raise ValueError("Möjlig dubblett eller konflikt. Kontrollera journal och inkorg först.")
        reference = digest([row["source"],asset,row["ref"] or row["txid"] or digest(row)])
        db.execute("""INSERT OR IGNORE INTO original_links SELECT digest,'receipt',?
                      FROM original_links WHERE kind='incomplete' AND ref=?""",(reference,form["resolve"]))
    db.execute("UPDATE incomplete SET done=1 WHERE id=?", (form["resolve"],))
