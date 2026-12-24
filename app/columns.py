"""Map a selected worksheet to the same guarded reader as ordinary tables."""
from . import readers as r, imports

SOURCES = ("Tabell", "QuickBit", "Proton Wallet", "Revolut")
FIELDS = ("date", "type", "asset", "qty", "into", "out", "fee", "value", "currency", "txid", "ref")
ALIASES = {"transactiondate": "date", "completeddate": "date", "direction": "type",
           "cryptoamount": "qty", "bitcoinamount": "qty", "cryptoasset": "asset",
           "fiatamount": "value", "fiatcurrency": "currency", "blockchainhash": "txid"}


def sheets(data):
    if not data or len(data) > r.MAX_BYTES:
        r.fail("Välj en CSV- eller Excel-fil.")
    if data.startswith(b"PK\x03\x04"):
        return r._workbook(data)
    if data.startswith(b"%PDF-"):
        r.fail("Välj CSV eller XLSX i stället för PDF.")
    return [r.Sheet("", r._csv_rows(data))]


def position(value):
    if not str(value).isascii() or not str(value).isdigit() or len(str(value)) > 4:
        r.fail("Kontrollera val av blad, rubrikrad och kolumner.")
    return int(value)


def select(data, form):
    book = sheets(data)
    index, top = position(form.get("sheet", 0)), position(form.get("header", 1)) - 1
    if not 0 <= index < len(book):
        r.fail("Välj ett blad som finns i filen.")
    sheet = book[index]
    if not 0 <= top < min(100, len(sheet.rows)) or len(sheet.rows[top]) > 512:
        r.fail("Kontrollera rubrikraden. Högst 512 kolumner stöds.")
    return book, sheet, top


def describe(data, form):
    book, sheet, top = select(data, form)
    guesses = {}
    labels = []
    for i, value in enumerate(sheet.rows[top]):
        labels.append(r._letter(i) + " · " + str(value or "–")[:70])
        field, tag = r.classify(value) or (ALIASES.get(r.norm(value)), None)
        if field in FIELDS and tag != "sat":
            guesses[field] = i if field not in guesses else None
    return dict(sheets=[s.name or "CSV" for s in book], labels=labels, guesses=guesses,
                signature=imports.digest([str(v) for v in sheet.rows[top]]))


def parse(data, form):
    _, sheet, top = select(data, form)
    source = form.get("provider", "Tabell")
    asset, fiat = form.get("fixed_asset", ""), form.get("fixed_currency", "")
    if source not in SOURCES or asset not in ("", "BTC", "SOL") or fiat not in ("", *r.FIATS):
        r.fail("Kontrollera källa och valuta.")
    cols = {}
    used = set()
    for field in FIELDS:
        value = form.get("col_"+field)
        if not value:
            continue
        index = position(value)
        if index in used or not 0 <= index < len(sheet.rows[top]):
            r.fail("Välj olika kolumner för varje uppgift.")
        used.add(index)
        found, tag = r.classify(sheet.rows[top][index]) or (None, None)
        if field in ("qty", "into", "out", "fee"):
            if found == "fiatfee" or tag in r.FIATS:
                r.fail("Avgift och antal måste vara i kryptovalutan.")
            if tag == "sat" or (asset and tag and tag != asset):
                r.fail("Kontrollera enheten. Använd antal i BTC eller SOL.")
            tag = tag or asset
        elif field == "value":
            if tag and tag not in r.FIATS or tag and fiat and tag != fiat:
                r.fail("Kontrollera valutan för beloppet.")
            tag = tag or fiat
        else:
            tag = None
        cols[field] = (index, tag)
    if "date" not in cols or not {"qty", "into", "out"} & cols.keys():
        r.fail("Välj datum och antal eller kolumnerna för in och ut.")
    if "qty" in cols and ("into" in cols or "out" in cols):
        r.fail("Välj antingen antal eller separata kolumner för in och ut.")
    if source == "Proton Wallet" and asset == "SOL":
        r.fail("Kontrollera tillgången för Proton Wallet.")
    if source == "Revolut" and fiat:
        from .statement import HEAD, read
        names = [r.norm(v) for v in sheet.rows[top]]
        if HEAD <= set(names) and all(names.count(h) == 1 for h in HEAD):
            original = {key: names.index(key) for key in HEAD | (set(names) & {"status", "txid", "id", "currency"})}
            if all(cols.get(k, (None,))[0] == original[f] for k, f in
                   (("date","date"), ("type","type"), ("asset","symbol"), ("qty","quantity"), ("value","value"))):
                return read(sheet, top, fiat)
    rows = r._table(sheet, top, cols)
    if not rows:
        r.fail("Inga transaktioner hittades med de valda kolumnerna.")
    for row in rows:
        if source == "Proton Wallet" and row["asset"] != "BTC":
            r.fail("Proton Wallet kräver BTC.")
        row.update(source=source, review=True)
    return rows
