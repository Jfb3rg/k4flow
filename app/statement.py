"""Revolut Crypto Account Statement tables. Never infer net BTC from fiat fees."""
import re
from datetime import datetime
from . import readers as r

HEAD = {"symbol", "type", "quantity", "price", "value", "fees", "date"}


def find(sheets):
    matches = [(s, i) for s in sheets for i, row in enumerate(s.rows[:30])
               if HEAD <= {r.norm(v) for v in row}]
    if not matches:
        return None
    if len(matches) != 1:
        r.fail("Flera transaktionstabeller. Välj ett blad med Anpassa kolumner.")
    sheet, top = matches[0]
    return read(sheet, top)


def read(sheet, top, fiat=None):
    names = [r.norm(v) for v in sheet.rows[top]]
    if any(names.count(h) != 1 for h in HEAD):
        r.fail("Revolut har dubbla kolumnnamn.")
    cols = {h: names.index(h) for h in HEAD | (set(names) & {"currency", "txid", "status", "state", "id"})}
    result = []
    for i in range(top+1, len(sheet.rows)):
        if sheet.blank(i, cols.values()):
            continue
        with r.place("Revolut · " + sheet.label(i)):
            values = {k: sheet.get(i, c) for k, c in cols.items()}
            if fiat:
                if values.get("currency") and r.fiat_of(values["currency"]) != fiat:
                    r.fail("Kontrollera betalvalutan.")
                values["currency"] = fiat
            result.append(transaction(values))
    if not result:
        r.fail("Inga transaktioner hittades.")
    return result


def timestamp(raw):
    if isinstance(raw, str):
        m = re.fullmatch(r"([a-zA-Z]{3}) (\d{1,2}), (\d{4}),? (\d{1,2}):(\d\d):(\d\d) ([AP]M)", raw.strip())
        if m:
            if m[1].lower() not in r.MONTHS or not 1 <= int(m[4]) <= 12:
                r.fail("Kontrollera månad och klockslag.")
            raw = datetime(int(m[3]), r.MONTHS[m[1].lower()], int(m[2]),
                           int(m[4]) % 12 + (12 if m[7] == "PM" else 0), int(m[5]), int(m[6]))
    return r.when(raw)


def cash(value):
    if r.empty(value) or str(value).strip() in ("-", "—"):
        return None, None
    text = str(value).strip().upper().replace("€", "EUR").replace("$", "USD")
    m = re.fullmatch(r"(SEK|USD|EUR|KR)?\s*([+−-]?[\d\s.,]+)\s*(SEK|USD|EUR|KR)?", text)
    if not m or (m[1] and m[3]):
        r.fail("Kontrollera belopp och valuta. SEK, USD och EUR stöds.")
    if re.fullmatch(r"[+−-]?\d{1,3}[.,]\d{3}", m[2].strip()):
        r.fail("Otydligt belopp. Ange två decimaler utan tusentalsavgränsare.")
    return abs(r.money_of(m[2])), r.fiat_of(m[1] or m[3]) if m[1] or m[3] else None


def transaction(row):
    if any(r.norm(row[k]) not in ("completed", "complete", "slutford") for k in ("status","state") if k in row):
        r.fail("Importera bara genomförda transaktioner.")
    asset = r.asset_of(row["symbol"])
    code = r.norm(row["type"])
    kind = {"buy": "Köp", "sell": "Sälj", "send": "Sälj", "receive": "Köp",
            "withdrawal": "Sälj", "deposit": "Köp"}.get(code)
    if not kind:
        r.fail("Okänd typ i kontoutdraget. Kontrollera " + r.clip(row["type"]))
    qty = r.atoms_of(row["quantity"], asset)
    if not qty or (qty < 0 and kind == "Köp"):
        r.fail("Kontrollera antal och riktning.")
    value, currency = cash(row["value"])
    fee, fee_currency = cash(row["fees"])
    explicit = r.fiat_of(row["currency"]) if not r.empty(row.get("currency")) else None
    if len({v for v in (currency, explicit, fee_currency) if v}) > 1:
        r.fail("Belopp och avgift har olika valutor.")
    currency = currency or explicit
    trade = code in ("buy", "sell")
    if trade and not value:
        r.fail("Köp eller försäljning saknar faktiskt belopp.")
    if (trade or fee) and not currency:
        r.fail("Valuta saknas. Välj den under Anpassa kolumner.")
    result = r.entry("Revolut", asset, timestamp(row["date"]), kind, abs(qty),
                     original=r.text_of(value) if trade and value else "", currency=currency,
                     txid=row.get("txid"), ref=row.get("id"))
    result["review"] = True
    result["operation"] = code
    if not trade:
        result["direction"] = "in" if kind == "Köp" else "out"
        result["kind"] = "Okänd"
    if fee:
        result["fiat_charge"] = r.text_of(fee)
    return result
