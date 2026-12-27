"""Suggest existing journal entries for one receipt. Read-only, and never a decision.

Every readable field must agree. A field that says something else rules the entry out, and a
field that cannot be read is named in the reason. Equal entries are all returned, so more than
one suggestion for the same asset means that the user has to choose.
"""
import json
import re
import sqlite3
from collections import defaultdict
from datetime import date, datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

from . import archive, documents, readers, statement
from .imports import TZ, digest
from .ledger import ASSETS

PROVIDERS = ("MoonPay", "Ramp", "Exodus")
# A purchase has one seller. Exodus is left out, since its history also shows coins bought elsewhere.
SELLERS = ("MoonPay", "Ramp", "Revolut", "QuickBit", "Safello")
KINDS = {"Köp": ("Köp",), "Sälj": ("Sälj",), "Inkommande": ("Köp", "Mottaget", "Egen flytt"),
         "Utgående": ("Sälj", "Avgift", "Egen flytt")}
MAX_TEXT = 400000
MAX_DAYS = 3
CENT, HALF = Decimal("0.01"), Decimal("0.5")

OCR_DIGITS = str.maketrans("OoIl", "0011")
OCR_UNITS = re.compile(r"(?<![\w.,])[0-9OoIl]+[.,][0-9OoIl]+(?=\s*(?:BTC|SOL)\b)")
UNITS_AFTER = re.compile(r"\b(BTC|SOL)\s*:?\s*(\d+[.,]\d+)(?![\d.,])(?!\s*(?:SEK|kr|EUR|USD|BTC|SOL|€|\$))", re.I)
NAMES = {"BTC": re.compile(r"\b(?:BTC|Bitcoin)\b", re.I), "SOL": re.compile(r"\b(?:SOL|Solana)\b", re.I)}
APPROXIMATE = re.compile(r"[=≈≃~]\s*$")
PER_COIN = re.compile(r"\s*(?:/|per\b)\s*(?:1\s*)?(?:BTC|SOL|Bitcoin|Solana)\b", re.I)
TOTAL = re.compile(rf"(?:{documents.PAID}|{documents.TOTAL}|{documents.PAYOUT}){documents.WITH_FEE}[\s:.]*[-+]?", re.I)

STOPPED = rf"(?:{documents.UNFINISHED}|on hold|in progress|expired|avbröts|utgången)"
OPEN_STATUS = re.compile(
    rf"(?:(?:your|din|ditt)\s+)?(?:(?:status|state|transaction|order|payment|purchase|transaktion\w*|"
    rf"betalning\w*|köp\w*)\b.{{0,30}}?\b)?{STOPPED}\b[\s.!…]*", re.I)
CONDITION = re.compile(r"\b(?:cannot|can't|can not|may|if|kan|om)\b", re.I)
QUOTE = re.compile(r"\bquote (?:refreshes|expires)\b", re.I)

LONG = re.compile(r"(?<![0-9A-Za-z])[0-9A-Za-z]{64,90}(?![0-9A-Za-z])")
SHORT = re.compile(r"(?<![0-9A-Za-z])([0-9A-Za-z]{4,})\s?(?:\.{2,}|…)\s?([0-9A-Za-z]{4,})(?![0-9A-Za-z])")
REFERENCE = re.compile(r"(?<![\w-])[0-9A-Za-z][0-9A-Za-z_-]{7,199}(?![\w-])")
ID_LABEL = re.compile(r"\b(?:id|order\w*|ref\w*|reference|kvittonummer|transaktionsnummer)\b", re.I)


def suggest(db, text):
    """Dicts with id, stamp, asset, kind and reason, best first. An empty list means no safe match."""
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        return []
    text = documents.clean(text)
    if NAMES["BTC"].search(text):
        text = re.sub(r"(?<=\d)(\s*)BIC\b", r"\1BTC", text)
    text = OCR_UNITS.sub(lambda m: m[0].translate(OCR_DIGITS), text)
    if QUOTE.search(text):
        return []
    entries = _entries(db)
    if not entries:
        return []
    issuer = _issuer(text)
    chosen = {}
    for part in _parts(text):
        receipt = _read(part, issuer)
        if not receipt:
            continue
        receipt["refs"] = _references(db, part)
        by_asset = defaultdict(list)
        for entry in entries:
            hit = _compare(receipt, entry)
            if hit:
                by_asset[entry["asset"]].append((entry, hit))
        for hits in by_asset.values():
            for entry, hit in _narrow(hits):
                old = chosen.get(entry["id"])
                if old is None or hit["order"] < old[1]["order"]:
                    chosen[entry["id"]] = entry, hit
    documented = archive.linked(db) if chosen else {}
    result = []
    for entry, hit in sorted(chosen.values(), key=lambda pair: (pair[1]["order"], pair[0]["id"])):
        notes = list(hit["notes"])
        if documented.get(entry["id"]):
            notes.append("Posten har redan ett underlag.")
        result.append(dict(id=entry["id"], stamp=entry["stamp"], asset=entry["asset"], kind=entry["kind"],
                           reason=" ".join(notes)))
    return result


# ---------------------------------------------------------------- Journal

def _query(db, sql, args=()):
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    return cursor.execute(sql, args)


def _entries(db):
    links = defaultdict(list)
    for r in _query(db, """SELECT i.event,i.txid,i.atoms,i.fee,e.source FROM inbox i
            LEFT JOIN evidence e USING(asset,txid)
            WHERE i.event IS NOT NULL AND NOT i.stale AND NOT i.conflict"""):
        links[r["event"]].append(r)
    result = []
    for r in _query(db, """SELECT * FROM events WHERE NOT cancelled
            AND kind IN ('Köp','Sälj','Mottaget','Avgift','Egen flytt') ORDER BY id"""):
        if r["asset"] not in ASSETS:
            continue
        scale = -ASSETS[r["asset"]]
        legacy = json.loads(r["legacy"]) if r["legacy"] else {}
        precision = legacy.get("precision") or {}
        units = Decimal(precision["atoms"]) if "atoms" in precision else Decimal(r["atoms"] or 0).scaleb(scale)
        fee = Decimal(precision["fee"]) if "fee" in precision else Decimal(r["fee_atoms"] or 0).scaleb(scale)
        quantities = {units, units + fee} if units else set()
        txids = {legacy["txid"]} if legacy.get("txid") else set()
        sources = [r["source"] or ""]
        for link in links[r["id"]]:
            moved, network = abs(link["atoms"] or 0), link["fee"] or 0
            if moved > network:
                quantities |= {Decimal(moved).scaleb(scale), Decimal(moved - network).scaleb(scale)}
            if not link["txid"].startswith("fil-"):
                txids.add(link["txid"])
            sources.append(link["source"] or "")
        cash = set()
        # Fees and own transfers hold the value of the fee, not an amount from a receipt.
        if r["kind"] in ("Köp", "Sälj", "Mottaget"):
            original = Decimal(r["original"] or 0)
            if original:
                cash.add((original, r["currency"]))
                if r["kind"] == "Sälj" and r["currency"] == "SEK":
                    cash.add((original - Decimal(r["fee_value"] or 0), "SEK"))
            if r["currency"] != "SEK" and r["verified"]:
                cash.add((Decimal(r["sek"] or 0), "SEK"))
        result.append(dict(id=r["id"], stamp=r["stamp"], asset=r["asset"], kind=r["kind"], txids=txids,
                           quantities={q for q in quantities if q > 0}, cash={c for c in cash if c[0] > 0},
                           sellers={name for name in SELLERS for s in sources if s.startswith(name)},
                           sources=sources))
    return result


def _references(db, text):
    """Entries whose saved import has an order number printed on the receipt: {id: provider}."""
    tokens = {}
    for line in text.splitlines():
        for m in REFERENCE.finditer(line):
            token = m[0]
            if re.search(r"\d", token) and (re.search("[A-Za-z]", token) or ID_LABEL.search(line[:m.start()])):
                tokens[token] = None
    found = {}
    for token in list(tokens)[:300]:
        for source in PROVIDERS:
            for ref in dict.fromkeys((token, token.lower())):
                for ending in ("", readers.FEE_REF) if source == "Exodus" else ("",):
                    for asset in ASSETS:
                        for r in _query(db, """SELECT i.event FROM receipts r JOIN inbox i USING(asset,txid)
                                WHERE r.fingerprint=? AND i.event IS NOT NULL AND NOT i.stale AND NOT i.conflict""",
                                        (digest([source, asset, ref + ending]),)):
                            found[r["event"]] = source
    return found


# ---------------------------------------------------------------- Receipt

def _issuer(text):
    source = documents.provider(text)
    if source == "Kvitto":
        named = {m[1].lower() for m in re.finditer(r"\bservice provider\s*:?\s*(ramp|moonpay)\b", text, re.I)}
        if len(named) == 1:
            source = {"ramp": "Ramp", "moonpay": "MoonPay"}[named.pop()]
    return source


def _parts(text):
    """One text per transaction, so that amounts and dates never mix between rows in a list."""
    rows = [line for line in text.splitlines() if documents.DATE.search(line)
            and (documents.QUANTITY.search(line) or documents.ROW.match(line))]
    different = {(tuple(m[0] for m in documents.QUANTITY.finditer(line)) or documents.ROW.match(line)[0],
                  documents.DATE.search(line)[0]) for line in rows}
    return rows if len(different) > 1 else [text]


def _days(m):
    """([possible days], exact Swedish time or None)."""
    try:
        day, exact = documents.moment(m)
    except (ValueError, OverflowError):
        g = m.groupdict()
        if g["clock"]:
            # An unknown time zone or impossible clock still leaves the day.
            bare = documents.DATE.search(m[0][:m.start("clock") - m.start()])
            return _days(bare) if bare and not bare["clock"] else ([], None)
        if not g["ny"]:
            return [], None
        try:
            return [date(int(g["ny"]), int(g[a]), int(g[b])) for a, b in (("nb", "na"), ("na", "nb"))], None
        except ValueError:
            return [], None
    if exact and exact.tzinfo:
        exact = exact.astimezone(TZ).replace(tzinfo=None)
        day = exact.date()
    return [day], exact


def _dates(lines):
    usual, trade = [], []
    for i, line in enumerate(lines):
        found = list(documents.DATE.finditer(line))
        label = line
        if found and not line[:found[0].start()].strip() and i and not re.search(r"\d", lines[i-1]):
            label = lines[i-1] + " " + line
        if found and not documents.WRONG_DATE.search(label):
            (trade if documents.TRADE_DATE.search(label) else usual).extend(found)
    days, times, unclear = set(), [], False
    for m in trade or usual:
        options, exact = _days(m)
        days.update(options)
        unclear = unclear or len(options) > 1
        if exact:
            times.append(exact)
    return days, times, unclear


def _quantities(lines):
    found = defaultdict(set)
    for line in lines:
        row = documents.ROW.match(line)
        if row and not documents.QUANTITY.search(line):
            pairs = [(row[1], row[3], row.start(3), row.end(3))]
        elif documents.BALANCE.search(line) or documents.RATE.match(line) or (
                documents.FEE_WORD.search(line) and not documents.BOUNDED.search(line)):
            continue
        else:
            pairs = [(m[2], m[1], m.start(), m.end()) for m in documents.QUANTITY.finditer(line)]
            if not pairs and not re.search("[=≈≃~]", line):
                pairs = [(m[1], m[2], m.start(), m.end()) for m in UNITS_AFTER.finditer(line)]
        for name, raw, start, end in pairs:
            asset = readers.ASSET_NAMES.get(readers.norm(name))
            raw = raw.lstrip("+-")
            before = line[:start]
            if (not asset or not re.fullmatch(r"\d+(?:[.,]\d+)?", raw)
                    or re.fullmatch(r"[1-9]\d{0,2},\d{3}", raw)  # Swedish decimals or English thousands.
                    or re.search(r"(?:\bper|/|\bà)\s*$", before, re.I)
                    or re.match(r"\s*[=≈≃~]", line[end:])
                    or re.search(r"\d $", before)):  # A split number.
                continue
            value = Decimal(raw.replace(",", "."))
            if value:
                found[asset].add(value)
    return found


def _cash(lines):
    """Labelled totals and other amounts. Rates, fees, balances and estimates are never compared."""
    totals, others = set(), set()
    for line in lines:
        total = TOTAL.match(line)
        if documents.BALANCE.search(line) or documents.ESTIMATE.search(line) or (
                documents.FEE_WORD.search(line) and not documents.BOUNDED.search(line)) or (
                documents.RATE.match(line) and not total):
            continue
        for m in documents.CASH.finditer(line):
            if APPROXIMATE.search(line[:m.start()]) or PER_COIN.match(line[m.end():]):
                continue
            try:
                value, currency = statement.cash(m[0])
            except (ValueError, ArithmeticError):
                continue
            if value and currency:
                (totals if total and m.start() == total.end() else others).add((value, currency))
    return totals, others


def _identifiers(lines):
    """Printed ids, and ids that only count when they hit since they were repaired or joined."""
    sure, repaired = {"BTC": set(), "SOL": set()}, {"BTC": set(), "SOL": set()}

    def add(target, raw):
        for asset, pattern in readers.TXID.items():
            value = raw.lower() if asset == "BTC" else raw
            if pattern.fullmatch(value):
                target[asset].add(value)

    for i, line in enumerate(lines):
        for m in LONG.finditer(line):
            add(sure, m[0])
            add(repaired, m[0].translate(OCR_DIGITS))
        tail = re.search(r"(?<![0-9A-Za-z])[0-9A-Za-z]{8,}$", line)
        joined = tail[0] if tail else ""
        for below in lines[i+1:i+5] if joined else ():
            if not re.fullmatch("[0-9A-Za-z]{4,}", below):
                break
            joined += below
            add(repaired, joined)
            add(repaired, joined.translate(OCR_DIGITS))
    short = {m.groups() for line in lines for m in SHORT.finditer(line) if re.search(r"\d", m[0])}
    return sure, repaired, short


def _unfinished(lines, row):
    if row:
        return bool(re.search(rf"\b{STOPPED}\b", lines[0], re.I))
    return any(OPEN_STATUS.fullmatch(line) and not CONDITION.search(line) for line in lines)


def _read(text, issuer):
    lines = [re.sub(" {2,}", "  ", line.strip()) for line in text.splitlines() if line.strip()]
    if not lines or _unfinished(lines, len(lines) == 1):
        return None
    days, times, unclear = _dates(lines)
    kind = documents.receipt_kind(lines)
    sure, repaired, short = _identifiers(lines)
    # Dates and percentages must not be mistaken for amounts.
    lines = [re.sub(r"\(?(?<![\d.,])\d+(?:[.,]\d+)?\s*%\)?", "", documents.DATE.sub(" ", line)).strip() for line in lines]
    lines = [line for line in lines if line]
    paired = documents.fields(lines)
    loose = [line for line in lines if documents.is_value(line) and not any(line in other for other in paired)]
    quantities = _quantities(paired + loose)
    totals, others = _cash(paired)
    fee = documents.receipt_fee(paired)
    derived = set()
    if fee:
        for value, currency in totals:
            if currency == fee[1]:
                derived |= {(value - fee[0], currency)} if kind != "Sälj" else set()
                derived |= {(value + fee[0], currency)} if kind != "Köp" else set()
        if not totals and kind != "Sälj":
            derived = {(value + fee[0], currency) for value, currency in others if currency == fee[1]}
    named = {asset for asset, pattern in NAMES.items() if any(pattern.search(line) for line in lines)}
    return dict(issuer=issuer, kind=kind, days=days, times=times, unclear=unclear, sure=sure, repaired=repaired,
                short=short, quantities=quantities, assets=set(quantities) or named, totals=totals, others=others,
                loose=set().union(*_cash(loose)), derived=derived)


# ---------------------------------------------------------------- Comparison

def _digits(value):
    return len(value.normalize().as_tuple().digits)


def _same_units(shown, booked):
    """'exact', 'rounded' or ''. Rounding needs three figures to say anything."""
    if shown == booked:
        return "exact"
    for rough, fine in ((shown, booked), (booked.normalize(), shown)):
        if _digits(rough) < 3 or rough.as_tuple().exponent <= fine.normalize().as_tuple().exponent:
            continue
        step = Decimal(1).scaleb(rough.as_tuple().exponent)
        if rough in (fine.quantize(step, ROUND_HALF_UP), fine.quantize(step, ROUND_DOWN)):
            return "rounded"
    return ""


def _same_cash(shown, booked):
    gap = abs(shown - booked)
    if gap <= CENT:
        return "exact"
    whole = shown.as_tuple().exponent >= 0 or booked == booked.to_integral_value()
    return "rounded" if whole and gap <= HALF and booked >= 50 else ""


def _units(receipt, entry):
    shown = receipt["quantities"].get(entry["asset"])
    if not shown or not entry["quantities"]:
        return "unknown"
    grades = {_same_units(a, b) for a in shown for b in entry["quantities"]}
    return "exact" if "exact" in grades else "rounded" if "rounded" in grades else "conflict"


def _money(receipt, entry):
    """(grade, currency). The grade is exact, rounded, fee, loose, unknown or conflict."""
    def grade(amounts):
        best = None
        for value, currency in amounts:
            for booked, unit in entry["cash"]:
                same = currency == unit and _same_cash(value, booked)
                if same == "exact":
                    return same, unit
                if same:
                    best = same, unit
        return best

    hit = grade(receipt["totals"])
    if hit:
        return hit
    for amounts, label in ((receipt["others"] | receipt["loose"], "loose"), (receipt["derived"], "fee")):
        hit = grade(amounts)
        if hit:
            return (label if hit[0] == "exact" else "rounded"), hit[1]
    currencies = {currency for _, currency in entry["cash"]}
    readable = {currency for _, currency in receipt["totals"] | receipt["others"]}
    # A wallet shows today's value of a transfer, which is not what was paid.
    market = receipt["kind"] in ("Inkommande", "Utgående") or receipt["issuer"] == "Exodus" and not receipt["totals"]
    return ("conflict" if currencies & readable and not market else "unknown"), ""


def _date(receipt, entry):
    """(grade, days apart)."""
    if not receipt["days"]:
        return "unknown", 0
    if len(entry["stamp"]) == 7:
        return ("month" if entry["stamp"] in {f"{d:%Y-%m}" for d in receipt["days"]} else "conflict"), 0
    booked = date.fromisoformat(entry["stamp"][:10])
    gap = min(abs((d - booked).days) for d in receipt["days"])
    return ("near" if gap <= 1 else "far" if gap <= MAX_DAYS else "conflict"), gap


def _seconds(receipt, entry):
    if not receipt["times"] or len(entry["stamp"]) < 16:
        return 86400 * 9
    booked = datetime.fromisoformat(entry["stamp"])
    return min(abs((t - booked).total_seconds()) for t in receipt["times"])


def _misread(printed, saved):
    return len(printed) == len(saved) and sum(a != b for a, b in zip(printed, saved)) <= 4


def _compare(receipt, entry):
    asset = entry["asset"]
    units, (money, currency), (day, gap) = _units(receipt, entry), _money(receipt, entry), _date(receipt, entry)
    wrong_kind = bool(receipt["kind"]) and entry["kind"] not in KINDS[receipt["kind"]]
    printed = receipt["sure"][asset]
    same_id = entry["txids"] & (printed | receipt["repaired"][asset])
    reference = receipt["refs"].get(entry["id"])
    seconds = _seconds(receipt, entry)
    if same_id or reference:
        notes = ["Samma transaktions-ID." if same_id else f"Samma ordernummer från {reference}."]
        differs = [label for label, bad in (("antalet", units == "conflict"), ("beloppet", money == "conflict"),
                                            ("datumet", day == "conflict"), ("händelsen", wrong_kind)) if bad]
        if differs:
            notes.append("Kontrollera " + " och ".join(differs) + " mot kvittot, uppgifterna skiljer sig.")
        return dict(certain=True, short=False, gap=gap, order=(0, len(differs), gap, seconds), notes=notes)

    if asset not in receipt["assets"] or wrong_kind or "conflict" in (units, money, day):
        return None
    if printed and entry["txids"] and not any(_misread(a, b) for a in printed for b in entry["txids"]):
        return None
    if (receipt["issuer"] in ("MoonPay", "Ramp") and entry["sellers"] and receipt["issuer"] not in entry["sellers"]):
        return None

    shown = receipt["quantities"].get(asset, set())
    same_units, same_money = units in ("exact", "rounded"), money != "unknown"
    # Labelled totals only. A lone amount can be a discount or a part of the price.
    paid = money == "exact" and len(receipt["totals"]) == 1
    clear_day = day == "near" and not receipt["unclear"]
    if same_units and same_money:
        if units == "exact" and money != "rounded":
            safe = day != "unknown" or max(map(_digits, shown)) >= 4
        else:
            safe = clear_day
    elif same_units:
        safe = (units == "exact" and len(shown) == 1 and max(map(_digits, shown)) >= 3
                and clear_day and len(receipt["days"]) == 1)
    else:
        safe = (paid and units == "unknown" and not shown and clear_day and gap == 0
                and len(receipt["days"]) == 1 and len(receipt["assets"]) == 1 and bool(receipt["kind"]))
    if not safe:
        return None

    short = any(txid.lower().startswith(a.lower()) and txid.lower().endswith(b.lower())
                for a, b in receipt["short"] for txid in entry["txids"])
    matched = []
    if same_units:
        matched.append(f"samma antal {asset}" + (" efter avrundning" if units == "rounded" else ""))
    if same_money:
        matched.append(f"samma belopp i {currency}" + {"rounded": " efter avrundning",
                       "fee": " när avgiften räknas bort eller läggs till"}.get(money, ""))
    if day == "month":
        matched.append("samma månad")
    elif day != "unknown":
        matched.append("samma dag" if not gap else "en dags skillnad" if gap == 1 else f"{gap} dagars skillnad")
    if short:
        matched.append("samma början och slut på transaktions-ID")
    sentence = ", ".join(matched)
    notes = [sentence[0].upper() + sentence[1:] + "."]
    if any(s.startswith(receipt["issuer"]) for s in entry["sources"]):
        notes.append(f"Båda kommer från {receipt['issuer']}.")
    missing = [label for label, gone in (("antalet", not same_units), ("beloppet", not same_money),
                                         ("datumet", day == "unknown")) if gone]
    if missing:
        notes.append("Kunde inte jämföra " + " och ".join(missing) + ".")
    if receipt["unclear"]:
        notes.append("Kvittots datum kan läsas på två sätt.")
    if day == "month":
        notes.append("Journalposten saknar dag.")
    if not receipt["kind"]:
        notes.append("Kvittot visar inte säkert om det är köp, sälj eller flytt.")
    weak = (units != "exact") + (money not in ("exact", "loose")) + (day != "near") + receipt["unclear"]
    return dict(certain=False, short=short, gap=gap, order=(1, weak, gap, seconds), notes=notes)


def _narrow(hits):
    """Keep every entry that the receipt cannot tell apart, and say so."""
    for key in ("certain", "short"):
        if any(hit[key] for _, hit in hits):
            hits = [pair for pair in hits if pair[1][key]]
    if any(not hit["gap"] and hit["order"][1] == 0 for _, hit in hits):
        # Clearly later purchases are other purchases. One day can be a time zone, so it stays.
        hits = [pair for pair in hits if pair[1]["certain"] or pair[1]["gap"] <= 1]
    if len(hits) > 1:
        for _, hit in hits:
            hit["notes"].insert(0, f"{len(hits)} möjliga poster. Välj själv rätt post.")
    return hits


def archive_fields(text):
    """Classify older completed Ramp summaries without treating rounded values as an import."""
    try:
        rows = documents.suggestions(text)
    except ValueError:
        clean = documents.clean(text)
        completed = re.findall(r"^\s*completed\s+([^\n]+)$", clean, re.I | re.M)
        if (len(completed) != 1 or QUOTE.search(clean) or "next transaction" in clean.lower()
                or not re.search(r"\btransaction completed\b", clean, re.I)
                or not re.search(r"\bramp swaps\b", clean, re.I)
                or not re.search(r"^\s*bought\s+\d+[.,]\d+\s+btc\s*$", clean, re.I | re.M)
                or not re.search(r"\bfees in total\b", clean, re.I)
                or re.search(rf"\b{STOPPED}\b", clean, re.I)):
            raise
        when = documents.instant(list(documents.DATE.finditer(completed[0])))
        if when is None:
            raise
        return "Ramp", [dict(asset="BTC", stamp=datetime.fromtimestamp(when, TZ).isoformat())]
    return ("Ramp" if rows and rows[0].get("ramp") else documents.provider(text)), rows
