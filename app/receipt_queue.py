"""Central receipt queue. All decisions use current journal data inside the transaction."""
import re
from collections import defaultdict
from decimal import Decimal

from . import archive, inspection, receipt_match, verification
from .imports import digest

AUTO = "Automatiskt kopplat"
SKIP = re.compile(r"^ej(?:[ _.-]|$)", re.IGNORECASE)
KINDS = {"Köp": ("Köp",), "Sälj": ("Sälj",), "Skickat": ("Sälj", "Egen flytt"),
         "Mottaget": ("Köp", "Mottaget", "Egen flytt")}


class Queue:
    def __init__(self, db):
        self.files = inspection.observations(db)
        self.checks = verification.states(db)
        self.entries = {e["id"]: e for e in receipt_match._entries(db)}
        self.links = defaultdict(set)
        self.refs = defaultdict(set)
        self.days = defaultdict(list)
        self.excluded = {k for k, in db.execute("SELECT digest FROM original_links WHERE kind='exclude'")}
        self.marked = {y for y, in db.execute("SELECT year FROM year_marks")}
        for event, keys in archive.linked(db).items():
            for key in keys:
                self.links[key].add(event)
                f = self.files.get(key)
                if f and f["status"] == "Slutförd":
                    for ref in f["refs"]:
                        self.refs[ref].add(event)
        for event, entry in self.entries.items():
            self.days[entry["stamp"][:10]].append(event)
            for txid in entry["txids"]:
                self.refs[digest(txid)].add(event)

    def evaluate(self, key):
        f = self.files[key]
        if self.links[key]:
            return sorted(self.links[key]), "Redan kopplad", False
        if SKIP.match(f["name"]):
            return [], "Märkt EJ · undantagen från automatisk koppling", False
        if key in self.excluded:
            return [], "Tidigare bortkopplad", False
        if not f["analyzed"]:
            return [], "Väntar på läsning", False
        if f.get("unreadable"):
            return [], "Kunde inte läsa texten", False
        if f["status"] in ("Avvisad", "Pågår"):
            return [], f["status"] + " · saknar slutbekräftelse", False
        refs = {event for ref in f["refs"] for event in self.refs[ref]}
        foreign = (Decimal(f["foreign"]), f["currency"]) if f.get("foreign") else None
        day = f["stamp"][:10] or f.get("purchase_day", "")
        units = Decimal(f["units"]) if f["units"] else None
        sek = Decimal(f["sek"]) if f["sek"] else None
        if foreign and f["role"] in ("Bank", "Kortbetalning"):
            # A card debit alone cannot prove which asset or trade was bought.
            matches = [event for event in self.days[day]
                       if self.entries[event]["kind"] == "Köp"
                       and foreign in self.entries[event]["cash"] and (not refs or event in refs)]
            return matches, "Jämför originalbelopp, datum och kortdebitering", False
        hits = []
        for event in self.days[day]:
            e = self.entries[event]
            if e["kind"] not in KINDS.get(f["role"], ()) or e["asset"] != f["asset"]:
                continue
            if units and units not in e["quantities"]:
                continue
            if foreign and foreign not in e["cash"]:
                continue
            if sek and (sek, "SEK") not in e["cash"]:
                continue
            if f["provider"] in ("Ramp", "MoonPay") and e["sellers"] and f["provider"] not in e["sellers"]:
                continue
            if units or sek or foreign or event in refs:
                hits.append(event)
        if refs:
            if len(refs) != 1 or not refs.issubset(hits):
                return [], "Referens och journal behöver jämföras", False
            hits = sorted(refs)
        if not hits:
            return [], "Ingen säker träff", False
        if len(hits) > 1:
            return hits, "Flera möjliga transaktioner", False
        state = self.checks[hits[0]]
        if state["conflict"]:
            return [], "Konflikt i journalen", False
        if state["verified"] or state["year"] in self.marked:
            return hits, "Tidigare granskad · kräver ditt godkännande", False
        if f["status"] != "Slutförd":
            return hits, "Slutstatus saknas", False
        if foreign and f.get("debit") and (Decimal(f["debit"]), "SEK") not in self.entries[hits[0]]["cash"]:
            return hits, "Debiterat SEK behöver jämföras", False
        if refs and units:
            return hits, "Referens, datum och antal stämmer", True
        if units and (sek or foreign) and f["role"] in ("Köp", "Sälj"):
            return hits, "Datum, belopp och antal stämmer", True
        return hits, "Ofullständigt underlag", False


def auto_link(db, key, candidates):
    queue = Queue(db)
    hits, reason, safe = queue.evaluate(key)
    # A second reader sees the full text, including partial IDs and other possible matches.
    if safe and {h["id"] for h in candidates} == set(hits):
        event, = hits
        archive.manage(db, key, dict(action="link", event=event))
        inspection.record(db, AUTO + " · " + reason, event, key)
        return event
    return None


def ramp_delivery(db, key, text, fact, candidates):
    """Corroborate an undated Ramp Updates screen with a linked, dated Summary."""
    from . import documents

    if (len(candidates) != 1 or fact["stamp"] or fact["role"] != "Köp"
            or fact["provider"] not in ("Ramp", "Okänd") or fact["asset"] != "BTC"
            or not fact["units"] or fact.get("foreign") or fact["refs"]
            or fact["status"] not in ("Slutförd", "Okänd")):
        return False
    capture = re.fullmatch(r"Screenshot_(\d{8})_(\d{2})(\d{2})[0-5]\d_Ramp Network\.(?:jpe?g|png)",
                           archive.info(db, key)["name"], re.I)
    if not capture:
        return False
    day, hour, minute = capture.groups()
    stamp = f"{day[:4]}-{day[4:6]}-{day[6:]} {hour}:{minute}"
    body = documents.clean(text).lower()
    if (re.search(r"\b(?:pending|failed|rejected|refunded|declined|cancelled|reverted|processing|not|on hold)\b", body)
            or documents.DATE.search(body) or body.count("transaction completed") != 1
            or body.count("crypto delivered") != 1 or body.count("bought") != 1
            or not re.search(rf"\bcrypto delivered {hour}:{minute}\b", body)
            or "your btc is now available" not in body):
        return False
    totals = re.findall(r"^for (.+)$", body, re.M)
    rates = re.findall(r"^rate 1 ?btc [≈=~] ?(.+)$", body, re.M)
    if len(totals) != 1 or len(rates) != 1:
        return False
    total, rate = (documents.money(x) for x in (totals[0], rates[0]))
    if (not total or not rate or total[1] != "SEK" or rate[1] != "SEK"
            or min(total[0], rate[0]) <= 0 or fact["sek"] and Decimal(fact["sek"]) != total[0]):
        return False
    event = candidates[0]["id"]
    files = inspection.observations(db)
    for other in archive.linked(db).get(event, ()):
        receipt = files[other]
        if (receipt["provider"] == "Ramp" and receipt["role"] == "Köp"
                and receipt["status"] == "Slutförd" and receipt["stamp"] == stamp
                and receipt["asset"] == "BTC" and receipt["units"] == fact["units"]
                and receipt["sek"] and Decimal(receipt["sek"]) == total[0] and receipt["fee_sek"]
                and abs(rate[0]*Decimal(fact["units"]) + Decimal(receipt["fee_sek"]) - total[0]) <= Decimal("0.02")):
            fact.update(provider="Ramp", status="Slutförd", stamp=stamp, sek=receipt["sek"])
            break
    return True  # May need a second pass after the Summary in the same batch.
