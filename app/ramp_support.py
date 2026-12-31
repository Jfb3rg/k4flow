"""Identify supporting screenshots only against a separately linked Ramp final receipt."""

import re
from datetime import datetime, timedelta
from decimal import Decimal

from . import archive, documents, ramp
from .receipt_queue import Queue

SCREEN = re.compile(
    r"Screenshot_(\d{8}_\d{6})_(Ramp Network|Google Play services|Swedbank)\.(?:png|jpe?g)",
    re.IGNORECASE,
)
STOP = re.compile(
    r"\b(?:failed|declined|refunded|rejected|cancelled|canceled|reverted|aborted|"
    r"nekad|avvisad|avbruten|misslyckad|återbetala\w*|eur|usd|nok|dkk|sol|eth|moonpay)\b"
)
PRICE = r"(\d{1,9}(?: \d{3}){0,3}(?:[,.]\d{2})?)"
COIN = r"(?<![\d.,])(\d{1,8}[.,]\d{1,8})"
MONTHS = ramp.MONTHS


def capture(name):
    match = SCREEN.fullmatch(name)
    if match:
        try:
            return datetime.strptime(match[1], "%Y%m%d_%H%M%S"), match[2].lower()
        except ValueError:
            pass


def anchor(db, key, shot):
    """Require a single dated summary on an active, unreviewed BTC purchase."""
    queue = Queue(db)
    if key in queue.excluded or queue.links[key]:
        return
    when = shot[0]
    found = []
    for event in queue.days[when.date().isoformat()]:
        entry = queue.entries[event]
        if entry["kind"] != "Köp" or entry["asset"] != "BTC":
            continue
        for other, links in queue.links.items():
            if event not in links or len(links) != 1:
                continue
            f = queue.files[other]
            if (
                f["provider"] != "Ramp"
                or f["status"] != "Slutförd"
                or f["role"] != "Köp"
                or f["asset"] != "BTC"
                or not all(f[x] for x in ("stamp", "units", "sek", "fee_sek"))
                or not f["preview"]
            ):
                continue
            end = datetime.fromisoformat(f["stamp"])
            if not -60 <= (end - when).total_seconds() <= 3600:
                continue
            found.append((event, other))
    if len(found) != 1:
        return
    event, other = found[0]
    state = queue.checks[event]
    if (
        state["verified"]
        or state["conflict"]
        or state["stale"]
        or state["year"] in queue.marked
    ):
        return
    f = queue.files[other]
    total, units = Decimal(f["sek"]), Decimal(f["units"])
    # Another same-day purchase with the same debit or quantity makes weak screens ambiguous.
    for i in queue.days[when.date().isoformat()]:
        entry = queue.entries[i]
        if (
            i != event
            and entry["kind"] == "Köp"
            and (
                (total, "SEK") in entry["cash"]
                or entry["asset"] == "BTC"
                and units in entry["quantities"]
            )
        ):
            return
    row = db.execute(
        "SELECT original,currency,atoms,stamp FROM events WHERE id=?", (event,)
    ).fetchone()
    if (
        row["currency"] != "SEK"
        or Decimal(row["original"]) != total
        or row["atoms"] != units * 10**8
        or abs(
            (
                datetime.fromisoformat(row["stamp"])
                - datetime.fromisoformat(f["stamp"])
            ).total_seconds()
        )
        > 3600
    ):
        return
    return event, other, state["key"], f["stamp"], units, total, Decimal(f["fee_sek"])


def number(value):
    return Decimal(value.replace(" ", "").replace(",", "."))


def classify(shot, text, summary, match):
    """The filename only narrows time. Check actual on-screen evidence for each step."""
    when, source = shot
    _, _, _, stamp, units, total, fee = match
    row = ramp.receipt(summary)
    if (
        not row
        or row["stamp"][:16].replace("T", " ") != stamp
        or Decimal(row["units"]) != units
        or Decimal(row["value"]) != total
        or Decimal(row["fee"] or 0) != fee
    ):
        return
    summary = documents.clean(summary).lower()
    body = documents.clean(text).strip().lower()
    created = re.findall(
        r"^created (\d{1,2}) ([a-z]{3})\.? (\d{4}) (\d\d:\d\d)$", summary, re.MULTILINE
    )
    if (
        len(created) != 1
        or STOP.search(body)
        or not re.match(when.strftime("%H:%M") + r"\b", body)
    ):
        return
    day, month, year, clock = created[0]
    start = datetime(
        int(year), MONTHS.index(month) + 1, int(day), *map(int, clock.split(":"))
    )
    if not start <= when < datetime.fromisoformat(stamp) + timedelta(minutes=1):
        return
    elapsed = (when - start).total_seconds()
    pay = "paid with google pay" in summary
    if any(
        line not in summary.splitlines()
        for line in body.splitlines()
        if line.startswith(("rate ", "fees "))
    ):
        return
    if any(number(v) != units for v in re.findall(COIN + r" btc\b(?! *[=≈])", body)):
        return
    amounts = re.sub(r"^(?:rate |fees ).*$", "", body, flags=re.MULTILINE)
    prices = [
        number(v)
        for v in re.findall(r"(?<![\d.,])" + PRICE + r" (?:kr|sek)\b", amounts)
    ]
    if not re.search(r"\bbuy bitcoin\b", body) and any(p != total for p in prices):
        return
    if source == "swedbank":
        debits = re.findall(r"^-" + PRICE + r" (\d{4}-\d\d-\d\d)$", body, re.MULTILINE)
        if (
            pay
            and elapsed < 300
            and "reserverat belopp" in body
            and "ramp swaps ltd" in body
            and len(debits) == 1
            and number(debits[0][0]) == total
            and debits[0][1] == start.date().isoformat()
        ):
            return "Swedbank · reservation"
        return
    if source == "google play services":
        if (
            pay
            and elapsed < 300
            and prices == [total]
            and "ramp swaps ltd" in body
            and "transaktions-id" in body
            and re.search(rf"\b{int(day)} {month}\.? kl\.? {clock}\b", body)
        ):
            return "Google Pay · kortbetalning"
        return
    quantities = re.findall(r"^buy " + COIN + r" btc$", body, re.MULTILINE)
    if not quantities:
        # The amount picker also contains preset amounts and a misread currency icon.
        chosen = re.findall(
            r"^" + PRICE + r"(?: [^\n ]{1,2})? sek\b", body, re.MULTILINE
        )
        coins = re.findall(r"^buy bitcoin\n" + COIN + r"\b", body, re.MULTILINE)
        if (
            elapsed < 60
            and "buy sell swap" in body
            and "continue" in body
            and len(chosen) == len(coins) == 1
            and number(chosen[0]) == total
            and number(coins[0]) == units
        ):
            return "Ramp · beloppsval"
        return
    if len(quantities) != 1 or number(quantities[0]) != units or not prices:
        return
    if (
        elapsed < 60
        and pay
        and "order summary" in body
        and "exodus wallet" in body
        and "google pay" in body
    ):
        return "Ramp · orderöversikt"
    if (
        elapsed < 120
        and f"transaction created {clock}" in body
        and f"payment confirmed {clock}" in body
        and "crypto delivery in progress" in body
    ):
        return "Ramp · betalning bekräftad"
    order = r"^transaction id ([a-z0-9]{5,}(?:\.{2,}|…)[a-z0-9]{4,})\b"
    refs = re.findall(order, summary, re.MULTILINE)
    if (
        len(refs) == 1
        and refs == re.findall(order, body, re.MULTILINE)
        and "in progress" in body
        and created
        == re.findall(
            r"^created (\d{1,2}) ([a-z]{3})\.? (\d{4}) (\d\d:\d\d)$", body, re.MULTILINE
        )
        and "service provider ramp" in body
        and "completed -" in body
    ):
        return "Ramp · pågående leverans"


def prepare(db, key, shot, text, fact):
    """Read the other image before requesting the journal write lock."""
    if (
        not text
        or len(text) > 16000
        or fact["status"] in ("Slutförd", "Avvisad")
        or fact.get("foreign")
    ):
        return
    match = anchor(db, key, shot)
    if not match:
        return
    try:
        summary = documents.extract(archive.read(db, match[1])[1])
        role = classify(shot, text, summary, match)
    except (ValueError, OSError, ArithmeticError):
        return
    if role:
        return match, role


def link(db, key, shot, prepared, candidates):
    from . import inspection
    from .receipt_queue import AUTO

    match, role = prepared
    event = match[0]
    if (
        any(hit["id"] != event for hit in candidates)
        or capture(archive.info(db, key)["name"]) != shot
        or anchor(db, key, shot) != match
    ):
        return
    archive.manage(db, key, {"action": "link", "event": event})
    inspection.record(db, AUTO + " · Kompletterande bild · " + role, event, key)
    return event
