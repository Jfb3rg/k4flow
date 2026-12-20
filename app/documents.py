"""Local OCR only. Documents are temporary and every proposed row is reviewed."""
import re
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from . import readers, statement

LIMIT = threading.BoundedSemaphore(1)
MAX_PAGES = 6
MAX_SIZE = 8 * 1024 * 1024
FORMATS = {b"%PDF-": "pdf", b"\x89PNG\r\n\x1a\n": "png", b"\xff\xd8\xff": "jpg"}
KINDS = {"buy": "Köp", "sell": "Sälj", "send": "Utgående", "receive": "Inkommande",
         "withdrawal": "Utgående", "deposit": "Inkommande"}
CODES = {"Köp": "buy", "Sälj": "sell", "Utgående": "send", "Inkommande": "receive"}
DATE = re.compile(r"[A-Za-z]{3} \d{1,2}, \d{4},? \d{1,2}:\d\d:\d\d [AP]M|\d{4}-\d\d-\d\d(?:[ T]\d\d:\d\d(?::\d\d)?)?")
NUMBER = r"\d+(?:[ \u00a0\u202f]\d{3})*(?:[.,]\d+)*"
CASH = re.compile(rf"(?:{NUMBER}\s*(?:SEK|EUR|USD|kr)\b|(?:SEK|EUR|USD|€|\$)\s*{NUMBER})", re.I)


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
                with tempfile.TemporaryFile(dir=tmp) as result:
                    subprocess.run(["prlimit", "--as=805306368", "--fsize=25165824", "--cpu=18", "--", *cmd],
                                   cwd=tmp, check=True, timeout=max(.1, deadline-time.monotonic()),
                                   stdin=subprocess.DEVNULL, stdout=result, stderr=subprocess.DEVNULL,
                                   env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "OMP_THREAD_LIMIT": "1",
                                        "HOME": tmp, "TMPDIR": tmp})
                    if result.tell() > 400000:
                        raise ValueError("För mycket text. Dela upp underlaget.")
                    result.seek(0)
                    return result.read().decode("utf-8", "replace")

            def scan(image):
                return run("tesseract", str(image), "stdout", "-l", "eng", "--psm", "6")

            if suffix == "pdf":
                info = run("pdfinfo", str(src))
                count = re.search(r"^Pages:\s+(\d+)", info, re.M)
                if not count or not 1 <= int(count[1]) <= MAX_PAGES:
                    raise ValueError("Välj en PDF med högst sex sidor.")
                pages = []
                for i in range(1, int(count[1])+1):
                    page = run("pdftotext", "-layout", "-f", str(i), "-l", str(i), str(src), "-")
                    if not DATE.search(page) or not re.search(r"\b(BTC|SOL)\b", page, re.I):
                        run("pdftoppm", "-singlefile", "-scale-to", "2200", "-png",
                            "-f", str(i), "-l", str(i), str(src), "page")
                        page = scan(Path(tmp) / "page.png")
                    pages.append(page)
                text = "\n".join(pages)
            else:
                text = scan(src)
            if not text.strip():
                raise ValueError("Ingen läsbar text. Prova en tydligare bild.")
            if len(text) > 400000:
                raise ValueError("För mycket text. Dela upp underlaget.")
            return text
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Dokumentet kunde inte läsas. Prova en mindre, olåst PDF eller en tydligare bild.") from exc
    finally:
        LIMIT.release()


def suggestions(text):
    """Use only allowlisted fields. No raw receipt text is retained."""
    rows = []
    for line in text.splitlines():
        m = re.match(r"\s*(BTC|SOL|BIC)\s+(Buy|Sell|Send|Receive|Withdrawal|Deposit)\s+([-\d.,]+)\s+(.+)", line, re.I)
        if not m:
            continue
        asset, code, units, tail = m.groups()
        if asset.upper() == "BIC" and re.search(r"\bBTC\b", text) and re.search(r"\bBitcoin\b", text, re.I):
            asset = "BTC"
        date = DATE.search(tail)
        amounts = CASH.findall(tail[:date.start()] if date else tail)
        rows.append(proposal(asset, code, units, date, amounts if len(amounts) == 3 else []))
    if not rows:
        # Simple single receipts. Never infer a trade from just a balance.
        if re.search(r"crypto account statement|quantity.+price.+value.+fees", text, re.I):
            raise ValueError("Ingen transaktion kunde läsas säkert. Prova Revoluts CSV eller Excel.")
        qty = re.findall(r"(?<![\d.,])(-?\d+(?:[.,]\d+)?)\s*(BTC|SOL)\b(?![ \t]*=)", text, re.I)
        codes = set(re.findall(r"\b(buy|sell|send|receive|withdrawal|deposit)\b", text.lower()))
        prices = [line for line in text.splitlines()
                  if re.match(r"^\s*(?:total(?: paid)?|totalt|belopp|amount paid)[: ]", line, re.I)
                  and not re.search("fee|avgift", line, re.I)]
        units, asset = qty[0] if len(qty) == 1 else ("", "")
        amounts = CASH.findall(prices[0]) if len(prices) == 1 else []
        rows.append(proposal(asset, codes.pop() if len(codes) == 1 else "", units, DATE.search(text),
                             amounts if len(amounts) == 1 else []))
    if len(rows) > 100:
        raise ValueError("Dela upp dokumentet i högst 100 transaktioner per fil.")
    return rows


def proposal(asset, code, units, date, amounts):
    row = dict(asset=asset.upper() if asset.upper() in readers.PLACES else "",
               kind=KINDS.get(code.lower(), ""), units=units.lstrip("-"), stamp="", value="", fee="", currency="")
    if units.startswith("-") and row["kind"] in ("Köp", "Inkommande"):
        row["kind"] = ""
    try:
        if date:
            instant = statement.timestamp(date[0])
            row["stamp"] = datetime.fromtimestamp(instant, readers.TZ).strftime("%Y-%m-%dT%H:%M:%S")
        if len(amounts) == 3:
            fee, row["currency"] = statement.cash(amounts[2])
            row["fee"] = readers.text_of(fee)
        if row["kind"] in ("Köp", "Sälj") and len(amounts) in (1, 3):
            value, currency = statement.cash(amounts[1 if len(amounts) == 3 else 0])
            if not row["currency"] or row["currency"] == currency:
                row.update(value=readers.text_of(value), currency=currency)
    except (ValueError, ArithmeticError, OverflowError):
        pass
    return row


def confirmed(form):
    if form.get("reviewed") != "yes":
        raise ValueError("Jämför med originalet och bekräfta uppgifterna.")
    if not re.fullmatch(r"[0-9]{1,3}", form.get("count", "")):
        raise ValueError("Kontrollera antalet händelser.")
    count = int(form["count"])
    source = form["provider"]
    if not 1 <= count <= 100 or source not in ("Revolut", "Kvitto"):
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
