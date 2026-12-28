"""Read-only comparison of foreign purchase totals and documented SEK debits."""
from datetime import datetime
from decimal import Decimal
import re

from . import documents, readers

FOREIGN = ("EUR", "USD", "NOK", "DKK")
ORIGINAL = re.compile(r"^(?:original(?: amount|belopp)|ursprungligt belopp|transaction amount|transaction value)\b", re.I)
DEBIT = re.compile(r"^(?:debiterat(?: belopp)?|belopp draget|charged(?: amount)?|amount charged|card charged)\b", re.I)


def labelled(lines, label):
    values = {documents.money(line) for line in lines if label.match(line)}
    return values.pop() if len(values) == 1 else None


def extract(result, lines, amounts):
    """Keep the original currency separate from SEK and never infer debits from top-ups."""
    if result["role"] not in ("Köp", "Kortbetalning", "Bank"):
        return
    original = labelled(amounts, ORIGINAL)
    if not original and any(ORIGINAL.match(line) for line in amounts):
        return
    if result["role"] == "Köp":
        total = documents.receipt_value(amounts, "Köp")
        if total and original and total != original:
            return
        original = total or original
    if not original or original[1] not in FOREIGN or original[0] <= 0:
        return
    value, currency = original
    day = result["stamp"][:10]
    if not day:
        instant = documents.receipt_time(lines)
        if instant is not None:
            day = datetime.fromtimestamp(instant, readers.TZ).date().isoformat()
    result.update(foreign=readers.text_of(value), currency=currency, purchase_day=day)
    fee = documents.receipt_fee(amounts)
    if fee and fee[1] == currency and 0 <= fee[0] < value:
        result["foreign_fee"] = readers.text_of(fee[0]) or "0"
    debit = labelled(amounts, DEBIT)
    if debit and debit[1] == "SEK" and debit[0] > 0 and result["status"] == "Slutförd":
        result["debit"] = readers.text_of(debit[0])


def review(row, files):
    if row["kind"] != "Köp":
        return None
    day = row["stamp"][:10]
    receipts = [f for f in files if f.get("foreign") and f["status"] == "Slutförd"
                and f["role"] in ("Köp", "Bank", "Kortbetalning")]
    booked = row["currency"] in FOREIGN
    if not receipts and not booked:
        return None
    issues = []
    if booked and not row["verified"] and (not row["rate"] or not row["observed"]):
        issues.append("Sparad kurs eller kursdatum saknas")
    actual = Decimal(row["sek"]) if booked and row["verified"] else None
    amounts = {(Decimal(f["foreign"]), f["currency"]) for f in receipts}
    if booked:
        amounts.add((Decimal(row["original"]), row["currency"]))
    if len(amounts) != 1 or any(f.get("purchase_day") != day or
                               f["asset"] and f["asset"] != row["asset"] for f in receipts):
        return dict(issue="Kontrollera köpdatum, tillgång och valuta mot originalen")
    value, currency = amounts.pop()
    debits = {Decimal(f["debit"]) for f in receipts if f.get("debit")}
    if len(debits) > 1:
        issues.append("Olika SEK-debiteringar i underlagen")
    debit = next(iter(debits)) if len(debits) == 1 else None
    if debit and debit != Decimal(row["sek"]):
        issues.append("Debiterat SEK skiljer sig från journalen")
    if not booked and not debit:
        issues.append("Kontrollera valutakursen mot köpet i " + currency)
    if booked and not actual and debit:
        issues.append("Jämför kortdebiteringen med sparad dagskurs")
    return dict(issue=" · ".join(issues), day=day, currency=currency, value=value,
                actual=actual, debit=debit, rate=row["rate"] if booked and not actual else None,
                observed=row["observed"] if booked and not actual else None,
                effective=(actual or debit) / value if value and (actual or debit) else None)
