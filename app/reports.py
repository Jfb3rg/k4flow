"""One local, read-only snapshot for previews and downloadable reports."""

import csv
import json
import re
import unicodedata
from datetime import datetime
from decimal import Decimal
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import SpooledTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile

from werkzeug.datastructures import MultiDict

from . import (
    annual_checks,
    archive,
    charges,
    declarations,
    diagnostics,
    excel,
    exchanges,
    imports,
    k4pdf,
    prices,
    review,
    verification,
    watch,
    years,
)
from .ledger import ASSETS, k4_view, line_result, money, report

LIMIT = 100 * 1024 * 1024
MAX_FILES = 100
MIME = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv; charset=utf-8",
    "pdf": "application/pdf",
    "zip": "application/zip",
}


def csv_cell(v):
    if isinstance(v, Decimal):
        return format(v, "f").replace(".", ",")
    if isinstance(v, str) and v.lstrip().lstrip(" \t\r\n\ufeff\x00").startswith(
        ("=", "+", "-", "@", "＝", "＋", "－", "＠")
    ):
        return "'" + v
    return v


def csv_file(headers, rows):
    stream = StringIO(newline="")
    writer = csv.writer(stream, delimiter=";", quoting=csv.QUOTE_ALL)
    writer.writerow(headers)
    writer.writerows([csv_cell(v) for v in row] for row in rows)
    return stream.getvalue().encode("utf-8-sig")


def originals(db, year, coins):
    items = []
    for doc in archive.catalogue(db, MultiDict())["items"]:
        periods = doc["periods"]
        if not any(y == str(year) and (a in coins or (not a and len(coins) > 1)) for y, a in periods):
            continue
        shared = any(y != str(year) or a not in coins for y, a in periods)
        items.append(
            dict(
                key=doc["digest"],
                events=sorted(e["id"] for e in doc["events"]
                              if e["asset"] in coins and e["stamp"][:4] == str(year)),
                name=doc["name"],
                size=doc["size"],
                shared=shared,
                assets=" + ".join(sorted({a for y, a in periods if y == str(year) and a})),
            )
        )
    return items


def local_date(stamp):
    return datetime.fromtimestamp(stamp, imports.TZ).strftime("%Y-%m-%d %H:%M")


def incomplete(db, coins):
    for asset, payload in db.execute("SELECT asset,payload FROM incomplete WHERE done=0 ORDER BY id"):
        if asset in coins:
            row = json.loads(payload)
            yield asset, row.get("month") or local_date(row["timestamp"]), row


def k4_document(db, year, portfolio, mark, current):
    periods = [int(when[:4]) for _, when, _ in incomplete(db, portfolio)]
    older=[]
    checks=annual_checks.build(db,year,portfolio,history=older)
    older.sort(key=lambda r: ("dubblett" not in r[2], -r[1]))
    return k4pdf.document(
        portfolio,
        year,
        mark["date"],
        sum(c["attention"] for c in checks),
        year == current,
        periods.count(year),
        len(periods) - periods.count(year),
        older=older,
    )


def sections(db, year, history, portfolio):
    journal, transfers, rates, balances, missing, questions, calculations = [], [], [], [], [], [], []
    docs = archive.linked(db)
    fx_labels = exchanges.labels(db)
    paired = exchanges.linked(db)
    for coin, d in portfolio.items():
        comp = prices.comparisons(db, coin, year)
        network = diagnostics.network(db, coin, year, history[coin], watch.INTERVAL)
        balances.append(
            (
                coin,
                d["opening"],
                d["qty"],
                network.get("total"),
                network.get("diff"),
                network.get("error")
                or (
                    "Kontrollera från " + network["current"]["day"]
                    if network.get("current")
                    else "Avstämt mot bevakade plånböcker"
                ),
            )
        )
        for r in reversed(d["entries"]):
            key = (r["stamp"], r["id"], coin, r["kind"])
            journal.append(
                (
                    *key,
                    r["units"],
                    r["fee"],
                    Decimal(r["original"]),
                    r["currency"],
                    Decimal(r["sek"]),
                    r["balance"],
                )
            )
            for p in r["parts"]:
                calculations.append(
                    (
                        *key[:3],
                        p["label"],
                        p["units"],
                        money(p["price"]),
                        money(p["basis"]),
                        line_result(p),
                    )
                )
            if r["kind"] == "Egen flytt":
                transfers.append((*key[:3], "Journal", r["units"] or None, r["fee"]))
            if r["id"] in comp:
                q = comp[r["id"]]
                rate = Decimal(r["rate"]) if r["rate"] else None
                desc = q.get("source") or (
                    "Dag saknas" if q["status"] == "month" else "Jämförelsepris saknas"
                )
                if r["id"] in fx_labels:
                    desc += " · " + fx_labels[r["id"]]
                if r["id"] in paired:
                    desc += f" · Kryptobyte med journalpost {paired[r['id']]}"
                rates.append((*key[:3], r["currency"], rate, r["observed"], q.get("price"), desc, r["kind"], money(Decimal(r["sek"])),
                              local_date(q["fetched"]) if q.get("fetched") else ""))
                if r["kind"] in ("Köp", "Sälj") and not docs.get(r["id"]):
                    missing.append((*key, r["units"], money(Decimal(r["sek"]))))
        groups = review.groups(db, coin, year)
        codes = {t: code for code, ids in groups.items() for t in ids}
        for item in db.execute(
            """SELECT i.*,e.timestamp AS trade_time FROM inbox_status i
            LEFT JOIN evidence e USING(asset,txid) WHERE i.asset=? AND NOT i.network_only ORDER BY i.timestamp,i.txid""",
            (coin,),
        ):
            if item["txid"] in codes:
                when = local_date(item["trade_time"] or item["timestamp"])
                questions.append(
                    (
                        when,
                        coin,
                        watch.KINDS.get(item["kind"], "Okänd"),
                        review.LABELS[codes[item["txid"]]],
                        item["txid"],
                    )
                )
            elif not item["event"] and (
                item["ignored"] == watch.OWN_TRANSFER
                or (item["ignored"] and item["kind"] == "transfer" and not item["atoms"] and not item["fee"])
            ):
                when = local_date(item["timestamp"])
                if int(when[:4]) == year and not item["stale"]:
                    units = Decimal(abs(item["atoms"] + item["fee"])).scaleb(-ASSETS[coin])
                    transfers.append(
                        (
                            when,
                            None,
                            coin,
                            "Granskad i inkorgen",
                            units or None,
                            Decimal(item["fee"]).scaleb(-ASSETS[coin]),
                        )
                    )
    for coin, when, r in incomplete(db, portfolio):
        if int(when[:4]) <= year:
            questions.append(
                (when, coin, r.get("kind"), "Ofullständig import", r.get("location") or r.get("source"))
            )
    fees = [
        (
            r["date"],
            r["asset"],
            r["label"],
            r["amount"],
            r["currency"],
            money(r["result"]) if "result" in r else None,
            r["effect"],
        )
        for r in charges.annual(db, portfolio)["lines"]
    ]
    checks = [
        (r["asset"], r["title"], "Granska" if r["attention"] else "Visa", r["detail"])
        for r in annual_checks.build(db, year, portfolio)
    ]
    order = {r["id"]: (r["instant"], r["id"]) for rows in history.values() for r in rows}
    for table in (journal, rates, missing, calculations):
        table.sort(key=lambda row: order[row[1]])
    for table in (transfers, fees, questions):
        table.sort(key=lambda row: row[0])
    return [
        (
            "Saldoavstämning",
            ("Tillgång", "Ingående", "Utgående", "Bevakat", "Skillnad", "Kommentar"),
            balances,
        ),
        ("Årskontroller", ("Tillgång", "Kontroll", "Status", "Förklaring"), checks),
        (
            "Journal",
            (
                "Tid i Stockholm",
                "ID",
                "Tillgång",
                "Typ",
                "Antal",
                "Avgift",
                "Belopp",
                "Valuta",
                "SEK",
                "Saldo",
            ),
            journal,
        ),
        (
            "Beräkningar",
            ("Datum", "ID", "Tillgång", "Typ", "Antal", "Pris SEK", "Omkostnad SEK", "Resultat SEK"),
            calculations,
        ),
        ("Avgifter", ("Datum", "Tillgång", "Typ", "Belopp", "Valuta", "Resultat SEK", "Förklaring"), fees),
        (
            "Egna överföringar",
            ("Datum", "ID", "Tillgång", "Källa", "Känt antal", "Avgift i krypto"),
            transfers,
        ),
        (
            "Kurser",
            (
                "Datum",
                "ID",
                "Tillgång",
                "Valuta",
                "SEK per valuta",
                "Kursdatum",
                "Marknad SEK per enhet",
                "Jämförelsekälla",
                "Typ", "Sparat SEK", "Hämtad (Stockholm)",
            ),
            rates,
        ),
        ("Saknade original", ("Datum", "ID", "Tillgång", "Typ", "Antal", "SEK"), missing),
        ("Öppna frågor till och med året", ("Datum", "Tillgång", "Typ", "Kontroll", "Referens"), questions),
    ]


def snapshot(db, year, asset, current):
    coins = [asset] if asset else list(ASSETS)
    history = {
        coin: db.execute(
            "SELECT * FROM events WHERE asset=? AND cancelled=0 ORDER BY instant,id", (coin,)
        ).fetchall()
        for coin in coins
    }
    portfolio = {coin: k4_view(report(rows, year)) for coin, rows in history.items()}
    tables = sections(db, year, history, portfolio)
    docs = originals(db, year, coins)
    mark = years.states(db, current)[year]
    notes = {r["event"]: tuple(r)[1:] for r in db.execute("SELECT event,wallet,tag,note FROM event_notes")}
    labels = [(e["id"], *notes.get(e["id"], ("", "", ""))) for d in portfolio.values() for e in d["entries"]]
    checks = verification.states(db)
    status = [(e["id"], e["stamp"], coin, e["kind"],
               "Granskas separat i historiken" if e["kind"] == "Justering" else
               "Verifierad" if checks[e["id"]]["verified"] else
               "Granska igen" if checks[e["id"]]["stale"] else "Ej verifierad")
              for coin,d in portfolio.items() for e in d["entries"]]
    revision = imports.digest([year, coins, mark, tables, docs, labels, status, declarations.RULE])
    return dict(
        year=year,
        asset=asset,
        current=current,
        portfolio=portfolio,
        sections=tables,
        status=status,
        docs=docs,
        mark=mark,
        labels=dict((r[0], r[1:]) for r in labels),
        revision=revision,
        scope=asset or "BTC-SOL",
    )


def journal_csv(data):
    _, headers, rows = next(s for s in data["sections"] if s[0] == "Journal")
    entries = {e["id"]: e for d in data["portfolio"].values() for e in d["entries"]}

    def lines():
        for row in rows:
            e = entries[row[1]]
            yield (
                *row,
                Decimal(e["fee_value"] or 0),
                money(e["remaining"]),
                money(e["change"]) if e["change"] is not None else None,
                Decimal(e["rate"]) if e["rate"] else None,
                e["observed"],
                e["source"],
                *data["labels"][row[1]],
            )

    return csv_file(
        (
            *headers,
            "Avgift SEK",
            "Omkostnad kvar SEK",
            "Resultat SEK",
            "Kurs",
            "Kursdatum",
            "Källa",
            "Plånbok",
            "Märkning",
            "Anteckning",
        ),
        lines(),
    )


def pick(data, keys):
    allowed = {doc["key"]: doc for doc in data["docs"]}
    if len(set(keys)) != len(keys) or any(k not in allowed for k in keys):
        raise ValueError("Dokumenturvalet har ändrats. Välj original på nytt.")
    if len(keys) > MAX_FILES or sum(allowed[k]["size"] for k in keys) > LIMIT:
        raise ValueError("Välj högst 100 original och totalt högst 100 MB per paket.")
    return [allowed[k] for k in keys]


def path_for(index, name):
    name = unicodedata.normalize("NFC", name)
    ext = Path(name).suffix.lower()
    stem = re.sub(r"[^a-zA-Z0-9ÅÄÖåäö _-]", "_", Path(name).stem).strip()[:80] or "Dokument"
    return f"Underlag/{index:03d}-{stem}{ext}"


def export(db, data, kind, keys):
    """Build the complete file before serving. Discard partial ZIPs on any read failure."""
    from . import reportpdf

    year, portfolio, mark, tables = (data[k] for k in ("year", "portfolio", "mark", "sections"))
    selected = data["docs"] if kind == "annual" else pick(data, keys)
    marked = mark["date"] if mark["done"] else None
    if kind == "csv":
        return BytesIO(journal_csv(data))
    if kind == "pdf":
        db.commit()
        return BytesIO(reportpdf.document(year, portfolio, tables, marked))
    book = excel.workbook(db, year, portfolio=portfolio, sections=tables)
    if kind == "xlsx":
        return BytesIO(book)
    out = SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
    try:
        with ZipFile(out, "w", compression=ZIP_DEFLATED, compresslevel=5) as z:
            prefix = f"{year}-{data['scope']}"
            manifest = []
            for i, doc in enumerate(selected, 1):
                name, raw = archive.checked_file(db, doc["key"], doc["name"])
                path = path_for(i, name)
                z.writestr(path, raw)
                manifest.append((path, name, ", ".join(map(str,doc["events"])), doc["key"]))
            if kind == "annual":
                z.writestr("CSV/Originalregister.csv", csv_file(
                    ("Fil i paketet", "Originalnamn", "Journalposter", "SHA-256"), manifest))
                z.writestr("CSV/Granskning.csv", csv_file(
                    ("ID", "Tid", "Tillgång", "Typ", "Status"), data["status"]))
            if marked:
                z.writestr(f"K4-D-{prefix}.pdf", k4_document(db, year, portfolio, mark, data["current"]))
            db.commit()
            z.writestr(f"Årsrapport-{prefix}.pdf", reportpdf.document(year, portfolio, tables, marked))
            z.writestr(f"Beräkningar-{prefix}.xlsx", book)
            z.writestr(f"Journal-{prefix}.csv", journal_csv(data))
            for title, headers, rows in tables:
                if title != "Journal":
                    z.writestr(f"CSV/{title}.csv", csv_file(headers, rows))
            z.writestr(
                "CSV/K4-utkast.csv",
                csv_file(
                    (
                        "Tillgång",
                        "Grupp",
                        "Antal",
                        "Försäljningspris SEK",
                        "Omkostnad SEK",
                        "Vinst",
                        "Förlust",
                    ),
                    declarations.groups(portfolio),
                ),
            )
            z.writestr(
                "Läs mig.txt",
                f"""K4Flow · Inkomstår {year} · {data['scope']} · {declarations.RULE}
{'Personligen klarmarkerat '+marked if marked else 'Utkast. Separat K4-PDF kräver klarmarkering.'}
{'Urval för en enda tillgång. Se den samlade rapporten för helheten.' if data['asset'] else 'Samlad rapport för BTC och SOL.'}
Kontrollera alla frågor och avgifter. Rapporterna skickas inte in.
Belopp är i SEK om inget annat anges. Enskilda avrundade rader kan ge öresdifferenser.
Journalen avser årets aktiva poster. Tidigare års öppna frågor finns också med.
Tomt antal vid egen flytt betyder att flyttat belopp saknas i journalen.
Marknadspriser är sparade jämförelser. Kurs för bokföringen visas separat.
Saknade original gäller köp och sälj utan kopplad arkivfil, även om en händelse är matchad.
Antal bifogade original: {len(selected)}. Originalen är oförändrade och kan innehålla andra år och tillgångar.
Paketet är privat och okrypterat. Förvara det säkert. Använd säkerhetskopior för återställning.
""".encode(
                    "utf-8-sig"
                ),
            )
        out.seek(0)
        return out
    except BaseException:
        out.close()
        raise
