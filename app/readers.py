"""Läser importfiler till ett gemensamt radformat. Inga nätanrop.

parse(data, filename) -> list[dict] med nycklarna source, asset, timestamp, kind, atoms, fee,
original, currency, txid och ref. Excel-rader med bråkdelar av satoshi sparas för granskning. Övriga formatfel ger ValueError med svensk
förklaring och radnummer. Inga rader hoppas över tyst och inga belopp gissas.

Konventioner
- atoms är huvudbeloppet utan nätverksavgift. fee är avgiften i samma tillgång, annars 0.
- 'Avgift' saknar huvudbelopp: atoms är avgiften och fee är 0.
- Vid 'Sälj' med fee avser original hela avyttringen, även avgiften (som i båda förlagorna).
- original är tom sträng när belopp saknas eller är 0. currency är då SEK utan betydelse.
- MoonPay-köp: original = baseCurrencyAmount + feeAmount + extraFeeAmount + networkFeeAmount.
  MoonPay-sälj: original = quoteCurrencyAmount. Ramp: källbeloppet vid köp, målbeloppet vid sälj.
- Schemat saknar riktning och imports.py räknar 'Okänd' som inkommande. 'Okänd' används därför
  bara för inkommande rader. Precis som kedjebevakningen blir Exodus-insättningar 'Köp' och uttag
  'Sälj' med tomt original. De bokförs inte förrän belopp och typ har bekräftats.
  Utgående rader med okänt syfte i vanliga tabeller blir också 'Sälj'.
- Kryptoantal som '1,234' är 1,234. Penningbelopp, satoshi och öre skrivna så avvisas som tvetydiga.
- Exodus-avgifter får FEE_REF efter ORDERID, så att köpet och avgiften i samma order hålls isär.
- Tid utan tidszon i Excel och tabeller avser Stockholm. Leverantörs-CSV kräver tidszon.
  Enbart datum ger kl. 12.00 i Stockholm. Tvetydiga klockslag vid sommartid avvisas.
"""
from . import privacy
from contextlib import contextmanager
import csv
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import io
import math
import re
import unicodedata
import zipfile
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Stockholm")
PLACES = {"BTC": 8, "SOL": 9}
LIMIT = {"BTC": 21_000_000 * 10**8, "SOL": 10**18}
KINDS = ("Köp", "Sälj", "Startsaldo", "Avgift", "Egen flytt", "Okänd")
FIATS = ("SEK", "USD", "EUR", "NOK", "DKK")
MAX_BYTES = 20 * 2**20
MAX_UNPACKED = 200 * 2**20
MAX_ROWS = 100_000
EARLIEST = int(datetime(2009, 1, 3, tzinfo=timezone.utc).timestamp())
LATEST = int(datetime(2100, 1, 1, tzinfo=timezone.utc).timestamp())
ASSET_NAMES = {"btc": "BTC", "xbt": "BTC", "bitcoin": "BTC", "btcbtc": "BTC",
               "sol": "SOL", "solana": "SOL", "solsol": "SOL", "solanasol": "SOL"}
FIAT_NAMES = {"sek": "SEK", "kr": "SEK", "usd": "USD", "eur": "EUR"}
TXID = {"BTC": re.compile(r"[0-9a-f]{64}"), "SOL": re.compile(r"[1-9A-HJ-NP-Za-km-z]{80,90}")}
NUMBER = re.compile(r"[-+]?\d+(\.\d+)?([eE][-+]?\d+)?")
THOUSANDS = re.compile(r"[-+−]?[1-9]\d{0,2}[.,]\d{3}")
JS_DATE = re.compile(r"(?:[A-Za-z]{3},? )?([A-Za-z]{3}) (\d{1,2}),? (\d{4}),? (\d{1,2}):(\d{2}):(\d{2}) "
                     r"(?:GMT|UTC)([+-])(\d{2}):?(\d{2})(?: \(.*\))?")
MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def fail(message):
    raise ValueError(message)


@contextmanager
def place(label):
    try:
        yield
    except ValueError as exc:
        raise ValueError(f"{label}: {exc}") from None


def norm(value):
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", str(value or "")).lower())


def empty(value):
    return value is None or (isinstance(value, str) and not value.strip())


def clip(value):
    text = str(value).strip()
    return f"'{text[:40]}…'" if len(text) > 40 else f"'{text}'"


def asset_of(value):
    return ASSET_NAMES.get(norm(value)) or fail(f"tillgången {clip(value)} stöds inte (endast BTC och SOL)")


def fiat_of(value):
    return FIAT_NAMES.get(norm(value)) or fail(f"valutan {clip(value)} stöds inte (endast SEK, USD och EUR)")


def _european(text, raw):
    """Svenskt decimalkomma, tusentalsavgränsare och decimalpunkt. '1,234' läses som 1.234."""
    sign = text[0] if text[:1] in "+-" else ""
    body = text[len(sign):]
    if "," in body and "." in body:
        point = "," if body.rfind(",") > body.rfind(".") else "."
        group = "." if point == "," else ","
        whole, _, frac = body.rpartition(point)
        if not re.fullmatch(r"\d{1,3}(" + re.escape(group) + r"\d{3})*", whole) or not frac.isdigit():
            fail(f"{clip(raw)} är inget entydigt tal")
        return sign + whole.replace(group, "") + "." + frac
    for sep in ",.":
        if body.count(sep) > 1:
            if not re.fullmatch(r"\d{1,3}(" + re.escape(sep) + r"\d{3})+", body):
                fail(f"{clip(raw)} är inget entydigt tal")
            return sign + body.replace(sep, "")
    return sign + body.replace(",", ".")


def number(value, strict=False):
    """Decimal eller None om cellen är tom. strict kräver maskinformat med decimalpunkt."""
    if empty(value):
        return None
    if isinstance(value, bool):
        fail(f"{clip(value)} är inget tal")
    if isinstance(value, (int, Decimal)):
        result = Decimal(value)
    elif isinstance(value, float):
        result = Decimal(repr(value))
    elif isinstance(value, str):
        text = value.strip() if strict else re.sub(r"\s", "", value).replace("−", "-")
        if not strict:
            text = _european(text, value)
        if not NUMBER.fullmatch(text) or (not strict and "e" in text.lower()):
            fail(f"{clip(value)} är inget giltigt tal")
        result = Decimal(text)
    else:
        fail(f"{clip(value)} är inget tal")
    if not result.is_finite() or abs(result) >= Decimal(10) ** 20:
        fail(f"{clip(value)} är inget rimligt tal")
    return result


def _clear(value, strict, what):
    """Avvisa '10,000' och '25.000', som kan vara både tusental och tre decimaler."""
    if strict or not isinstance(value, str):
        return
    if THOUSANDS.fullmatch(re.sub(r"\s", "", value)):
        fail(f"{what} {clip(value)} är tvetydigt: tusental eller decimaler? "
             "Skriv utan tusentalsavgränsare, t.ex. 10000 eller 10000,00")


def atoms_of(value, asset, strict=False, places=None, what="antalet", review_excel=False):
    """Heltal i minsta enhet med tecken, eller None om tomt. Avrundar aldrig bort decimaler."""
    amount = number(value, strict)
    if amount is None:
        return None
    digits = PLACES[asset] if places is None else places
    if not digits:
        # Satoshi och öre är heltal, så '10,000' får inte bli 10.
        _clear(value, strict, what)
    scaled = amount.scaleb(digits)
    whole = scaled.to_integral_value()
    if scaled != whole and not (isinstance(value, float) and abs(scaled - whole) < Decimal("0.001")):
        if review_excel and asset == "BTC" and digits == 8 and abs(scaled) <= LIMIT[asset]:
            return scaled
        fail(f"{what} {clip(value)} har fler än {digits} decimaler")
    if abs(whole) > LIMIT[asset]:
        fail(f"{what} {clip(value)} är orimligt stort för {asset}")
    return int(whole)


def money_of(value, strict=False):
    amount = number(value, strict)
    if amount is None:
        return None
    _clear(value, strict, "beloppet")
    if isinstance(value, float):
        cents = amount.quantize(Decimal("0.01"))
        if abs(amount - cents) < Decimal("0.000001"):
            amount = cents
    if abs(amount) >= Decimal(10) ** 12:
        fail(f"beloppet {clip(value)} är orimligt stort")
    return amount


def text_of(amount):
    if not amount:
        return ""
    text = format(abs(amount), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def when(value, zone_required=False):
    """Unixtid i sekunder."""
    midday = False
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, date):
        moment, midday = datetime.combine(value, time(12)), True
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        js = JS_DATE.fullmatch(text)
        if js:
            month = MONTHS.get(js[1].lower()) or fail(f"datumet {clip(text)} kan inte tolkas")
            offset = timedelta(hours=int(js[8]), minutes=int(js[9])) * (1 if js[7] == "+" else -1)
            try:
                moment = datetime(int(js[3]), month, int(js[2]), int(js[4]), int(js[5]), int(js[6]),
                                  tzinfo=timezone(offset))
            except ValueError:
                fail(f"datumet {clip(text)} finns inte")
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            try:
                moment = datetime.fromisoformat(text).replace(hour=12)
            except ValueError:
                fail(f"datumet {clip(text)} finns inte")
            midday = True
        elif re.fullmatch(r"\d{4}(-\d{1,2})?", text):
            fail(f"datumet {clip(text)} saknar dag")
        else:
            try:
                moment = datetime.fromisoformat(re.sub(r"\s*(UTC|GMT|Z)$", "+00:00", text))
            except ValueError:
                fail(f"datumet {clip(text)} kan inte tolkas. Använd ÅÅÅÅ-MM-DD TT:MM")
    elif empty(value):
        fail("datum saknas")
    else:
        fail(f"datumet {clip(value)} kan inte tolkas")
    if moment.tzinfo is None:
        if zone_required and not midday:
            fail(f"tidszon saknas i {clip(value)}")
        first, second = moment.replace(tzinfo=TZ, fold=0), moment.replace(tzinfo=TZ, fold=1)
        if first.utcoffset() != second.utcoffset():
            fail(f"klockslaget {moment:%Y-%m-%d %H:%M} är tvetydigt eller saknas vid byte av sommartid")
        moment = first
    stamp = math.floor(moment.timestamp())
    if not EARLIEST <= stamp < LATEST:
        fail(f"datumet {clip(value)} ligger utanför 2009–2099")
    return stamp


def entry(source, asset, stamp, kind, atoms, fee=0, original="", currency="", txid="", ref=""):
    if kind not in KINDS and not (source == "Krypto-K4" and kind == "Justering"):
        fail(f"händelsen {kind} är okänd")
    precision = {}
    if isinstance(atoms, Decimal):
        precision["atoms"] = format(atoms.scaleb(-PLACES[asset]), "f")
    if isinstance(fee, Decimal):
        precision["fee"] = format(fee.scaleb(-PLACES[asset]), "f")
    if not isinstance(atoms, (int, Decimal)) or atoms <= 0:
        fail("antal saknas eller är noll")
    if not isinstance(fee, (int, Decimal)) or fee < 0:
        fail("avgiften är ogiltig")
    if original and currency not in FIATS:
        fail("valuta saknas för beloppet")
    txid = "" if empty(txid) else str(txid).strip()
    if txid:
        txid = txid.lower() if asset == "BTC" else txid
        if not TXID[asset].fullmatch(txid):
            fail(f"transaktions-ID {clip(txid)} är ogiltigt för {asset}")
    if isinstance(ref, float) and ref.is_integer():
        ref = int(ref)
    ref = "" if empty(ref) else str(ref).strip()
    if len(ref) > 200 or any(unicodedata.category(c)[0] == "C" for c in ref):
        fail("referensen är för lång eller innehåller styrtecken")
    return dict(source=source, asset=asset, timestamp=stamp, kind=kind,
                atoms=None if "atoms" in precision else atoms, fee=None if "fee" in precision else fee,
                **({"precision": precision} if precision else {}),
                original=original, currency=currency if currency in FIATS else "SEK", txid=txid, ref=ref)


class Sheet:
    """Tabell med 0-baserade index. pending innehåller formler utan sparat värde."""
    def __init__(self, name, rows, pending=frozenset()):
        self.name, self.rows, self.pending = name, rows, pending

    def raw(self, r, c):
        row = self.rows[r] if r < len(self.rows) else ()
        return row[c] if c < len(row) else None

    def get(self, r, c):
        if (r, c) in self.pending:
            fail(f"cell {_letter(c)}{r + 1} har en formel utan sparat värde. Öppna och spara filen i Excel")
        return self.raw(r, c)

    def blank(self, r, cols):
        return all(empty(self.raw(r, c)) and (r, c) not in self.pending for c in cols)

    def label(self, r):
        return f"Blad {self.name}, rad {r + 1}" if self.name else f"Rad {r + 1}"


def _letter(c):
    out = ""
    c += 1
    while c:
        c, rest = divmod(c - 1, 26)
        out = chr(65 + rest) + out
    return out


# ---------------------------------------------------------------- CSV

def _decode(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    fail("Filen har okänd teckenkodning. Spara den som UTF-8.")


def _csv_rows(data):
    text = _decode(data)
    privacy.check(text)
    if "\x00" in text:
        fail("Filen är ingen textfil eller CSV.")
    lines = [line for line in text.splitlines()[:30] if line.strip()]
    if not lines:
        fail("Filen innehåller inga transaktioner.")
    delimiter = max(",;\t", key=lambda d: max(line.count(d) for line in lines))
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True))
    except csv.Error as exc:
        fail(f"CSV-filen är felaktigt formaterad: {exc}.")
    if len(rows) > MAX_ROWS:
        fail(f"Filen har fler än {MAX_ROWS} rader.")
    while rows and all(empty(c) for c in rows[0]):
        rows.pop(0)
    return rows


def _records(rows, source):
    header = [norm(h) for h in rows[0]]
    named = [h for h in header if h]
    if len(set(named)) != len(named):
        fail(f"{source}: rubrikraden innehåller dubbla kolumnnamn.")
    for n, raw in enumerate(rows[1:], 2):
        if all(empty(c) for c in raw):
            continue
        if any(not empty(c) for c in raw[len(header):]):
            fail(f"{source} rad {n}: fler värden än rubriker.")
        yield n, dict(zip(header, list(raw) + [""] * (len(header) - len(raw))))


FEE_REF = " · avgift"
EXODUS = {"date", "type", "outamount", "outcurrency", "feeamount", "feecurrency", "inamount", "incurrency"}
MOONPAY = {"createdat", "status", "basecurrency", "basecurrencyamount", "quotecurrency", "quotecurrencyamount"}
RAMP = {"date", "transactiontype", "status", "sourceamount", "sourceasset", "destinationamount", "destinationasset"}


def _pick(record, names):
    return next((record[n] for n in names if not empty(record.get(n))), "")


def _exodus(records):
    out = []
    for n, r in records:
        with place(f"Exodus rad {n}"):
            stamp = when(r["date"], zone_required=True)
            kind = norm(r["type"])
            if kind not in ("deposit", "withdrawal", "exchange"):
                fail(f"typen {clip(r['type'])} är okänd")
            fee_asset, fee = None, 0
            if number(r["feeamount"], True):
                if empty(r["feecurrency"]):
                    fail("avgiftens valuta saknas")
                fee_asset = ASSET_NAMES.get(norm(r["feecurrency"]))
                if fee_asset:
                    fee = abs(atoms_of(r["feeamount"], fee_asset, True, what="avgiften"))
                if kind == "deposit":
                    fail("en insättning med avgift kan inte tolkas")
            produced, foreign, out_asset = [], [], None
            for side in ("out", "in"):
                amount = number(r[side + "amount"], True)
                unused = (kind, side) in (("deposit", "out"), ("withdrawal", "in"))
                if unused or not amount:
                    if unused and amount:
                        fail(f"oväntat belopp i {side.upper()}AMOUNT för typen {r['type']}")
                    continue
                asset = ASSET_NAMES.get(norm(r[side + "currency"]))
                if side == "out":
                    out_asset = asset or "annan"
                if not asset:
                    foreign.append(r[side + "currency"].strip() or "okänd")
                    continue
                atoms = abs(atoms_of(r[side + "amount"], asset, True))
                carried = fee if side == "out" and fee_asset == asset else 0
                fee -= carried
                produced.append(entry("Exodus", asset, stamp, "Sälj" if side == "out" else "Köp", atoms, carried,
                                      txid=r.get(side + "txid"), ref=r.get("orderid")))
            if fee:
                if out_asset not in (None, "annan"):
                    fail("avgiften är i en annan valuta än uttaget")
                produced.append(entry("Exodus", fee_asset, stamp, "Avgift", fee,
                                      txid=r.get("outtxid"), ref=r.get("orderid")))
                if produced[-1]["ref"]:
                    produced[-1]["ref"] += FEE_REF
            if fee_asset is None and number(r["feeamount"], True) and out_asset not in (None, "annan"):
                fail(f"avgift i {clip(r['feecurrency'])} stöds inte")
            if not produced:
                if foreign:
                    fail(f"tillgången {clip(foreign[0])} stöds inte (endast BTC och SOL). "
                         "Exportera BTC- och SOL-historiken var för sig")
                fail("raden saknar belopp")
            if kind == "deposit":
                # Keep only recognized labels. Free-form notes can contain private information.
                note = norm(r.get("personalnote")).replace("qick", "quick")
                for label in ("QuickBit", "Proton", "Revolut", "Exodus", "Ledger", "Trezor"):
                    if note in {"fran"+norm(label)+suffix for suffix in ("", "wallet")}:
                        produced[0]["origin"] = label
                        break
            out += produced
    return out


def _moonpay(records):
    out = []
    for n, r in records:
        with place(f"MoonPay rad {n}"):
            status = r["status"].strip()
            if norm(status) != "completed":
                fail(f"status {clip(status or 'saknas')} är inte genomförd. Exportera bara genomförda transaktioner")
            stamp = when(r["createdat"], zone_required=True)
            base, quote = norm(r["basecurrency"]), norm(r["quotecurrency"])
            if base in FIAT_NAMES and quote in ASSET_NAMES:
                kind, asset, currency = "Köp", ASSET_NAMES[quote], FIAT_NAMES[base]
                atoms = atoms_of(r["quotecurrencyamount"], asset, True)
                parts = [money_of(r.get(k), True) for k in
                         ("basecurrencyamount", "feeamount", "extrafeeamount", "networkfeeamount")]
                if parts[0] is None:
                    fail("baseCurrencyAmount saknas")
                if any(p is not None and p < 0 for p in parts):
                    fail("negativt belopp eller avgift")
                original = text_of(sum(p or 0 for p in parts))
            elif base in ASSET_NAMES and quote in FIAT_NAMES:
                kind, asset, currency = "Sälj", ASSET_NAMES[base], FIAT_NAMES[quote]
                atoms = atoms_of(r["basecurrencyamount"], asset, True)
                payout = money_of(r["quotecurrencyamount"], True)
                if payout is not None and payout < 0:
                    fail("negativt belopp")
                original = text_of(payout)
            else:
                fail(f"valutaparet {clip(r['basecurrency'])}/{clip(r['quotecurrency'])} stöds inte")
            operation = norm(r.get("operation"))
            if operation and operation != ("buy" if kind == "Köp" else "sell"):
                fail(f"operation {clip(r['operation'])} stämmer inte med valutorna")
            if not atoms or atoms < 0:
                fail("kryptobeloppet saknas eller är negativt")
            if not original:
                fail("beloppet i fiatvaluta saknas")
            out.append(entry("MoonPay", asset, stamp, kind, atoms, 0, original, currency,
                             _pick(r, ("cryptotransactionid", "cryptotransactionhash", "txid", "txhash")),
                             r.get("id")))
    return out


def _ramp(records):
    out = []
    for n, r in records:
        with place(f"Ramp rad {n}"):
            status = r["status"].strip()
            if norm(status) not in ("completed", "released"):
                fail(f"status {clip(status or 'saknas')} är inte genomförd. Exportera bara genomförda transaktioner")
            stamp = when(r["date"], zone_required=True)
            typ = norm(r["transactiontype"])
            source, target = norm(r["sourceasset"]), norm(r["destinationasset"])
            if typ in ("buy", "onramp") and source in FIAT_NAMES and target in ASSET_NAMES:
                kind, asset, currency = "Köp", ASSET_NAMES[target], FIAT_NAMES[source]
                atoms, money = r["destinationamount"], r["sourceamount"]
            elif typ in ("sell", "offramp") and source in ASSET_NAMES and target in FIAT_NAMES:
                kind, asset, currency = "Sälj", ASSET_NAMES[source], FIAT_NAMES[target]
                atoms, money = r["sourceamount"], r["destinationamount"]
            elif typ not in ("buy", "onramp", "sell", "offramp"):
                fail(f"typen {clip(r['transactiontype'])} är okänd")
            else:
                fail(f"{clip(r['sourceasset'])} till {clip(r['destinationasset'])} stöds inte för typen "
                     f"{clip(r['transactiontype'])}")
            atoms, money = atoms_of(atoms, asset, True), money_of(money, True)
            if not atoms or atoms < 0 or not money or money < 0:
                fail("belopp saknas eller är negativt")
            out.append(entry("Ramp", asset, stamp, kind, atoms, 0, text_of(money), currency,
                             _pick(r, ("cryptotransactionhash", "transactionhash", "txhash", "txid",
                                       "blockchaintransactionhash")),
                             _pick(r, ("id", "purchaseid", "saleid", "orderid", "transactionid"))))
    return out


# ---------------------------------------------------------------- Excel

def check_workbook(data, *, restoring=False):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            names = {i.filename for i in infos}
    except zipfile.BadZipFile:
        fail("Filen är ingen giltig .xlsx-arbetsbok.")
    if "xl/workbook.xml" not in names:
        fail("ZIP-filen är ingen Excel-arbetsbok (.xlsx).")
    if restoring:
        return
    if len(infos) > 5000 or sum(i.file_size for i in infos) > MAX_UNPACKED:
        fail("Arbetsboken är för stor.")
    if len(names) != len(infos) or any(
        i.flag_bits & 1 or i.filename.startswith("/") or ".." in i.filename.split("/")
        or i.filename.lower().endswith("vbaproject.bin") for i in infos
    ):
        fail("Välj en XLSX-arbetsbok utan makron, kryptering eller ogiltiga filer.")

    # Inspect literal text before an original can be archived without importing it.
    from defusedxml.ElementTree import iterparse
    from xml.etree.ElementTree import ParseError
    import zlib
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as book:
            for name in names:
                if not (name == "xl/sharedStrings.xml" or
                        (name.startswith("xl/worksheets/") and name.endswith(".xml"))):
                    continue
                with book.open(name) as stream:
                    for _, node in iterparse(stream, forbid_dtd=True):
                        if node.tag.rsplit("}", 1)[-1] in ("t", "v", "f"):
                            privacy.check(node.text)
                        node.clear()
    except (ParseError, zipfile.BadZipFile, NotImplementedError, zlib.error, EOFError, LookupError):
        fail("Excel-filen är skadad eller har ett format som inte stöds.")


def _workbook(data):
    try:
        import openpyxl
        from openpyxl.xml import DEFUSEDXML
    except ImportError:
        fail("Excel-import kräver paketet openpyxl.")
    if not DEFUSEDXML:
        fail("Excel-import kräver paketet defusedxml.")
    check_workbook(data)
    books = []
    try:
        for data_only in (True, False):
            books.append(openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=data_only,
                                                keep_links=False))
        sheets = []
        cells = 0
        for ws in books[0].worksheets:
            if (ws.max_column or 0) > 512 or (ws.max_row or 0)>MAX_ROWS:
                fail("För många kolumner eller rader. Exportera endast transaktionstabellen.")
            rows = []
            for row in ws.iter_rows(min_row=1, min_col=1, values_only=True):
                cells += len(row)
                if cells > 2000000:
                    fail("För många celler. Dela upp arbetsboken.")
                rows.append(list(row))
                if len(rows) > MAX_ROWS:
                    fail(f"Bladet {ws.title} har fler än {MAX_ROWS} rader.")
            pending = set()
            for row in books[1][ws.title].iter_rows(min_row=1, min_col=1):
                for cell in row:
                    if getattr(cell, "data_type", None) == "f":
                        pending.add((cell.row - 1, cell.column - 1))
            sheets.append(Sheet(ws.title, rows))
            sheets[-1].pending = {p for p in pending if empty(sheets[-1].raw(*p))}
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Excel-filen kunde inte läsas. Kontrollera att den är en hel .xlsx-fil.") from exc
    finally:
        for book in books:
            book.close()
    return sheets


def _excel(data):
    sheets = _workbook(data)
    by_name = {s.name: s for s in sheets}
    journal = by_name.get("Journal")
    if journal and [journal.raw(0, 0), journal.raw(0, 1)] == ["Id", "Tid"]:
        return _btcd_journal(journal)
    years = [s for s in sheets if re.fullmatch(r"20\d{2}", s.name)
             and [s.raw(3, c) for c in range(3)] == ["Datum", "Wallet", "Typ"]]
    if years:
        return _btcd_years(sheets, years)
    krypto = [s for s in sheets if s.raw(3, 0) == "Datum" and s.raw(3, 2) == "Typ"
              and re.fullmatch(r"Köpt/mottaget \w+", str(s.raw(3, 4) or ""))]
    if krypto:
        return _krypto(krypto)
    from .statement import find
    found = find(sheets)
    return found if found is not None else _generic(sheets)


def _btcd_journal(sheet):
    head = [sheet.raw(0, c) for c in range(7)]
    places = None
    if head[2:4] == ["Satoshi", "Avgift sat"]:
        asset, places = "BTC", 0
    elif re.fullmatch(r"Antal \w+", str(head[2] or "")) and head[3] == "Avgift " + head[2][6:]:
        with place("BTC-Declaration, bladet Journal"):
            asset = asset_of(head[2][6:])
    else:
        fail("BTC-Declaration: okända kolumner i bladet Journal.")
    if head[4:] != ["Typ", "Öre", "Avgift öre"]:
        fail("BTC-Declaration: bladet Journal saknar kolumnerna Typ, Öre och Avgift öre.")
    out = []
    for r in range(1, len(sheet.rows)):
        if sheet.blank(r, range(7)):
            continue
        with place("BTC-Declaration, " + sheet.label(r).lower()):
            key, stamp, qty, fee, kind, ore, fee_ore = (sheet.get(r, c) for c in range(7))
            stamp = when(stamp)
            qty = atoms_of(qty, asset, places=places) or 0
            fee = atoms_of(fee, asset, places=places, what="avgiften") or 0
            ore, fee_ore = (atoms_of(v, "BTC", places=0, what="öresbeloppet") or 0 for v in (ore, fee_ore))
            kind = "" if empty(kind) else str(kind).strip()
            if fee < 0 or ore < 0 or fee_ore < 0:
                fail("negativ avgift eller negativt belopp")
            money = text_of(Decimal(ore) / 100)
            txid = key if asset == "BTC" and TXID["BTC"].fullmatch(str(key or "").lower()) else ""
            row = dict(txid=txid, ref=key)
            if kind in ("Köp", "Startsaldo"):
                if qty <= 0 or fee or not ore:
                    fail(f"{kind.lower()} kräver positivt antal, belopp och ingen avgift")
                out.append(entry("BTC-Declaration", asset, stamp, kind, qty, 0, money, "SEK", **row))
            elif kind == "Betalning/sälj":
                if qty >= 0 or not ore or fee_ore > ore:
                    fail("betalning/sälj kräver negativt antal och belopp")
                out.append(entry("BTC-Declaration", asset, stamp, "Sälj", -qty, fee, money, "SEK", **row))
            elif kind == "Egen flytt" and not qty:
                out.append(entry("BTC-Declaration", asset, stamp, "Avgift", fee, 0,
                                 text_of(Decimal(fee_ore) / 100), "SEK", **row))
            elif kind == "Egen flytt":
                if fee and fee_ore:
                    fail("egen flytt med både antal och avgiftsvärde kan inte tolkas entydigt")
                out.append(entry("BTC-Declaration", asset, stamp, "Egen flytt", abs(qty), fee, **row))
            elif kind in ("Mottaget", "") and qty > 0 and not fee:
                out.append(entry("BTC-Declaration", asset, stamp, "Okänd", qty, 0, money, "SEK", **row))
            elif kind == "" and qty < 0:
                out.append(entry("BTC-Declaration", asset, stamp, "Sälj", -qty, fee, money, "SEK", **row))
                out[-1]["review"] = True
            elif kind in ("Mottaget", "Ignorera", "Justering", ""):
                fail(f"typen {clip(kind or 'tom')} med detta antal och denna avgift kan inte importeras. "
                     "Registrera den manuellt")
            else:
                fail(f"typen {clip(kind)} är okänd")
    return out


YEAR_HEAD = ["Datum", "Wallet", "Typ", "Köp BTC", "Avyttrat BTC", "Köp SEK", "Brutto SEK"]


def partial_month(value):
    match = re.fullmatch(r"(20[0-9]{2})-(0?[1-9]|1[0-2])", str(value).strip())
    if not match:
        return None
    month = f"{match[1]}-{int(match[2]):02}"
    if not "2009-01" <= month <= datetime.now(TZ).strftime("%Y-%m"):
        fail("månaden ligger utanför importperioden")
    return month


def _btcd_years(sheets, years):
    if any("förslag" in s.name.lower() for s in sheets):
        fail("BTC-Declaration: arbetsboken innehåller förslagsblad. Välj kontrollkopian med årsflikar.")
    out = []
    for sheet in sorted(years, key=lambda s: s.name):
        if [sheet.raw(3, c) for c in range(7)] != YEAR_HEAD:
            fail(f"BTC-Declaration: bladet {sheet.name} har okända kolumner på rad 4.")
        rows = []
        for r in range(5, len(sheet.rows)):
            d, wallet, kind, buy, sold, cost, gross, charge = (sheet.raw(r, c) for c in range(8))
            if d == "K4 D" or (empty(d) and buy == "Antal BTC"):
                break
            if sheet.blank(r, range(8)):
                continue
            with place("BTC-Declaration, " + sheet.label(r).lower()):
                d, kind, buy, sold, cost, gross, charge = (sheet.get(r, c) for c in (0, 2, 3, 4, 5, 6, 7))
                month = partial_month(d)
                stamp = None if month else when(d)
                if (int(month[:4]) if month else datetime.fromtimestamp(stamp, TZ).year) != int(sheet.name):
                    fail(f"datumet hör inte till {sheet.name}")
                bought, disposed = (atoms_of(v, "BTC") or 0 for v in (buy, sold))
                if min(bought, disposed) < 0:
                    fail("negativt antal")
                qty = bought if kind == "Köp" else disposed
                if not qty:
                    fail("antal saknas i kolumnen för vald typ")
                before = len(rows)
                if kind == "Köp":
                    rows.append(entry("BTC-Declaration", "BTC", stamp, "Köp", qty, 0,
                                      text_of(money_of(cost)), "SEK"))
                elif kind == "Betalning":
                    rows.append(entry("BTC-Declaration", "BTC", stamp, "Sälj", qty, 0,
                                      text_of(money_of(gross)), "SEK"))
                    rows[-1]["_charge"] = money_of(charge) or 0
                elif kind == "Betalningsavgift":
                    last = rows[-1] if rows else {}
                    if (last.get("kind") != "Sälj" or last["timestamp"] != stamp or last.get("month") != month or last["fee"]
                            or last["_charge"] != (money_of(gross) or 0)):
                        fail("betalningsavgiften saknar matchande betalning på raden före")
                    last["fee"] = qty
                elif kind == "Flyttavgift":
                    rows.append(entry("BTC-Declaration", "BTC", stamp, "Avgift", qty, 0,
                                      text_of(money_of(gross)), "SEK"))
                else:
                    fail(f"typen {clip(kind)} är okänd")
                if month or (bought and disposed):
                    item = rows[-1]
                    item["location"] = sheet.label(r if len(rows) > before else r-1)
                    if month:
                        item["month"] = month
                    if bought and disposed:
                        item["both"] = [bought, disposed]
                        item["amounts"] = [text_of(money_of(cost)), text_of(money_of(gross))]
        for row in rows:
            row.pop("_charge", None)
        out += rows
    wallet = next((s for s in sheets if s.name == "Wallet"), None)
    for r in range(len(wallet.rows) if wallet else 0):
        if wallet.raw(r, 1) == "Exodus" and str(wallet.raw(r, 2) or "").startswith("Från "):
            with place("BTC-Declaration, " + wallet.label(r).lower()):
                value = wallet.get(r, 0)
                month = partial_month(value)
                out.append(entry("BTC-Declaration", "BTC", None if month else when(value), "Egen flytt",
                                 atoms_of(wallet.get(r, 3), "BTC")))
                if month:
                    out[-1].update(month=month, location=wallet.label(r))
    return out


KRYPTO_INPUT = (0, 2, 4, 5, 6, 7, 8)


def _krypto(sheets):
    out = []
    for sheet in sheets:
        asset = asset_of(sheet.raw(3, 4)[len("Köpt/mottaget "):])
        expect = {5: "Köpbelopp SEK", 6: f"Sålt/skickat {asset}", 7: f"Nätverksavgift {asset}",
                  8: "Försäljningspris SEK"}
        if any(not str(sheet.raw(3, c) or "").startswith(v) for c, v in expect.items()):
            fail(f"Krypto-K4: bladet {sheet.name} har okända kolumner på rad 4.")
        for r in range(4, len(sheet.rows)):
            if sheet.blank(r, KRYPTO_INPUT):
                continue
            with place("Krypto-K4, " + sheet.label(r).lower()):
                d, kind, bought, cost, sold, fee, price = (sheet.get(r, c) for c in KRYPTO_INPUT)
                kind = "" if empty(kind) else str(kind).strip()
                if not kind:
                    fail("typ saknas i kolumn C")
                month = partial_month(d)
                stamp = None if month else when(d)
                e, g, h = (atoms_of(v, asset, review_excel=True) or 0 for v in (bought, sold, fee))
                f, i = money_of(cost), money_of(price)
                if min(e, g, h) < 0 or (f or 0) < 0 or (i or 0) < 0:
                    fail("negativa värden stöds inte")
                note = str(sheet.get(r, 15) or "")
                found = re.search(r"\b[0-9a-f]{64}\b" if asset == "BTC" else r"\b[1-9A-HJ-NP-Za-km-z]{80,90}\b", note)
                tx = found.group(0) if found else ""
                if kind in ("Köp", "Mottaget"):
                    if g or h or i:
                        fail(f"{kind.lower()} får inte ha värden i kolumn G–I")
                    out.append(entry("Krypto-K4", asset, stamp, "Köp" if kind == "Köp" else "Okänd", e, 0,
                                     text_of(f), "SEK", tx))
                elif kind in ("Sälj", "Avgift"):
                    if e or f:
                        fail(f"{kind.lower()} får inte ha värden i kolumn E–F")
                    if kind == "Sälj":
                        out.append(entry("Krypto-K4", asset, stamp, "Sälj", g, h, text_of(i), "SEK", tx))
                    else:
                        if g and h:
                            fail("avgiftsrad med både sålt antal och avgift")
                        out.append(entry("Krypto-K4", asset, stamp, "Avgift", h or g, 0, text_of(i), "SEK", tx))
                elif kind == "Justering":
                    if e or f or i:
                        fail("justering kräver utgående antal eller avgift utan SEK-belopp")
                    out.append(entry("Krypto-K4", asset, stamp, kind, g + h, txid=tx))
                    out[-1].update(location=sheet.label(r), adjustment_fee=str(h))
                else:
                    fail(f"typen {clip(kind)} är okänd")
                out[-1]["line"] = sheet.label(r)
                if out[-1].get("precision"):
                    out[-1]["location"] = sheet.label(r)
                if month:
                    out[-1].update(month=month, location=sheet.label(r))
    return out


# ---------------------------------------------------------------- Vanlig tabell

ASSET_RE = "btc|xbt|bitcoin|sol|solana"
FIAT_RE = "sek|kr|usd|eur"
SIMPLE = {
    "date": {"datum", "tid", "tidpunkt", "date", "datetime", "timestamp", "time", "transaktionsdatum",
             "datumtid", "affarsdag", "affarsdatum", "createdat"},
    "type": {"typ", "type", "handelse", "transaktionstyp", "transactiontype", "action", "operation", "kind"},
    "asset": {"tillgang", "asset", "coin", "krypto", "kryptovaluta", "symbol", "token"},
    "currency": {"valuta", "currency", "fiat", "fiatvaluta", "betalvaluta"},
    "txid": {"txid", "txhash", "hash", "transactionhash", "transaktionshash"},
    "ref": {"id", "ref", "referens", "reference", "orderid", "ordernummer", "order", "kvitto", "verifikation",
            "transactionid", "transaktionsid"},
}
COST = "kostnad|kopbelopp|kopesumma|omkostnadsbelopp|anskaffningsvarde|cost|kop"
SALE = "forsaljningspris|forsaljningsbelopp|likvid|proceeds|brutto"
VALUE = "belopp|summa|varde|total|totalt|totalbelopp|value"
KIND_NAMES = {
    "Köp": {"kop", "kopt", "buy", "bought", "purchase", "inkop"},
    "Sälj": {"salj", "salt", "sell", "sold", "sale", "forsaljning", "avyttring", "betalning", "payment",
             "betalningsalj"},
    "Startsaldo": {"startsaldo", "ingaendesaldo", "ingaendebalans", "openingbalance"},
    "Avgift": {"avgift", "fee", "natverksavgift", "networkfee", "flyttavgift"},
    "Egen flytt": {"egenflytt", "egenoverforing", "internflytt", "internaltransfer"},
    "Okänd": {"okand", "unknown", "mottaget", "receive", "received", "deposit", "insattning", "gava", "gift",
              "overforing", "transfer", "send", "sent", "withdrawal", "uttag"},
}
INCOMING = {"mottaget", "receive", "received", "deposit", "insattning", "gava", "gift"}
OUTGOING = {"send", "sent", "withdrawal", "uttag"}
LABELS = dict(date="datum", type="typ", asset="tillgång", currency="valuta", txid="transaktions-ID",
              ref="referens", qty="antal", into="inkommande antal", out="utgående antal", fee="avgift",
              fiatfee="avgift i fiatvaluta", cost="köpbelopp", sale="försäljningsbelopp", value="belopp")


def classify(head):
    """(fält, märkning) för en rubrik. Märkning är tillgång, 'sat' eller fiatvaluta."""
    if not isinstance(head, str):
        return None
    h = norm(head)
    for field, names in SIMPLE.items():
        if h in names:
            return field, None
    if h in ("satoshi", "sats", "sat", "antalsatoshi", "antalsats"):
        return "qty", "sat"
    m = re.fullmatch(rf"(antal|amount|quantity|mangd|volym|belopp|)({ASSET_RE})?", h)
    if m and h and (m[1] != "belopp" or m[2]):
        return "qty", ASSET_NAMES.get(m[2] or "")
    for field, roots in (("into", "inamount|received|mottaget|koptmottaget|kopt|inkopt|in|kop"),
                         ("out", "outamount|sent|skickat|saltskickat|salt|ut|avyttrat|salj")):
        m = re.fullmatch(rf"({roots})({ASSET_RE})?", h)
        if m and (m[2] or m[1] in ("inamount", "outamount", "received", "sent")):
            return field, ASSET_NAMES.get(m[2] or "")
    m = re.fullmatch(rf"(avgift|fee|natverksavgift|networkfee|transaktionsavgift|courtage)"
                     rf"({ASSET_RE}|sat|sats|satoshi|{FIAT_RE})?", h)
    if m:
        tag = m[2] or ""
        if tag in FIAT_NAMES:
            return "fiatfee", FIAT_NAMES[tag]
        return "fee", "sat" if tag.startswith("sat") else ASSET_NAMES.get(tag)
    m = re.fullmatch(rf"({COST}|{SALE}|{VALUE})?({FIAT_RE})?(inkl[a-z]*)?", h)
    if m and (m[1] or m[2]) and not (m[1] == "kop" and not m[2]):
        field = "cost" if re.fullmatch(COST, m[1] or "") else "sale" if re.fullmatch(SALE, m[1] or "") else "value"
        return field, FIAT_NAMES.get(m[2] or "")
    return None


def _header(sheet):
    for r in range(min(30, len(sheet.rows))):
        cols = {}
        for c, cell in enumerate(sheet.rows[r]):
            found = classify(cell)
            if found:
                cols.setdefault(found[0], []).append((c, found[1]))
        if "date" in cols and cols.keys() & {"qty", "into", "out", "fee"}:
            for field, items in cols.items():
                if len(items) > 1:
                    fail(f"{sheet.label(r)}: flera kolumner tolkas som {LABELS[field]}.")
            return r, {field: items[0] for field, items in cols.items()}
    return None


def _generic(sheets):
    found = [(s, h) for s in sheets if (h := _header(s))]
    if not found:
        fail("Okänt format. Hittade varken Exodus, MoonPay, Ramp, Krypto-K4, BTC-Declaration "
             "eller en rubrikrad med datum och antal.")
    if len(found) > 1 and not all(norm(s.name) in ASSET_NAMES for s, _ in found):
        fail("Flera blad ser ut som transaktionstabeller (" + ", ".join(s.name for s, _ in found)
             + "). Spara bladet som ska importeras i en egen fil.")
    out = []
    for sheet, (top, cols) in found:
        out += _table(sheet, top, cols)
    return out


def _table(sheet, top, cols):
    tags = {"BTC" if cols[f][1] == "sat" else cols[f][1] for f in ("qty", "into", "out", "fee") if f in cols}
    tags.discard(None)
    if len(tags) > 1:
        fail(f"{sheet.label(top)}: rubrikerna blandar BTC och SOL.")
    head_asset = next(iter(tags), None)
    sheet_asset = ASSET_NAMES.get(norm(sheet.name))
    if "currency" in cols and "asset" not in cols:
        seen = {norm(sheet.raw(r, cols["currency"][0])) for r in range(top + 1, len(sheet.rows))} - {""}
        if seen and seen <= ASSET_NAMES.keys():
            cols["asset"] = cols.pop("currency")
    used = [c for c, _ in cols.values()]
    states = [c for c, v in enumerate(sheet.rows[top]) if norm(v) in ("status", "state")]
    out = []
    for r in range(top + 1, len(sheet.rows)):
        if sheet.blank(r, used):
            continue
        with place(sheet.label(r)):
            def cell(field):
                return sheet.get(r, cols[field][0]) if field in cols else None
            if any(norm(sheet.get(r, c)) not in (
                    "completed", "complete", "confirmed", "slutford", "bekraftad", "success", "successful")
                   for c in states):
                fail("Välj bara genomförda transaktioner. Kontrollera status i filen.")
            raw_asset = cell("asset")
            asset = asset_of(raw_asset) if not empty(raw_asset) else head_asset or sheet_asset
            if not asset:
                fail("tillgång saknas. Lägg till en kolumn för tillgång eller skriv t.ex. Antal BTC i rubriken")
            if head_asset and asset != head_asset:
                fail(f"raden avser {asset} men rubriken {head_asset}")
            stamp = when(cell("date"))
            code = norm(cell("type"))
            kind = next((k for k, names in KIND_NAMES.items() if code in names), None) if code else "Okänd"
            if not kind:
                fail(f"händelsetypen {clip(cell('type'))} är okänd")

            def qty(field):
                if field not in cols:
                    return 0
                if cols[field][1] == "sat":
                    return atoms_of(cell(field), "BTC", places=0) or 0
                if field == "fee" and cols[field][1] is None and number(cell(field)):
                    fail("ange avgiftens valuta i rubriken, t.ex. Avgift BTC eller Avgift SEK")
                return atoms_of(cell(field), asset, what=LABELS[field], review_excel=bool(sheet.name)) or 0
            q, into, out_, fee = qty("qty"), qty("into"), qty("out"), qty("fee")
            if q and (into or out_) or (into and out_):
                fail("raden har både antal och in/ut eller både in och ut")
            if into < 0 or out_ < 0:
                fail("negativt värde i in- eller ut-kolumnen")
            amount, fee = abs(q or into or out_), abs(fee)
            if kind in ("Köp", "Startsaldo") and (q < 0 or out_):
                fail(f"{kind.lower()} med utgående antal")
            if kind == "Sälj" and into:
                fail("sälj med inkommande antal")
            if code in INCOMING and (q < 0 or out_) or code in OUTGOING and into:
                fail("typen stämmer inte med riktningen")
            inferred_out = kind == "Okänd" and (q < 0 or out_ or code in OUTGOING)
            if inferred_out:
                kind = "Sälj"
            if kind == "Avgift" or (not amount and fee and kind in ("Egen flytt", "Okänd")):
                if amount and fee:
                    fail("avgiftsrad med både antal och avgift")
                kind, amount, fee = "Avgift", amount or fee, 0
            if not amount:
                fail("antal saknas")
            if "fiatfee" in cols and money_of(cell("fiatfee")):
                fail("avgift i fiatvaluta kan inte läggas till utan att gissa om den ingår i beloppet. "
                     "Ange totalbeloppet i stället")
            allowed = {"Köp": {"cost", "value"}, "Startsaldo": {"cost", "value"},
                       "Sälj": {"sale", "value"}}.get(kind, {"cost", "sale", "value"})
            amounts = [(f, money_of(cell(f)), cols[f][1]) for f in ("cost", "sale", "value") if f in cols]
            amounts = [a for a in amounts if a[1]]
            for field, _, _ in amounts:
                if field not in allowed:
                    fail(f"{LABELS[field]} kan inte anges för typen {kind}")
            if len(amounts) > 1:
                fail("flera belopp på samma rad")
            original = currency = ""
            if amounts:
                _, money, tag = amounts[0]
                row_currency = fiat_of(cell("currency")) if not empty(cell("currency")) else None
                if tag and row_currency and tag != row_currency:
                    fail(f"valutan {row_currency} stämmer inte med rubrikens {tag}")
                currency = tag or row_currency or fail("valuta saknas för beloppet")
                original = text_of(money)
            out.append(entry("Tabell", asset, stamp, kind, amount, fee, original, currency,
                             cell("txid"), cell("ref")))
            if out[-1].get("precision"):
                out[-1]["location"] = sheet.label(r)
            if inferred_out:
                out[-1]["review"] = True
            if code in ("receive", "send", "sent"):
                out[-1].update(kind="Okänd", direction="out" if inferred_out else "in",
                               review=True, original="")
    return out


# ---------------------------------------------------------------- Ingång

def parse(data: bytes, filename: str) -> list[dict]:
    if not isinstance(data, (bytes, bytearray)):
        fail("Filen kunde inte läsas.")
    data = bytes(data)
    if not data.strip():
        fail("Filen är tom.")
    if len(data) > MAX_BYTES:
        fail("Filen är för stor (högst 20 MB).")
    name = str(filename or "").lower()
    if data[:4] == b"PK\x03\x04":
        rows = _excel(data)
    elif data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        fail("Äldre .xls och lösenordsskyddade arbetsböcker stöds inte. Spara som .xlsx utan lösenord.")
    elif data[:5] == b"%PDF-" or name.endswith((".xlsx", ".xlsm", ".xls", ".ods", ".pdf")):
        fail("Filtypen stöds inte eller filen är skadad. Använd CSV eller .xlsx.")
    else:
        table = _csv_rows(data)
        if not table:
            fail("Filen innehåller inga transaktioner.")
        head = {norm(h) for h in table[0]}
        if EXODUS <= head:
            rows = _exodus(_records(table, "Exodus"))
        elif MOONPAY <= head:
            rows = _moonpay(_records(table, "MoonPay"))
        elif RAMP <= head:
            rows = _ramp(_records(table, "Ramp"))
        else:
            from .statement import find
            sheets = [Sheet("", table)]
            rows = find(sheets)
            if rows is None:
                rows = _generic(sheets)
    if not rows:
        fail("Filen innehåller inga transaktioner.")
    return rows
