"""Local OCR only. Documents are temporary and every proposed row is reviewed."""
import re
import subprocess
import tempfile
import threading
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from . import readers, statement, file_guard

LIMIT = threading.BoundedSemaphore(1)
PREVIEW_LIMIT = threading.BoundedSemaphore(1)
MAX_PAGES = 6
MAX_SIZE = 8 * 1024 * 1024
FORMATS = {b"%PDF-": "pdf", b"\x89PNG\r\n\x1a\n": "png", b"\xff\xd8\xff": "jpg"}
KINDS = {"buy": "Köp", "sell": "Sälj", "send": "Utgående", "receive": "Inkommande",
         "withdrawal": "Utgående", "deposit": "Inkommande"}
CODES = {"Köp": "buy", "Sälj": "sell", "Utgående": "send", "Inkommande": "receive"}
PROVIDERS = ("Revolut", "MoonPay", "Ramp", "Exodus", "Kvitto")

MONTH = (r"jan(?:uari|uary)?|feb(?:r|ruari|ruary)?|mar(?:s|ch)?|apr(?:il)?|ma[jy]|jun[ie]?|jul[iy]?|"
         r"aug(?:usti|ust)?|sep(?:t|tember)?|o[kc]t(?:ober)?|nov(?:ember)?|dec(?:ember)?")
MONTHS = dict(readers.MONTHS, maj=5, okt=10)
# A dot between hours and minutes needs "kl": "2024-03-02 10.50 SEK" is an amount.
CLOCK = r"(?:(?:kl\.?|klockan)[ ]*\d{1,2}[.:]\d\d(?:[.:]\d\d)?|\d{1,2}:\d\d(?::\d\d(?:\.\d+)?)?)(?!\d|:\d)(?:[ ]?[ap]\.?m\b\.?)?"
ZONE = (r"(?:[ ]?\(?(?:(?:UTC|GMT)(?:[ ]?[+-]\d{1,2}(?::?\d\d)?)?|Z|CES?T|EES?T|BST|IST|JST|[ECMP][SD]T)\b\)?"
        r"|[+-]\d\d:?\d\d\b|[ ][+-]\d\d:\d\d\b)")
DATE = re.compile(
    rf"(?:(?<![\d-])(?P<iy>\d{{4}})(?P<sep>[-/.])(?P<im>\d\d)(?P=sep)(?P<id>\d\d)(?!\d|[-/]\d)"
    rf"|(?<![\d.,/-])(?P<dd>\d{{1,2}})(?:\.|:[ae]|st|nd|rd|th)?[ ]+(?P<dm>{MONTH})\.?,?[ ]+(?P<dy>\d{{4}})\b"
    rf"|\b(?P<mm>{MONTH})\.?[ ]+(?P<md>\d{{1,2}})(?:st|nd|rd|th)?,?[ ]+(?P<my>\d{{4}})\b"
    rf"|(?<![\d./-])(?P<na>\d{{1,2}})(?P<ns>[-/.])(?P<nb>\d{{1,2}})(?P=ns)(?P<ny>\d{{4}})\b)"
    rf"(?:(?:T|[ ]*,?[ ]*(?:(?:at|-|–|·)[ ]+)?)(?P<clock>{CLOCK})(?P<zone>{ZONE})?)?", re.I)
TIME = re.compile(rf"(?:tid|tidpunkt|klockslag|time)?[ ]*:?[ ]*(?P<clock>{CLOCK})(?P<zone>{ZONE})?", re.I)
WRONG_DATE = re.compile(r"utskri|printed|generera|generated|export|förfall|\bdue\b|giltig|valid|expir|född|birth|period", re.I)
TRADE_DATE = re.compile(r"transaktionsdatum|transaction date|köpdatum|purchase date|sälj?datum|försäljningsdatum|"
                        r"genomför|slutför|utförd|completed|executed", re.I)

NUMBER = r"(?<![\d.,])(?<!\d:)\d+(?:[ ]\d{3})*(?:[.,]\d+)*"
CASH = re.compile(rf"(?:{NUMBER}\s*(?:(?:SEK|EUR|USD|kr)\b|[€$](?!\d))|(?:\b(?:SEK|EUR|USD)|€|\$)\s*\d+(?:[ ]\d{{3}})*(?:[.,]\d+)*)", re.I)
QUANTITY = re.compile(r"(?<![\d.,])(?<!\d:)([-+]?\d+(?:[.,]\d+)?)\s*(BTC|SOL|Bitcoin|Solana)\b(?!\s*[=≈])", re.I)

# Words that name the event by themselves, and words that only count next to an amount or alone on a line.
STRONG = {
    "buy": r"buy|bought|purchased?(?!\s+(?:price|date))|köp(?:te?)?|kop|inköp",
    "sell": r"sell|sold|sälj|salj|sålt|såld|sålde|försäljning|forsaljning",
    "send": r"(?<!you )send|transfer out|överföring ut|utgående(?!\s+(?:moms|saldo|balans))",
    "receive": r"(?<!you )(?<!you'll )(?<!you will )receive|transfer in|överföring in|inkommande(?!\s+(?:moms|saldo|balans|betalning))",
    "withdrawal": r"withdrawal|uttag",
    "deposit": r"deposit|insättning|insattning",
}
WEAK = {"send": r"sent|skicka|skickat|skickade|skickats",
        "receive": r"received|ta emot|tog emot|tagit emot|mottagit|mottaget|mottagen|mottagna"}
# Direction is unknown for a bare transfer. Such rows are shown with an empty event.
TRANSFER = r"transfer|överföring|overforing|flytt|egen flytt"
WORDS = "|".join([*STRONG.values(), *WEAK.values(), TRANSFER])
ROW = re.compile(rf"\s*(BTC|SOL|BIC)\s+({WORDS})\s+([-+]?[\d.,]+)\s+(.+)", re.I)
TYPE = re.compile(r"(?:transaktions?typ|transaction type|typ|type|händelse|operation)(?:\s*:\s*|\s+)(.+)", re.I)
NOT_TRADE = re.compile(rf"\b(?:{TRANSFER}|swap|exchange|byte|växling|reward|belöning)\b", re.I)
UNFINISHED = (r"failed|pending|cancell?ed|declined|rejected|refunded|reverted|processing|misslyckad|misslyckades|avbruten|"
              r"väntar|väntande|pågår|pågående|behandlas|nekad|avvisad|återbetald|makulerad|ej genomförd|inte genomförd")

BALANCE = re.compile(r"\b(?:\w*saldo|balance|innehav|holdings)\b", re.I)
RATE = re.compile(r"(?:\w+\s+)?(?:\w*kurs|rate|price|\w*pris)\b", re.I)
FEE_WORD = re.compile(r"(?:avgift(?:er|en|erna)?|\bfees?|\bcourtage)\b", re.I)
FEE = re.compile(r"((?:[^\W\d]+[ -]){0,3}?[^\W\d]*(?:avgift(?:er|en|erna)?|\bfees?|\bcourtage))[\s:.]*[-+]?(?=[\d€$SEU])", re.I)
BOUNDED = re.compile(r"\b(?:inkl\w*|incl\w*|exkl\w*|excl\w*|före|efter|before|after|utan|without)\b", re.I)
ESTIMATE = re.compile(r"\b(?:est|estimated|uppskattad\w*|beräknad\w*|max\w*|min|minsta|minimum|från|from|cirka|ca)\b", re.I)
WITH_FEE = r"(?:\s*\(?\s*(?:inkl\w*|incl\w*)\.?\s+(?:alla\s+|all\s+)?(?:avgift(?:er)?|fees?|moms|vat)\s*\)?)?"
TOTAL = r"total(?:t|summa|belopp| amount|t belopp)?"
PAID = (r"total paid|totalt betalt|amount paid|att betala|betalt(?: belopp)?|"
        r"du (?:har )?(?:betalar|betalade|betalat)|you (?:paid|pay)")
PAYOUT = (r"du (?:får|fick|har fått|tar emot)|you(?:'ll| will)? (?:receive|received|get|got)|utbetalning|"
          r"utbetalt(?: belopp)?|mottaget belopp|(?:total )?payout")
AMOUNT = r"belopp|summa|amount"
LABEL = re.compile(rf"(?:{TOTAL}|{PAID}|{PAYOUT}|{AMOUNT}|(?:[^\W\d]+[ -]){{0,3}}?[^\W\d]*(?:avgift(?:er)?|\bfees?|\bcourtage)|"
                   rf"(?:\w+\s+)?(?:\w*saldo|balance|\w*kurs|rate|price|\w*pris)|antal|kvantitet|quantity){WITH_FEE}\s*:?", re.I)

ISSUERS = {
    "Revolut": (r"revolut", r"ltd|limited|bank|uab|digital assets|payments|securities|crypto|krypto", r"revolut\.com"),
    "MoonPay": (r"moon ?pay", r"ltd|limited|usa|inc|netherlands", r"moonpay\.(?:com|io)"),
    # "Ramp" is also an ordinary word, so it needs a line of its own or the company's name.
    "Ramp": (r"ramp", r"network|swaps", r"(?:ramp\.network|rampnetwork\.com)"),
    "Exodus": (r"exodus", r"movement|wallet|inc", r"exodus\.(?:com|io)"),
}
DOCUMENT = (r"(?:kvitto|köpkvitto|receipt|order|orderbekräftelse|order confirmation|transaction receipt|"
            r"statement|account statement|kontoutdrag|kryptokontoutdrag)")
# A named card, bank or wallet says where money went, not who issued the document.
COUNTERPART = re.compile(r"\b(?:betal\w*|paid|pay|payment|kort|card|wallet|plånbok|till|to|från|from|via|with|med|"
                         r"destination|mottagare|recipient|avsändare|sender|adress|address|bank|konto|account|note|"
                         r"anteckning|meddelande|powered|partner)\b", re.I)


def _run(tmp, deadline, *cmd, png=False):
    with tempfile.TemporaryFile(dir=tmp) as result:
        subprocess.run(file_guard.command(tmp, *cmd),
                       cwd=tmp, check=True, timeout=max(.1, deadline-time.monotonic()),
                       stdin=subprocess.DEVNULL, stdout=result, stderr=subprocess.DEVNULL,
                       env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "OMP_THREAD_LIMIT": "1",
                            "HOME": tmp, "TMPDIR": tmp})
        if png:
            result.seek(0)
            data = result.read(25165825)
            if len(data) > 25165824 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("Ogiltig PDF-bild.")
            return data
        if result.tell() > 400000:
            raise Unreadable("För mycket text. Dela upp underlaget.")
        result.seek(0)
        return result.read().decode("utf-8", "replace")


class PreviewBusy(ValueError):
    pass


class LargeThumbnail(ValueError):
    pass


def thumbnail(data, *, scan=False):
    if not data or len(data) > readers.MAX_BYTES:
        raise ValueError("Ogiltig bildstorlek.")
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryFile(dir=tmp) as output:
        try:
            result = subprocess.run(
                file_guard.command(tmp, thumbnail=True) + (["--scan"] if scan else []),
                input=data, stdout=output, stderr=subprocess.DEVNULL,
                timeout=12, cwd=tmp,
                env={"PATH": "/usr/bin:/bin", "HOME": tmp, "TMPDIR": tmp,
                     "VIPS_CONCURRENCY": "1", "VIPS_BLOCK_UNTRUSTED": "1"},
            )
            output.seek(0)
            image = output.read(1048577)
        except subprocess.TimeoutExpired:
            raise ValueError("Bilden tog för lång tid att läsa.") from None
    if result.returncode == 3:
        raise LargeThumbnail("Bilden är för stor.")
    magic = b"\x89PNG\r\n\x1a\n" if scan else b"\xff\xd8\xff"
    if result.returncode or len(image) > 1048576 or not image.startswith(magic):
        raise ValueError("Kunde inte läsa bilden.")
    return image


def screen_text(data):
    """Second pass for photographed displays. Never alter the original."""
    with LIMIT, tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "screen.png"
        src.write_bytes(thumbnail(data, scan=True))
        return _run(tmp, time.monotonic()+10, "tesseract", str(src), "stdout", "-l", "eng", "--psm", "11")


def preview_page(data, page, small=False):
    """Render one bounded PDF page without executing document content in the browser."""
    if not PREVIEW_LIMIT.acquire(timeout=2):
        raise PreviewBusy("En annan PDF visas. Försök igen.")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            return _render_page(tmp, data, page, small)
    finally:
        PREVIEW_LIMIT.release()


def _render_page(tmp, data, page, small):
    src = Path(tmp) / "input.pdf"
    src.write_bytes(data)
    deadline = time.monotonic() + 12
    try:
        info = _run(tmp, deadline, "pdfinfo", str(src))
        count = re.search(r"^Pages:\s+(\d+)", info, re.M)
        if not count or not 1 <= page <= int(count[1]):
            raise ValueError("Ogiltig sida.")
        image = _run(tmp, deadline, "pdftoppm", "-singlefile", "-scale-to", "240" if small else "1800", "-png",
             "-f", str(page), "-l", str(page), str(src), png=True)
        return image, int(count[1])
    except subprocess.SubprocessError as exc:
        raise ValueError("PDF-filen kunde inte visas.") from exc


class Unreadable(ValueError):
    """The original needs manual review. Retrying transient failures stays possible."""


def extract(data):
    suffix = next((ext for magic, ext in FORMATS.items() if data.startswith(magic)), None)
    if not suffix or len(data) > MAX_SIZE:
        raise ValueError("Välj PDF, PNG eller JPEG på högst 8 MB.")
    if not LIMIT.acquire(False):
        raise ValueError("En annan fil håller på att läsas. Försök igen om en stund.")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / ("input." + suffix)
            src.write_bytes(data)
            deadline = time.monotonic() + 22

            def run(*cmd):
                return _run(tmp, deadline, *cmd)

            def scan(image):
                return run("tesseract", str(image), "stdout", "-l", "eng+swe", "--psm", "6")

            if suffix == "pdf":
                info = run("pdfinfo", str(src))
                count = re.search(r"^Pages:\s+(\d+)", info, re.M)
                if not count or not 1 <= int(count[1]) <= MAX_PAGES:
                    raise Unreadable("Välj en PDF med högst sex sidor.")
                pages = []
                for i in range(1, int(count[1])+1):
                    page = run("pdftotext", "-layout", "-f", str(i), "-l", str(i), str(src), "-")
                    if not DATE.search(clean(page)) or not re.search(r"\b(BTC|SOL)\b", page, re.I):
                        run("pdftoppm", "-singlefile", "-scale-to", "2200", "-png",
                            "-f", str(i), "-l", str(i), str(src), "page")
                        page = scan(Path(tmp) / "page.png")
                    pages.append(page)
                text = "\n".join(pages)
            else:
                text = scan(src)
            if not text.strip():
                raise Unreadable("Ingen läsbar text. Prova en tydligare bild.")
            if len(text) > 400000:
                raise Unreadable("För mycket text. Dela upp underlaget.")
            return text
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Dokumentet kunde inte läsas. Prova en mindre, olåst PDF eller en tydligare bild.") from exc
    finally:
        LIMIT.release()


def clean(text):
    """Same letters and spaces whatever the PDF or OCR engine produced."""
    text = unicodedata.normalize("NFC", text).replace("\u2212", "-").replace("\u2019", "'")
    return re.sub(r"[\t\u00a0\u2007\u2009\u202f]", " ", text)


def provider(text):
    """Name the issuer only on clear evidence from exactly one of them, otherwise 'Kvitto'."""
    # Columns in a PDF are separate cells.
    lines = [cell.strip() for line in clean(text).splitlines() for cell in re.split(" {3,}", line) if cell.strip()]
    found = set()
    for i, line in enumerate(lines):
        # "Payment method" on one line and "Revolut" on the next.
        heading = i and not re.search(r"\d", lines[i-1]) and len(lines[i-1].split()) <= 4 and lines[i-1]
        labelled = heading and COUNTERPART.search(heading) and not re.search(rf"\b{DOCUMENT}\b", heading, re.I) and not any(
            re.search(rf"\b{name}\b", heading, re.I) for name, _, _ in ISSUERS.values())
        for source, (name, company, site) in ISSUERS.items():
            title = rf"(?:{name}(?:\s+(?:{company}))*(?:\s+{DOCUMENT})?|{DOCUMENT}\s+(?:from|från)\s+{name}|(?:your|ditt|din)\s+{name}\s+{DOCUMENT})"
            if re.fullmatch(title + r"\s*[.:!]?", line, re.I):
                if not labelled:
                    found.add(source)
                continue
            own = re.match(rf"(?:(?:©|\(c\)|copyright)\s*)?(?:\d{{4}}\s+)?{name}(?:\s+(?:{company}))+\b(.*)", line, re.I)
            web = re.search(rf"(?<![\w-])(?:[\w-]+\.)*{site}\b(?![.-]\w)", line, re.I)
            if not labelled and (own and not COUNTERPART.search(own[1]) or web and not COUNTERPART.search(line)):
                found.add(source)
    return found.pop() if len(found) == 1 else "Kvitto"


def moment(m, clock=None):
    """(day, exact time or None). Raises ValueError rather than choosing between day and month."""
    g = m.groupdict()
    if g["iy"]:
        year, month, day = g["iy"], g["im"], g["id"]
    elif g["dy"] or g["my"]:
        year, day = g["dy"] or g["my"], g["dd"] or g["md"]
        month = MONTHS[(g["dm"] or g["mm"])[:3].lower()]
    else:
        year, a, b = int(g["ny"]), int(g["na"]), int(g["nb"])
        if a <= 12 and b <= 12 and a != b:
            raise ValueError("Tvetydigt datum.")
        day, month = (b, a) if b > 12 else (a, b)
    day = date(int(year), int(month), int(day))
    clock = clock or (m if g["clock"] else None)
    if not clock:
        return day, None
    raw, zone = clock["clock"], (clock["zone"] or "").strip(" ()").upper()
    hour, minute, *rest = (int(v) for v in re.findall(r"\d+", raw)[:3])
    half = re.search(r"([ap])\.?m\b", raw, re.I)
    if half:
        if not 1 <= hour <= 12:
            raise ValueError("Ogiltigt klockslag.")
        hour = hour % 12 + (12 if half[1].lower() == "p" else 0)
    exact = datetime(day.year, day.month, day.day, hour, minute, *rest)
    if zone:
        offset = re.fullmatch(r"(?:UTC|GMT)?\s?([+-])(\d{1,2}?):?(\d\d)?", zone)
        if zone in ("UTC", "GMT", "Z"):
            shift = timedelta(0)
        elif zone in ("CET", "CEST"):
            shift = timedelta(hours=len(zone) - 2)
        elif offset:
            shift = timedelta(hours=int(offset[2]), minutes=int(offset[3] or 0)) * (1 if offset[1] == "+" else -1)
        else:
            raise ValueError("Okänd tidszon.")
        exact = exact.replace(tzinfo=timezone(shift))
    return day, exact


def instant(matches, clock=None):
    """One unambiguous time, else None. A bare day may repeat a day that also has a clock."""
    try:
        found = [moment(m) for m in matches]
        exact = {readers.when(t) for _, t in found if t}
        days = {d for d, _ in found}
        if len(exact) > 1 or len(days) != 1:
            return None
        if exact:
            return exact.pop()
        if clock:
            return readers.when(moment(matches[0], clock)[1])
        return readers.when(days.pop())
    except (ValueError, OverflowError):
        return None


def receipt_time(lines):
    usual, trade, clocks = [], [], []
    for i, line in enumerate(lines):
        found = list(DATE.finditer(line))
        label = line
        if found and not line[:found[0].start()].strip() and i and not re.search(r"\d", lines[i-1]):
            label = lines[i-1] + " " + line
        if found and not WRONG_DATE.search(label):
            usual += found
            if TRADE_DATE.search(label):
                trade += found
        m = TIME.fullmatch(line)
        if m:
            clocks.append(m)
    return instant(trade or usual, clocks[0] if len({m[0].lower() for m in clocks}) == 1 else None)


def events(text, words):
    return {KINDS[code] for code, pattern in words.items() if re.search(rf"\b(?:{pattern})\b", text, re.I)}


def receipt_kind(lines):
    if any(re.match(rf"(?:status|state)\b.*\b(?:{UNFINISHED})\b|(?:{UNFINISHED})[.!]?$", line, re.I) for line in lines):
        return ""
    # "Withdrawal fee" describes a fee, not the event.
    lines = [re.sub(r"\b[^\W\d]+[ -](?:fees?|avgift(?:er)?)\b", "", line, flags=re.I) for line in lines]
    for line in lines:
        m = TYPE.fullmatch(line)
        if m:
            found = events(m[1], STRONG) | events(m[1], WEAK)
            if found or NOT_TRADE.search(m[1]):
                return found.pop() if len(found) == 1 else ""
    found = set()
    for line in lines:
        found |= events(line, STRONG)
        if QUANTITY.search(line) or any(re.fullmatch(p, line, re.I) for p in WEAK.values()):
            found |= events(line, WEAK)
    return found.pop() if len(found) == 1 else ""


def money(text):
    """Exactly one readable amount with a currency, else None."""
    found = CASH.findall(text)
    try:
        value, currency = statement.cash(found[0]) if len(found) == 1 else (None, None)
    except (ValueError, ArithmeticError):
        return None
    return (value, currency) if value is not None and currency else None


def is_value(line):
    return bool(re.fullmatch(rf"[-+]?\s*(?:{CASH.pattern})", line, re.I)
                or QUANTITY.fullmatch(line))


def fields(lines):
    """Join a label with the value below it, but only when the pairing is certain."""
    out, loose, i = [], False, 0
    while i < len(lines):
        below = lines[i+1] if i+1 < len(lines) else ""
        if LABEL.fullmatch(lines[i]):
            alone = not (i and LABEL.fullmatch(lines[i-1])) and not (i+2 < len(lines) and is_value(lines[i+2]))
            if is_value(below) and alone:
                out.append(lines[i].rstrip(": ") + " " + below)
                i += 2
                continue
            loose = loose or is_value(below) or bool(LABEL.fullmatch(below))
        out.append(lines[i])
        i += 1
    # Labels and values in separate columns cannot be paired. Use neither.
    return [line for line in out if not (loose and is_value(line))]


def quantity(lines):
    """(asset, units). Repeats of the same amount are one amount. Anything uncertain is left empty."""
    found, assets, certain, negative = {}, set(), True, False
    for line in lines:
        if BALANCE.search(line) or RATE.match(line):
            continue
        for m in QUANTITY.finditer(line):
            number, before = Decimal(m[1].replace(",", ".")), line[:m.start()]
            if not number or re.search(r"(?:\bper|/|\bà)\s*$", before, re.I):
                continue
            # A fee in crypto may be part of the amount, and a space may split a number.
            if FEE_WORD.search(line) or (re.search(r"\d $", before) and re.match(r"\d{3}(?!\d)", m[1])):
                certain = False
            negative = negative or number < 0
            assets.add(readers.asset_of(m[2]))
            found.setdefault(abs(number), m[1].lstrip("+-"))
    if len(assets) != 1:
        return "", ""
    units = found.popitem()[1] if certain and len(found) == 1 else ""
    return assets.pop(), "-" * (negative and bool(units)) + units


def receipt_fee(lines):
    found = {}
    for line in lines:
        if not FEE_WORD.search(line) or BOUNDED.search(line):
            continue
        if any(Decimal(m[1].replace(",", ".")) for m in QUANTITY.finditer(line)):
            return None
        if not CASH.search(line):
            continue
        m = FEE.match(line)
        amount = money(line)
        if not m or not amount or not CASH.match(line[m.end():]) or ESTIMATE.search(line):
            return None
        label = m[1].lower()
        if found.setdefault(label, amount) != amount:
            return None
    total = {v for k, v in found.items() if re.match("total|summa", k)}
    plain = {v for k, v in found.items() if re.fullmatch("avgift(?:er|en|erna)?|fees?", k)}
    parts = [v for k, v in found.items() if not re.match("total|summa", k)]
    if total or plain:
        # Without a total, a plain fee may or may not include the named ones.
        if not total and len(plain) != len(set(parts)):
            return None
        chosen = total or plain
        return chosen.pop() if len(chosen) == 1 else None
    if len({currency for _, currency in parts}) != 1:
        return None
    return sum(v for v, _ in parts), parts[0][1]


def receipt_value(lines, kind):
    """Total paid at a purchase, amount received at a sale. Never computed from other fields."""
    has_fee = any(FEE_WORD.search(line) and not re.search(r"\b(?:ingen|inga|no|free|gratis)\b", line, re.I)
                  and (re.search("[1-9]", line) or not re.search("0", line)) for line in lines)
    tiers = {"Köp": [f"{PAID}|{TOTAL}"] + [AMOUNT] * (not has_fee),
             "Sälj": [PAYOUT] + [f"{TOTAL}|{AMOUNT}"] * (not has_fee)}.get(kind, [])
    for labels in tiers:
        found = []
        for line in lines:
            m = re.match(rf"(?:{labels}){WITH_FEE}[\s:.]*[-+]?", line, re.I)
            if m and CASH.match(line, m.end()):
                found.append(money(line))
        if found:
            return found[0] if len(set(found)) == 1 else None
    return None


def suggestions(text):
    """Use only allowlisted fields. No raw receipt text is retained."""
    from . import ramp
    text = clean(text)
    purchase = ramp.receipt(text)
    if purchase:
        return [purchase]
    rows = []
    for line in text.splitlines():
        m = ROW.match(line)
        if not m:
            continue
        asset, word, units, tail = m.groups()
        if asset.upper() == "BIC" and re.search(r"\bBTC\b", text) and re.search(r"\bBitcoin\b", text, re.I):
            asset = "BTC"
        kinds = events(word, STRONG) | events(word, WEAK)
        if re.search(rf"\b(?:{UNFINISHED})\b", tail, re.I):
            kinds = set()
        dates = list(DATE.finditer(tail))
        found = CASH.findall(tail[:dates[0].start()] if dates else tail)
        amounts = [money(v) for v in found] if len(found) == 3 else [None] * 3
        rows.append(proposal(asset, kinds.pop() if len(kinds) == 1 else "", units,
                             instant(dates), amounts[1], amounts[2]))
    if not rows:
        # Simple single receipts. Never infer a trade from just a balance.
        if re.search(r"crypto account statement|quantity.+price.+value.+fees|"
                     r"^\s*(?:revolut\s+)?(?:krypto\w*[ -]?)?kontoutdrag(?:\s+för\s+krypto\w*)?\s*$|krypto\w*[ -]?kontoutdrag|"
                     r"(?:antal|kvantitet).+pris.+värde.+avgift", text, re.I | re.M):
            raise ValueError("Ingen transaktion kunde läsas säkert. Prova Revoluts CSV eller Excel.")
        lines = [re.sub(" {2,}", "  ", line.strip()) for line in text.splitlines() if line.strip()]
        stamp, kind = receipt_time(lines), receipt_kind(lines)
        # Dates and percentages must not be mistaken for amounts.
        lines = [re.sub(r"\(?(?<![\d.,])\d+(?:[.,]\d+)?\s*%\)?", "", DATE.sub("", line)).strip() for line in lines]
        lines = fields([line for line in lines if line])
        asset, units = quantity(lines)
        value, fee = receipt_value(lines, kind), receipt_fee(lines)
        if value and fee and value[1] != fee[1]:
            value = fee = None
        rows.append(proposal(asset, kind, units, stamp, value, fee))
    if len(rows) > 100:
        raise ValueError("Dela upp dokumentet i högst 100 transaktioner per fil.")
    return rows


def proposal(asset, kind, units, stamp, value, fee):
    row = dict(asset=asset.upper() if asset.upper() in readers.PLACES else "",
               kind=kind, units=units.lstrip("+-"), stamp="", value="", fee="", currency="")
    if units.startswith("-") and kind in ("Köp", "Inkommande"):
        row["kind"] = ""
    if re.fullmatch(r"[1-9]\d{0,2},\d{3}", row["units"]):
        row["units"] = ""  # Swedish decimals or English thousands.
    elif "." not in row["units"] and row["units"].count(",") == 1:
        row["units"] = row["units"].replace(",", ".")
    if stamp is not None:
        row["stamp"] = datetime.fromtimestamp(stamp, readers.TZ).strftime("%Y-%m-%dT%H:%M:%S")
    if fee:
        row.update(fee=readers.text_of(fee[0]), currency=fee[1])
    if value and row["kind"] in ("Köp", "Sälj") and row["currency"] in ("", value[1]):
        row.update(value=readers.text_of(value[0]), currency=value[1])
    return row


def confirmed(form):
    if form.get("reviewed") != "yes":
        raise ValueError("Jämför med originalet och bekräfta uppgifterna.")
    if not re.fullmatch(r"[0-9]{1,3}", form.get("count", "")):
        raise ValueError("Kontrollera antalet händelser.")
    count = int(form["count"])
    source = form.get("provider")
    if not 1 <= count <= 100 or source not in PROVIDERS:
        raise ValueError("Kontrollera filen.")
    records = []
    for i in range(count):
        def field(name):
            return form.get(f"{name}_{i}", "").strip()
        if field("skip"):
            continue
        with readers.place(f"Händelse {i+1}"):
            code = CODES.get(field("kind"))
            if not code or field("asset") not in readers.PLACES:
                raise ValueError("Välj händelse och tillgång.")
            if code not in ("buy", "sell") and field("value"):
                raise ValueError("Lämna beloppet tomt vid överföring.")
            if field("currency") not in readers.FIATS and (field("fee") or field("value")):
                raise ValueError("Välj valuta.")
            row = statement.transaction(dict(type=code, symbol=field("asset"), quantity=field("units"),
                 date=field("stamp"), value=field("value"), fees=field("fee"), currency=field("currency")))
            row["source"] = source
            records.append(row)
    if not records:
        raise ValueError("Välj minst en händelse.")
    return records
