"""Rena hjälpfunktioner för att dela en journalpost och känna igen möjliga dubbletter.

Inga databas- eller nätanrop. Indata ändras aldrig. Ogiltiga rader ger ValueError.

split(row, units, original) -> (första, andra)
- row är en fullständig rad från events (dict eller sqlite3.Row) med alla kolumner i COLUMNS.
- Endast 'Köp' eller 'Sälj' som är sparad (heltals-id), inte makulerad, inte från
  Krypto-K4 (legacy tomt), i SEK med kurs 1, utan verifierat belopp, utan nätverksavgift
  (fee_atoms 0 och fee_value 0) och där original är lika med sek med högst två decimaler.
- Raden får inte vara kopplad. Kopplingar finns i inkorgen och kontrolleras av anroparen.
  En eventuell nyckel 'linked' med värde avvisas ändå.
- units och original avser första delen och skrivs som i formuläret (ledger.amount):
  decimalkomma eller decimalpunkt, inga mellanslag, högst tillgångens decimaler för antal
  och högst två decimaler för belopp. Båda delarna måste få positivt antal och positivt belopp.
- Summan av delarnas atoms är exakt radens atoms och summan av deras original och sek är
  exakt radens sek. Andra delen får resten. Ingen proportionalitet mellan antal och belopp krävs.
- Alla övriga fält kopieras oförändrade, även token och source. Första delen behåller id,
  andra delen får id=None. Anroparen ger andra delen ny token (token är UNIQUE) och sköter
  källa, kopplingar, kontantavgifter, sparning och ångra.

duplicate(a, b) -> bool
- True när två giltiga, ej makulerade 'Köp'/'Sälj' har samma tillgång, typ, antal, belopp
  (original), valuta, nätverksavgift (antal och värde), verifieringsstatus och SEK-belopp
  och ligger högst tre dygn (WINDOW) från varandra. Decimaltal jämförs som tal.
- False för samma post (samma id eller token), annan typ, saknat belopp, månadsdatum,
  bråkdelar av minsta enhet från Krypto-K4 (precision) och olika transaktions-ID i legacy.
- Raderna valideras alltid först. En ogiltig rad ger ValueError och räknas aldrig som dubblett.
"""
import json
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

from .ledger import ASSETS, amount, money
from .readers import FIATS

WINDOW = 3 * 86400
TRADES = ("Köp", "Sälj")
COLUMNS = ("id", "token", "asset", "stamp", "kind", "instant", "atoms", "original", "currency",
           "rate", "observed", "sek", "verified", "cancelled", "fee_atoms", "fee_value", "source", "legacy")
STAMP = re.compile(r"\d{4}-\d{2}(-\d{2} \d{2}:\d{2})?")
SEK = re.compile(r"[0-9]{1,12}([.][0-9]{1,2})?")
FLAGS = (0, 1)


def _fail(message):
    raise ValueError(message)


def _whole(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _decimal(value, what):
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        _fail(f"{what} är inget tal.")
    try:
        result = Decimal(value.strip() if isinstance(value, str) else value)
    except InvalidOperation:
        _fail(f"{what} är inget tal.")
    if not result.is_finite() or result < 0:
        _fail(f"{what} är ogiltigt.")
    return result


def _checked(row):
    """Kopia av raden samt tolkade värden. ValueError om raden inte är en giltig events-rad."""
    if not hasattr(row, "keys"):
        _fail("Journalposten saknas.")
    data = {key: row[key] for key in row.keys()}
    missing = [c for c in COLUMNS if c not in data]
    if missing:
        _fail("Journalposten saknar " + ", ".join(missing) + ".")
    if data["id"] is not None and (not _whole(data["id"]) or data["id"] <= 0):
        _fail("Journalpostens id är ogiltigt.")
    if data["asset"] not in ASSETS:
        _fail("Tillgången är ogiltig.")
    if not isinstance(data["kind"], str) or not data["kind"]:
        _fail("Händelsetypen är ogiltig.")
    if not isinstance(data["stamp"], str) or not STAMP.fullmatch(data["stamp"]):
        _fail("Tiden är ogiltig.")
    try:
        moment = datetime.fromisoformat(data["instant"])
    except (TypeError, ValueError):
        _fail("Tidpunkten är ogiltig.")
    if moment.utcoffset() is None:
        _fail("Tidpunkten saknar tidszon.")
    if data["currency"] not in FIATS:
        _fail("Valutan är ogiltig.")
    if data["verified"] not in FLAGS or data["cancelled"] not in FLAGS:
        _fail("Status är ogiltig.")
    legacy = data["legacy"]
    if legacy in (None, ""):
        legacy = {}
    else:
        try:
            legacy = json.loads(legacy) if isinstance(legacy, str) else None
        except ValueError:
            legacy = None
        if not isinstance(legacy, dict):
            _fail("Importuppgifterna är ogiltiga.")
    precision = legacy.get("precision")
    precision = {} if precision is None else precision
    if not isinstance(precision, dict):
        _fail("Importuppgifterna är ogiltiga.")
    for column, key in (("atoms", "atoms"), ("fee_atoms", "fee")):
        value = data[column]
        if value is None and key in precision:
            continue
        if not _whole(value) or value < 0 or (column == "atoms" and not value and data["kind"] in TRADES):
            _fail("Antalet är ogiltigt.")
    txid = legacy.get("txid") or ""
    if not isinstance(txid, str):
        _fail("Transaktions-ID är ogiltigt.")
    original = data["original"]
    return dict(
        row=data,
        timestamp=moment.timestamp(),
        legacy=legacy,
        inexact=bool(precision),
        txid=txid,
        original=None if original in (None, "") else _decimal(original, "Beloppet"),
        sek=_decimal(data["sek"], "SEK-beloppet"),
        fee_value=_decimal("0" if data["fee_value"] is None else data["fee_value"], "Avgiftens värde"),
    )


def split(row, units, original):
    """Två nya rader för första och andra delen. Se modulbeskrivningen för villkoren."""
    checked = _checked(row)
    data = checked["row"]
    if data["id"] is None:
        _fail("Endast sparade journalposter kan delas.")
    if data["cancelled"]:
        _fail("Journalposten är makulerad.")
    if checked["legacy"]:
        _fail("Poster från Krypto-K4 kan inte delas.")
    if data["kind"] not in TRADES:
        _fail("Endast köp och sälj kan delas.")
    if data.get("linked"):
        _fail("Journalposten är kopplad. Ta bort kopplingen först.")
    if data["currency"] != "SEK":
        _fail("Endast poster i SEK kan delas.")
    if data["verified"]:
        _fail("Poster med verifierat SEK-belopp kan inte delas.")
    if data["fee_atoms"] or checked["fee_value"]:
        _fail("Poster med nätverksavgift kan inte delas.")
    if data["rate"] not in (None, "") and _decimal(data["rate"], "Kursen") != 1:
        _fail("Kursen stämmer inte för SEK.")
    total = checked["sek"]
    if (not isinstance(data["sek"], str) or not SEK.fullmatch(data["sek"].strip())
            or checked["original"] != total or not total):
        _fail("Beloppet stämmer inte med SEK-beloppet.")
    if not isinstance(units, str) or not isinstance(original, str):
        _fail("Ange antal och belopp för första delen.")
    places = ASSETS[data["asset"]]
    first_atoms = int(amount(units, places).scaleb(places))
    second_atoms = data["atoms"] - first_atoms
    if second_atoms <= 0:
        _fail("Första delens antal måste vara mindre än hela antalet.")
    first_value = amount(original, 2)
    second_value = total - first_value
    if second_value <= 0:
        _fail("Första delens belopp måste vara mindre än hela beloppet.")
    first = dict(data, atoms=first_atoms, original=str(first_value), sek=str(money(first_value)))
    # Resten räknas från original för att behålla dess skrivsätt, t.ex. 1000 - 400.5 = 599.5.
    second = dict(data, id=None, atoms=second_atoms, original=str(checked["original"] - first_value),
                  sek=str(money(second_value)))
    if (first["atoms"] + second["atoms"] != data["atoms"]
            or Decimal(first["sek"]) + Decimal(second["sek"]) != total
            or Decimal(first["original"]) + Decimal(second["original"]) != total):
        _fail("Delningen bevarar inte summan.")  # Skydd. Ska inte kunna inträffa.
    return first, second


def duplicate(a, b):
    """True om två giltiga köp eller sälj kan vara samma affär. Se modulbeskrivningen."""
    x, y = _checked(a), _checked(b)
    left, right = x["row"], y["row"]
    if left["id"] is not None and left["id"] == right["id"]:
        return False
    if left["token"] and left["token"] == right["token"]:
        return False
    for checked in (x, y):
        row = checked["row"]
        if (row["cancelled"] or row["kind"] not in TRADES or checked["inexact"]
                or len(row["stamp"]) == 7 or checked["original"] is None):
            return False
    if x["txid"] and y["txid"] and x["txid"] != y["txid"]:
        return False
    same = all(left[k] == right[k] for k in ("asset", "kind", "atoms", "fee_atoms", "currency"))
    return (same and bool(left["verified"]) == bool(right["verified"])
            and all(x[k] == y[k] for k in ("original", "sek", "fee_value"))
            and abs(x["timestamp"] - y["timestamp"]) <= WINDOW)
