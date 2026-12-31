"""Local document observations. Never insert transactions or change ledger values."""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
import json
import re
from pathlib import Path

from . import archive, charges, edits, verification, purchase_fx
from .imports import TZ, digest

TABLES = ("doc_facts", "review_log")
ROLES = ("Bank", "Påfyllning", "Kortbetalning", "Köp", "Sälj", "Mottaget", "Skickat", "Okänd")
PROVIDERS = ("MoonPay", "Ramp", "Revolut", "Exodus", "Safello", "Bank", "Okänd")
STATUSES = ("Slutförd", "Pågår", "Avvisad", "Okänd")
MONEY = ("units", "fee_units", "sek", "fee_sek")


def schema(db):
    db.execute("CREATE TABLE IF NOT EXISTS doc_facts (digest TEXT PRIMARY KEY, payload TEXT NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS review_log (
        id INTEGER PRIMARY KEY, stamp TEXT, event INTEGER, digest TEXT, label TEXT)""")


def clean(raw):
    result = {"unreadable": True} if raw.get("unreadable") is True else {}
    for key, allowed in (("role", ROLES), ("provider", PROVIDERS), ("status", STATUSES), ("asset", ("BTC","SOL",""))):
        result[key] = raw.get(key) if raw.get(key) in allowed else allowed[-1]
    result["stamp"] = ""
    try:
        date = datetime.fromisoformat(str(raw.get("stamp", "")))
        result["stamp"] = date.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        pass
    for key in MONEY:
        value = str(raw.get(key, ""))
        result[key] = value if re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,12})?", value) else ""
    if raw.get("fx_read") is True:
        result["fx_read"] = True
    foreign = str(raw.get("foreign", ""))
    if (raw.get("currency") in purchase_fx.FOREIGN
            and re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,2})?", foreign) and Decimal(foreign) > 0):
        result.update(currency=raw["currency"], foreign=foreign)
        for key in ("foreign_fee", "debit"):
            value = str(raw.get(key, ""))
            if re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,2})?", value):
                result[key] = value
        try:
            result["purchase_day"] = datetime.strptime(str(raw.get("purchase_day","")), "%Y-%m-%d").date().isoformat()
        except ValueError:
            pass
    result["refs"] = sorted({x for x in raw.get("refs", []) if isinstance(x,str) and re.fullmatch("[a-f0-9]{64}", x)})[:20]
    return result


def validate(copy):
    for key, value in copy.execute("SELECT digest,payload FROM doc_facts"):
        try:
            raw = json.loads(value)
            if (not isinstance(raw,dict) or clean(raw) != raw or
                    not copy.execute("SELECT 1 FROM originals WHERE digest=?", (key,)).fetchone()):
                raise ValueError()
        except (TypeError, ValueError, RecursionError) as exc:
            raise ValueError("Kontrollera kopians dokumentanalys.") from exc
    for stamp,event,key,label in copy.execute("SELECT stamp,event,digest,label FROM review_log"):
        if (not isinstance(stamp,str) or not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d",stamp)
                or event is not None and not isinstance(event,int)
                or key is not None and (not isinstance(key,str) or not re.fullmatch("[a-f0-9]{64}",key))
                or not isinstance(label,str) or not label.isprintable() or len(label)>250):
            raise ValueError("Kontrollera kopians händelselogg.")


def record(db, label, event=None, key=None):
    db.execute("INSERT INTO review_log(stamp,event,digest,label) VALUES (?,?,?,?)",
               (datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),event,key,label))


def save(db, key, observed, suggestions):
    archive.info(db,key)
    fact = clean(dict(observed, fx_read=True))
    payload = json.dumps(fact, sort_keys=True)
    old = db.execute("SELECT payload FROM doc_facts WHERE digest=?", (key,)).fetchone()
    if not old or old[0] != payload:
        db.execute("INSERT OR REPLACE INTO doc_facts VALUES (?,?)", (key,payload))
        record(db, "Ingen läsbar text" if fact.get("unreadable") else f"Dokumentanalys · {fact['provider']} · {fact['role']} · {fact['status']}",key=key)
    for hit in suggestions:
        if not db.execute("SELECT 1 FROM review_log WHERE digest=? AND event=? AND label LIKE 'Matchningsförslag%'",(key,hit["id"])).fetchone():
            record(db, "Matchningsförslag · " + " ".join(hit["reason"].split())[:210], hit["id"],key)
    return fact


def history(db, page):
    combined = """SELECT l.stamp,l.event,l.label,o.name,NULL AS asset,l.id,l.digest FROM review_log l
        LEFT JOIN originals o ON o.digest=l.digest
        UNION ALL SELECT stamp,NULL,action,NULL,asset,id,NULL FROM revisions
        ORDER BY stamp DESC,id DESC"""
    items = [dict(r) for r in db.execute(combined+" LIMIT 51 OFFSET ?", (page*50,))]
    for row in items:
        if row["asset"]:
            row["label"] = edits.ACTIONS.get(row["label"],row["label"])
    return items[:50], len(items)>50


def observations(db):
    files = {}
    for row in db.execute("""SELECT o.name,o.digest,o.provider AS source,d.payload FROM originals o
                           LEFT JOIN doc_facts d USING(digest) ORDER BY o.name,o.digest"""):
        info = clean(json.loads(row["payload"])) if row["payload"] else clean({})
        files[row["digest"]] = dict(info, key=row["digest"], name=row["name"], source=row["source"],
                                   analyzed=bool(row["payload"]), preview=Path(row["name"]).suffix.lower() in archive.IMAGE)
    return files


def groups(files):
    """Same role + reference suggests repeated captures. Equal sums alone never suffice."""
    clusters = defaultdict(list)
    for f in files.values():
        if f["status"] == "Avvisad":
            continue
        for ref in f["refs"]:
            if f["role"] != "Okänd":
                clusters[("Referens",f["role"],ref)].append(f["key"])
        if (f["stamp"] and f["asset"] and f["units"] and f["sek"]
                and f["provider"] != "Okänd" and f["role"] != "Okänd"):
            clusters[("Tid, belopp och antal",f["provider"],f["role"],f["stamp"],f["asset"],
                      Decimal(f["units"]),Decimal(f["sek"]))].append(f["key"])
    seen = set()
    for signature, keys in clusters.items():
        if len(keys)<2 or tuple(keys) in seen:
            continue
        if signature[0] != "Referens" and len({ref for k in keys for ref in files[k]["refs"]})>1:
            continue
        seen.add(tuple(keys))
        yield dict(reason=signature[0], files=[files[k] for k in keys])


def differences(entry, files, fees):
    result = []
    compared = set()
    for f in files:
        if f["role"] in ("Bank","Påfyllning","Kortbetalning") or not f["analyzed"] or f["status"] in ("Avvisad","Pågår"):
            continue
        if f["asset"] and f["asset"] != entry["asset"]:
            continue
        fields = [("fee_sek","SEK"),("fee_units",entry["asset"])]
        if f.get("foreign_fee") and f.get("currency") == entry.get("currency"):
            fields.append(("foreign_fee", f["currency"]))
        for field, currency in fields:
            if not f[field] or field=="fee_units" and f["asset"] != currency:
                continue
            value = Decimal(f[field])
            if (currency,value) in compared:
                continue
            compared.add((currency,value))
            amount = fees.get(currency)
            if amount is None and not value:
                continue
            status = "Saknar separat avgift" if amount is None else "Stämmer" if value==amount else "Avvikelse"
            result.append(dict(status=status, currency=currency, value=value, booked=amount, file=f))
    return result


def comparison_reasons(comparisons, verified):
    for x in comparisons:
        if x["status"] == "Avvikelse":
            yield "Avgiften på kvittot skiljer sig från journalen"
        elif x["status"] == "Saknar separat avgift" and not verified:
            yield "Kvittot visar en avgift som kan ingå i totalen"


def prior_tasks(db, year, portfolio, checks, docs, files, history):
    """Expand historical checks and compare older receipts without changing any snapshots."""
    from . import readiness, ledger
    older = {}
    for coin in portfolio:
        rows = db.execute("SELECT * FROM events WHERE asset=? AND NOT cancelled AND stamp<? ORDER BY instant,id",
                          (coin, str(year))).fetchall()
        entries = []
        for period in sorted({int(r["stamp"][:4]) for r in rows}, reverse=True):
            entries.extend(ledger.report(rows, period)["entries"])
        older[coin] = dict(entries=entries)
    index = {e["id"]: e for data in older.values() for e in data["entries"]}
    amounts, reasons = defaultdict(dict), defaultdict(list)
    tasks = defaultdict(list)

    def add(event, title, *_):
        if title not in reasons[event]:
            reasons[event].append(title)

    for line in charges.annual(db, older, checks=checks)["lines"]:
        if "event" in line:
            event = line["event"]
            amounts[event][line["currency"]] = line["amount"]
            readiness.fee(int(line["date"][:4]), index[event], line, add)
    for coin, period, text in history:
        match = readiness.ENTRY.fullmatch(text)
        if match:
            title, first, second = match.groups()
            if title == "Uppskattat belopp" and index[int(first)]["kind"] == "Egen flytt" and reasons.get(int(first)):
                continue
            if not second:
                add(int(first), title)
                continue
            rows = [index[int(first)], index[int(second)]]
            text = title
        else:
            rows = [e for e in older[coin]["entries"] if e["stamp"][:4] == str(period)
                    and e["legacy"] and e["kind"] != "Justering" and not checks[e["id"]]["verified"]
                    and text.startswith("Krypto-K4")]
        tasks[period].append(dict(title=text, asset=coin, rows=rows))
    for event, entry in index.items():
        coin = entry["asset"]
        if entry["fee"]:
            amounts[event].setdefault(coin, Decimal(entry["fee"]))
        attached = [files[k] for k,_ in docs.get(event, [])]
        comparisons = differences(entry, attached, amounts[event])
        for reason in comparison_reasons(comparisons, checks[event]["verified"]):
            add(event, reason)
        fx = purchase_fx.review(entry, attached)
        if fx and fx["issue"]:
            add(event, fx["issue"])
        if reasons.get(event):
            tasks[int(entry["stamp"][:4])].append(dict(title=" · ".join(reasons[event]), asset=coin, rows=[entry]))
    return dict(sorted(tasks.items(), reverse=True))


def unresolved_groups(files, docs):
    owners = defaultdict(set)
    for event, links in docs.items():
        for key, _ in links:
            owners[key].add(event)
    for group in groups(files):
        links = [owners[f["key"]] for f in group["files"]]
        if len(links[0]) != 1 or any(ids != links[0] for ids in links):
            yield group


def build(db, year, portfolio):
    from . import readiness
    checks = verification.states(db)
    docs = archive.event_docs(db)
    files = observations(db)
    history = []
    state = readiness.build(db,year,portfolio,checks,docs,history=history)
    prior = prior_tasks(db, year, portfolio, checks, docs, files, history)
    notes = dict(db.execute("SELECT event,note FROM event_notes"))
    fee_map = defaultdict(dict)
    for line in charges.annual(db,portfolio,checks=checks)["lines"]:
        if "event" in line:
            fee_map[line["event"]][line["currency"]] = line["amount"]
    linked = {k for links in docs.values() for k,_ in links}
    cards, by_ref = [], defaultdict(set)
    anchors = defaultdict(list)
    network = {r["event"]:r for r in db.execute(
        "SELECT * FROM inbox WHERE event IS NOT NULL AND NOT stale AND NOT conflict")}
    for coin, data in portfolio.items():
        for entry in data["entries"]:
            event = entry["id"]
            attached = [files[k] for k,_ in docs.get(event,[])]
            attached.sort(key=lambda f:(f["stamp"] or "9999", ROLES.index(f["role"]),f["name"]))
            for f in attached:
                if f["status"]=="Avvisad":
                    continue
                for ref in f["refs"]:
                    by_ref[ref].add(event)
                if (not f.get("foreign") and f["stamp"] and f["role"] in ("Köp","Kortbetalning") and entry["kind"]=="Köp"
                        and (not f["sek"] or Decimal(f["sek"]) == Decimal(entry["sek"]))
                        and (not f["asset"] or f["asset"] == coin)):
                    anchors[Decimal(entry["sek"])].append((datetime.fromisoformat(f["stamp"]),event))
            timeline = [dict(stamp=f["stamp"], file=f) for f in attached]
            timeline.append(dict(stamp=entry["stamp"][:16].replace("T"," "), label="Journal · "+entry["kind"]))
            tx = network.get(event)
            if tx:
                if not tx["txid"].startswith("fil-"):
                    by_ref[digest(tx["txid"])].add(event)
                label = {"in":"Mottaget", "out":"Skickat"}.get(tx["kind"],"Händelse")
                if tx["txid"].startswith("fil-"):
                    label = "Import"
                timeline.append(dict(stamp=datetime.fromtimestamp(tx["timestamp"],TZ).strftime("%Y-%m-%d %H:%M"),
                                     label=f"{coin} · {label} · {tx['txid'][:10]}…"))
            timeline.sort(key=lambda t:t["stamp"] or "9999")
            if entry["fee"]:
                fee_map[event].setdefault(coin,Decimal(entry["fee"]))
            comparisons = differences(entry, attached, fee_map[event])
            issues = list(state["items"].get(event,[]))
            cards.append(dict(row=entry, note=notes.get(event), timeline=timeline, files=attached, verified=checks[event]["verified"],
                              issues=issues, comparisons=comparisons, suggestions=[]))
    cards.sort(key=lambda c:(c["row"]["stamp"],c["row"]["id"]),reverse=True)
    index = {c["row"]["id"]:c for c in cards}
    for key,f in files.items():
        if key in linked or f["status"]=="Avvisad":
            continue
        targets = {event for ref in f["refs"] for event in by_ref[ref]}
        reason = "Gemensam referens"
        if not targets and not f.get("foreign") and f["role"] in ("Bank","Påfyllning","Kortbetalning") and f["sek"] and f["stamp"]:
            t = datetime.fromisoformat(f["stamp"])
            targets = {event for when,event in anchors[Decimal(f["sek"])] if abs((when-t).total_seconds())<=1800}
            reason = "Samma belopp inom 30 minuter"
        if len(targets)==1:
            event = next(iter(targets))
            card = index[event]
            if not f["asset"] or f["asset"] == card["row"]["asset"]:
                card["suggestions"].append(dict(file=f, reason=reason))
    for card in cards:
        reasons = [i["title"] for i in card["issues"]]
        card["fx"] = purchase_fx.review(card["row"], card["files"])
        if card["fx"] and card["fx"]["issue"]:
            reasons.append(card["fx"]["issue"])
        if card["suggestions"]:
            reasons.append("Möjligt underlag att koppla")
        reasons.extend(comparison_reasons(card["comparisons"], card["verified"]))
        card["reasons"] = list(dict.fromkeys(reasons))
        card["attention"] = bool(reasons)
    return dict(state=state, cards=cards, prior=prior, duplicates=list(unresolved_groups(files, docs)), files=files,
                unlinked=sum(1 for k,f in files.items() if f["preview"] and k not in linked),
                unreadable=[f for f in files.values() if f.get("unreadable")],
                queue=[k for k,f in files.items() if f["preview"] and not f["analyzed"]])
