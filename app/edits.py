"""Reversible journal changes. Preview and commit use the same SQLite transaction."""

import json
import secrets
from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from . import verification, exchanges, archive, charges, overlap, portions, years
from .imports import digest
from .ledger import ASSETS, amount, money, report, k4_view
from .rates import quote

TZ = ZoneInfo("Europe/Stockholm")
KINDS = ("Köp", "Sälj", "Startsaldo", "Egen flytt", "Avgift")
TAGS = ("", "Betalning", "Gåva mottagen", "Gåva skickad", "Historisk rättelse", "Okänd")
REVIEW = ("Gåva mottagen", "Gåva skickad", "Okänd")
ACTIONS = {
    "edit": "Rättelse",
    "split": "Dela upp",
    "merge": "Sammanför dubbletter",
    "cancel": "Ta bort ur beräkningen",
    "batch": "Ändra flera",
    "undo": "Ångra ändring",
    "link": "Koppla underlag",
    "unlink": "Koppla loss underlag",
    "restore": "Återställ post",
}
FIELDS = (
    "stamp",
    "kind",
    "instant",
    "atoms",
    "original",
    "currency",
    "rate",
    "observed",
    "sek",
    "verified",
    "fee_atoms",
    "fee_value",
    "source",
    "legacy",
    "cancelled",
)
STALE = "Underlaget har ändrats. Öppna posten igen och granska de senaste uppgifterna."


def schema(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS event_notes (
        event INTEGER PRIMARY KEY, wallet TEXT, tag TEXT, note TEXT)"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS revisions (
        id INTEGER PRIMARY KEY, asset TEXT, stamp TEXT, action TEXT, payload TEXT)"""
    )


def text(value, limit):
    value = value.strip()
    if len(value) > limit or not value.isprintable() and value:
        raise ValueError(f"Använd högst {limit} synliga tecken.")
    return value


def states(db, asset):
    result = {}
    for r in db.execute("SELECT * FROM events WHERE asset=? ORDER BY instant,id", (asset,)):
        item = dict(r)
        item["token"] = None
        item.update(wallet="", tag="", note="", charge=None, link=None)
        result[r["id"]] = item
    for r in db.execute("SELECT * FROM event_notes"):
        if r["event"] in result:
            result[r["event"]].update(wallet=r["wallet"], tag=r["tag"], note=r["note"])
    for r in db.execute("SELECT * FROM cash_charges"):
        if r["event"] in result:
            result[r["event"]]["charge"] = dict(r)
    for event, settlement in db.execute("SELECT event,settlement FROM fx_checks"):
        if event in result:
            result[event]["fx"] = settlement
    for r in links(db, asset):
        if r["event"] in result:
            result[r["event"]]["link"] = dict(r)
    return result


def links(db, asset):
    return db.execute(
        """SELECT i.*, e.original, e.currency, e.source, e.timestamp AS trade_time
        FROM inbox i LEFT JOIN evidence e USING(asset,txid) WHERE i.asset=? ORDER BY i.txid""",
        (asset,),
    )


def revision(db, asset, data):
    return digest(
        [
            list(data.values()),
            [tuple(r) for r in links(db, asset)],
            db.execute("SELECT max(id) FROM revisions WHERE asset=?", (asset,)).fetchone()[0],
        ]
    )


def save_log(db, asset, action, before, after):
    changes = [[before.get(k), r] for k, r in after.items() if before.get(k) != r]
    if changes:
        db.execute(
            "INSERT INTO revisions(asset,stamp,action,payload) VALUES(?,?,?,?)",
            (
                asset,
                datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),
                action,
                json.dumps(changes, ensure_ascii=False),
            ),
        )
    return changes


def logbook(db, asset):
    return [
        dict(r, changes=json.loads(r["payload"]))
        for r in db.execute("SELECT * FROM revisions WHERE asset=? ORDER BY id DESC", (asset,))
    ]


def units(r, field="atoms"):
    precision = json.loads(r["legacy"]).get("precision", {}) if r["legacy"] else {}
    key = "atoms" if field == "atoms" else "fee"
    if key in precision:
        return Decimal(precision[key])
    return Decimal(r[field] or 0).scaleb(-ASSETS[r["asset"]])


def defaults(r):
    return dict(
        stamp=r["stamp"].replace(" ", "T") if len(r["stamp"]) > 7 else "",
        kind=r["kind"],
        units=format(units(r), "f"),
        currency=r["currency"],
        original=r["original"],
        fx_date="" if r.get("fx")=="later" else r.get("fx",""),
        fx_later="yes" if r.get("fx")=="later" else "",
        verified=r["sek"] if r["verified"] and r["currency"] != "SEK" else "",
        fee=format(units(r, "fee_atoms"), "f") if units(r, "fee_atoms") else "",
        fee_value=r["fee_value"] if Decimal(r["fee_value"] or 0) else "",
        wallet=r["wallet"],
        tag=r["tag"],
        note=r["note"],
        cash_charge=r["charge"]["amount"] if r["charge"] else "",
        charge_category=r["charge"]["category"] if r["charge"] else charges.CATEGORIES[0],
    )


def update_values(r, form, now, rates):
    initial = defaults(r)
    f = {**initial, **form}
    if f["currency"]=="SEK" or f["kind"]!="Sälj":
        f.update(fx_date=form.get("fx_date",""),fx_later=form.get("fx_later",""))
    if "fx_date" in form and "fx_later" not in form:
        f["fx_later"]=""
    if f.get("sale_basis") != "after" and all(
        f[k] == initial[k]
        for k in ("kind", "currency", "stamp", "units", "fee", "fee_value", "original", "verified", "fx_date", "fx_later")
    ):
        return
    kind, currency = f["kind"], f["currency"]
    if kind not in KINDS and not (kind == r["kind"] and (kind == "Mottaget" or (r["legacy"] and kind=="Justering"))):
        raise ValueError("Välj en transaktionstyp.")
    if currency in ("NOK", "DKK") and kind != "Köp":
        raise ValueError("NOK och DKK stöds för köp.")
    if currency not in ("SEK", "EUR", "USD", "NOK", "DKK") or (currency != "SEK" and kind not in ("Köp", "Sälj")):
        raise ValueError("Välj SEK för den här typen.")
    raw = f["stamp"]
    if raw != initial["stamp"]:
        try:
            local = datetime.strptime(raw, "%Y-%m-%dT%H:%M").replace(tzinfo=TZ)
        except ValueError:
            raise ValueError("Ange datum och klockslag.") from None
        if local.year < 2009 or local > now or local.utcoffset() != local.replace(fold=1).utcoffset():
            raise ValueError("Kontrollera datum och tid, även vid sommartidsbyte.")
        r.update(stamp=local.strftime("%Y-%m-%d %H:%M"), instant=local.astimezone(timezone.utc).isoformat())
    if (
        r["legacy"]
        and currency == "SEK"
        and all(
            f[k] == initial[k]
            for k in ("kind", "currency", "units", "fee", "fee_value", "original", "verified", "fx_date", "fx_later")
        )
    ):
        # Keep imported sub-öre values and original source precision for time-only repairs.
        return
    digits = ASSETS[r["asset"]]
    legacy = json.loads(r["legacy"]) if r["legacy"] else {}
    if legacy.get("precision") and (
        kind != r["kind"] or f["units"] != initial["units"] or f["fee"] != initial["fee"]
    ):
        raise ValueError(
            "Den importerade mängden har extra decimaler. Behåll typen och mängderna för att bevara precisionen."
        )
    if not legacy.get("precision"):
        qty = f["units"].strip()
        allow_zero = kind in ("Avgift", "Egen flytt")
        r["atoms"] = (
            0
            if allow_zero and qty in ("", "0", "0.0", "0.00000000", "0.000000000")
            else int(amount(qty, digits).scaleb(digits))
        )
        r["fee_atoms"] = int(amount(f["fee"], digits).scaleb(digits)) if f["fee"].strip() else 0
        if r["atoms"] + r["fee_atoms"] > 2**63 - 1:
            raise ValueError("För stort antal.")
    fee = units(r, "fee_atoms")
    if fee and kind not in ("Sälj", "Avgift", "Egen flytt"):
        raise ValueError("Kontrollera nätverksavgiften för den valda typen.")
    if kind == "Avgift" and not legacy and (not fee or r["atoms"]):
        raise ValueError("Ange avgiften i avgiftsfältet och sätt antal till 0.")
    if kind == "Egen flytt" and not (fee or units(r)):
        raise ValueError("Ange flyttat antal eller nätverksavgift.")
    if legacy and kind == "Avgift" and not (units(r) or fee):
        raise ValueError("Avgiften måste vara större än noll.")
    split = legacy and kind=="Sälj" and fee and f["fee_value"].strip()
    if split and f.get("legacy_split")!="yes" and any(f[k]!=initial[k] for k in ("fee","units","fee_value","original","currency")):
        raise ValueError("Bekräfta först att avgiftsvärdet och säljbeloppet före avgift stämmer med originalet.")
    if legacy and initial["fee_value"] and not split and f.get("legacy_bundle")!="yes":
        raise ValueError("Bekräfta återgång till den samlade Excel-avgiften.")
    bundled = legacy and kind in ("Sälj", "Avgift") and not split
    if bundled and f["fee_value"].strip():
        raise ValueError(
            "Excel-postens avgift ingår i den samlade avyttringen. Ange inget separat avgiftsvärde."
        )
    if not fee and f["fee_value"].strip():
        raise ValueError("Ta bort avgiftsvärdet när nätverksavgift saknas.")
    fee_value = amount(f["fee_value"], 10) if fee and not bundled else Decimal(0)
    if kind == "Egen flytt" or (kind == "Avgift" and not legacy):
        value = fee_value
    elif kind in ("Justering", "Mottaget") and verification.zero(f["original"]):
        value = Decimal(0)
    elif (
        (legacy or kind == r["kind"] == "Sälj")
        and r["currency"] == currency == "SEK"
        and f["original"] == r["original"]
        and Decimal(r["original"]) > 0
    ):
        value = Decimal(r["original"])
    else:
        value = amount(f["original"], 2)
    if not legacy:
        value = charges.sale_amount(f, kind, currency, value, fee_value, r["fee_atoms"])
    if kind == "Justering" and value:
        raise ValueError("En historisk justering har inget köpbelopp.")
    verified = f["verified"].strip()
    fx = exchanges.settlement(f, kind, currency, r["stamp"], verified, now.date())
    if fx:
        r["fx"] = fx
    else:
        r.pop("fx",None)
    if verified and currency == "SEK":
        raise ValueError("Töm faktiskt SEK när beloppet redan anges i kronor.")
    if verified:
        sek, rate, observed = amount(verified, 2), None, fx if fx and fx!="later" else None
    elif currency == "SEK":
        sek = value if legacy or kind=="Sälj" else money(value)
        rate, observed = "1", "" if legacy else r["stamp"][:10]
    else:
        if len(r["stamp"]) == 7:
            raise ValueError("Ange en dag för att hämta valutakursen.")
        day = datetime.fromisoformat(r["stamp"]).date()
        if (
            r["currency"] == currency
            and r["rate"]
            and r["observed"]
            and raw[:10] == initial["stamp"][:10]
            and not r["verified"]
        ):
            rate, observed = r["rate"], r["observed"]
        else:
            key = currency + day.isoformat()
            if key not in rates:
                value_rate, date_rate = quote(currency, day)
                rates[key] = [str(value_rate), date_rate.isoformat()]
            rate, observed = rates[key]
        sek = money(value * Decimal(rate))
    if r["charge"] and currency != r["currency"] and f["cash_charge"].strip():
        raise ValueError("Ta först bort avgiften i den gamla valutan.")
    if charges.IMPORTED.search(r["source"]) and (currency != r["currency"] or kind != r["kind"]):
        raise ValueError("Utdragets avgift är knuten till affärstyp och valuta.")
    r.update(
        kind=kind,
        original=str(value),
        currency=currency,
        verified=int(
            bool(verified)
            or (
                currency == r["currency"] == "SEK"
                and r["verified"]
                and kind == r["kind"]
                and value == Decimal(r["original"])
            )
        ),
        rate=rate,
        observed=observed,
        sek=str(sek),
        fee_value=str(fee_value),
    )
    if legacy and kind == "Egen flytt" and fee:
        raise ValueError("En Excel-post med samlad avgift kan inte bli en flytt med separat avgift.")


def annotate(r, f):
    r["wallet"] = text(f.get("wallet", r["wallet"]), 40)
    r["note"] = text(f.get("note", r["note"]), 200)
    r["tag"] = f.get("tag", r["tag"])
    if r["tag"] not in TAGS or (r["tag"] == "Betalning" and r["kind"] != "Sälj"):
        raise ValueError("Betalning behöver typen Sälj. Kontrollera märkningen.")


def write(db, r, new=False):
    data = {k: r[k] for k in FIELDS}
    data.update(id=r["id"], asset=r["asset"])
    if new:
        data["token"] = secrets.token_hex(24)
        db.execute("INSERT INTO events(" + ",".join(data) + ") VALUES(:" + ",:".join(data) + ")", data)
    else:
        sql = ",".join(k + "=:" + k for k in FIELDS)
        if db.execute("UPDATE events SET " + sql + " WHERE id=:id AND asset=:asset", data).rowcount != 1:
            raise ValueError(STALE)
    exchanges.set_fx(db,r["id"],r.get("fx"))
    db.execute("DELETE FROM event_notes WHERE event=?", (r["id"],))
    if r["wallet"] or r["tag"] or r["note"]:
        db.execute("INSERT INTO event_notes VALUES(:id,:wallet,:tag,:note)", r)
    db.execute("DELETE FROM cash_charges WHERE event=?", (r["id"],))
    if r["charge"]:
        charges.save(
            db,
            r["id"],
            dict(
                cash_charge=r["charge"]["amount"],
                currency=r["currency"],
                charge_category=r["charge"]["category"],
            ),
            r["kind"],
            Decimal(r["original"]),
            r["source"], stored=True,
        )


def detach(db, row):
    db.execute("UPDATE inbox SET event=NULL,conflict=0 WHERE asset=? AND event=?", (row["asset"], row["id"]))


def cancel(db, row):
    detach(db, row)
    db.execute("UPDATE events SET cancelled=1 WHERE asset=? AND id=?", (row["asset"], row["id"]))


def stable_link(link):
    # Source descriptions and sync timestamps can change independently of the trade.
    if link:
        return {
            k: link.get(k)
            for k in (
                "asset",
                "txid",
                "event",
                "conflict",
                "stale",
                "ignored",
                "kind",
                "atoms",
                "fee",
                "original",
                "currency",
            )
        }


def undo(db, asset, data, revision_id):
    log = db.execute("SELECT payload FROM revisions WHERE id=? AND asset=?", (revision_id, asset)).fetchone()
    if not log:
        raise ValueError(STALE)
    changes = json.loads(log[0])
    for old, current in changes:
        actual = data.get(current["id"])
        if not actual or current["asset"] != asset or dict(current, link=None) != dict(actual, link=None):
            raise ValueError("En berörd post har ändrats. Ångra den nyare ändringen först.")
        if stable_link(current["link"]) != stable_link(actual["link"]):
            raise ValueError("Underlaget har ändrats. Kontrollera kopplingen i inkorgen.")
        if old and (old["id"] != current["id"] or old["asset"] != asset):
            raise ValueError(STALE)
        if current["link"] != (old or {}).get("link"):
            detach(db, current)
    available = {r["txid"]: dict(r) for r in links(db, asset)}
    for old, current in changes:
        if not old:
            cancel(db, current)
            continue
        write(db, old)
        link = old["link"]
        if link and current["link"] != link:
            if stable_link(available.get(link["txid"])) != stable_link(dict(link, event=None, conflict=0)):
                raise ValueError("Underlaget har ändrats eller används redan. Inget återställdes.")
            db.execute(
                "UPDATE inbox SET event=?,conflict=? WHERE asset=? AND txid=?",
                (old["id"], link["conflict"], asset, link["txid"]),
            )


def change(db, asset, data, f, now, candidate_fn, rates):
    op = f.get("action")
    if op not in ACTIONS:
        raise ValueError("Välj åtgärd.")
    if op == "undo":
        undo(db, asset, data, f.get("version"))
        return
    ids = f.getlist("entry")
    if (
        not ids
        or len(ids) > 200
        or len(set(ids)) != len(ids)
        or (op not in ("batch", "cancel") and len(ids) != 1)
    ):
        raise ValueError("Välj en eller flera poster, högst 200 åt gången.")
    for key in ids:
        if not key.isdecimal() or len(key) > 19:
            raise ValueError(STALE)
        r = dict(data[int(key)])
        if bool(r["cancelled"]) != (op == "restore"):
            raise ValueError(STALE)
        if op == "edit":
            update_values(r, f.to_dict(), now, rates)
            annotate(r, f)
            if (
                r["fee_atoms"]
                and not r["legacy"]
                and any(r[k] != data[r["id"]][k] for k in ("instant", "kind", "atoms", "fee_atoms"))
            ):
                clash = db.execute(
                    """SELECT 1 FROM events WHERE asset=? AND id!=? AND NOT cancelled
                    AND ((kind='Justering' AND substr(stamp,1,4)=?)
                    OR (fee_atoms=? AND kind=? AND atoms=? AND abs(unixepoch(instant)-unixepoch(?))<60))""",
                    (asset, r["id"], r["stamp"][:4], r["fee_atoms"], r["kind"], r["atoms"], r["instant"]),
                ).fetchone()
                if clash and f.get("distinct_fee") != "1":
                    raise ValueError(
                        "Kontrollera att avgiften inte redan ingår i årets justering eller en tidigare avgift. Bekräfta i kryssrutan."
                    )
            if "cash_charge" in f:
                r["charge"] = (
                    dict(category=f.get("charge_category"), amount=f["cash_charge"].strip())
                    if f["cash_charge"].strip()
                    else None
                )
            if r["link"] and any(r[k] != data[r["id"]][k] for k in ("instant", "kind", "atoms", "fee_atoms")):
                if f.get("release") != "yes":
                    raise ValueError(
                        "Ändrad tid, typ eller mängd kräver att du kopplar loss underlaget. Kryssa i rutan för att fortsätta."
                    )
                detach(db, r)
            write(db, r)
            previous=data[r["id"]]
            charge_changed=any((r["charge"] or {}).get(k)!=(previous["charge"] or {}).get(k)
                               for k in ("category","amount"))
            if charge_changed or any(r[k] != previous[k] for k in ("kind","fee_value","fee_atoms","sek","original","currency")):
                check_form = dict(f.to_dict(), cash_charge=r["charge"]["amount"] if r["charge"] else "",
                                  charge_category=r["charge"]["category"] if r["charge"] else "")
                charges.check(db, r["id"], check_form, r["kind"], Decimal(r["original"]))
        elif op == "batch":
            annotate(r, {"wallet": f["wallet"]})
            write(db, r)
        elif op == "cancel":
            cancel(db, r)
        elif op == "restore":
            if any(row["id"] == r["id"] for log in logbook(db, asset) for _, row in log["changes"]):
                raise ValueError(
                    "Ångra borttagningen i ändringshistoriken så att även kopplingen kontrolleras."
                )
            db.execute("UPDATE events SET cancelled=0 WHERE id=?", (r["id"],))
        elif op == "split":
            if r["charge"] or r["link"] or charges.IMPORTED.search(r["source"]):
                raise ValueError("Dela endast en affär utan koppling och separat avgift.")
            a, b = portions.split(r, f["part_units"], f["part_value"])
            b["id"] = db.execute("SELECT max(id)+1 FROM events").fetchone()[0]
            if db.execute(
                """SELECT 1 FROM events WHERE asset=? AND instant=? AND id>?""",
                (asset, r["instant"], r["id"]),
            ).fetchone():
                raise ValueError("En annan affär har samma tid. Kontrollera ordningen innan du delar.")
            write(db, a)
            write(db, b, True)
            for original in archive.linked(db).get(r["id"], ()):
                archive.link(db,original,"event",b["id"])
        elif op == "merge":
            if not f["duplicate"].isdecimal() or len(f["duplicate"]) > 19:
                raise ValueError(STALE)
            other = data[int(f["duplicate"])]
            if (
                r["id"] == other["id"]
                or other["cancelled"]
                or not portions.duplicate(r, other)
                or other["link"]
                or other["charge"]
                or charges.IMPORTED.search(other["source"])
                or other["legacy"]
                and json.loads(other["legacy"]).get("txid")
            ):
                raise ValueError(
                    "Behåll posten med underlag eller avgift. Kontrollera att båda affärerna stämmer överens."
                )
            files = archive.linked(db)
            if files.get(other["id"],set()) - files.get(r["id"],set()):
                raise ValueError("Dubbletten har egna original. Koppla dem även till posten du behåller i Dokumentarkiv.")
            cancel(db, other)
        elif op == "unlink":
            if not r["link"] or r["link"]["conflict"] or r["link"]["stale"]:
                raise ValueError("Kontrollera kopplingen i inkorgen.")
            detach(db, r)
        elif op == "link":
            item = db.execute(
                """SELECT * FROM inbox WHERE txid=? AND asset=? AND event IS NULL
                                 AND NOT ignored AND NOT stale AND NOT conflict""",
                (f["txid"], asset),
            ).fetchone()
            if not item or not any(c["id"] == r["id"] for c in candidate_fn(db, asset, item)):
                raise ValueError(STALE)
            db.execute("UPDATE inbox SET event=? WHERE asset=? AND txid=?", (r["id"], asset, f["txid"]))


def preview(db, asset, data, f, now, candidate_fn, rates):
    if f.get("revision") != revision(db, asset, data):
        raise ValueError(STALE)
    marks = years.states(db, now.year)
    change(db, asset, data, f, now, candidate_fn, rates)
    return evaluate(db, asset, data, f, now, marks)


def evaluate(db, asset, data, f, now, marks):
    """Validate a staged journal edit, record the undo data and compare all affected years."""
    exchanges.validate(db)
    updated = states(db, asset)
    changes = save_log(db, asset, f["action"], data, updated)
    if not changes:
        raise ValueError("Inga värden ändrades.")
    first = min(int(r["stamp"][:4]) for pair in changes for r in pair if r)
    new_marks = years.states(db, now.year)
    for year, mark in marks.items():
        if mark["filed"] and year < first and mark["fingerprint"] != new_marks[year]["fingerprint"]:
            first=year
            break
        if mark["done"] and year < first:
            # Linking across New Year can reopen an earlier year.
            if not new_marks[year]["done"]:
                first = year
                break
    impact = []
    before = [r for r in data.values() if not r["cancelled"]]
    after = [r for r in updated.values() if not r["cancelled"]]
    warnings = set()
    overlaps = []
    for old,new in changes:
        if new["cancelled"] or (old and all(old[k]==new[k] for k in ("cancelled","kind","instant","atoms","fee_atoms","stamp"))):
            continue
        link=new["link"] or {}
        source=json.loads(new["legacy"]) if new["legacy"] else {}
        ref=source.get("txid")
        precision=source.get("precision",{})
        quantity=overlap.comparison_units(asset,new["atoms"],precision,"atoms")
        fee=overlap.comparison_units(asset,new["fee_atoms"],precision,"fee")
        if new["kind"]=="Avgift":
            quantity,fee=0,fee or quantity
        if new["kind"]=="Egen flytt" and link:
            quantity=abs(link["atoms"]+link["fee"])
        hits=overlap.movement(db,asset,new["kind"],quantity,fee,
            int(datetime.fromisoformat(new["instant"]).timestamp()),ref or link.get("txid"),
            network_time=link.get("timestamp"),exclude=new["id"],
            month=new["stamp"] if len(new["stamp"])==7 else None)
        for hit in hits:
            overlaps.append((new["id"],hit))
            warnings.add(f'Möjlig överlappning för journalpost {new["id"]}. {hit[0]} · {hit[1]} · {hit[2]} · {asset}. Kontrollera att samma uttag inte räknas två gånger.')

    for old, new in changes:
        if not old or new["cancelled"]:
            continue
        moved = new["instant"] != old["instant"]
        restored = old["cancelled"]
        if not (moved or restored or old["kind"] != new["kind"]):
            continue
        for other in after:
            if other["id"] == new["id"]:
                continue
            if other["instant"] == new["instant"] and other["kind"] != new["kind"] and len(new["stamp"]) > 7:
                if moved and f["action"] == "edit":
                    raise ValueError(
                        "En annan typ av affär har samma klockslag. Kontrollera tiden och ordningen."
                    )
                warnings.add(
                    "Flera typer av affärer har samma tid. Kontrollera ordningen i journalen innan du bekräftar."
                )
            if (
                restored
                and new["kind"] == other["kind"]
                and new["atoms"] == other["atoms"]
                and abs(
                    (
                        datetime.fromisoformat(new["instant"]) - datetime.fromisoformat(other["instant"])
                    ).total_seconds()
                )
                <= 259200
            ):
                warnings.add(
                    "Möjlig dubblett vid återställning. Kontrollera att affären inte redan har bokförts."
                )
    for year in range(first, now.year + 1):
        a, b = k4_view(report(before, year)), k4_view(report(after, year))
        impact.append(
            dict(year=year, before=a, after=b,
                 filed=marks[year]["filed"] if marks[year]["fingerprint"]!=new_marks[year]["fingerprint"] else None,
                 reopens=marks[year]["done"] and not new_marks[year]["done"])
        )
    if impact[-1]["after"]["qty"].scaleb(ASSETS[asset]) % 1:
        raise ValueError("Kontrollera decimalerna i den importerade historiken.")
    signature = digest(
        [asset, f["revision"], f["action"], changes, overlaps, [(y["year"], y["reopens"],y["filed"],marks[y["year"]]["revision"]) for y in impact]]
    )
    return dict(changes=changes, impact=impact, signature=signature, overlaps=overlaps, warnings=sorted(warnings))
