"""Yearly checklist for the declaration view. Reads saved data only, never posts or fetches.

An item is without attention only when saved data supports it or nothing is recorded to check.
"""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
import json
import re

from . import verification, past, archive, charges, diagnostics, matching, review, watch
from .ledger import money

TZ = review.TZ
TRADES = ("Köp", "Sälj")
SHOWN = 3


def build(db, year, portfolio, *, history=None, comparisons=None):
    """Return dicts with asset, title, detail, attention and href, five per asset."""
    originals = archive.linked(db)
    marks=verification.states(db)
    facts = [collect(db, asset, year, data, originals, marks) for asset, data in portfolio.items()]
    empty = not any(f["active"] for f in facts)
    result = []
    for f in facts:
        if comparisons is not None:
            comparisons[f["asset"]]=past.comparison(f["data"],f["analysis"])
        if not f["active"]:
            result += unused(f, empty)
            continue
        for title, check in (("Saldo", balance), ("Omkostnadsbelopp", cost),
                             ("Överföringar", transfers), ("Avgifter", fees),
                             ("Underlag/inkorg", evidence)):
            detail, attention, href = check(f)
            result.append(item(f, title, detail, attention, href))
        if history is not None:
            history.extend((f["asset"],y,text) for y,text in f["issues"] if y<year)
    return result


def item(f, title, detail, attention, href):
    return dict(asset=f["asset"], title=title, detail=detail, attention=bool(attention), href=href)


def collect(db, asset, year, data, originals, marks=None):
    if marks is None:
        marks=verification.states(db)
    rows = db.execute("SELECT * FROM events WHERE asset=? AND NOT cancelled ORDER BY instant,id",
                      (asset,)).fetchall()
    by_year = defaultdict(list)
    for row in rows:
        if int(row["stamp"][:4]) <= year:
            by_year[int(row["stamp"][:4])].append(dict(row))
    # Cost carries over, so an unanswered question from an earlier year still matters.
    issues, failed = [], False
    for y in sorted(by_year.keys() | {year}):
        for _, text, code in review.checks(db, y, {asset: dict(entries=by_year[y])},marks=marks):
            if code is False:
                issues.append((y, text))
            elif code is True:
                failed = True
        issues += [(y, f"Mottaget utan omkostnadsbelopp · journalpost {r['id']}")
                   for r in by_year[y] if r["kind"] == "Mottaget" and not Decimal(r["sek"]) and not marks[r["id"]]["purpose"]]

    inbox = {r["txid"]: r for r in db.execute("""SELECT i.*,e.original,b.kind AS booked_kind
        FROM inbox_status i LEFT JOIN evidence e USING(asset,txid)
        LEFT JOIN events b ON b.id=i.event AND NOT b.cancelled
        WHERE i.asset=? AND NOT i.network_only""", (asset,))}
    groups = review.groups(db, asset, year)
    incomplete = later = 0
    for (payload,) in db.execute("SELECT payload FROM incomplete WHERE asset=? AND NOT done", (asset,)):
        raw = json.loads(payload)
        if (int(raw["month"][:4]) if raw.get("month") else local_year(raw["timestamp"])) <= year:
            incomplete += 1
        else:
            later += 1
    setup = db.execute("SELECT addresses FROM watches WHERE asset=?", (asset,)).fetchone()
    watched = bool(setup and setup["addresses"])
    open_ids = set().union(*groups.values())
    return dict(
        db=db, asset=asset, year=year, data=data, issues=issues, failed=failed, inbox=inbox,
        groups=groups, open=open_ids, incomplete=incomplete, later=later, watched=watched,
        booked=any(by_year.values()),marks=marks, originals=originals,
        analysis=diagnostics.network(db, asset, year, rows, watch.INTERVAL),
        active=bool(watched or incomplete or open_ids or any(by_year.values())
                    or any(local_year(r["timestamp"]) <= year for r in inbox.values())))


def local_year(timestamp):
    return datetime.fromtimestamp(timestamp, TZ).year


def fmt(value):
    text = f"{value:,f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(",", " ").replace(".", ",")


def count(n, one, many):
    return f"{n} {one if n == 1 else many}"


def link(f, path="/", extra="", anchor=""):
    return f"{path}?asset={f['asset']}&year={f['year']}{extra}{anchor}"


def inbox_link(f, codes):
    """One question opens its own group. Several open the whole inbox, all years."""
    codes = list(codes)
    extra = f"&review={codes[0]}" if len(codes) == 1 else "&scope=all"
    return link(f, extra=extra, anchor="#watch")


def codes_of(f, ids):
    return [code for code, members in f["groups"].items() if members & ids]


def unused(f, empty):
    asset, year = f["asset"], f["year"]
    text = (f"Inga uppgifter om {asset} till och med {year}. "
            "Det visar bara att inget är inläst, inte att innehav saknas.")
    return [item(f, title, text, empty and title == "Underlag/inkorg", href) for title, href in (
        ("Saldo", link(f, "/avstamning")), ("Omkostnadsbelopp", link(f, anchor="#journal")),
        ("Överföringar", link(f, "/matchning")), ("Avgifter", link(f, anchor="#journal")),
        ("Underlag/inkorg", link(f, extra="&scope=all", anchor="#watch")))]


def balance(f):
    asset, year, analysis = f["asset"], f["year"], f["analysis"]
    when = "hittills" if year == datetime.now(TZ).year else "vid årets slut"
    journal = f"Journalen visar {fmt(f['data']['qty'])} {asset} {when} {year}."
    if not f["watched"]:
        return (f"{journal} Ingen plånbok bevakas, så saldot är inte jämfört. "
                "Det är ingen konstaterad skillnad.", True, link(f, "/planbocker"))
    if analysis.get("error"):
        return (f"{journal} Saldot kunde inte jämföras med bevakade plånböcker. {analysis['error']}",
                True, link(f, "/avstamning"))
    seen = f"Bevakade plånböcker visar {fmt(analysis['total'])} {asset}."
    if analysis["diff"]:
        sign = "+" if analysis["diff"] > 0 else ""
        detail = f"{journal} {seen} Skillnad {sign}{fmt(analysis['diff'])} {asset}"
        point = analysis["current"]
        detail += f" sedan {point['day']}. {point['hints'][0]}" if point else "."
        return detail, True, link(f, "/avstamning")
    return (f"{journal} {seen} Ingen skillnad. Gäller bara de plånböcker som bevakas.",
            False, link(f, "/avstamning"))


def cost(f):
    data, asset, year = f["data"], f["asset"], f["year"]
    if not f["booked"]:
        parts = [f"Inget omkostnadsbelopp för {asset} är bokfört till och med {year}."]
    else:
        parts = [f"Kvarvarande omkostnadsbelopp {fmt(money(data['cost']))} kr för {fmt(data['qty'])} {asset}."]
        if data["qty"]:
            parts.append(f"Genomsnitt {fmt(money(data['average']))} kr per {asset}.")
    href = link(f, anchor="#journal")
    pending = len(f["open"]) + f["incomplete"]
    if f["issues"]:
        # This year's questions first, then the most recent earlier ones.
        issues = sorted(f["issues"], key=lambda i: -i[0])
        listed = " • ".join(f"{y} · {text}" for y, text in issues[:SHOWN])
        more = f" och {len(issues) - SHOWN} till" if len(issues) > SHOWN else ""
        parts.append(f"Att kontrollera i journalen ({len(issues)}) · {listed}{more}.")
        entry = re.search(r"journalpost (\d+)", issues[0][1])
        if issues[0][0] < year and entry:
            # The journal lists one year. The editor opens an older entry directly.
            href = link(f, "/andra", f"&id={entry[1]}")
    if pending:
        parts.append(f"{count(pending, 'öppen post', 'öppna poster')} kan ändra beloppet.")
        if not f["issues"]:
            href = inbox_link(f, codes_of(f, f["open"]) + ["incomplete"] * bool(f["incomplete"]))
    if not f["issues"] and not pending:
        parts.append("Inga frågor i de automatiska kontrollerna. Beloppet bygger på det som är bokfört.")
    return " ".join(parts), f["issues"] or pending, href


def transfers(f):
    year, inbox = f["year"], f["inbox"]
    moves = [e for e in f["data"]["entries"] if e["kind"] == "Egen flytt"]
    marked = sum(1 for r in inbox.values() if local_year(r["timestamp"]) == year and (
        r["ignored"] == watch.OWN_TRANSFER or (r["ignored"] and r["kind"] == "transfer")))
    registered = len(moves) + marked
    parts = [f"{count(registered, 'egen överföring registrerad', 'egna överföringar registrerade')} {year}."
             if registered else f"Inga egna överföringar registrerade {year}."]
    spent = sum(e["fee"] for e in moves)
    if spent:
        parts.append(f"Flyttavgifter {fmt(spent)} {f['asset']}.")
    hints = {i["txid"] for i, reason in matching.scan(f["db"], f["asset"])["review"]
             if reason == "Möjlig egen flytt"} & f["open"]
    unclear = {txid for txid in f["open"] if maybe_transfer(inbox[txid])} | hints
    if hints:
        parts.append(f"{count(len(hints), 'post', 'poster')} kan höra ihop som egen flytt.")
    if unclear:
        parts.append(f"{count(len(unclear), 'öppen post', 'öppna poster')} till och med {year} "
                     "kan vara egen överföring och behöver granskas.")
    blind = not f["watched"] or bool(f["analysis"].get("error"))
    if blind:
        parts.append("Utan jämförbar plånbokshistorik kan överföringar saknas här.")
    elif not unclear:
        parts.append("Inga öppna överföringar bland bevakade plånböcker.")
    if hints:
        href = link(f, "/matchning")
    elif unclear:
        href = inbox_link(f, codes_of(f, unclear))
    else:
        href = link(f, "/planbocker" if not f["watched"] else "/avstamning")
    return " ".join(parts), unclear or blind, href


def maybe_transfer(row):
    if row["event"]:
        return row["booked_kind"] == "Egen flytt"
    return row["kind"] in ("transfer", "unknown") or (row["kind"] in ("in", "out") and not row["original"])


def fees(f):
    asset, year, entries = f["asset"], f["year"], f["data"]["entries"]
    overview = charges.annual(f["db"], {asset: f["data"]},checks=f["marks"])
    totals = overview["totals"]
    parts, attention = [], False
    if totals:
        listed = ", ".join(f"{label} {fmt(value)} {currency}" for label, currency, value in totals)
        parts.append(f"Särredovisade avgifter {year} · {listed}.")
    else:
        parts.append(f"Inga avgifter särredovisade {year}.")
        if any(e["kind"] in TRADES and not f["marks"][e["id"]]["verified"] for e in entries):
            attention = True
            parts.append("Jämför köp och sälj med underlagen, saknade avgifter syns inte här.")
    pending=[line for line in overview["lines"] if line["status"]!=charges.CONFIRMED]
    if any(line.get("changed") for line in pending):
        parts.append("Underlaget för en tidigare bekräftad avgift har ändrats. Granska igen.")
        attention=True
    uncertain = any(line["label"] in ("Växlingsavgift", "Uttagsavgift", "Nätverksavgift")
                    and line["currency"] not in ("BTC", "SOL") for line in pending)
    if uncertain:
        attention = True
        parts.append("Kontrollera att avgiften i pengar hör direkt till köpet eller försäljningen "
                     "och bara ingår en gång i beloppet.")
    if any(line["label"]=="Avgift vid sälj" for line in pending):
        attention = True
        parts.append("Historisk försäljning med samlad avgift. Jämför med originalet innan du lägger till en avgift.")
    imported = sum(bool(charges.IMPORTED.search(e["source"])) and not f["marks"][e["id"]]["verified"] for e in entries)
    if imported:
        parts.append(f"{count(imported, 'avgift', 'avgifter')} enligt utdrag. "
                     "Kontrollera om avgiften ingår i bokfört belopp.")
    estimated = sum(line["status"]==charges.ESTIMATED for line in overview["lines"])
    if estimated:
        parts.append(f"{count(estimated, 'post med avgift', 'poster med avgift')} bygger på uppskattat värde.")
    adjusted = sum(not r["reviewed"] for r in past.reviews(f["db"],asset,year).values())
    if adjusted:
        parts.append(f"{count(adjusted, 'historisk justering', 'historiska justeringar')} ingår inte i summan. "
                     "Kontrollera överlapp med avgifter.")
    unbooked = {t for t in f["open"] if not f["inbox"][t]["event"]
                and (f["inbox"][t]["fee"] or f["inbox"][t]["kind"] == "fee")}
    if unbooked:
        parts.append(f"{count(len(unbooked), 'öppen post', 'öppna poster')} med nätverksavgift "
                     f"till och med {year} är inte bokförda.")
    pending_fx = f["db"].execute("""SELECT count(*) FROM events e LEFT JOIN fx_checks x ON e.id=x.event
        WHERE e.asset=? AND NOT e.cancelled AND e.kind='Sälj' AND e.currency IN ('EUR','USD')
        AND substr(e.stamp,1,4)=? AND x.event IS NULL""",(asset,str(year))).fetchone()[0]
    if pending_fx:
        attention=True
        parts.append(f"Kontrollera 30-dagarsregeln för {pending_fx} försäljningar i utländsk valuta under Deklaration.")
    in_journal = attention or imported or estimated or adjusted
    href = inbox_link(f, codes_of(f, unbooked)) if unbooked and not in_journal else link(f, anchor="#journal")
    return " ".join(parts), in_journal or unbooked, href


def evidence(f):
    year, inbox = f["year"], f["inbox"]
    parts = []
    codes = [code for code in review.LABELS if f["groups"].get(code)]
    if codes:
        listed = ", ".join(f"{review.LABELS[code]} ({len(f['groups'][code])})" for code in codes)
        parts.append(f"{count(len(f['open']), 'öppen post', 'öppna poster')} till och med {year} · {listed}.")
    if f["incomplete"]:
        codes.append("incomplete")
        parts.append(f"{count(f['incomplete'], 'ofullständig importrad', 'ofullständiga importrader')} "
                     f"till och med {year}.")
    if not codes:
        parts.append(f"Inga öppna poster i inkorgen till och med {year}.")
    if f["later"]:
        parts.append(f"{count(f['later'], 'ofullständig importrad', 'ofullständiga importrader')} "
                     "från senare år räknas inte här.")
    if f["failed"]:
        parts.append("Senaste synken misslyckades, historiken kan vara ofullständig.")
    dismissed = sum(1 for r in inbox.values() if r["ignored"] == 1 and r["kind"] != "transfer"
                    and local_year(r["timestamp"]) == year)
    if dismissed:
        parts.append(f"{count(dismissed, 'ignorerad post', 'ignorerade poster')} {year} ingår inte.")
    trades = [e["id"] for e in f["data"]["entries"] if e["kind"] in TRADES]
    linked = {r["event"] for r in inbox.values() if r["event"] and not r["stale"] and not r["conflict"]}
    missing = [i for i in trades if i not in linked and not f["originals"].get(i)]
    if missing:
        parts.append(f"{len(missing)} av {len(trades)} köp och sälj {year} saknar kopplad händelse eller original.")
    elif trades:
        parts.append(f"{len(trades)} av {len(trades)} köp och sälj {year} har en kopplad händelse eller ett original.")
    else:
        parts.append(f"Inga köp eller sälj bokförda {year}.")
    parts.append("Kontrollera själv att alla konton finns med.")
    if codes or f["failed"]:
        href = inbox_link(f, codes)
    elif missing:
        href = link(f, "/arkiv")
    else:
        href = link(f, extra="&scope=all", anchor="#watch")
    return " ".join(parts), codes or f["failed"] or missing, href
