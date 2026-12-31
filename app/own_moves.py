"""One reviewed Bitpanda purchase and its withdrawal to a named wallet."""

from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from . import (
    backups,
    broker_api,
    dashboard,
    edits,
    imports,
    inspection,
    ledger,
    prices,
    wallets,
    watch,
)

TZ = ZoneInfo("Europe/Stockholm")
STALE = "Flytten har ändrats eller är redan hanterad. Hämta på nytt."


def clock(stamp):
    return datetime.fromtimestamp(stamp, TZ).strftime("%Y-%m-%d %H:%M")


def fee_quote(db, asset, hint):
    minute = hint["stamp"] // 60
    day = datetime.fromtimestamp(hint["stamp"], UTC).date()
    quote = db.execute(
        """SELECT price,source FROM quotes WHERE asset=? AND (minute=? OR source=?)
           ORDER BY minute=? DESC,minute DESC LIMIT 1""",
        (asset, minute, f"CoinGecko · dagsvärde {day} UTC", minute),
    ).fetchone()
    if not quote:
        return "", ""
    value = prices.valid(quote[0]) * Decimal(hint["fee"]).scaleb(-ledger.ASSETS[asset])
    return str(value.quantize(Decimal("0.0000000001"))), quote[1]


def preview_offers(db, records, txid=None):
    """Look up one matching withdrawal before taking the write lock. Never fetch at confirmation."""
    plans = offers(db, records)
    if not dashboard.enabled() or db.in_transaction:
        return plans
    for plan in plans.values():
        if txid and txid not in (plan["txid"], plan["target"]):
            continue
        row = plan["row"]
        job = (row["asset"], row["withdrawal"]["stamp"] // 60)
        if db.execute("""SELECT 1 FROM quotes WHERE asset=? AND minute=?
                          UNION ALL SELECT 1 FROM price_retry WHERE asset=? AND minute=? AND retry>unixepoch()""",
                      (*job, *job)).fetchone():
            continue
        if not backups.WORKER.acquire(False):
            return plans
        try:
            prices.fill(db, [job])
        finally:
            backups.WORKER.release()
        return offers(db, records)
    return plans


def offers(db, records):
    result = {}
    if not any(r.get("withdrawal") for r in records):
        return result
    rows = broker_api.preview(db, records)
    candidates = [
        (r, broker_api.deposit_hits(db, r)) for r in rows if r.get("withdrawal")
    ]
    counts = Counter((r["asset"], h["txid"]) for r, hits in candidates for h in hits)
    for row, hits in candidates:
        if len(hits) != 1 or hits[0]["event"] or row["source"] != "Bitpanda":
            continue
        txid = hits[0]["txid"]
        asset, hint = row["asset"], row["withdrawal"]
        if (
            counts[asset, txid] != 1
            or not hint["fee"]
            or row["currency"] != "SEK"
            or hint["sent"] + hint["fee"] != row["atoms"]
            or row["status"] not in ("Ny", "Redan inläst")
            or row.get("overlap")
        ):
            continue
        original = db.execute(
            """SELECT i.*,e.kind AS booked,e.cancelled,e.atoms AS units,e.sek,e.source
               FROM receipts r JOIN inbox i USING(asset,txid) LEFT JOIN events e ON i.event=e.id
               WHERE r.fingerprint=? AND r.asset=?""",
            (imports.digest(["Bitpanda", asset, row["ref"]]), asset),
        ).fetchone()
        if row["status"] == "Redan inläst" and not original:
            continue
        if original and (
            original["ignored"]
            or original["conflict"]
            or original["stale"]
            or original["atoms"] != row["atoms"]
            or original["kind"] != "in"
            or not original["txid"].startswith("fil-")
        ):
            continue
        purchase = original["event"] if original else None
        if purchase and (
            original["cancelled"]
            or original["booked"] != "Köp"
            or original["units"] != row["atoms"]
            or not original["source"].startswith("Bitpanda")
            or Decimal(original["sek"]) != Decimal(row["original"])
        ):
            continue
        if db.execute(
            """SELECT 1 FROM events WHERE asset=? AND NOT cancelled AND
            ((kind='Köp' AND id!=? AND atoms IN (?,?) AND abs(unixepoch(instant)-?)<=172800)
             OR (kind IN ('Egen flytt','Avgift') AND fee_atoms=? AND abs(unixepoch(instant)-?)<=259200)
             OR (kind='Justering' AND substr(stamp,1,4)=?))""",
            (
                asset,
                purchase or -1,
                row["atoms"],
                hint["sent"],
                row["timestamp"],
                hint["fee"],
                hint["stamp"],
                clock(hint["stamp"])[:4],
            ),
        ).fetchone():
            continue
        deposit = db.execute(
            "SELECT * FROM inbox WHERE asset=? AND txid=?", (asset, txid)
        ).fetchone()
        if db.execute(
            """SELECT 1 FROM evidence WHERE asset=? AND txid=? AND original!=''""",
            (asset, txid),
        ).fetchone():
            continue
        if db.execute(
            "SELECT 1 FROM year_marks WHERE year>=?", (int(row["when"][:4]),)
        ).fetchone():
            continue
        names = {wallets.field(s): n for s, n in wallets.labels(db, asset).items()}
        moves = list(
            db.execute(
                "SELECT account,delta FROM wallet_moves WHERE asset=? AND txid=? AND delta!=0",
                (asset, txid),
            )
        )
        if len(moves) != 1 or moves[0][1] != hint["sent"] or not names.get(moves[0][0]):
            continue
        value, source = fee_quote(db, asset, hint)
        plan = {
            "row": row,
            "purchase": purchase,
            "target": original["txid"] if original else row["target"],
            "txid": txid,
            "wallet": names[moves[0][0]],
            "sent": clock(hint["stamp"]),
            "received": clock(deposit["timestamp"]),
            "quote": value,
            "quote_source": source,
        }
        plan["signature"] = imports.digest([plan, moves[0][0], dict(deposit)])
        result[row["ref"]] = plan
    return result


def add_event(db, asset, stamp, kind, value, units, fee, source, wallet, note):
    event = db.execute("SELECT coalesce(max(id),0)+1 FROM events").fetchone()[0]
    entry = {
        "id": event,
        "asset": asset,
        "stamp": clock(stamp),
        "kind": kind,
        "instant": datetime.fromtimestamp(stamp, UTC).isoformat(),
        "atoms": units,
        "fee_atoms": fee,
        "fee_value": str(value) if fee else "0",
        "original": str(value),
        "currency": "SEK",
        "rate": "1",
        "observed": clock(stamp)[:10],
        "sek": str(ledger.money(value)),
        "verified": 0,
        "source": source,
        "legacy": None,
        "cancelled": 0,
        "wallet": wallet,
        "tag": "",
        "note": note,
        "charge": None,
    }
    edits.write(db, entry, new=True)
    inspection.record(db, "Journalpost skapad", event)
    return event


def apply(db, records, form):
    if not db.in_transaction or form.get("own") != "yes":
        raise ValueError("Bekräfta att båda kontona är dina.")
    plan = next(
        (p for p in offers(db, records).values() if p["signature"] == form.get("move")),
        None,
    )
    if not plan:
        raise ValueError(STALE)
    row, wallet = plan["row"], plan["wallet"]
    asset, hint = row["asset"], row["withdrawal"]
    fee = ledger.amount(form.get("fee_value", ""), 10)
    if fee >= Decimal(row["original"]):
        raise ValueError("Kontrollera uttagsavgiftens värde i kronor.")
    if row["status"] == "Ny":
        record = next(r for r in records if r["ref"] == row["ref"])
        (saved,) = imports.preview(db, [broker_api.purchase_only(record)], True)
        if saved["status"] != "Ny" or saved["target"] != plan["target"]:
            raise ValueError(STALE)
    purchase = plan["purchase"]
    route = "Bitpanda → " + wallet
    if not purchase:
        evidence = db.execute(
            "SELECT * FROM evidence WHERE asset=? AND txid=?", (asset, plan["target"])
        ).fetchone()
        if not evidence or not evidence["source"].startswith("Bitpanda"):
            raise ValueError(STALE)
        purchase = add_event(
            db,
            asset,
            row["timestamp"],
            "Köp",
            Decimal(row["original"]),
            row["atoms"],
            0,
            evidence["source"],
            "Bitpanda",
            "Egen flytt till " + wallet,
        )
        if (
            db.execute(
                """UPDATE inbox SET event=? WHERE asset=? AND txid=? AND event IS NULL
                         AND NOT stale AND NOT ignored AND NOT conflict AND atoms=?""",
                (purchase, asset, plan["target"], row["atoms"]),
            ).rowcount
            != 1
        ):
            raise ValueError(STALE)
    source = route + " · uttagsavgift"
    if plan["quote"] and fee == Decimal(plan["quote"]):
        source += " · uppskattning " + plan["quote_source"]
    amount = format(row["sent_units"], "f").replace(".", ",")
    note = f"Köp #{purchase}. Mottaget {plan['received']} · {amount} {asset}. Bara uttagsavgiften minskar saldot."
    event = add_event(
        db,
        asset,
        hint["stamp"],
        "Egen flytt",
        fee,
        0,
        hint["fee"],
        source,
        wallet,
        note,
    )
    if (
        db.execute(
            """UPDATE inbox SET ignored=? WHERE asset=? AND txid=? AND event IS NULL
                     AND NOT ignored AND NOT stale AND NOT conflict AND atoms=?""",
            (watch.OWN_TRANSFER, asset, plan["txid"], hint["sent"]),
        ).rowcount
        != 1
    ):
        raise ValueError(STALE)
    inspection.record(db, f"Egen flytt från köp #{purchase} · {route}", event)
    ledger.report(
        db.execute(
            "SELECT * FROM events WHERE asset=? AND NOT cancelled ORDER BY instant,id",
            (asset,),
        ),
        datetime.now(TZ).year,
    )
    return event, asset, plan["sent"][:4]


def manual_route(form, asset, item):
    origin, destination = (
        edits.text(form.get(k, ""), 40) for k in ("move_from", "move_to")
    )
    if not origin and not destination:
        return None
    if (
        not origin
        or not destination
        or any("→" in s or "·" in s for s in (origin, destination))
    ):
        raise ValueError(
            "Ange både avsändare och mottagare utan pil eller punkttecken ·."
        )
    note = ""
    if item and item["kind"] == "out":
        quantity = Decimal(abs(item["atoms"] + item["fee"])).scaleb(
            -ledger.ASSETS[asset]
        )
    elif form.get("move_amount", "").strip():
        quantity = ledger.amount(form["move_amount"], ledger.ASSETS[asset])
    else:
        quantity = None
    if quantity:
        note = f"Flyttat {format(quantity, 'f').replace('.', ',')} {asset} exklusive avgift."
    return f"{origin} → {destination}", destination, note
