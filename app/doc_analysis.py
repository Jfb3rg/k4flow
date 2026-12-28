"""Describe one document from its local OCR text. Pure text analysis: no database, files or network.

Every field stands on its own evidence. What cannot be read safely is left empty or 'Okänd', and a
text with several transactions gives no transaction fields at all. No raw text is returned.
"""
import re
from datetime import datetime
from decimal import Decimal

from . import documents, ramp, readers, receipt_match
from .imports import digest

UNKNOWN = "Okänd"
SELLERS = ("MoonPay", "Ramp", "Safello")
CASH_ROLES = ("Bank", "Påfyllning", "Kortbetalning")

BANKS = (r"swedbank|seb|handelsbanken|nordea|danske bank|länsförsäkringar(?: bank)?|ica banken|skandiabanken|skandia|"
         r"sbab|sparbanken(?: \w+)?|lunar|marginalen bank|resurs bank|forex bank|ikano bank")
# Words from a bank's own ledger. A merchant or an exchange does not print them.
LEDGER = re.compile(r"\b(?:bokföringsda(?:g|tum)|bokförd|reskontra\w*|transaktionsdag|valutadag|kontohändelser?)\b", re.I)
TOPUP = re.compile(r"\b(?:top(?:ped)?[ -]?up|påfyllning\w*|fyllt? på|added money|money added)\b", re.I)
CARD = re.compile(r"\b(?:card (?:payment|purchase)|kortbetalning\w*|kortköp\w*|(?:paid|payment) (?:by|with) card|betal\w+ med kort)\b",
                  re.I)
CARD_NUMBER = re.compile(r"\b(?:card|kort|visa|mastercard)\b.*(?:[•*·.xX]{2,}\s?)\d{4}\b", re.I)
REVOLUT = re.compile(r"\brevolut\b", re.I)
BUTTONS = re.compile(r"(?:(?:send|receive|buy|sell|swap|exchange|stake|skicka|ta emot|köp|sälj|byt)\b\W*)+", re.I)
MOVED = re.compile(rf"({documents.WEAK['send']}|{documents.WEAK['receive']})\s+(?:BTC|SOL|Bitcoin|Solana)", re.I)
RATE = re.compile(rf"\b1 ?(?:BTC|SOL|Bitcoin|Solana)\s*[=≈~]\s*({documents.CASH.pattern})", re.I)
# "•• 1234 500,00 kr" is a card number and an amount, not 1 234 500,00.
GLUED = re.compile(r"(?<!\d)\d{4,} \d{3}(?!\d)")

STATES = {
    "Slutförd": r"completed?|success(?:ful(?:ly)?)?|succeeded|executed|slutför(?:d|t|des)|genomför(?:d|t|des)|utför(?:d|t|des)|"
                r"lyckades|klar|bokförd",
    "Pågår": r"pending|processing|in progress|on hold|väntar|väntande|pågår|pågående|(?:under behandling|behandlas)|reservera[dt]",
    "Avvisad": r"declined|failed|unsuccessful|rejected|cancell?ed|refunded|reverted|expired|(?:av|miss)lyckad|"
               r"(?:avvisa|neka|makulera|återbetala)(?:d|t|des|ts)|misslyckat|misslyckades|misslyckats|avbru(?:ten|tet|tits)|avbröts|"
               r"utgången|(?:ej|inte) (?:genomförd|genomfört|godkänd|godkänt)",
}
SUBJECT = (r"(?:(?:your|the|din|ditt)\s+)?(?:(?:card|bank)\s+)?(?:transaction|order|payment|purchase|transfer|top[ -]?up|"
           r"transaktion|betalning|kortbetalning|köp|överföring|påfyllning|insättning|uttag)(?:e[nt])?")
STATUS_LABEL = r"(?:\w+\s+)?(?:status|state)"
STATE_LINES = {name: re.compile(
    rf"(?P<label>{STATUS_LABEL}\b[\W_]*)?(?:{SUBJECT}\b[\W_]*)?(?:(?:was|is|has been|har|är|blev)\s+)?(?:{words})\b"
    + (r"(?:\s+(?:on|at|den|kl))?\W*" if name == "Slutförd" else r"(?:\s*[-–·:,(].*|\s+(?:by|av|due to|på grund av)\b.*|\W*)"),
    re.I) for name, words in STATES.items()}

ID_LABEL = re.compile(
    r"\W*(?:(?:moonpay|ramp|revolut|safello|exodus|your|ditt)\s+)?(?:(?:order|purchase|payment|transaction|transaktions?|köp|betalnings?|tx)"
    r"[ -]?(?:id|no|nr|number|nummer|reference|referens|ref|hash)\b|order\s*(?=#)|tx(?:id|hash)\b)[\s:.#]*", re.I)
FOREIGN_HASH = re.compile(r"\b(?:block|merkle|address|adress|public key|contract|checksum)\b", re.I)
TOKEN = re.compile(r"[0-9A-Za-z][0-9A-Za-z_-]*")
CUT = re.compile(r"\s?(?:\.{2,}|…|[*•])")
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
PART_OF_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){2,3}(?:-[0-9a-f]*)?|.*-", re.I)


def analyze(text):
    """JSON-safe dict with provider, role, status, stamp, sek, fee_sek, fee_units, asset, units and refs.

    Numbers are plain decimal strings without trailing zeros. '0' means that the document says zero, and
    an empty string that nothing could be read safely.
    """
    result = dict(provider=UNKNOWN, role=UNKNOWN, status=UNKNOWN, stamp="", sek="", fee_sek="", fee_units="",
                  asset="", units="", refs=[])
    if not isinstance(text, str) or not text.strip() or len(text) > receipt_match.MAX_TEXT:
        return result
    # No printed line is this long, and the shared patterns are slow on one that is.
    text = "\n".join(line for line in documents.clean(text).splitlines() if len(line) <= 2000)
    if receipt_match.NAMES["BTC"].search(text):
        text = re.sub(r"(?<=\d)(\s*)BIC\b", r"\1BTC", text)
    text = receipt_match.OCR_UNITS.sub(lambda m: m[0].translate(receipt_match.OCR_DIGITS), text)
    cells = [cell.strip() for line in text.splitlines() for cell in re.split(" {3,}", line) if cell.strip()]
    lines = [re.sub(" {2,}", "  ", line.strip()) for line in text.splitlines() if line.strip()]
    issuer = _issuer(text, cells)
    if receipt_match.QUOTE.search(text) or re.search(r"\bnext transaction\b", text, re.I) or len(receipt_match._parts(text)) > 1:
        # A price quote is not a transaction, and a list is more than one.
        return dict(result, provider=issuer)

    amounts = _amount_lines(lines, issuer)
    asset, units, fee_units, negative = _crypto(amounts)
    kind = _kind(lines, amounts, issuer)
    provider, role = _role(cells, amounts, issuer, kind, asset)
    if (role == "Mottaget" and negative) or (role == "Skickat" and re.search(r"(?<!\S)\+\s?\d[\d.,]*\s*(?:BTC|SOL)\b", text)):
        role = UNKNOWN
    result.update(provider=provider, role=role, status=_status(cells), stamp=_stamp(lines), refs=_refs(cells))

    if role == "Sälj" and result["status"] != "Slutförd":
        result["role"] = role = UNKNOWN
    if role in CASH_ROLES:
        fee = _fee(amounts)
        sek = _payment(amounts, fee)
    else:
        result.update(asset=asset, units=_text(units), fee_units=_text(fee_units))
        fee, sek = _fee(amounts), None
        if role in ("Köp", "Sälj") or provider != "Exodus" and role == UNKNOWN:
            # Wallets show today's value of a transfer, which is not what was paid.
            value = documents.receipt_value(amounts, "Sälj" if kind == "Sälj" else "Köp")
            sek = value[0] if value and value[1] == "SEK" else None
    if role == "Köp":
        exact = _ramp(text)
        if exact:
            sek, fee = Decimal(exact["value"]), Decimal(exact["fee"] or 0)
        elif not _adds_up(amounts, units, sek, fee):
            sek = fee = None
            result["units"] = ""
    if sek is not None and fee is not None and fee >= sek:
        sek = fee = None
    result.update(sek=_text(sek), fee_sek=_text(fee))
    from . import purchase_fx
    if not TOPUP.search(text):
        purchase_fx.extract(result, lines, amounts)
    return result


def _text(value):
    return "" if value is None else readers.text_of(value) or "0"


# ---------------------------------------------------------------- Provider, role and status

def _titled(cells, name):
    """The name heads a line of its own, and is not the value of a field such as 'Från' or 'Payment method'."""
    for i, cell in enumerate(cells):
        heading = cells[i-1] if i and len(cells[i-1].split()) <= 4 and not re.search(r"\d", cells[i-1]) else ""
        if documents.COUNTERPART.search(heading):
            continue
        if re.fullmatch(rf"(?:©\s*)?(?:{name})(?:\s+(?:ab|bank))*(?:\s+\(publ\))?(?:\s+{documents.DOCUMENT})?\W*", cell, re.I):
            return True
    return False


def _issuer(text, cells):
    found = {receipt_match._issuer(text)} - {"Kvitto"}
    site = any(re.search(r"(?<![\w-])safello\.(?:com|se)\b", cell, re.I) and not documents.COUNTERPART.search(cell) for cell in cells)
    if site or _titled(cells, "safello"):
        found.add("Safello")
    return found.pop() if len(found) == 1 else UNKNOWN


def _kind(lines, amounts, issuer):
    """The event as documents names it. Status is judged separately, so a declined purchase is still a purchase."""
    lines = [line for line in lines if not any(p.fullmatch(_undated(line)) for p in STATE_LINES.values())
             and not re.fullmatch(rf"{STATUS_LABEL}\W*", line, re.I)
             and not re.fullmatch(rf"\W*(?:{documents.UNFINISHED})\W*", line, re.I)]
    lines = [TOPUP.sub(" ", CARD.sub(" ", line)) for line in lines]
    if issuer == "Exodus":
        lines = [re.sub(r"^(?:receiving|tar emot)\b", "Received", re.sub(r"^(?:sending|skickar)\b", "Sent", line, flags=re.I),
                        flags=re.I) for line in lines]
        lines = [MOVED.sub(r"\1", line) for line in lines if not BUTTONS.fullmatch(line)]
    kind = documents.receipt_kind(lines)
    if issuer not in SELLERS or kind in ("Köp", "Sälj"):
        return kind
    # "You bought ... we sent it to your wallet" is one purchase. Only a seller can be read that way.
    moves = {"Inkommande", "Utgående"}
    trade = documents.receipt_kind([line for line in lines if not (
        documents.events(line, documents.STRONG) | documents.events(line, documents.WEAK)) & moves])
    sold = any("Sälj" in documents.events(line, documents.STRONG) for line in lines)
    paid = any(re.match(rf"(?:{documents.PAID})\b", line, re.I) and documents.CASH.search(line) for line in amounts)
    if not trade and paid and not sold and any(documents.QUANTITY.search(line) for line in lines):
        return "Köp"
    return trade or (kind if issuer == "Safello" else "")


def _role(cells, amounts, issuer, kind, asset):
    whole = "\n".join(cells)
    quantity = any(documents.QUANTITY.search(line) for line in amounts)
    card = any(CARD.search(cell) for cell in cells)
    if not quantity and not (kind == "Köp" and issuer != UNKNOWN and (asset or not card)
                             and not LEDGER.search(whole) and not TOPUP.search(whole)):
        # The merchant is often the largest name on a payment, so the issuer alone proves nothing here.
        revolut = bool(REVOLUT.search(whole))
        bank = _titled(cells, BANKS)
        if LEDGER.search(whole) or bank and not (revolut and TOPUP.search(whole)):
            return "Bank", "Bank"
        payer = "Revolut" if revolut else UNKNOWN
        if TOPUP.search(whole):
            return payer, "Påfyllning"
        spent = any(re.match(rf"-\s?(?:{documents.CASH.pattern})", line, re.I) for line in amounts)
        if card or spent and any(CARD_NUMBER.search(cell) for cell in cells):
            return payer, "Kortbetalning"
    role = {"Köp": "Köp", "Sälj": "Sälj", "Inkommande": "Mottaget", "Utgående": "Skickat"}.get(kind, UNKNOWN)
    if not asset and issuer not in (*SELLERS, "Exodus"):
        role = UNKNOWN  # Bought or sent what?
    return issuer, role


def _undated(line):
    return documents.DATE.sub("", line).strip()


def _status(cells):
    """One clear status. A labelled one wins, and contradictions are unknown."""
    labelled, plain = set(), set()
    cells = [_undated(cell) for cell in cells]
    for i, cell in enumerate(cells):
        after = i and re.fullmatch(rf"{STATUS_LABEL}\W*", cells[i-1], re.I)
        for name, pattern in STATE_LINES.items():
            m = pattern.fullmatch(re.sub(r"^[\W_]+", "", cell))
            if m:
                (labelled if after or m["label"] else plain).add(name)
    found = labelled or plain
    return found.pop() if len(found) == 1 else UNKNOWN


def _stamp(lines):
    """Local time to the minute. A bare day is not a time, so it is never shown as noon."""
    found = documents.receipt_time(lines)
    if found is None:
        return ""
    # receipt_time only uses a separate clock if there is exactly one distinct time.
    separate = {line.lower(): m for line in lines if (m := documents.TIME.fullmatch(line))}
    clocks = [None]
    if len(separate) == 1:
        clocks.extend(separate.values())
    printed = set()
    for m in (m for line in lines for m in documents.DATE.finditer(line)):
        for clock in clocks:
            try:
                exact = documents.moment(m, clock)[1]
                printed.add(readers.when(exact) if exact else None)
            except (ValueError, OverflowError):
                continue
    if found not in printed:
        return ""
    return datetime.fromtimestamp(found, readers.TZ).strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------- Amounts

def _amount_lines(lines, issuer):
    """Labels joined with their values. Dates and percentages must not be mistaken for amounts."""
    result = []
    for line in lines:
        line = re.sub(r"\(?(?<![\d.,])\d+(?:[.,]\d+)?\s*%\)?", "", documents.DATE.sub(" ", line)).strip()
        line = re.sub(r"\bSEK\s*-\s*(?=\d)", "SEK ", line, flags=re.I)
        line = re.sub(r"^fees in total\b", "Total fees", line, flags=re.I)
        if issuer == "MoonPay":
            line = re.sub(r"^(Total|Network fee|MoonPay fee|Ecosystem fee) +kr *(?=[0-9])",
                          r"\1 SEK ", line, flags=re.I)
        if issuer == "Ramp":
            line = re.sub(rf"^for (?={documents.CASH.pattern}$)", "Total paid ", line, flags=re.I)
        if line and not GLUED.search(line):
            result.append(line)
    return documents.fields(result)


def _crypto_fee(line):
    return bool(documents.FEE_WORD.search(line) and not documents.BOUNDED.search(line) and documents.QUANTITY.search(line))


def _decimal(raw, asset):
    raw = documents.proposal(asset, "", raw, None, None, None)["units"]
    try:
        readers.atoms_of(raw, asset)
        return readers.number(raw)
    except ValueError:
        return None


def _crypto(lines):
    """(asset, units, network fee, minus sign). Units never include a fee that is printed separately."""
    fees = [line for line in lines if _crypto_fee(line)]
    rest = [line for line in lines if not _crypto_fee(line)]
    sure = [line for line in rest if not re.search(r"[≈≃~]\s*[\d.,]+\s*(?:BTC|SOL)\b", line, re.I)]
    asset, raw = documents.quantity(sure)
    named = {a for a, pattern in receipt_match.NAMES.items() if any(pattern.search(line) for line in rest)}
    if not asset and len(named) == 1 and not any(documents.BALANCE.search(line) for line in rest):
        asset = min(named)
    if not asset:
        return "", None, None, False
    found = {(readers.asset_of(m[2]), _decimal(m[1].lstrip("+-"), asset)) for line in fees for m in documents.QUANTITY.finditer(line)}
    fee = None
    if len(found) == 1 and not any(documents.ESTIMATE.search(line) for line in fees):
        coin, value = found.pop()
        fee = value if coin == asset else None
    if not raw and fee:
        # "Sent 0.1, fee 0.01, total 0.11" is one transfer of 0.1.
        parts = [line for line in sure if not receipt_match.TOTAL.match(line)]
        coin, part = documents.quantity(parts)
        totals = {_decimal(m[1].lstrip("+-"), asset) for line in sure if line not in parts for m in documents.QUANTITY.finditer(line)}
        net = _decimal(part.lstrip("-"), asset) if coin == asset and part else None
        if net and totals == {net + fee}:
            raw = part
    units = _decimal(raw.lstrip("-"), asset) if raw else None
    if fee is not None and units is not None and fee >= units:
        units = fee = None
    return asset, units, fee, raw.startswith("-")


def _fee(lines):
    """Sum of the fees in SEK, or None. A fee in crypto with a value beside it is an estimate of an unknown part."""
    crypto = [line for line in lines if _crypto_fee(line)]
    if any(documents.CASH.search(line) for line in crypto):
        return None
    fee = documents.receipt_fee([line for line in lines if line not in crypto])
    return fee[0] if fee and fee[1] == "SEK" else None


def _payment(lines, fee):
    """The amount of a payment: a labelled total, else the only amount if no fee could be on top of it."""
    totals, others = ({value for value, currency in found if currency == "SEK"} for found in receipt_match._cash(lines))
    if totals:
        return totals.pop() if len(totals) == 1 else None
    charged = any(documents.FEE_WORD.search(line) and re.search("[1-9]", line) for line in lines)
    return others.pop() if len(others) == 1 and not charged and not fee else None


def _ramp(text):
    try:
        # The strict reader wants every field once, but a scan may hold the same page twice.
        return ramp.receipt("\n".join(dict.fromkeys(line.strip() for line in text.splitlines())))
    except ValueError:
        return None  # Older and unfinished receipts are read field by field instead.


def _adds_up(lines, units, sek, fee):
    """False when units, rate, fee and total contradict each other, so that one of them must be misread."""
    rates = {documents.money(m[1]) for line in lines for m in RATE.finditer(line)} - {None}
    if not units or sek is None or fee is None or len(rates) != 1:
        return True
    rate, currency = rates.pop()
    # Older receipts round the units.
    rounding = rate.scaleb(units.as_tuple().exponent)
    return currency != "SEK" or abs(units * rate + fee - sek) <= 1 + sek / 100 + rounding


# ---------------------------------------------------------------- References

def _refs(cells):
    """Fingerprints of complete order and transaction ids, equal for the same id whoever printed it."""
    found = set()
    for i, cell in enumerate(cells):
        if not FOREIGN_HASH.search(cell) and not (i and FOREIGN_HASH.search(cells[i-1])):
            found.update(_txid(m, cell, cells[i+1:i+6]) for m in TOKEN.finditer(cell))
        label = ID_LABEL.match(cell)
        if label and label.end() < len(cell):
            found.add(_order(cell[label.end():], cells[i+1:i+4]))
        elif label and i+1 < len(cells) and not ID_LABEL.match(cells[i+1]):
            found.add(_order(cells[i+1], cells[i+2:i+5]))
    return sorted(digest(value) for value in found - {None})


def _whole(m, cell):
    return not CUT.match(cell, m.end()) and not re.search(r"(?:\.{2,}|…|[*•])\s?$", cell[:m.start()])


def _txid(m, cell, below):
    """A transaction id on one line or wrapped over the next ones. An unclear end is not an id."""
    if len(m[0]) < 8 or not _whole(m, cell):
        return None
    joined, hits = m[0], []
    for part in ("", *(below if m.end() == len(cell) else ())):
        if part and not re.fullmatch("[0-9A-Za-z]+", part):
            if CUT.search(part):
                return None
            break
        joined += part
        # Only 0 and 1 can be meant by O, I and l in a hexadecimal id.
        value = joined.translate(receipt_match.OCR_DIGITS).lower()
        if readers.TXID["BTC"].fullmatch(value):
            return value
        if readers.TXID["SOL"].fullmatch(joined):
            hits.append(joined)
    if len(hits) > 1:
        hits = [value for value in hits if len(value) in (87, 88)]  # 64 bytes in base58.
    return hits[0] if len(hits) == 1 else None


def _order(value, below):
    """A labelled order number, unless it is shortened, split or something else than a number."""
    m = TOKEN.match(value)
    if not m or not _whole(m, value) or re.search(r"\w\w", value[m.end():]) or documents.DATE.match(value):
        return None
    token = m[0]
    for part in below if m.end() == len(value) and not UUID.fullmatch(token) else ():
        rest = re.fullmatch(r"[0-9A-Za-z-]{2,}", part)
        if not rest or not (re.search(r"\d", part) or re.fullmatch("[0-9a-f-]+", part, re.I) or len(part) >= 20):
            break
        token += part
        if UUID.fullmatch(token):
            break
    if UUID.fullmatch(token):
        return token.lower()
    if token != m[0] or PART_OF_UUID.fullmatch(token) or not 8 <= len(token) <= 40 or not re.search(r"\d", token):
        return None
    return token.lower()
