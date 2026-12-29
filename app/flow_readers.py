"""Strict readers for exchange and wallet history: Safello CSV, QuickBit CSV and Proton Wallet PDF.

Each layout is checked field by field. Anything unknown stops the whole file, so no row is lost silently.
"""

import csv
import hashlib
import io
import re
import subprocess
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from . import documents

TZ = ZoneInfo("Europe/Stockholm")
MAX_SIZE = 8 * 1024 * 1024
MAX_TEXT = 400000
MAX_PAGES = 20
MAX_BTC = Decimal(21000000)
MAX_FEE = Decimal(
    "0.01"
)  # A small withdrawal may cost more than it moves, so the limit is absolute.
SAFELLO = (
    "amount;completed;created;currency;fee;fiat_currency;fiat_fee;fiat_gross_amount;status;"
    "tx_address;tx_hash;type;order_id;wallet_id"
).split(";")
QUICKBIT = (
    "ID,Date,Sent Amount,Sent Currency,Received Amount,Received Currency,Fee Amount,Fee Currency,"
    "Description,TxHash"
).split(",")
MONTHS = (
    "January February March April May June July August September October November December"
).split()
DAYS = "Mon Tue Wed Thu Fri Sat Sun".split()
HASH = re.compile(r"[0-9a-fA-F]{64}")
ADDRESS = re.compile(r"[0-9A-Za-z]{26,90}")
UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
# A browser writes its own zone here, so the offset is read and never assumed.
JS_DATE = re.compile(
    r"([A-Z][a-z]{2}) ([A-Z][a-z]{2}) (\d\d) (\d{4}) (\d\d):(\d\d):(\d\d) "
    r"GMT([+-])(\d\d)([0-5]\d)(?: \([^()]+\))?",
    re.ASCII,
)
QB_DATE = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", re.ASCII)

BTC = r"(\d+\.\d{8}) BTC"
CASH = r"\d[\d,]*\.\d\d [A-Z]{3}"
PROTON_ROW = re.compile(
    rf"({'|'.join(MONTHS)}) (\d{{1,2}}), (\d{{4}})\s+(Sent|Received)\s+{BTC}\s+{BTC}",
    re.ASCII,
)
PROTON_CASH = re.compile(rf"\({CASH}\)\s+\({CASH}\)", re.ASCII)
PROTON_BALANCE = re.compile(rf"{BTC}\s+{CASH}", re.ASCII)
PROTON_COUNT = re.compile(r"(\d+) transactions? found", re.ASCII)
PROTON_HEAD = re.compile(r"Date\s+Transaction type\s+Amount\s+Account balance")


def _require(test, where, message):
    if not test:
        raise ValueError(f"{where}: {message}")


def _number(raw, where, what, places=8, signed=False):
    pattern = rf"{'-?' if signed else ''}\d{{1,12}}(?:\.\d{{1,{places}}})?"
    _require(
        re.fullmatch(pattern, raw, re.ASCII), where, f"{what} har ett oväntat format."
    )
    return Decimal(raw)


def _btc(value, where):
    _require(0 < value <= MAX_BTC, where, "antalet BTC är orimligt.")
    return value


def _day(value, where):
    # One day of slack, because some files do not state their timezone.
    _require(
        date(2009, 1, 3) <= value <= datetime.now(TZ).date() + timedelta(days=1),
        where,
        "datumet är orimligt.",
    )
    return value.isoformat()


def _entry(wallet, kind, day, qty, fee=None, sek=None, txid=""):
    return dict(
        wallet=wallet, kind=kind, date=day, qty=qty, fee=fee, sek=sek, txid=txid.lower()
    )


def _js_date(raw, where):
    m = JS_DATE.fullmatch(raw)
    _require(m, where, "tidpunkten har ett oväntat format.")
    weekday, month, day, year, hour, minute, second, sign, off_h, off_m = m.groups()
    names = [name[:3] for name in MONTHS]
    try:
        offset = timedelta(hours=int(off_h), minutes=int(off_m)) * (
            -1 if sign == "-" else 1
        )
        moment = datetime(
            int(year),
            names.index(month) + 1,
            int(day),
            int(hour),
            int(minute),
            int(second),
            tzinfo=timezone(offset),
        )
    except ValueError:
        raise ValueError(f"{where}: tidpunkten finns inte.") from None
    _require(
        DAYS[moment.weekday()] == weekday, where, "veckodagen stämmer inte med datumet."
    )
    return moment


def _safello(rows):
    result, seen = [], set()
    for line, values in rows:
        where = f"Safello, rad {line}"
        r = dict(zip(SAFELLO, values))
        _require(
            r["currency"] == "BTC" and r["fiat_currency"] == "SEK",
            where,
            "bara BTC mot SEK stöds.",
        )
        _require(r["type"] in ("BUY", "WITHDRAWAL"), where, "okänd typ av händelse.")
        _require(
            r["status"] in ("COMPLETED", "REJECTED"),
            where,
            "okänd eller pågående status.",
        )
        _require(
            UUID.fullmatch(r["wallet_id"]),
            where,
            "plånbokens id har ett oväntat format.",
        )
        created = _js_date(r["created"], where)
        amount = _number(r["amount"], where, "antalet", signed=True)
        fee = _number(r["fee"], where, "avgiften")
        fiat_fee = _number(r["fiat_fee"], where, "avgiften i SEK", 2)
        if r["status"] == "REJECTED":
            _require(
                not amount and not fee and not r["completed"] and not r["tx_hash"],
                where,
                "ett nekat köp eller uttag har ändå ett antal, en avgift eller en transaktion.",
            )
            continue
        completed = _js_date(r["completed"], where)
        _require(completed >= created, where, "händelsen är klar innan den skapades.")
        day = _day(completed.astimezone(TZ).date(), where)
        gross = _number(r["fiat_gross_amount"], where, "beloppet i SEK", 2)
        if r["type"] == "BUY":
            _require(
                re.fullmatch(r"[0-9A-Z]{4,20}", r["order_id"]),
                where,
                "ordernumret har ett oväntat format.",
            )
            _require(
                not r["tx_hash"] and not r["tx_address"],
                where,
                "ett köp har oväntat en transaktion.",
            )
            _require(not fee, where, "ett köp har oväntat en avgift i BTC.")
            _require(gross > 0, where, "köpet saknar belopp i SEK.")
            key = r["order_id"]
            item = _entry("Safello", "buy", day, _btc(amount, where), fee, gross)
            item["order_ref"] = hashlib.sha256(key.encode("ascii")).hexdigest()[:32]
            item["fee_sek"] = fiat_fee
        else:
            _require(amount < 0, where, "ett uttag ska ha negativt antal.")
            _require(
                HASH.fullmatch(r["tx_hash"]),
                where,
                "transaktionens id har ett oväntat format.",
            )
            _require(
                ADDRESS.fullmatch(r["tx_address"]),
                where,
                "adressen har ett oväntat format.",
            )
            _require(not r["order_id"], where, "ett uttag har oväntat ett ordernummer.")
            _require(fee <= MAX_FEE, where, "avgiften är orimligt hög.")
            key = (r["tx_hash"].lower(), r["tx_address"], amount)
            # The amount column is what was sent. The fee is taken from the balance on top of it.
            item = _entry(
                "Safello", "out", day, _btc(fee - amount, where), fee, txid=r["tx_hash"]
            )
            item["fee_sek"] = fiat_fee
        item["clock"] = completed.astimezone(TZ).strftime("%Y-%m-%d %H:%M")
        _require(key not in seen, where, "samma händelse finns två gånger.")
        seen.add(key)
        result.append(item)
    return result


def _quickbit(rows):
    result, seen = [], set()
    for line, values in rows:
        where = f"QuickBit, rad {line}"
        r = dict(zip(QUICKBIT, values))
        _require(
            re.fullmatch(r"[0-9A-Za-z]{4,40}", r["ID"]),
            where,
            "händelsens id har ett oväntat format.",
        )
        _require(r["ID"] not in seen, where, "samma händelse finns två gånger.")
        seen.add(r["ID"])
        _require(
            QB_DATE.fullmatch(r["Date"]), where, "tidpunkten har ett oväntat format."
        )
        try:
            moment = datetime.strptime(r["Date"], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            raise ValueError(f"{where}: tidpunkten finns inte.") from None
        # The file names no timezone. Its own date is kept, not converted.
        day = _day(moment.date(), where)
        _require(
            not r["Fee Amount"] and not r["Fee Currency"],
            where,
            "avgiftskolumnen används på ett okänt sätt.",
        )
        text = r["Description"].strip()
        sent, received = r["Sent Amount"], r["Received Amount"]
        pair = (r["Sent Currency"], r["Received Currency"])
        if pair == ("SEK", "BTC"):
            sek, qty = (
                _number(sent, where, "beloppet i SEK", 2),
                _number(received, where, "antalet"),
            )
            _require(sek > 0, where, "köpet saknar belopp i SEK.")
            _require(
                text == f"Bought {received} BTC for {sent} SEK",
                where,
                "beskrivningen stämmer inte med beloppen.",
            )
            _require(not r["TxHash"], where, "ett köp har oväntat en transaktion.")
            result.append(_entry("QuickBit", "buy", day, _btc(qty, where), sek=sek))
        elif pair == ("BTC", "") and not received:
            qty = _number(sent, where, "antalet")
            _require(
                text == f"Sent {sent} BTC",
                where,
                "beskrivningen stämmer inte med antalet.",
            )
            _require(
                HASH.fullmatch(r["TxHash"]),
                where,
                "transaktionens id har ett oväntat format.",
            )
            result.append(
                _entry("QuickBit", "out", day, _btc(qty, where), txid=r["TxHash"])
            )
        else:
            _require(False, where, "bara köp av BTC för SEK och skickade BTC stöds.")
        result[-1]["clock"] = moment.strftime("%Y-%m-%d %H:%M")
    return result


def _csv(data):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(
            "CSV-filen är inte sparad som UTF-8. Använd originalfilen."
        ) from None
    from .privacy import check
    check(text)
    head = text.split("\n", 1)[0].rstrip("\r")
    for names, mark, reader in ((SAFELLO, ";", _safello), (QUICKBIT, ",", _quickbit)):
        if head == mark.join(names):
            break
    else:
        raise ValueError(
            "CSV-filen känns inte igen. Välj originalfilen från Safello eller QuickBit."
        )
    rows = []
    try:
        lines = csv.reader(io.StringIO(text, newline=""), delimiter=mark, strict=True)
        next(lines)
        for values in lines:
            if not values:
                continue
            _require(
                len(values) == len(names),
                f"Rad {lines.line_num}",
                "fel antal kolumner.",
            )
            rows.append((lines.line_num, values))
    except csv.Error:
        raise ValueError("CSV-filen är skadad. Hämta en ny originalfil.") from None
    if not rows:
        raise ValueError("Filen innehåller inga händelser.")
    return reader(rows)


def _pdf_text(data):
    """Text layer only, with the same limits as documents.extract. Never OCR, since a misread digit is a wrong amount."""
    if not documents.LIMIT.acquire(False):
        raise ValueError("En annan fil håller på att läsas. Försök igen om en stund.")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "input.pdf"
            src.write_bytes(data)
            deadline = time.monotonic() + 22

            def run(*cmd):
                with tempfile.TemporaryFile(dir=tmp) as result:
                    subprocess.run(
                        [
                            "prlimit",
                            "--as=805306368",
                            "--fsize=25165824",
                            "--cpu=18",
                            "--",
                            *cmd,
                        ],
                        cwd=tmp,
                        check=True,
                        timeout=max(0.1, deadline - time.monotonic()),
                        stdin=subprocess.DEVNULL,
                        stdout=result,
                        stderr=subprocess.DEVNULL,
                        env={
                            "PATH": "/usr/bin:/bin",
                            "LC_ALL": "C",
                            "HOME": tmp,
                            "TMPDIR": tmp,
                        },
                    )
                    if result.tell() > MAX_TEXT:
                        raise ValueError("PDF-filen innehåller för mycket text.")
                    result.seek(0)
                    return result.read().decode("utf-8", "replace")

            count = re.search(r"^Pages:\s+(\d+)", run("pdfinfo", str(src)), re.M)
            if not count or not 1 <= int(count[1]) <= MAX_PAGES:
                raise ValueError(f"Välj en PDF med högst {MAX_PAGES} sidor.")
            return run("pdftotext", "-layout", "-enc", "UTF-8", str(src), "-")
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(
            "PDF-filen kunde inte läsas. Välj en olåst originalfil från Proton Wallet."
        ) from exc
    finally:
        documents.LIMIT.release()


def _proton(text):
    where = "Proton"
    lines = [
        line.strip()
        for line in documents.clean(text).replace("\f", "\n").splitlines()
        if line.strip()
    ]
    _require(
        "Account statement" in lines and "Proton Wallet" in lines,
        where,
        "PDF-filen känns inte igen som ett kontoutdrag från Proton Wallet.",
    )
    start = next(
        (i for i, line in enumerate(lines) if PROTON_HEAD.fullmatch(line)), None
    )
    _require(start is not None, where, "tabellen med händelser saknas.")
    counts = [m for line in lines[:start] if (m := PROTON_COUNT.fullmatch(line))]
    _require(len(counts) == 1, where, "uppgiften om antal händelser saknas.")
    balances = {}
    for label, line in zip(lines[:start], lines[1:start]):
        if label in ("Total account value", "Primary BTC balance"):
            m = PROTON_BALANCE.fullmatch(line)
            _require(
                m and label not in balances, where, "saldot har ett oväntat format."
            )
            balances[label] = Decimal(m[1])
    _require(len(balances) == 2, where, "saldot saknas.")

    rows, cash_due = [], False
    for line in lines[start + 1 :]:
        if line == "Proton Wallet" or PROTON_HEAD.fullmatch(line):
            continue
        if cash_due:
            # Converted at the export rate, not at the time of the event, so it is checked but not returned.
            _require(
                PROTON_CASH.fullmatch(line),
                where,
                "en händelse har ett oväntat format.",
            )
            cash_due = False
            continue
        m = PROTON_ROW.fullmatch(line)
        _require(m, where, "tabellen innehåller en rad med oväntat format.")
        month, day, year, kind, qty, balance = m.groups()
        try:
            day = date(int(year), MONTHS.index(month) + 1, int(day))
        except ValueError:
            raise ValueError(f"{where}: ett datum finns inte.") from None
        rows.append((day, kind, _btc(Decimal(qty), where), Decimal(balance)))
        cash_due = True
    _require(
        rows and not cash_due and len(rows) == int(counts[0][1]),
        where,
        "antalet händelser stämmer inte med utdraget.",
    )
    _require(
        all(new[0] >= old[0] for new, old in zip(rows, rows[1:])),
        where,
        "händelserna står inte i datumordning.",
    )
    _require(
        set(balances.values()) == {rows[0][3]},
        where,
        "saldot stämmer inte med den senaste händelsen. Utdrag med flera konton stöds inte.",
    )
    # The account balance proves that Sent includes the network fee and that no row is missing.
    before = Decimal(0)
    for day, kind, qty, balance in reversed(rows):
        before += qty if kind == "Received" else -qty
        _require(
            before == balance,
            where,
            "saldot stämmer inte rad för rad. Välj ett utdrag med hela historiken.",
        )
    return [
        _entry("Proton", "in" if kind == "Received" else "out", _day(day, where), qty)
        for day, kind, qty, _ in rows
    ]


def parse(data: bytes, filename: str) -> list[dict]:
    """Return events in file order as dicts with wallet, kind, date, qty, fee, sek and txid."""
    if not data:
        raise ValueError("Filen är tom.")
    if len(data) > MAX_SIZE:
        raise ValueError("Filen är för stor. Högst 8 MB.")
    suffix = Path(filename).suffix.lower()
    if data.startswith(b"%PDF-") and suffix == ".pdf":
        return _proton(_pdf_text(data))
    if not data.startswith(b"%PDF-") and suffix == ".csv":
        return _csv(data)
    raise ValueError(
        "Välj en CSV-fil från Safello eller QuickBit, eller en PDF-fil från Proton Wallet."
    )
