"""Private, replaceable BTC statements. A statement is evidence, never a journal entry."""

import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal as D

from . import overlap, edits, readers, revx_review, years
from .imports import digest, TZ
from .ledger import amount

WALLETS = ("Safello", "QuickBit", "Proton", "Exodus")
LIMIT = 4000
UNIT = D("0.00000001")


def schema(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS flow_files(wallet TEXT PRIMARY KEY, payload TEXT NOT NULL)"
    )


def parse(data, name):
    from . import flow_readers

    if not name.lower().endswith((".pdf", ".csv")):
        raise ValueError("Välj ett kontoutdrag i CSV eller PDF.")
    if name.lower().endswith(".csv") and b"FROMPORTFOLIO" in data[:1000].upper():
        rows = []
        for i in readers.parse(data, name):
            if (
                i["source"] != "Exodus"
                or i["asset"] != "BTC"
                or i["kind"] not in ("Köp", "Sälj")
            ):
                raise ValueError("Välj Exodus CSV med endast BTC.")
            out = i["kind"] == "Sälj"
            rows.append(
                dict(
                    wallet="Exodus",
                    clock=datetime.fromtimestamp(i["timestamp"], TZ).strftime(
                        "%Y-%m-%d %H:%M"
                    ),
                    date=datetime.fromtimestamp(i["timestamp"], TZ).date().isoformat(),
                    kind="out" if out else "in",
                    qty=(i["atoms"] + i["fee"]) * UNIT,
                    fee=i["fee"] * UNIT if out else None,
                    sek=None,
                    txid=i["txid"],
                    origin=i.get("origin", ""),
                )
            )
    else:
        rows = flow_readers.parse(data, name)
    if not rows:
        raise ValueError("Inga BTC-poster hittades.")
    return rows[0]["wallet"], json.dumps(rows, default=str, sort_keys=True)


def unpack(wallet, payload):
    try:
        rows = json.loads(payload)
        if (
            wallet not in WALLETS
            or not isinstance(rows, list)
            or not 1 <= len(rows) <= LIMIT
        ):
            raise ValueError
        for r in rows:
            if not isinstance(r, dict) or set(r) - {
                "wallet",
                "date",
                "kind",
                "qty",
                "fee",
                "fee_sek",
                "sek",
                "txid",
                "origin",
                "clock",
                "order_ref",
            }:
                raise ValueError
            if "order_ref" in r and (
                wallet != "Safello"
                or r["kind"] != "buy"
                or not re.fullmatch("[a-f0-9]{32}", r["order_ref"])
            ):
                raise ValueError
            if "clock" in r and (
                datetime.strptime(r["clock"], "%Y-%m-%d %H:%M").strftime(
                    "%Y-%m-%d %H:%M"
                )
                != r["clock"]
                or r["date"] != r["clock"][:10]
            ):
                raise ValueError
            if r["wallet"] != wallet or r["kind"] not in ("buy", "in", "out"):
                raise ValueError
            if (
                date.fromisoformat(r["date"]).isoformat() != r["date"]
                or r["date"] < "2009-01-01"
            ):
                raise ValueError
            for key in ("qty", "fee", "sek", "fee_sek"):
                if r.get(key) is not None:
                    if not re.fullmatch(
                        r"[0-9]{1,12}(?:\.[0-9]{1,10})?(?:E-\d{1,2})?", str(r[key])
                    ):
                        raise ValueError
                    r[key] = D(r[key])
                    if key in ("qty", "fee") and r[key].scaleb(8) % 1:
                        raise ValueError
            if (
                not r["qty"]
                or (r["fee"] or 0) >= r["qty"]
                or r.get("origin")
                not in (None, "", *WALLETS, "Revolut", "Ledger", "Trezor")
            ):
                raise ValueError
            if r["kind"] == "buy" and not r["sek"]:
                raise ValueError
            if r["txid"] and not re.fullmatch("[a-fA-F0-9]{64}", r["txid"]):
                raise ValueError
            r["txid"] = (r["txid"] or "").lower()
        return rows
    except (
        ValueError,
        TypeError,
        KeyError,
        ArithmeticError,
        AttributeError,
        RecursionError,
    ):
        raise ValueError(
            f"Kontrollera kontoutdragets BTC-belopp, datum och format. Högst {LIMIT} poster per källa."
        ) from None


def load(db):
    return {
        w: unpack(w, p)
        for w, p in db.execute("SELECT wallet,payload FROM flow_files ORDER BY wallet")
    }


def network(db, files, rev):
    rows = [dict(i) for batch in files.values() for i in batch]
    decisions = dict(db.execute("SELECT uid,choice FROM revx_links"))
    for r in rev:
        if r["asset"] != "BTC" or r["status"] != "completed" or r["differences"]:
            continue
        if r["kind"] == "buy" and r["currency"] == "SEK":
            item = dict(kind="buy", qty=r["quantity"], sek=r["value"], fee=None)
        elif r["kind"] == "send" and r["debit"] >= r["quantity"]:
            stated = sum((value for value, asset in r["fees"] if asset == "BTC"), D(0))
            item = dict(
                kind="out",
                qty=r["debit"],
                fee=r["debit"] - r["quantity"],
                sek=None,
                not_transfer=decisions.get(r.get("id"))
                in ("sale", "payment", "gift", "unknown"),
                mismatch=bool(stated and stated != r["debit"] - r["quantity"]),
            )
        else:
            continue
        rows.append(
            dict(
                item,
                clock=r["stamp"],
                date=r["stamp"][:10],
                wallet="Revolut",
                txid=r["txid"].lower(),
            )
        )
    received = {r["txid"] for r in rows if r["kind"] == "in" and r["txid"]}
    anonymous = [i for i in rows if i["kind"] == "in" and not i["txid"]]
    for (
        tx,
        stamp,
        atoms,
    ) in db.execute("""SELECT txid,timestamp,atoms FROM inbox WHERE asset='BTC' AND kind='in'
            AND NOT conflict AND NOT stale AND ignored=2 AND event IS NULL"""):
        if tx.lower() not in received and re.fullmatch("[a-fA-F0-9]{64}", tx):
            if any(
                i["qty"] == atoms * UNIT
                and abs(
                    (
                        date.fromisoformat(i["date"])
                        - datetime.fromtimestamp(stamp, TZ).date()
                    ).days
                )
                <= 1
                for i in anonymous
            ):
                continue
            rows.append(
                dict(
                    wallet="Bevakad plånbok",
                    kind="in",
                    date=datetime.fromtimestamp(stamp, TZ).date().isoformat(),
                    qty=atoms * UNIT,
                    fee=None,
                    txid=tx.lower(),
                    sek=None,
                )
            )
    for n, r in enumerate(rows):
        r.update(key=n, day=date.fromisoformat(r["date"]), peer=None)
    return rows


def pair(rows):
    incoming = defaultdict(list)
    for r in rows:
        if r["kind"] == "in":
            incoming[r["day"].toordinal()].append(r)
    bids = defaultdict(list)
    # Prefer network identity and stated net amounts. A date alone can only suggest a transfer.
    for a in rows:
        if a["kind"] != "out" or a.get("not_transfer") or a.get("mismatch"):
            continue
        for offset in (-1, 0, 1):
            for b in incoming[a["day"].toordinal() + offset]:
                if a["wallet"] == b["wallet"] or b["qty"] > a["qty"]:
                    continue
                if b.get("origin") and b["origin"] != a["wallet"]:
                    continue
                if a["fee"] is not None and a["qty"] - a["fee"] != b["qty"]:
                    continue
                if a["txid"] and b["txid"]:
                    if a["txid"] != b["txid"]:
                        continue
                    score = 4
                elif a["fee"] is not None:
                    score = 3
                elif b.get("origin"):
                    score = 2
                elif offset == 0 and b["qty"] >= a["qty"] * D(".90"):
                    score = 1
                else:
                    continue
                bids[score].append((a, b))
                if len(bids[score]) > 20000:
                    raise ValueError(
                        "För många möjliga kombinationer. Välj kortare utdrag."
                    )
    blocked = set()
    for score in sorted(bids, reverse=True):
        candidates = [
            (a, b)
            for a, b in bids[score]
            if not a["peer"]
            and not b["peer"]
            and a["key"] not in blocked
            and b["key"] not in blocked
        ]
        counts = Counter(x["key"] for p in candidates for x in p)
        for a, b in candidates:
            if counts[a["key"]] != 1 or counts[b["key"]] != 1:
                blocked.update([a["key"], b["key"]])
                continue
            a.update(
                peer=b["wallet"],
                net=b["qty"],
                difference=a["qty"] - b["qty"],
                received=b["date"],
                reason={
                    4: "Samma transaktions-ID",
                    3: "Angiven avgift och mottaget antal stämmer",
                    2: "Avsändare enligt Exodus-anteckning",
                    1: "Möjlig träff på datum och belopp",
                }[score],
            )
            b.update(peer=a["wallet"])


def near(stamp, r):
    if len(stamp) == 7:
        return stamp == r["date"][:7]
    return abs((date.fromisoformat(stamp[:10]) - r["day"]).days) <= 3


def order_source(r):
    return "Safello · order " + r["order_ref"]


def different_order(r, event):
    return (
        r.get("order_ref")
        and re.fullmatch(r"Safello · order [0-9a-f]{32}", event["source"] or "")
        and event["source"] != order_source(r)
    )


def analyse(db, rev, year):
    files = load(db)
    rows = network(db, files, rev)
    pair(rows)
    states = edits.states(db, "BTC")
    active = [e for e in states.values() if not e["cancelled"]]
    linked = {i for pair in db.execute("SELECT sale,purchase FROM swaps") for i in pair}
    claims = Counter()
    by_order = defaultdict(list)
    for e in active:
        by_order[e["source"]].append(e)
    for r in rows:
        if r["kind"] == "in":
            continue
        buy = r["kind"] == "buy"
        exact = by_order.get(order_source(r)) if r.get("order_ref") else None
        if exact:
            r["hits"] = exact
            claims.update(e["id"] for e in exact)
            continue
        hits = []
        for e in active:
            if different_order(r, e):
                continue
            if e["kind"] != ("Köp" if buy else "Sälj") or not r["date"].startswith(
                e["stamp"][:10]
            ):
                continue
            units = edits.units(e)
            if not buy:
                units += edits.units(e, "fee_atoms")
            if units == r["qty"] or (
                buy
                and r["wallet"] == "Revolut"
                and D(e["sek"]) == r["sek"]
                and abs(units - r["qty"]) <= UNIT * 10
            ):
                hits.append(e)
        r["hits"] = hits
        claims.update(e["id"] for e in hits)
    selected = sorted(
        [r for r in rows if r["day"].year == year], key=lambda r: r["date"]
    )
    moves = []
    buys = []
    rest = []
    dates = []
    corrections = []
    for r in selected:
        hits = r.get("hits", [])
        hit = hits[0] if len(hits) == 1 and claims[hits[0]["id"]] == 1 else None
        r.update(hit=hit, ambiguous=bool(hits and not hit))
        if r["kind"] == "in":
            incoming = [
                e
                for e in active
                if e["kind"] == "Köp"
                and r["date"].startswith(e["stamp"][:10])
                and edits.units(e) == r["qty"]
            ]
            if len(incoming) == 1:
                r["hit"] = incoming[0]
            if not r["peer"]:
                rest.append(r)
            continue
        if r["kind"] == "out" and r["peer"]:
            overlap_found = any(
                overlap.movement(
                    db,
                    "BTC",
                    "Egen flytt",
                    int(r["net"].scaleb(8)),
                    int(r["difference"].scaleb(8)),
                    minute(r) * 60,
                    r["txid"],
                )
            )
            r["booked"] = any(
                e["kind"] == "Egen flytt"
                and e["source"].startswith(
                    r["wallet"] + " · datum från utdrag → " + r["peer"]
                )
                and e["stamp"][:10] == r["date"]
                and edits.units(e, "fee_atoms") == r["difference"]
                for e in active
            )
            r["conflict"] = (
                bool(hits)
                or overlap_found
                or any(
                    e["kind"] in ("Avgift", "Egen flytt")
                    and (edits.units(e, "fee_atoms") or edits.units(e))
                    == r["difference"]
                    and near(e["stamp"], r)
                    for e in active
                )
            )
            moves.append(r)
            continue
        if r["kind"] == "buy":
            buys.append(r)
            if hit:
                r["old"] = edits.units(hit)
                if r["wallet"] == "Safello":
                    r["gap"] = (D(hit["sek"]) - r["sek"]).quantize(D("0.01"))
                    r["order_conflict"] = (
                        r["old"] != r["qty"]
                        or hit["kind"] != "Köp"
                        or not r["date"].startswith(hit["stamp"][:10])
                    )
                elif r["old"] != r["qty"]:
                    corrections.append(r)
        else:
            rest.append(r)
        if (
            hit
            and len(hit["stamp"]) == 7
            and hit["id"] not in linked
            and not hit["link"]
        ):
            if not r.get("order_conflict"):
                dates.append(r)
    adjustments = [
        e for e in active if e["kind"] == "Justering" and int(e["stamp"][:4]) == year
    ]
    fees = [r for r in moves if r["difference"] > 0]
    total = sum((r["difference"] for r in fees), D(0))
    delta = sum((r["qty"] - r["old"] for r in corrections), D(0))
    expected = sum((edits.units(e) for e in adjustments), D(0)) + delta
    ready = bool(
        fees
        and len(adjustments) == 1
        and total == expected
        and not any(r["conflict"] for r in fees)
    )
    prices_for(db, fees)
    return dict(
        files=files,
        year=year,
        buys=buys,
        moves=moves,
        rest=rest,
        dates=dates,
        fees=fees,
        total=total,
        expected=expected,
        ready=ready,
        corrections=corrections,
        adjustments=adjustments,
        revision=digest(
            [year, edits.revision(db, "BTC", states), selected, sorted(linked)]
        ),
        years=sorted({r["day"].year for r in rows} | {year}, reverse=True),
    )


def stamp(r, now):
    clock = r.get("clock", r["date"] + (" 23:59" if r["kind"] == "out" else " 00:00"))
    local = datetime.fromisoformat(clock).replace(tzinfo=TZ)
    if local.utcoffset() != local.replace(fold=1).utcoffset():
        raise ValueError("Kontrollera tiden vid sommartidsbytet.")
    if local > now or local.year < 2009:
        raise ValueError("Kontrollera datumet i utdraget.")
    return dict(stamp=clock, instant=local.astimezone(timezone.utc).isoformat())


def add(db, now, r, sek, fee=False, charge=None):
    key = db.execute("SELECT coalesce(max(id),0)+1 FROM events").fetchone()[0]
    source = r["wallet"] + " · datum från utdrag"
    if r.get("order_ref") and not fee:
        source = order_source(r)
    if fee:
        source += " → " + r["peer"]
        if r["fee"] is None:
            source += " · beräknad skillnad"
    if fee and r.get("estimate") and sek == r["fee_sek"]:
        source += " · uppskattning " + r["price_label"][:160]
    row = dict(
        id=key,
        asset="BTC",
        **stamp(r, now),
        kind="Egen flytt" if fee else "Köp",
        atoms=0 if fee else int(r["qty"].scaleb(8)),
        fee_atoms=int(r["difference"].scaleb(8)) if fee else 0,
        fee_value=str(sek) if fee else "0",
        original=str(sek),
        sek=str(sek),
        currency="SEK",
        rate="1",
        observed="",
        verified=0,
        source=source,
        legacy=None,
        cancelled=0,
        wallet=r["wallet"],
        tag="",
        note="",
        charge=charge,
    )
    edits.write(db, row, new=True)


def stage(db, plan, f, now):
    if f.get("revision") != plan["revision"]:
        raise ValueError(edits.STALE)
    data = edits.states(db, "BTC")
    revision = edits.revision(db, "BTC", data)
    marks = years.states(db, now.year)
    if f.get("operation") == "paid":
        r = next((x for x in plan["buys"] if str(x["key"]) == f.get("key")), None)
        if (
            not r
            or r["wallet"] != "QuickBit"
            or not r["hit"]
            or r["hit"]["currency"] != "SEK"
            or r["old"] != r["qty"]
        ):
            raise ValueError(edits.STALE)
        row = dict(data[r["hit"]["id"]])
        if (
            row["link"]
            or row["charge"]
            or row.get("fx")
            or db.execute(
                "SELECT 1 FROM swaps WHERE purchase=?", (row["id"],)
            ).fetchone()
        ):
            raise ValueError("Redigera den kopplade posten i journalen.")
        paid = amount(f.get("paid", ""), 2)
        row.update(original=str(paid), sek=str(paid))
        edits.write(db, row)
    elif f.get("operation") == "purchase":
        r = next((x for x in plan["buys"] if str(x["key"]) == f.get("key")), None)
        if not r or r["hits"] or r["wallet"] not in ("Safello", "QuickBit"):
            raise ValueError(edits.STALE)
        for e in data.values():
            if e["cancelled"] or e["kind"] != "Köp" or not near(e["stamp"], r):
                continue
            if different_order(r, e):
                continue
            if abs(edits.units(e) - r["qty"]) <= max(UNIT, r["qty"] * D(".02")):
                raise ValueError(
                    "En liknande affär finns redan i journalen. Kontrollera köpet först."
                )
        paid = amount(f.get("paid", ""), 2)
        charge = None
        if r["wallet"] == "Safello":
            if f.get("receipt") != "yes" or paid < r["sek"]:
                raise ValueError(
                    "Kontrollera Total kostnad på Safello-ordern. Den måste minst motsvara CSV-beloppet."
                )
            raw = f.get("buy_fee", "").strip()
            if raw:
                fee = amount(raw, 2)
                if fee >= paid or (paid - fee != r["sek"] and paid != r["sek"]):
                    raise ValueError(
                        "Köpavgiften och totalen stämmer inte med CSV-beloppet."
                    )
                charge = dict(category="Handelsavgift", amount=str(fee))
        add(db, now, r, paid, charge=charge)
    elif f.get("operation") == "split":
        if not plan["ready"]:
            raise ValueError(
                "Avgifterna matchar inte en enda aktiv justering. Inget har ändrats."
            )
        adjustment = data[plan["adjustments"][0]["id"]]
        if adjustment["link"] or not adjustment["legacy"]:
            raise ValueError(edits.STALE)
        edits.cancel(db, adjustment)
        for r in plan["corrections"]:
            if not any(r is i for i in plan["dates"]):
                raise ValueError("Kontrollera det avvikande köpantalet i journalen.")
        for r in plan["dates"]:
            row = dict(data[r["hit"]["id"]])
            row.update(stamp(r, now))
            if r in plan["corrections"]:
                revx_review.set_units(row, r["qty"])
            edits.write(db, row)
        for r in plan["fees"]:
            value = amount(f.get("fee_" + str(r["key"]), ""), 10)
            add(db, now, r, value, True)
    else:
        raise ValueError("Välj en åtgärd.")
    result = edits.evaluate(
        db, "BTC", data, dict(action="batch", revision=revision), now, marks
    )
    if any(
        (
            old
            and db.execute(
                "SELECT 1 FROM revx_links WHERE event=?", (old["id"],)
            ).fetchone()
        )
        for old, new in result["changes"]
    ):
        result["warnings"].append(
            "En kopplad Revolut-post ändras. Granska den på nytt i Revolut X efteråt."
        )
    if f["operation"] == "split" and any(
        y["before"]["qty"] != y["after"]["qty"] for y in result["impact"]
    ):
        raise ValueError("Uppdelningen ändrar årssaldot. Kontrollera underlagen.")
    if f["operation"] == "purchase" and r["wallet"] == "Safello":
        gap = paid - r["sek"]
        stated = r.get("fee_sek")
        entered = D(charge["amount"]) if charge else None
        check = bool(
            (gap and gap != entered)
            or (stated and stated != entered)
            or max(gap, entered or 0) > paid * D("0.2")
        )
        result["safello"] = dict(csv=r["sek"], gap=gap, stated=stated, check=check)
        if check and f.get("confirm") == "yes" and f.get("difference") != "yes":
            raise ValueError("Kontrollera skillnaden mot Safello-ordern före sparande.")
    result["signature"] = digest([plan["revision"], result["signature"]])
    return result


def minute(r):
    # When the statement lacks a time, show a labelled approximation, never an executed price.
    return (
        int(
            datetime.fromisoformat(r.get("clock", r["date"] + " 12:00"))
            .replace(tzinfo=TZ)
            .timestamp()
        )
        // 60
    )


def prices_for(db, fees):
    for r in fees:
        r["estimate"] = False
        if r.get("fee_sek"):
            r["price_label"] = "Avgift i kronor enligt utdraget"
            continue
        row = db.execute(
            "SELECT price,source FROM quotes WHERE asset='BTC' AND minute=?",
            (minute(r),),
        ).fetchone()
        if row:
            r.update(
                fee_sek=(D(row[0]) * r["difference"]).quantize(D("0.01")),
                price_label="Uppskattning · " + row[1],
                estimate=True,
            )


def fetch_prices(db, fees):
    from . import prices, dashboard
    from concurrent.futures import ThreadPoolExecutor

    if not dashboard.enabled():
        raise ValueError("Marknadspriser är avstängda.")
    missing = {minute(r) for r in fees if not r.get("fee_sek")}
    if not missing:
        return 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {m: pool.submit(prices.market, "BTC", m) for m in sorted(missing)[:8]}
        with db:
            for m, result in futures.items():
                try:
                    price, label = result.result()
                except prices.FAILURES:
                    continue
                db.execute(
                    "INSERT OR IGNORE INTO quotes(asset,minute,price,source) VALUES ('BTC',?,?,?)",
                    (m, str(price), label),
                )
    prices_for(db, fees)
    return sum(not r.get("fee_sek") for r in fees)
