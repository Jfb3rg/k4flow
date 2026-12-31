"""Supporting images for an outgoing Bitcoin payment. Never create ledger entries."""

import re
import subprocess
from datetime import datetime
from decimal import Decimal

from . import archive, documents, inspection, statement
from .receipt_queue import AUTO, SKIP, Queue

PHOTO = re.compile(r"(\d{8}_\d{6})\.jpe?g", re.IGNORECASE)
SCREEN = re.compile(r"Screenshot_(\d{8}_\d{6})_Exodus\.(?:jpe?g|png)", re.IGNORECASE)
COIN = r"(\d{1,8}[.,]\d{1,8}) b[ti]c\b"
CASH = r"([\d.,]{1,16}[.,]\d{2})"
PENDING = "Exodus · ID och skickat antal"
COMPLETE = "Exodus · slutstatus, tid och skickat antal"
QUOTE = "Exodus · belopp före sändning"
SENT = "Exodus · sändningsbekräftelse"
BOOST = "Exodus · förslag om höjd nätverksavgift"


def picture(name, data, text, fact):
    """Return only transient matching details. No addresses or IDs in the log."""
    photo = PHOTO.fullmatch(name)
    match = photo or SCREEN.fullmatch(name)
    if (
        not match
        or SKIP.match(name)
        or fact["status"] == "Avvisad"
        or fact.get("foreign")
    ):
        return
    try:
        when = datetime.strptime(match[1], "%Y%m%d_%H%M%S")
        if photo:
            text = documents.screen_text(data)
        body = " ".join(documents.clean(text).lower().split())
        if len(body) > 12000 or re.search(
            r"\b(failed|refunded|declined|rejected|cancelled|replaced|received)\b", body
        ):
            return
        if photo:
            found = camera(body)
        else:
            found = mobile(body, when, fact)
        if found:
            return dict(found, when=when)
    except (ValueError, ArithmeticError, OSError, subprocess.SubprocessError):
        return


def camera(body):
    extra = re.search(
        r"accelerate transaction\? you'll pay an additional kr"
        + CASH
        + r" to increase the network fee",
        body,
    )
    if extra:
        return {"role": BOOST, "extra": statement.cash("kr" + extra[1])[0]}
    sent = re.search(r"sent! you sent " + COIN, body)
    if sent:
        return {"role": SENT, "units": Decimal(sent[1].replace(",", "."))}
    offer = re.search(r"you're sending " + COIN + r" \(kr" + CASH + r"\)", body)
    confirm = re.search(r"sending kr" + CASH + r" " + COIN + r" to address", body)
    if not (offer or confirm) or "network fee" not in body:
        return
    coin, cash = offer.groups() if offer else confirm.groups()[::-1]
    units = Decimal(coin.replace(",", "."))
    price = statement.cash("kr" + cash)[0]
    fee = re.search(r"network fee [^/]{1,35}/ kr" + CASH, body)
    return {
        "role": QUOTE,
        "units": units,
        "price": price,
        "quoted": statement.cash("kr" + fee[1])[0] if fee else None,
    }


def mobile(body, when, fact):
    if (
        not body.startswith(when.strftime("%H:%M"))
        or "network bitcoin" not in body
        or not re.search(r"\bto\b.*\bstatus ", body)
        or "transaction id" not in body
    ):
        return
    amounts = re.findall(r"\bamount " + COIN, body)
    if len(amounts) != 1 or not fact["fee_sek"]:
        return
    units = Decimal(amounts[0].replace(",", "."))
    if fact["asset"] != "BTC" or not fact["units"] or Decimal(fact["units"]) != units:
        return
    ref = re.search(r"transaction id ([a-f0-9]{4,})(?:\.{2,}|…)([a-f0-9]{4,})\b", body)
    if not ref and "transaction id network bitcoin" not in body:
        return
    if "status pending" in body and ref and "sending" in body:
        role = PENDING
    elif "status complete" in body and fact["status"] == "Slutförd" and fact["stamp"]:
        role = COMPLETE
    else:
        return
    return {
        "role": role,
        "units": units,
        "ref": ref.groups() if ref else None,
        "stamp": fact["stamp"],
    }


def identify(db, key, pic):
    queue = Queue(db)
    if key in queue.excluded or queue.links[key]:
        return
    when = pic["when"]
    role = pic["role"]
    rows = db.execute(
        """SELECT e.id,e.atoms,e.stamp,e.original,e.fee_value,e.currency,i.txid
            FROM events e JOIN inbox i ON i.event=e.id AND i.asset=e.asset
            WHERE e.kind='Sälj' AND e.asset='BTC' AND NOT e.cancelled AND i.kind='out'
            AND NOT i.stale AND NOT i.conflict AND NOT i.ignored
            AND i.atoms=-(e.atoms+e.fee_atoms) AND i.fee=e.fee_atoms AND e.stamp LIKE ?""",
        (when.strftime("%Y-%m-%d") + "%",),
    )
    hits = []
    for row in rows:
        txid = row["txid"].lower()
        if not re.fullmatch("[a-f0-9]{64}", txid):
            continue
        if pic.get("ref"):
            first, last = pic["ref"]
            if not txid.startswith(first) or not txid.endswith(last):
                continue
        if pic.get("units") and row["atoms"] != pic["units"] * 10**8:
            continue
        if role == COMPLETE and row["stamp"] != pic["stamp"]:
            continue
        if role == QUOTE and (
            row["currency"] != "SEK"
            or Decimal(row["original"]) - Decimal(row["fee_value"]) != pic["price"]
        ):
            continue
        gap = (datetime.fromisoformat(row["stamp"]) - when).total_seconds()
        if -3600 <= gap <= 0 if role == COMPLETE else -60 <= gap <= 3600:
            hits.append(row)
    if len(hits) != 1:
        return
    event = hits[0]["id"]
    state = queue.checks[event]
    if (
        state["verified"]
        or state["conflict"]
        or state["stale"]
        or state["year"] in queue.marked
    ):
        return
    if role in (PENDING, COMPLETE):
        return event
    # A camera time alone never selects a payment. Require an independently linked phone screen.
    linked = {k: queue.files[k] for k, ids in queue.links.items() if ids == {event}}
    labels = {
        k: label
        for k, label in db.execute(
            "SELECT digest,label FROM review_log WHERE event=? ORDER BY id", (event,)
        )
    }

    def evidence(label):
        return [
            f
            for k, f in linked.items()
            if labels.get(k) == AUTO + " · " + label
            and f["units"]
            and Decimal(f["units"]) * 10**8 == hits[0]["atoms"]
        ]

    pending = evidence(PENDING)
    if role != BOOST:
        return event if pending or evidence(COMPLETE) else None
    # A speed-up prompt has no amount or transaction ID. Corroborate both the time and fee increase.
    for f in pending:
        shot = SCREEN.fullmatch(f["name"])
        if not shot or not f["fee_sek"]:
            continue
        gap = (datetime.strptime(shot[1], "%Y%m%d_%H%M%S") - when).total_seconds()
        if 0 <= gap <= 120 and any(
            x["fee_sek"]
            and abs(Decimal(x["fee_sek"]) + pic["extra"] - Decimal(f["fee_sek"]))
            <= Decimal("0.02")
            for x in evidence(QUOTE)
        ):
            return event


def link(db, key, pic, candidates):
    event = identify(db, key, pic)
    if event and all(c["id"] == event for c in candidates):
        archive.manage(db, key, {"action": "link", "event": event})
        inspection.record(db, AUTO + " · " + pic["role"], event, key)
        return event
