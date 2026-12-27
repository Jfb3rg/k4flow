"""Explain what remains to review for one year. Reads saved data only, never posts or fetches.

Every item comes from an existing check. Level warn marks an open question or a missing value,
info a recommended step. Nothing here says that a declaration is correct.
"""

from collections import defaultdict
import re

from . import annual_checks, charges, edits, exchanges, past, review, years

TRADES = annual_checks.TRADES
ENTRY = re.compile(r"(.+) · journalpost (\d+)(?: och (\d+))?")
REVIEW = "Granska posten mot underlaget och markera den som verifierad."


def build(db, year, portfolio, checks, docs, *, history=None):
    entries = {e["id"]: e for data in portfolio.values() for e in data["entries"]}
    # Adjustments cannot be verified. They have their own review under Deklaration.
    normal = {i: e for i, e in entries.items() if e["kind"] != "Justering"}
    items = defaultdict(list)

    def add(event, title, detail, action, href=None, level="warn"):
        entry = entries[event]
        items[event].append(dict(title=title, detail=detail, action=action, level=level, href=href or
            f"/?asset={entry['asset']}&year={year}&post={event}#affar-{event}"))

    fees = defaultdict(list)
    for line in charges.annual(db, portfolio, checks=checks)["lines"]:
        if line.get("event") in normal:
            fees[line["event"]].append(line)

    waiting = links(db, year, normal, checks, add)
    waiting |= values(db, year, portfolio, normal, checks, fees, add)
    for event, lines in fees.items():
        for line in lines:
            fee(year, normal[event], line, add)
    for row in exchanges.review(db, year):
        # Bundled worksheet fees are already covered by the fee lines.
        if row["id"] in normal and row["currency"] != "SEK":
            add(row["id"], "Kontrollera 30-dagarsregeln", row["reason"],
                "Ange växlingsdatum och eventuellt faktiskt belopp under Redigera.",
                editor(row, year))
    originals(db, normal, docs, add)
    for event, entry in normal.items():
        if not checks[event]["verified"] and event not in waiting:
            detail = "Du har inte markerat posten som granskad."
            if entry["kind"] in TRADES and not fees[event]:
                detail += " Ingen avgift är registrerad. Det behöver inte vara fel, jämför med underlaget."
            add(event, "Ej verifierad", detail, REVIEW, level="info")
    for asset in portfolio:
        for event, state in past.reviews(db, asset, year).items():
            if not state["reviewed"] and event in entries:
                add(event, "Justering ej granskad",
                    "Justeringen minskar saldot men visar inte orsaken. Den räknas inte som avgift.",
                    "Granska justeringen under Deklaration.", f"/deklaration?year={year}#fee-review")

    mark = years.states(db, year)[year]
    return dict(
        total=len(normal),
        verified=sum(checks[i]["verified"] for i in normal),
        blockers=blockers(db, year, portfolio, mark, history=history),
        done=mark["done"],
        items={i: sorted(found, key=lambda x: x["level"] != "warn") for i, found in items.items()},
    )


def editor(entry, year, anchor=""):
    return f"/andra?asset={entry['asset']}&year={year}&id={entry['id']}{anchor}"


def blockers(db, year, portfolio, mark, history=None):
    found = [f"{c['asset']} · {c['title']} · {c['detail']}"
             for c in annual_checks.build(db, year, portfolio, history=history) if c["attention"]]
    if mark["date"] and not mark["done"]:
        found.append(f"Årsstatus · Underlaget har ändrats sedan {year} klarmarkerades {mark['date']}. "
                     "Granska året igen.")
    return found


def links(db, year, normal, checks, add):
    """An unresolved link blocks verification, so it replaces the request to verify."""
    found = {i for i in normal if checks[i]["conflict"]}
    for event in found:
        add(event, "Kontrollera kopplingen",
            "Den kopplade händelsen i inkorgen har ändrats eller stämmer inte med posten. "
            "Posten kan inte verifieras förrän kopplingen är kontrollerad.",
            "Granska kopplingen i inkorgen.",
            f"/?asset={normal[event]['asset']}&year={year}&scope=all#watch")
    return found


def values(db, year, portfolio, normal, checks, fees, add):
    """Return events where an item already asks for the same review as Ej verifierad."""
    waiting = set()
    for _, text, code in review.checks(db, year, portfolio, marks=checks):
        match = ENTRY.fullmatch(text) if code is False else None
        if not match:
            continue
        title, *ids = match.groups()
        ids = [int(i) for i in ids if i]
        for event in ids:
            if event not in normal:
                continue
            entry = normal[event]
            if title == "Möjlig dubblett":
                other = next((i for i in ids if i != event), event)
                add(event, title, f"Samma tid, typ, antal och belopp som journalpost {other}. "
                    "Det kan vara två skilda affärer.",
                    "Jämför posterna och sammanför dem bara om det är samma händelse.",
                    editor(entry, year, "#dubletter"))
            elif title == "Inköpsvärde saknas":
                add(event, title, "Omkostnadsbeloppet är 0 kr, vilket kan ge för hög vinst vid försäljning.",
                    "Ange värdet enligt underlaget under Redigera.", editor(entry, year))
            elif title == "Ändrat underlag" and not checks[event]["conflict"]:
                add(event, title, "Posten eller dess underlag har ändrats sedan du verifierade den.",
                    "Granska posten igen och verifiera på nytt.")
                waiting.add(event)
            elif title == "Uppskattat belopp" and not (entry["kind"] == "Egen flytt" and fees[event]):
                # The value of a transfer is its fee, which the fee line explains.
                add(event, title, "Beloppet bygger på ett uppskattat marknadsvärde.",
                    "Jämför med underlaget. Rätta beloppet vid behov och verifiera posten.")
                waiting.add(event)
    for event, entry in normal.items():
        if checks[event]["verified"]:
            continue
        if checks[event]["free"]:
            add(event, "Omkostnadsbelopp saknas", "Mottaget är bokfört med 0 kr och saknar förklaring.",
                "Välj vad insättningen avser och verifiera, eller ange ett belopp under Redigera.")
            waiting.add(event)
        if charges.IMPORTED.search(entry["source"]):
            add(event, "Avgift enligt utdrag",
                "Utdraget anger en avgift men inte om den ingår i bokfört belopp.",
                "Kontrollera att avgiften räknas en gång och verifiera posten.")
            waiting.add(event)
    for event, tag in db.execute("SELECT event,tag FROM event_notes ORDER BY event"):
        if event in normal and tag in edits.REVIEW and not checks[event]["verified"]:
            add(event, f"Märkt {tag}", "Beräkningen kan behöva hanteras på annat sätt än ett vanligt köp eller sälj.",
                "Kontrollera typ och belopp och verifiera posten.")
            waiting.add(event)
    return waiting


def fee(year, entry, line, add):
    label, event = line["label"], entry["id"]
    if line["status"] == charges.CONFIRMED:
        return
    if line["changed"] and line["snapshot"]:
        add(event, "Granska avgiften igen", f"Underlaget för {label.lower()} har ändrats sedan du bekräftade den.",
            "Jämför avgiften med underlaget och bekräfta på nytt.")
    elif label == "Avgift vid sälj":
        add(event, "Samlad avgift", "Avgiften ingår redan i den importerade försäljningen. "
            "Separat värde i kronor saknas.",
            "Kontrollera att avgiften ingår en gång och bekräfta den. Lägg inte till den igen.")
    elif line["status"] == charges.UNKNOWN:
        add(event, "Avgiftens värde saknas", line["reason"],
            "Ange värdet i kronor enligt underlaget under Redigera.", editor(entry, year))
    elif line["status"] == charges.ESTIMATED:
        add(event, "Uppskattad avgift", f"Värdet för {label.lower()} bygger på ett uppskattat marknadspris.",
            "Jämför med underlaget. Rätta värdet vid behov och bekräfta avgiften.")
    elif label in charges.CATEGORIES[1:] and line["currency"] != entry["asset"]:
        add(event, "Kontrollera avgiften", f"{label} i pengar är inte bekräftad.",
            "Kontrollera att avgiften hör direkt till affären och ingår en gång i beloppet. Bekräfta den sedan.")


def originals(db, normal, docs, add):
    linked = {event for (event,) in db.execute(
        "SELECT event FROM inbox WHERE event IS NOT NULL AND NOT stale AND NOT conflict")}
    for event, entry in normal.items():
        if entry["kind"] not in TRADES or docs.get(event):
            continue
        href = f"/arkiv?event={event}"
        if event in linked:
            add(event, "Original saknas", "Posten har en kopplad händelse men inget sparat original.",
                "Koppla gärna ett original som styrker beloppet.", href, "info")
        else:
            add(event, "Underlag saknas", "Köpet eller försäljningen saknar både original och kopplad händelse.",
                "Koppla ett original om du har ett. Annars behöver beloppet styrkas på annat sätt.", href)
