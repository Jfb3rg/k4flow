"""Revolut decisions belong to the journal. Nothing in a sync can create a booking."""

import json
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal

from . import edits, exchanges, past, revx_links, wallets, years
from . import revx_match as match
from .imports import digest
from .ledger import ASSETS, amount

LABELS = {
    "own": "Egen överföring",
    "sale": "Försäljning",
    "payment": "Betalning",
    "gift": "Gåva – granska separat",
    "unknown": "Okänd – utred senare",
    "keep": "Behåll befintligt antal",
    "correct": "Använd Revoluts antal",
}
FILTERS = {
    "all": "Alla",
    "review": "Behöver granskas",
    "buy": "Köp",
    "transfer": "Överföringar",
    "sale": "Försäljningar",
    "done": "Klara",
}
STALE = edits.STALE


def event_hash(row):
    return digest([row[k] for k in ("asset", "id", *edits.FIELDS)])


def fee(r):
    return sum((n for n, code in r["fees"] if code == r["asset"]), Decimal(0))


def prepare(db, raw):
    records = [dict(row, fingerprint=digest(row)) for row in raw]
    match.compare(db, records)
    saved = {row["uid"]: dict(row) for row in db.execute("SELECT * FROM revx_links")}
    reserved = {d["event"]: uid for uid, d in saved.items() if d["event"]}
    events = {
        e["id"]: dict(e) for e in db.execute("SELECT * FROM events WHERE NOT cancelled")
    }
    items = match.load(db)
    journal = [i for i in items if i["place"] == "journal"]
    inbox = {(i["asset"], i["txid"]): i for i in items if i["place"] == "inbox"}
    swaps = {i for pair in db.execute("SELECT sale,purchase FROM swaps") for i in pair}
    names = {
        a: sorted(
            set(wallets.labels(db, a).values())
            | {i["name"] for i in past.accounts(db, a)}
            | {i["wallet"] for i in saved.values() if i["wallet"]}
        )
        for a in ASSETS
    }
    competing = Counter()
    seen_network = Counter(
        (r["asset"], match.clean(r["asset"], r["txid"]))
        for r in records
        if r["txid"] and r["status"] == "completed"
    )
    for r in records:
        asset = r["asset"]
        uid = r["id"]
        kind = r["kind"]
        d = saved.get(uid)
        movement = (
            inbox.get((asset, match.clean(asset, r["txid"]))) if r["txid"] else None
        )
        r["inbox_hit"] = bool(movement)
        r["shared_network"] = seen_network[asset, match.clean(asset, r["txid"])] > 1
        if movement:
            r["fingerprint"] = digest(
                [
                    r["fingerprint"],
                    [
                        movement[k]
                        for k in ("direction", "units", "fee", "unsure", "ignored")
                    ],
                    (movement["event"] or {}).get("key"),
                ]
            )
        old = events.get(d["event"]) if d else None
        stale = bool(
            d
            and (
                d["fingerprint"] != r["fingerprint"]
                or (
                    d["event"]
                    and (
                        not old
                        or d["event"] in swaps
                        or event_hash(old) != d["event_hash"]
                    )
                )
            )
        )
        r.update(
            saved=d,
            stale=stale,
            wallets=names[asset],
            options=[],
            adjustments=[],
            fee_hits=[],
            fee=fee(r),
            candidates=[],
        )
        if kind in ("buy", "sell") and r["currency"] not in ("SEK", "EUR", "USD"):
            r["level"] = "warn"
            if not r.get("swap"):
                r["match"] += " Kontrollera valutan. Ingen automatisk omräkning."
        eligible = (
            r["status"] == "completed" and not r["differences"] and not r.get("swap")
        )
        if not eligible:
            r["level"] = "warn"
        if eligible and kind in ("send", "receive"):
            r["options"] = ["own", "gift", "unknown"]
            if kind == "send" and not movement and not r["shared_network"]:
                r["options"][1:1] = ["sale", "payment"]
        for i in journal:
            if i["asset"] != asset:
                continue
            key = i["key"][1]
            if i["stamp"][:4] == r["stamp"][:4]:
                if i["kind"] == "Justering":
                    r["adjustments"].append(i)
                if (
                    r["fee"]
                    and (
                        i["fee"] == r["fee"]
                        or (i["kind"] == "Avgift" and i["units"] == r["fee"])
                    )
                    and match.when(r, i)
                ):
                    r["fee_hits"].append(key)
            if (
                not eligible
                or key in swaps
                or match.distinct(r, i)
                or not match.when(r, i)
            ):
                continue
            if kind == "send" and i["kind"] == "Sälj" and i["units"] == r["quantity"]:
                exact = bool(
                    match.when(r, i) == "same"
                    and r["fee"]
                    and i["fee"] == r["fee"]
                    and r["debit"] == i["units"] + i["fee"]
                )
            elif (
                kind == "buy"
                and match.when(r, i) == "same"
                and i["kind"] == "Köp"
                and match.same_value(r, i)
                and r["currency"] in ("SEK", "EUR", "USD")
                and (match.close_units(r, i) or len(i["stamp"]) == 7)
            ):
                exact = i["units"] == r["quantity"]
            else:
                continue
            r["candidates"].append(
                dict(
                    i,
                    event=key,
                    exact=exact,
                    extra=bool((r["quantity"] - i["units"]).scaleb(ASSETS[asset]) % 1),
                    blocked=reserved.get(key, uid) != uid,
                    delta=r["quantity"] - i["units"],
                )
            )
            competing[key] += 1
        if kind == "buy":
            exact = [i for i in r["candidates"] if i["exact"]]
            if exact:
                r["candidates"] = exact
            if r["candidates"] and (not exact or d or r["level"] == "warn"):
                r["options"] = ["keep"] + ([] if exact else ["correct"])
        r["needs_pair"] = any(i["extra"] for i in r["candidates"])
        r["snapshot"] = digest(
            [
                r["fingerprint"],
                d,
                [
                    (i["event"], event_hash(events[i["event"]]), i["blocked"])
                    for i in r["candidates"]
                ],
                [(i["key"], i["units"]) for i in r["adjustments"]],
                r["match"],
                r["fee_hits"],
            ]
        )
    for r in records:
        d = r["saved"]
        c = r["candidates"]
        choice = d["choice"] if d and not r["stale"] else ""
        r["decision"] = choice
        r["suggest"] = (
            len(c) == 1
            and c[0]["exact"]
            and not (r["kind"] == "send" and r["inbox_hit"])
            and not c[0]["blocked"]
            and competing[c[0]["event"]] == 1
        )
        done = r["level"] == "ok" and r["match"].startswith(
            ("Finns redan:", "Egen flytt")
        )
        if r["kind"] == "buy" and not r["suggest"]:
            done = False
        if d:
            done = choice in ("own", "sale", "payment", "keep", "correct")
            if choice:
                r["match"] = (
                    LABELS[choice]
                    + (" · " + d["wallet"] if d["wallet"] else "")
                    + (f" · Journalpost {d['event']}" if d["event"] else "")
                )
            else:
                r["match"] = (
                    "Uppgifterna har ändrats. Granska den tidigare kopplingen igen. "
                    + r["match"]
                )
        if r["shared_network"] and d:
            done = False
            r["match"] += (
                " · Samma transaktions-ID förekommer flera gånger. Kontrollera posterna."
            )
        if choice == "own" and c:
            r["match"] += (
                " · Det finns också en möjlig försäljning i journalen. Kontrollera att den är separat."
            )
            done = False
        r["level"] = "ok" if done else "warn"
        group = (
            "sale"
            if choice in ("sale", "payment") or r["kind"] == "sell"
            else "transfer"
            if r["kind"] in ("send", "receive")
            else r["kind"]
        )
        r["groups"] = ("all", group, "done" if done else "review")
    return records


def set_units(row, quantity):
    atoms = quantity.scaleb(ASSETS[row["asset"]])
    if quantity <= 0 or atoms % 1 or atoms > 2**63 - 1:
        raise ValueError("Antalet kan inte sparas med valutans precision.")
    row["atoms"] = int(atoms)
    if row["legacy"]:
        source = json.loads(row["legacy"])
        source.get("precision", {}).pop("atoms", None)
        if not source.get("precision"):
            source.pop("precision", None)
        source["atoms"] = row["atoms"]
        row["legacy"] = json.dumps(source)


def correct(db, data, r, key, f):
    row = data[key]
    if row["link"]:
        raise ValueError("Kontrollera kopplingen till inkorgen i journalen först.")
    delta = r["quantity"] - edits.units(row)
    updated = dict(row)
    set_units(updated, r["quantity"])
    edits.write(db, updated)
    if not delta.scaleb(ASSETS[r["asset"]]) % 1 and (
        f.get("paired") or f.get("adjusted")
    ):
        raise ValueError(
            "Ingen extra justering behövs för den här rättelsen. Ta bort valet och beloppet."
        )
    if delta.scaleb(ASSETS[r["asset"]]) % 1:
        # A worksheet can contain a matched pair of sub-unit amounts. No silent rounding.
        eligible = [
            i
            for i in r["adjustments"]
            if str(i["key"][1]) == f.get("paired")
            and i["stamp"] >= row["stamp"]
            and (i["units"] + delta).scaleb(ASSETS[r["asset"]]) % 1 == 0
        ]
        if len(eligible) != 1:
            raise ValueError(
                "Kontrollera saldojusteringen mot originalet och välj rätt motpost för köpet med extra decimaler."
            )
        other = dict(data[eligible[0]["key"][1]])
        target = edits.units(other) + delta
        if (
            other["link"]
            or f.get("paired") != str(other["id"])
            or not f.get("adjusted")
            or amount(f["adjusted"], ASSETS[r["asset"]]) != target
        ):
            raise ValueError(
                "Kontrollera saldojusteringen mot originalet. Ange det verifierade antalet för att behålla slutsaldot, eller behåll befintligt köp."
            )
        set_units(other, target)
        edits.write(db, other)


def create_sale(db, r, f, now, choice):
    if r["candidates"] or (r["saved"] and r["saved"]["event"]):
        raise ValueError(
            "Det finns redan en möjlig försäljning. Kontrollera journalen innan du registrerar en ny."
        )
    asset = r["asset"]
    local = datetime.fromisoformat(r["stamp"]).replace(tzinfo=match.TZ)
    if (
        local > now
        or local.year < 2009
        or local.utcoffset() != local.replace(fold=1).utcoffset()
    ):
        raise ValueError("Kontrollera tidpunkten i journalen.")
    scale = ASSETS[asset]
    units = amount(format(r["quantity"], "f"), scale)
    total = amount(f.get("sek", ""), 2)
    cost = amount(f["network"], scale) if f.get("network") else Decimal(0)
    if cost != r["debit"] - units or (r["fee"] and cost != r["fee"]):
        raise ValueError(
            "Avgiften måste stämma med skillnaden mellan skickat och mottaget. Kontrollera Revolut."
        )
    value = amount(f.get("fee_value", ""), 10) if cost else Decimal(0)
    atoms = int(units.scaleb(scale))
    if (
        (units + cost).scaleb(scale) > 2**63 - 1
        or value > total
        or (not cost and f.get("fee_value"))
    ):
        raise ValueError("Kontrollera belopp och avgift.")
    if exchanges.near_trade(db, asset, "Sälj", atoms, int(local.timestamp())):
        raise ValueError(exchanges.NEAR_TRADE)
    if r["txid"] and any(
        i["asset"] == asset and match.clean(asset, r["txid"]) in i["txids"]
        for i in match.load(db)
    ):
        raise ValueError("Transaktions-ID finns redan. Kontrollera tidigare underlag.")
    if r["inbox_hit"]:
        raise ValueError(
            "Samma transaktions-ID finns i inkorgen. Kontrollera mottagaren där först."
        )
    if any(
        match.when(r, i)
        and i["asset"] == asset
        and i["kind"] == "Sälj"
        and not match.distinct(r, i)
        and match.same_units(r, i)
        for i in match.load(db)
    ):
        raise ValueError(
            "En möjlig försäljning finns redan. Kontrollera journalen, inkorgen och importerade rader."
        )
    key = db.execute("SELECT coalesce(max(id),0)+1 FROM events").fetchone()[0]
    edits.write(
        db,
        {
            "id": key,
            "asset": asset,
            "kind": "Sälj",
            "stamp": r["stamp"],
            "instant": local.astimezone(timezone.utc).isoformat(),
            "atoms": atoms,
            "fee_atoms": int(cost.scaleb(scale)),
            "fee_value": str(value),
            "original": str(total),
            "sek": str(total),
            "currency": "SEK",
            "rate": "1",
            "observed": "",
            "verified": 0,
            "source": "Revolut X",
            "legacy": None,
            "cancelled": 0,
            "wallet": "Revolut X",
            "tag": "Betalning" if choice == "payment" else "",
            "note": "",
            "charge": None,
        },
        new=True,
    )
    return key


def stage(db, r, f, now):
    """Run inside BEGIN IMMEDIATE for preview and again for the actual confirmation."""
    if r["snapshot"] != f.get("snapshot"):
        raise ValueError(STALE)
    choice = f.get("choice")
    asset = r["asset"]
    target = f.get("event", "")
    key = None
    wallet = ""
    data = edits.states(db, asset)
    revision = edits.revision(db, asset, data)
    result = {
        "changes": [],
        "impact": [],
        "warnings": [],
        "overlaps": [],
        "signature": "",
    }
    if choice == "unlink" and r["saved"]:
        db.execute("DELETE FROM revx_links WHERE uid=?", (r["id"],))
        title = "Ta bort bekräftelsen. Eventuella journalposter finns kvar."
    else:
        if choice not in r["options"]:
            raise ValueError("Välj hur händelsen ska hanteras.")
        if (
            choice in ("own", "unknown", "gift")
            and r["saved"]
            and r["saved"]["choice"] in ("sale", "payment")
        ):
            raise ValueError(
                "Kontrollera försäljningen i journalen och ta bort bekräftelsen först. En ändrad koppling tar inte bort en försäljning från K4."
            )
        title = LABELS[choice]
        if choice == "own":
            wallet = past.clean(f.get("wallet", "").strip())
            title += " · " + wallet
        if choice in ("sale", "payment", "correct", "keep"):
            marks = years.states(db, now.year)
            if choice in ("sale", "payment") and target == "new":
                key = create_sale(db, r, f, now, choice)
            else:
                candidate = next(
                    (
                        i
                        for i in r["candidates"]
                        if str(i["event"]) == target and not i["blocked"]
                    ),
                    None,
                )
                if not candidate:
                    raise ValueError(
                        "Välj en ledig journalpost som stämmer med underlaget."
                    )
                key = candidate["event"]
                if choice == "correct":
                    correct(db, data, r, key, f)
            if choice == "correct" or target == "new":
                result = edits.evaluate(
                    db,
                    asset,
                    data,
                    {"action": "edit", "revision": revision},
                    now,
                    marks,
                )
            title += f" · Journalpost {key}"
        hashed = (
            event_hash(
                dict(db.execute("SELECT * FROM events WHERE id=?", (key,)).fetchone())
            )
            if key
            else ""
        )
        revx_links.check(r["id"], r["fingerprint"], choice, wallet, key, hashed)
        db.execute(
            """INSERT INTO revx_links(uid,fingerprint,choice,wallet,event,event_hash)
        VALUES(?,?,?,?,?,?) ON CONFLICT(uid) DO UPDATE SET fingerprint=excluded.fingerprint,
        choice=excluded.choice,wallet=excluded.wallet,event=excluded.event,event_hash=excluded.event_hash""",
            (r["id"], r["fingerprint"], choice, wallet, key, hashed),
        )
    if choice == "own" and (r["fee"] or (r["debit"] and r["debit"] != r["quantity"])):
        result["fee_check"] = (
            "Jag har kontrollerat att avgiften redan är hanterad. Kopplingen bokför ingen avgift."
        )
    elif (
        choice in ("sale", "payment")
        and target == "new"
        and (
            r["fee_hits"]
            or r["adjustments"]
            or Decimal(result["changes"][0][1]["fee_value"])
            > Decimal(result["changes"][0][1]["sek"]) * Decimal("0.2")
        )
    ):
        result["fee_check"] = (
            "Jag har kontrollerat avgiftens värde och att den inte räknas två gånger."
        )
    elif choice in ("sale", "payment") and target != "new" and not candidate["exact"]:
        result["fee_check"] = (
            "Jag har jämfört datum och avgift mot originalet och bekräftar att det gäller samma försäljning."
        )
    result.update(
        title=title,
        signature=digest(
            [r["id"], r["snapshot"], choice, title, revision, result["signature"]]
        ),
    )
    return result
