"""Compare normalized Revolut transactions with saved data. Read only, hints and never bookings.

"ok" means the comparison gave one clear answer, including that nothing similar is saved.
"warn" means the user has to check something before booking.
"""

import json
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from .ledger import ASSETS, money

TZ = ZoneInfo("Europe/Stockholm")
DAYS = 3  # same tolerance as the other comparisons
CLOSE = Decimal("0.02")  # a quantity this near, with an equal amount, may include or omit a fee
NAMES = {
    "buy": "Köp",
    "sell": "Sälj",
    "send": "Skickat",
    "receive": "Mottaget",
    "reward": "Belöning",
    "stake": "Staking",
    "un_stake": "Avslutad staking",
}
BOOKED_AS = {"buy": ("Köp",), "sell": ("Sälj",), "reward": ("Mottaget", "Köp")}
# Same direction but another kind is worth a warning when the quantity is identical.
ALIKE = {"buy": ("Köp", "Mottaget"), "sell": ("Sälj", "Egen flytt"), "reward": ("Mottaget", "Köp")}
TRADES = ("Köp", "Sälj", "Mottaget")
STOPPED = {"failed": "Misslyckad", "cancelled": "Avbruten", "reverted": "Återförd"}


def annotate(db, records):
    """Set r["match"] and r["level"] on every record. Nothing is written to the database."""
    saved = load(db)
    inbox = {(i["asset"], i["txid"]): i for i in saved if i["place"] == "inbox"}
    by_asset = defaultdict(list)
    for item in saved:
        by_asset[item["asset"]].append(item)
    done = [r for r in records if r["status"] == "completed"]
    ids = Counter(r["id"] for r in records)
    txids = Counter((r["asset"], clean(r["asset"], r["txid"])) for r in done if r["txid"])
    twins = Counter(twin(r) for r in done)

    # Exact matches first, so that a booked purchase is not suggested for another record too.
    exact = {}
    claims = Counter()
    for n, r in enumerate(records):
        if r["status"] == "completed" and r["kind"] in BOOKED_AS and r["asset"] in ASSETS:
            exact[n] = [i for i in by_asset[r["asset"]] if is_exact(r, i)]
            claims.update(i["key"] for i in exact[n])

    for n, r in enumerate(records):
        items = by_asset[r["asset"]]
        if r["asset"] not in ASSETS or r["kind"] not in NAMES:
            text, level = "Okänd valuta eller händelse. Kontrollera i Revolut.", "warn"
        elif r["status"] != "completed":
            text, level = unfinished(r, items, inbox, claims)
        elif r["kind"] in BOOKED_AS:
            text, level = trade(r, items, exact[n], claims)
        elif r["kind"] in ("send", "receive"):
            text, level = transfer(r, items, inbox, claims)
        else:
            text, level = staking(r, items, claims)
        repeated = None
        if ids[r["id"]] > 1:
            repeated = "Samma Revolut-id förekommer flera gånger i hämtningen."
        elif r["status"] == "completed" and r["txid"] and txids[r["asset"], clean(r["asset"], r["txid"])] > 1:
            repeated = "Samma transaktions-ID förekommer flera gånger i hämtningen."
        elif r["status"] == "completed" and twins[twin(r)] > 1:
            repeated = "Flera likadana transaktioner samma minut i hämtningen."
        if repeated:
            text, level = repeated + " " + text, "warn"
        r["match"], r["level"] = text, level


def load(db):
    """Journal entries, unreviewed worksheet rows and inbox rows in one common shape."""
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    events, result = {}, []
    for e in cursor.execute("SELECT * FROM events WHERE NOT cancelled ORDER BY instant,id"):
        if e["asset"] not in ASSETS:
            continue
        legacy = json.loads(e["legacy"]) if e["legacy"] else {}
        item = common(
            e["asset"],
            e["kind"],
            e["stamp"],
            e["atoms"],
            e["fee_atoms"],
            legacy.get("precision"),
            e["original"],
            e["currency"],
        )
        item.update(
            place="journal",
            key=("journal", e["id"]),
            sek=e["sek"],
            name=f"journalpost {e['id']} ({e['kind']}, {e['stamp'][:10]})",
            txids=real(e["asset"], legacy.get("txid")),
        )
        events[e["id"]] = item
        result.append(item)
    for key, payload in cursor.execute("SELECT id,payload FROM incomplete WHERE NOT done ORDER BY rowid"):
        raw = json.loads(payload)
        if raw["asset"] not in ASSETS:
            continue
        stamp = raw.get("month") or local(raw["timestamp"])
        item = common(
            raw["asset"],
            raw["kind"],
            stamp,
            raw.get("atoms"),
            raw.get("fee"),
            raw.get("precision"),
            raw.get("original"),
            raw.get("currency"),
        )
        item.update(
            place="incomplete",
            key=("incomplete", key),
            sek=None,
            name=f"ogranskad Excelrad ({raw['kind']}, {stamp[:10]})",
            txids=real(raw["asset"], raw.get("txid")),
        )
        result.append(item)
    for i in cursor.execute(
        """SELECT i.*,e.source,e.original,e.currency FROM inbox i
            LEFT JOIN evidence e USING(asset,txid) ORDER BY i.timestamp,i.txid"""
    ):
        if i["asset"] not in ASSETS:
            continue
        fee = i["fee"] or 0
        atoms = -i["atoms"] - fee if i["kind"] == "out" else i["atoms"]
        item = common(
            i["asset"],
            {"in": "Köp", "out": "Sälj"}.get(i["kind"], i["kind"]),
            local(i["timestamp"]),
            atoms,
            fee,
            None,
            i["original"],
            i["currency"],
        )
        txid = clean(i["asset"], i["txid"])
        event = events.get(i["event"])
        if event and not i["stale"] and not i["conflict"]:
            event["txids"] |= real(i["asset"], txid)
        source = (i["source"] or "").split(" · ")[0]
        item.update(
            place="inbox",
            key=("inbox", i["asset"], txid),
            sek=None,
            txid=txid,
            direction=i["kind"],
            source=source,
            event=event,
            ignored=i["ignored"],
            unsure=bool(i["stale"] or i["conflict"]),
            name=f"inkorgspost {local(i['timestamp'])}",
            txids=real(i["asset"], txid),
        )
        result.append(item)
    return result


def common(asset, kind, stamp, atoms, fee, precision, original, currency):
    precision = precision or {}
    units = [
        (
            Decimal(precision[name])
            if name in precision
            else None if raw is None else Decimal(raw).scaleb(-ASSETS[asset])
        )
        for name, raw in (("atoms", atoms), ("fee", fee or 0))
    ]
    return dict(
        asset=asset,
        kind=kind,
        stamp=stamp,
        units=units[0],
        fee=units[1],
        original=Decimal(original) if original else None,
        currency=currency or "",
    )


def local(timestamp):
    return datetime.fromtimestamp(timestamp, TZ).strftime("%Y-%m-%d %H:%M")


def clean(asset, txid):
    # Bitcoin IDs are hexadecimal. Solana signatures are case sensitive.
    txid = (txid or "").strip()
    return txid.lower() if asset == "BTC" and not txid.startswith("fil-") else txid


def real(asset, txid):
    txid = clean(asset, txid)
    return {txid} if txid and not txid.startswith("fil-") else set()


def twin(r):
    return r["asset"], r["kind"], r["quantity"], r["stamp"], r["currency"], r["value"]


def same_units(r, item):
    if item["units"] is None:
        return False
    places = Decimal(1).scaleb(-ASSETS[r["asset"]])
    options = {item["units"]}
    if item["kind"] in ("Sälj", "Egen flytt"):
        options.add(item["units"] + item["fee"])
    return r["quantity"].quantize(places) in {u.quantize(places) for u in options}


def close_units(r, item):
    return bool(item["units"]) and abs(item["units"] - r["quantity"]) <= r["quantity"] * CLOSE


def same_value(r, item):
    """True or False, or None when the amounts cannot be compared."""
    if r["value"] is None or not r["currency"]:
        return None
    if item["original"] is not None and item["currency"] == r["currency"]:
        return money(item["original"]) == money(abs(r["value"]))
    if r["currency"] == "SEK" and item["sek"] and Decimal(item["sek"]):
        # Converted by K4Flow. Equal is evidence, different may only be another rate.
        return money(Decimal(item["sek"])) == money(abs(r["value"])) or None
    return None


def when(r, item):
    """ "same" day or month, "near", or None. Worksheet rows may only have a month."""
    day = datetime.fromisoformat(r["stamp"][:10])
    if len(item["stamp"]) == 7:
        if r["stamp"][:7] == item["stamp"]:
            return "same"
        around = {(day + timedelta(days=d)).strftime("%Y-%m") for d in (-1, 1)}
        return "near" if item["stamp"] in around else None
    distance = abs((datetime.fromisoformat(item["stamp"][:10]) - day).days)
    return "same" if not distance else "near" if distance <= DAYS else None


def distinct(r, item):
    """Two different network IDs are two different movements."""
    mine = real(r["asset"], r["txid"])
    return bool(mine and item["txids"] and not mine & item["txids"])


def is_exact(r, item):
    if item["place"] == "inbox" or item["kind"] not in BOOKED_AS[r["kind"]] or distinct(r, item):
        return False
    value = same_value(r, item)
    return (
        when(r, item) == "same"
        and same_units(r, item)
        and (value or (value is None and r["kind"] == "reward"))
    )


def comparable(item):
    """An unpriced deposit is a movement, not proof of a trade. Booked rows are in the journal list."""
    return item["place"] != "inbox" or (
        not item["event"] and (item["original"] is not None or item["source"] == "Revolut")
    )


def trade(r, items, exact, claims):
    if len(exact) > 1:
        return f"Flera lika poster: {names(exact)}. Kontrollera om något är dubbelbokat.", "warn"
    if exact:
        item = exact[0]
        if claims[item["key"]] > 1:
            return (
                f"Flera Revolut-transaktioner passar {item['name']}. " "Kontrollera vilken som är bokförd."
            ), "warn"
        if item["place"] == "incomplete":
            return f"Finns som {item['name']}. Granska den först, bokför inte båda.", "warn"
        text = f"Finns redan: {item['name']}. Bokför inte igen."
        if len(item["stamp"]) == 7:
            text += " Journalen har bara månad."
        return text, "ok"
    found = []
    for item in items:
        if (
            item["kind"] not in ALIKE[r["kind"]]
            or claims[item["key"]]
            or distinct(r, item)
            or not comparable(item)
        ):
            continue
        time, units, value = when(r, item), same_units(r, item), same_value(r, item)
        if not time:
            continue
        if units:
            reason = (
                "annan händelsetyp"
                if item["kind"] not in BOOKED_AS[r["kind"]]
                else (
                    "datumet skiljer"
                    if time == "near"
                    else (
                        "beloppet skiljer"
                        if value is False
                        else "beloppet kan inte jämföras" if value is None else "ännu inte bokförd"
                    )
                )
            )
            found.append((0 if time == "same" else 1, reason, item))
        elif value and time == "same" and (close_units(r, item) or len(item["stamp"]) == 7):
            found.append((2, "samma belopp men antalet skiljer", item))
    if found:
        found.sort(key=lambda f: f[0])
        _, reason, item = found[0]
        more = f" och {len(found) - 1} till" if len(found) > 1 else ""
        return f"Möjlig dubblett av {item['name']}{more}: {reason}. Kontrollera före bokföring.", "warn"
    return "Ingen motsvarighet i journalen.", "ok"


def lookalikes(r, items, claims, kinds=TRADES, skip=None):
    """Journal and worksheet rows with the same quantity that no Revolut trade explains."""
    return [
        i
        for i in items
        if i["place"] != "inbox"
        and i is not skip
        and i["kind"] in kinds
        and not claims[i["key"]]
        and not distinct(r, i)
        and when(r, i)
        and same_units(r, i)
    ]


def transfer(r, items, inbox, claims):
    """A send from Revolut is a deposit in the own wallet, and the other way round."""
    sent = r["kind"] == "send"
    wanted = "in" if sent else "out"
    txid = clean(r["asset"], r["txid"])
    item = inbox.get((r["asset"], txid)) if txid else None
    if item:
        place = item["source"] or "bevakad plånbok"
        event = item["event"]
        if item["unsure"]:
            return (
                "Samma transaktions-ID i inkorgen, men posten har en konflikt eller är inaktuell. Granska den.",
                "warn",
            )
        if item["direction"] != wanted:
            booked = f" och är bokförd som {event['name']}" if event else ""
            return (
                f"Samma transaktions-ID finns i inkorgen{booked}, men inte i motsatt riktning. "
                "Risk för dubbelbokning."
            ), "warn"
        if not same_amount(r, item):
            return (
                f"Samma transaktions-ID hos {place}, men antalet skiljer: "
                f"{show(r['quantity'])} mot {show(item['units'])} {r['asset']}."
            ), "warn"
        if not when(r, item):
            return f"Samma transaktions-ID och antal hos {place}, men datumen skiljer. Kontrollera.", "warn"
        if event and event["kind"] not in ("Egen flytt", "Avgift"):
            return (
                f"Egen flytt {'till' if sent else 'från'} {place}, men bokförd som {event['name']}. "
                "Risk för dubbelbokning."
            ), "warn"
        doubles = lookalikes(r, items, claims, skip=event)
        if doubles:
            return (
                f"Egen flytt {'till' if sent else 'från'} {place}, men {names(doubles)} har samma antal. "
                "Risk för dubbelbokning."
            ), "warn"
        if item["ignored"] == 1:
            return (
                f"Samma transaktions-ID och antal hos {place}, men posten är dold i inkorgen. Kontrollera.",
                "warn",
            )
        text = f"Egen flytt {'till' if sent else 'från'} {place}: samma transaktions-ID och antal."
        if event:
            return text + f" Finns redan som {event['name']}.", "ok"
        if item["ignored"] == 2:
            return text + " Redan markerad som egen flytt.", "ok"
        return text + " Bokför inte som köp eller sälj.", "ok"

    linked = [i for i in items if i["place"] != "inbox" and txid and txid in i["txids"]]
    if linked:
        if len(linked) == 1 and linked[0]["place"] == "journal" and linked[0]["kind"] == "Egen flytt":
            units = linked[0]["units"]
            if units and not same_units(r, linked[0]):
                return f"Samma transaktions-ID som {linked[0]['name']}, men antalet skiljer.", "warn"
            return f"Egen flytt finns redan: {linked[0]['name']}, samma transaktions-ID.", "ok"
        return f"Samma transaktions-ID som {names(linked)}. Risk för dubbelbokning.", "warn"
    near = [
        i
        for i in items
        if i["place"] == "inbox"
        and i["direction"] == wanted
        and not i["unsure"]
        and not distinct(r, i)
        and when(r, i)
        and same_amount(r, i)
    ]
    if near:
        many = "Flera möjliga egna flyttar" if len(near) > 1 else "Möjlig egen flytt"
        event = next((i["event"] for i in near if i["event"]), None)
        booked = f" Redan bokförd: {event['name']}." if event else ""
        return (
            f"{many}: samma antal i {names(near)}, men gemensamt transaktions-ID saknas.{booked} Kontrollera.",
            "warn",
        )
    doubles = lookalikes(r, items, claims, (*TRADES, "Egen flytt"))
    if doubles:
        return (
            f"Samma antal som {names(doubles)}, men inget transaktions-ID bekräftar det. Kontrollera.",
            "warn",
        )
    if sent:
        return (
            "Ingen mottagning hittad i egna plånböcker. Kontrollera om det är en egen flytt eller betalning.",
            "warn",
        )
    return "Ingen avsändande egen plånbok hittad. Kontrollera ursprung och omkostnadsbelopp.", "warn"


def same_amount(r, item):
    """The net quantity that reached the receiver. A fee never makes two amounts equal here."""
    places = Decimal(1).scaleb(-ASSETS[r["asset"]])
    return item["units"] is not None and r["quantity"].quantize(places) == item["units"]


def unfinished(r, items, inbox, claims):
    txid = clean(r["asset"], r["txid"])
    observed = inbox.get((r["asset"], txid)) if txid else None
    linked = [i for i in items if i["place"] == "journal" and txid and txid in i["txids"]]
    linked = linked or [
        i
        for i in lookalikes(r, items, claims, (*TRADES, "Egen flytt"))
        if i["kind"] in ALIKE.get(r["kind"], (*TRADES, "Egen flytt"))
    ]
    pending = r["status"] == "pending"
    text = (
        "Väntar hos Revolut. Bokför inte ännu."
        if pending
        else STOPPED.get(r["status"], "Okänd status") + " hos Revolut. Ska inte bokföras."
    )
    if linked:
        return text + f" Men {names(linked)} liknar den. Kontrollera.", "warn"
    if observed:
        return text + " Men samma transaktions-ID finns i inkorgen. Kontrollera.", "warn"
    return text, "ok" if r["status"] in STOPPED else "warn"


def staking(r, items, claims):
    doubles = lookalikes(r, items, claims)
    if doubles:
        return f"{NAMES[r['kind']]} inom Revolut, men {names(doubles)} har samma antal. Kontrollera.", "warn"
    return f"{NAMES[r['kind']]} inom Revolut. Ingen liknande journalpost.", "ok"


def names(items):
    shown = ", ".join(i["name"] for i in items[:2])
    return shown + (f" och {len(items) - 2} till" if len(items) > 2 else "")


def show(value):
    return "okänt" if value is None else format(value.normalize(), "f").replace(".", ",")


def compare(db, records):
    """Compare both sides of BTC/SOL exchanges, without inferring SEK amounts."""
    regular, exchanges = [], []
    for r in records:
        if r["kind"] in ("buy", "sell") and r["currency"] in ASSETS and r["currency"] != r["asset"]:
            exchanges.append(r)
        else:
            regular.append(r)
    annotate(db, regular)
    if not exchanges:
        return
    saved = load(db)
    linked = set(tuple(pair) for pair in db.execute("SELECT sale,purchase FROM swaps"))
    for r in exchanges:
        sides = [(r["asset"], r["quantity"]), (r["currency"], r["value"])]
        if r["kind"] == "buy":
            sides.reverse()
        r["swap"] = " → ".join(f"{show(q)} {coin}" for coin, q in sides)
        hits = []
        for (coin, q), kind in zip(sides, ("Sälj", "Köp")):
            hits.append(
                [
                    item
                    for item in saved
                    if item["place"] == "journal"
                    and item["asset"] == coin
                    and item["kind"] == kind
                    and when(r, item) == "same"
                    and same_units(dict(r, asset=coin, quantity=q), item)
                ]
            )
        r["level"] = "warn"
        if r["status"] != "completed":
            r["match"] = "Bytet är inte genomfört. Kontrollera status hos Revolut."
        elif len(hits[0]) == len(hits[1]) == 1 and tuple(h[0]["key"][1] for h in hits) in linked:
            r["match"] = (
                "Båda beloppen matchar ett kopplat byte. Kontrollera värdet i kronor före eventuell ändring."
            )
        elif any(hits):
            r["match"] = (
                "Möjlig dubblett. Kontrollera " + names(hits[0] + hits[1]) + " och bytets värde i kronor."
            )
        else:
            r["match"] = "Ingen motsvarighet hittad. Kontrollera båda sidor och bytets värde i kronor."
