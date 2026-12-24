"""Explain fees without adding them a second time to confirmed cash amounts."""
from collections import defaultdict
from decimal import Decimal
import re
from .ledger import amount, line_result

CATEGORIES = ("Handelsavgift", "Växlingsavgift", "Uttagsavgift", "Nätverksavgift")
IMPORTED = re.compile(r" · Avgift enligt utdrag ([0-9]+(?:,[0-9]+)?) (SEK|EUR|USD)")


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS cash_charges (
        event INTEGER PRIMARY KEY, category TEXT, amount TEXT, currency TEXT)""")


def save(db, event, form, kind, value, source):
    raw = form.get("cash_charge", "").strip()
    if not raw:
        return
    category = form.get("charge_category")
    if kind not in ("Köp", "Sälj") or category not in CATEGORIES:
        raise ValueError("Ange en avgift i pengar bara för köp eller sälj.")
    if IMPORTED.search(source):
        raise ValueError("Underlaget anger redan en avgift. Registrera inte samma avgift igen.")
    charge = amount(raw, 2)
    if kind == "Köp" and charge > value:
        raise ValueError("Avgiften överstiger det totala köpbeloppet.")
    db.execute("INSERT INTO cash_charges VALUES(?,?,?,?)", (event, category, str(charge), form["currency"]))


def annual(db, portfolio):
    amounts = defaultdict(Decimal)
    lines = []
    saved = {r["event"]: r for r in db.execute("SELECT * FROM cash_charges")}
    for coin, data in portfolio.items():
        for entry in data["entries"]:
            def add(category, units, currency, effect):
                amounts[category, currency] += units
                lines.append(dict(date=entry["stamp"], asset=coin, label=category, amount=units,
                                  currency=currency, effect=effect))
            kind = entry["kind"]
            charge = saved.get(entry["id"])
            match = IMPORTED.search(entry["source"])
            if charge or match:
                value = Decimal(charge["amount"] if charge else match[1].replace(",", "."))
                currency = charge["currency"] if charge else match[2]
                category = charge["category"] if charge else "Enligt utdrag"
                if category in ("Handelsavgift", "Enligt utdrag") and kind in ("Köp", "Sälj"):
                    category = "Köpavgift" if kind == "Köp" else "Säljavgift"
                add(category, value, currency, "Redan med i angivet belopp" if charge else
                    "Enligt utdraget. Kontrollera om avgiften ingår i bokfört belopp.")
            if kind == "Justering":
                lines.append(dict(date=entry["stamp"], asset=coin, label="Historisk justering",
                                  amount=entry["units"], currency=coin,
                                  effect="Minskar saldo. Inte med i avgiftssumman. Kontrollera överlapp."))
                continue
            for part in entry["parts"]:
                if part["label"] == "Avgift":
                    category = "Flyttavgift" if kind == "Egen flytt" else "Nätverksavgift"
                    effect = "Minskar saldo. Resultat för avgiften ingår i K4."
                    if kind == "Sälj":
                        effect += " Avgiftsvärdet minskar även försäljningspriset."
                    if kind == "Egen flytt":
                        effect += " Inget avdrag för själva flytten."
                    add(category, part["units"], coin, effect)
                    lines[-1]["result"] = line_result(part)
            if entry["legacy"] and kind == "Sälj" and entry["fee"]:
                add("Avgift vid sälj", entry["fee"], coin, "Ingår redan i den importerade försäljningen.")
    return dict(lines=sorted(lines, key=lambda x: x["date"], reverse=True),
                totals=[(k, c, v) for (k,c),v in sorted(amounts.items())])
