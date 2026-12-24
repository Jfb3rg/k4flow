"""Explain fees without adding them a second time to confirmed cash amounts."""
from collections import defaultdict
from decimal import Decimal
import re
from .ledger import amount, line_result, money

CATEGORIES = ("Handelsavgift", "Växlingsavgift", "Uttagsavgift", "Nätverksavgift")
IMPORTED = re.compile(r" · Avgift enligt utdrag ([0-9]+(?:,[0-9]+)?) (SEK|EUR|USD)")
HIGH = Decimal("0.2")  # Ask before accepting fees above 20 % of the sale.
NEAR = Decimal("0.05")  # Fees this close in SEK may be the same fee entered twice.
# The templates show the confirmation box when an error ends with this sentence.
CONFIRM = "Rätta uppgiften eller bekräfta avgiften i kryssrutan."


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS cash_charges (
        event INTEGER PRIMARY KEY, category TEXT, amount TEXT, currency TEXT)""")


def sale_amount(form, kind, currency, value, fee_value, fee_atoms):
    """Return the amount before the separate network fee, in the trade currency.

    A missing sale_basis means a form from before 0.22.4, where the amount was always gross.
    """
    basis = form.get("sale_basis")
    if kind != "Sälj" or basis is None:
        return value
    if basis not in ("", "before", "after"):
        raise ValueError("Välj om säljbeloppet är före eller efter nätverksavgiften.")
    if not fee_atoms:
        if basis == "after":
            raise ValueError("Ange nätverksavgiften och dess värde i SEK när säljbeloppet är efter avgiften.")
        return value
    if not basis:
        raise ValueError("Välj om säljbeloppet är före eller efter nätverksavgiften.")
    if basis == "before":
        return value
    if currency != "SEK":
        raise ValueError(
            f"Nätverksavgiftens värde är i kronor men säljbeloppet i {currency}. "
            f"Ange beloppet i {currency} före nätverksavgiften och välj Före."
        )
    if fee_value <= 0:
        raise ValueError("Ange nätverksavgiftens värde i SEK.")
    # Preserve sub-öre fees so subtracting the fee recovers the entered net exactly.
    gross = value + fee_value
    return amount(format(gross if gross != money(gross) else money(gross), "f"), 10)


def check(db, event, form, kind, value):
    """Stop a fee entered twice, and ask before accepting an unusually high one."""
    if kind != "Sälj":
        return
    row = db.execute("SELECT sek,original,fee_atoms,fee_value FROM events WHERE id=?", (event,)).fetchone()
    sek, original, network, fee = (
        (Decimal(row[0]), Decimal(row[1]), row[2] or 0, Decimal(row[3] or 0)) if row else (value, value, 0, Decimal(0))
    )
    doubts = []
    # A fee above the whole price is rejected by the ledger and cannot be confirmed.
    if sek * HIGH < fee <= sek:
        doubts.append("Nätverksavgiftens värde är mer än 20 % av säljbeloppet.")
    raw = form.get("cash_charge", "").strip()
    if raw:
        charge = amount(raw, 2)
        if charge > value * HIGH:
            doubts.append("Avgiften i pengar är mer än 20 % av säljbeloppet.")
        if network:
            charge_sek = charge * sek / original if original else charge
            named = form.get("charge_category") == "Nätverksavgift"
            if named and money(charge_sek) == money(fee):
                raise ValueError(
                    "Samma nätverksavgift är angiven i både pengar och krypto. Ta bort avgiften i pengar."
                )
            if named or abs(charge_sek - fee) <= fee * NEAR:
                doubts.append("Avgiften i pengar kan vara samma avgift som nätverksavgiften i krypto.")
    if doubts and form.get("confirm_charge") != "1":
        raise ValueError(" ".join(doubts + [CONFIRM]))


def save(db, event, form, kind, value, source, *, stored=False):
    """Save a cash fee. Set stored when an unchanged journal entry is written back."""
    if not stored:
        check(db, event, form, kind, value)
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
                included = ("Ingår redan i köpbeloppet och därmed i omkostnadsbeloppet. Dras inte av igen."
                            if kind == "Köp" else
                            "Redan avdragen från säljbeloppet, som därför är lägre. Dras inte av igen.")
                add(category, value, currency, included if charge else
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
                        effect += (" Avgiftsvärdet minskar även försäljningspriset för såld mängd och blir"
                                   " i stället försäljningspris för avgiften. Summan av försäljningspriserna ändras"
                                   " inte. Avgiftens omkostnadsbelopp dras av i resultatet.")
                    if kind == "Egen flytt":
                        effect += " Inget avdrag för själva flytten."
                    add(category, part["units"], coin, effect)
                    lines[-1]["result"] = line_result(part)
            if entry["legacy"] and kind == "Sälj" and entry["fee"] and not Decimal(entry["fee_value"] or 0):
                add("Avgift vid sälj", entry["fee"], coin, "Ingår redan i den importerade försäljningen.")
    return dict(lines=sorted(lines, key=lambda x: x["date"], reverse=True),
                totals=[(k, c, v) for (k,c),v in sorted(amounts.items())])
