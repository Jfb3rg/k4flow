"""Settlement evidence and explicit, two-sided BTC/SOL exchanges."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo
from .ledger import ASSETS, amount, report
from .imports import digest
from . import overlap

TZ = ZoneInfo("Europe/Stockholm")
STALE = "Journalen har ändrats. Ladda om sidan och kontrollera båda affärerna."


def schema(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS swaps (sale INTEGER PRIMARY KEY, purchase INTEGER UNIQUE NOT NULL)"
    )
    db.execute("CREATE TABLE IF NOT EXISTS fx_checks (event INTEGER PRIMARY KEY, settlement TEXT NOT NULL)")


def settlement(form, kind, currency, stamp, verified, today):
    raw = form.get("fx_date", "").strip()
    if not raw and not form.get("fx_later"):
        return ""
    if kind != "Sälj" or currency not in ("EUR", "USD") or len(stamp) < 10:
        raise ValueError("Växlingsdatum gäller bara försäljning i EUR eller USD med känd dag.")
    sold = date.fromisoformat(stamp[:10])
    deadline = sold + timedelta(days=30)
    if form.get("fx_later"):
        if verified:
            raise ValueError("Töm faktiskt SEK om beloppet inte har växlats inom 30 dagar.")
        if raw or today <= deadline:
            raise ValueError(f"Töm växlingsdatumet och vänta tills tidsfristen gått ut den {deadline}.")
        return "later"
    try:
        converted = date.fromisoformat(raw)
    except ValueError:
        raise ValueError("Ange växlingsdatum som ÅÅÅÅ-MM-DD.") from None
    if raw != converted.isoformat() or not sold <= converted <= today:
        raise ValueError("Växlingsdatum ska ligga mellan försäljningsdagen och idag.")
    if converted <= deadline:
        if not verified:
            raise ValueError(
                "Växling inom 30 dagar. Ange faktiskt SEK för hela försäljningen enligt växlingen."
            )
    elif verified:
        raise ValueError(
            "Mer än 30 dagar. Töm faktiskt SEK för att använda säljdagens kurs. Kontrollera valutavinsten separat."
        )
    return converted.isoformat()


def set_fx(db, event, value):
    db.execute("DELETE FROM fx_checks WHERE event=?", (event,))
    if value:
        db.execute("INSERT INTO fx_checks VALUES(?,?)", (event, value))


def fx_label(value):
    if value == "later":
        return "Ingen full växling inom 30 dagar"
    return "Växlat till SEK " + value if value else ""


def validate(db, *, fx=True):
    for pair in db.execute(
        """SELECT a.sek,b.sek, a.id IS NULL OR b.id IS NULL OR a.cancelled OR b.cancelled
        OR a.kind!='Sälj' OR b.kind!='Köp' OR a.asset=b.asset
        OR a.currency!='SEK' OR b.currency!='SEK'
        OR substr(a.stamp,1,10)!=substr(b.stamp,1,10) OR length(a.stamp)<10
        FROM swaps s LEFT JOIN events a ON s.sale=a.id LEFT JOIN events b ON s.purchase=b.id"""
    ):
        if pair[2] or Decimal(pair[0]) != Decimal(pair[1]):
            raise ValueError(
                "Koppla först loss bytet under Kryptobyten om du ändrar dag eller värde. För en separat avgift, välj Före och behåll bytets SEK-värde."
            )
    if fx:
        for r in db.execute(
            """SELECT f.settlement,e.* FROM fx_checks f LEFT JOIN events e ON e.id=f.event"""
        ):
            raw = r["settlement"]
            form = {"fx_later": True} if raw == "later" else {"fx_date": raw}
            if (
                not raw
                or not r["id"]
                or settlement(
                    form, r["kind"], r["currency"], r["stamp"], r["verified"], datetime.now(TZ).date()
                )
                != raw
            ):
                raise ValueError("Kontrollera växlingsdatumen i säkerhetskopian.")


def labels(db):
    return {event: fx_label(value) for event, value in db.execute("SELECT event,settlement FROM fx_checks")}


def linked(db):
    result = {}
    for sale, buy in db.execute("SELECT sale,purchase FROM swaps"):
        result[sale], result[buy] = buy, sale
    return result


def view(db, year):
    pairs = linked(db)
    events = {
        r["id"]: dict(r)
        for r in db.execute(
            """SELECT id,asset,kind,stamp,sek,currency,atoms,fee_atoms,legacy
        FROM events WHERE NOT cancelled AND kind IN ('Köp','Sälj') AND length(stamp)>=10
        AND substr(stamp,1,4)=? AND currency='SEK' ORDER BY instant DESC,id DESC""",
            (str(year),),
        )
    }
    from .edits import units

    for event in events.values():
        event["quantity"] = units(event)
    revision = digest([year, list(events.values()), sorted(pairs.items())])
    free = {"Köp": [], "Sälj": []}
    bound = []
    for r in events.values():
        if r["id"] in pairs:
            if r["kind"] == "Sälj":
                bound.append((r, events[pairs[r["id"]]]))
        else:
            free[r["kind"]].append(r)
    by_day = {}
    for b in free["Köp"]:
        by_day.setdefault((b["asset"], b["stamp"][:10]), []).append(b)
    suggestions = []
    for a in free["Sälj"]:
        other = "SOL" if a["asset"] == "BTC" else "BTC"
        candidates = by_day.get((other, a["stamp"][:10]), [])
        if len(candidates) == 1:
            b = candidates[0]
            if a["stamp"] == b["stamp"] or Decimal(a["sek"]) == Decimal(b["sek"]):
                suggestions.append((a, b, Decimal(a["sek"]) == Decimal(b["sek"])))
    return dict(bound=bound, free=free, suggestions=suggestions, revision=revision, events=events)


def near_trade(db, asset, kind, atoms, timestamp):
    # A small fee or rounding can make two records of the same trade look different.
    delta = max(1, atoms // 100)
    low, high = atoms - delta, min(2**63 - 1, atoms + delta)
    return db.execute(
        """SELECT 1 FROM events WHERE asset=? AND kind=? AND NOT cancelled
             AND atoms BETWEEN ? AND ? AND atoms!=? AND abs(unixepoch(instant)-?)<=3600
             UNION ALL SELECT 1 FROM inbox WHERE asset=? AND kind=? AND event IS NULL
             AND NOT stale AND NOT ignored AND abs(timestamp-?)<=3600
             AND (abs(atoms+fee) BETWEEN ? AND ? OR abs(atoms) BETWEEN ? AND ?) LIMIT 1""",
        (
            asset,
            kind,
            low,
            high,
            atoms,
            timestamp,
            asset,
            "out" if kind == "Sälj" else "in",
            timestamp,
            low,
            high,
            low,
            high,
        ),
    ).fetchone()


NEAR_TRADE = "Nästan samma antal finns inom en timme. Kontrollera journalen och inkorgen innan du fortsätter."


def create(db, year, f, now, token):
    try:
        local = datetime.strptime(f.get("stamp", ""), "%Y-%m-%dT%H:%M").replace(tzinfo=TZ)
    except ValueError:
        raise ValueError("Ange datum och klockslag i svensk tid.") from None
    if local.year != year or local > now or local.utcoffset() != local.replace(fold=1).utcoffset():
        raise ValueError("Kontrollera år, tid och sommartidsbyte.")
    sale = f.get("asset")
    if sale not in ASSETS:
        raise ValueError("Välj vad du bytte bort.")
    buy = "SOL" if sale == "BTC" else "BTC"
    value = amount(f.get("value", ""), 2)
    ids = []
    for asset, kind, field in ((sale, "Sälj", "sold"), (buy, "Köp", "received")):
        atoms = int(amount(f.get(field, ""), ASSETS[asset]).scaleb(ASSETS[asset]))
        if atoms > 2**63 - 1:
            raise ValueError("För stort antal.")
        if db.execute(
            """SELECT 1 FROM events WHERE asset=? AND kind=? AND atoms=? AND NOT cancelled
             AND abs(unixepoch(instant)-?)<=259200 LIMIT 1""",
            (asset, kind, atoms, int(local.timestamp())),
        ).fetchone():
            raise ValueError(
                "Liknande journalpost inom tre dygn. Kontrollera journalen och koppla befintliga poster."
            )
        if any(overlap.movement(db, asset, kind, atoms, 0, int(local.timestamp()), pending=True)):
            raise ValueError(
                "Möjlig överlappning med en tidigare försäljning eller flytt. Kontrollera journalen."
            )
        if db.execute(
            """SELECT 1 FROM inbox WHERE asset=? AND event IS NULL AND NOT stale AND NOT ignored
             AND kind=? AND abs(atoms+fee)=? AND abs(timestamp-?)<=259200 LIMIT 1""",
            (asset, "out" if kind == "Sälj" else "in", atoms, int(local.timestamp())),
        ).fetchone():
            raise ValueError("En liknande rörelse finns i inkorgen. Granska den innan du registrerar bytet.")
        if f.get("distinct_trade") != "yes" and near_trade(db, asset, kind, atoms, int(local.timestamp())):
            raise ValueError(NEAR_TRADE)
        ids.append(
            db.execute(
                """INSERT INTO events
          (token,asset,stamp,kind,instant,atoms,original,currency,rate,observed,sek,verified,source)
          VALUES(?,?,?,?,?,?,?,'SEK','1',?,?,0,'Kryptobyte')""",
                (
                    token + asset,
                    asset,
                    local.strftime("%Y-%m-%d %H:%M"),
                    kind,
                    local.astimezone(timezone.utc).isoformat(),
                    atoms,
                    str(value),
                    local.date().isoformat(),
                    str(value),
                ),
            ).lastrowid
        )
        report(
            db.execute(
                "SELECT * FROM events WHERE asset=? AND NOT cancelled ORDER BY instant,id", (asset,)
            ).fetchall(),
            now.year,
        )
    return ids


def apply(db, year, form, now):
    state = view(db, year)
    if form.get("revision") != state["revision"] or form.get("confirm") != "yes":
        raise ValueError(STALE)
    action = form.get("action")
    if action == "create":
        sale, buy = create(db, year, form, now, form["token"])
    else:
        try:
            sale, buy = int(form["sale"]), int(form["purchase"])
            a, b = state["events"][sale], state["events"][buy]
        except (ValueError, KeyError):
            raise ValueError(STALE) from None
        if action == "unlink":
            if db.execute("DELETE FROM swaps WHERE sale=? AND purchase=?", (sale, buy)).rowcount != 1:
                raise ValueError(STALE)
            return "Kopplingen är borttagen. Båda journalposterna finns kvar."
        if action != "link" or a not in state["free"]["Sälj"] or b not in state["free"]["Köp"]:
            raise ValueError(STALE)
        if a["asset"] == b["asset"] or a["stamp"][:10] != b["stamp"][:10]:
            raise ValueError("Välj två olika kryptovalutor och samma affärsdag.")
        if Decimal(a["sek"]) != Decimal(b["sek"]):
            raise ValueError(
                "Beloppen skiljer sig. Kontrollera avgifterna och rätta värdet i journalen före koppling."
            )
    db.execute("INSERT INTO swaps VALUES(?,?)", (sale, buy))
    validate(db, fx=False)
    return "Försäljningen och köpet är kopplade med samma SEK-värde."


def review(db, year):
    from . import verification
    checked=verification.checked_fees(db,verification.states(db),"Avgift vid sälj")
    questions = []
    for r in db.execute(
        """SELECT e.*, f.settlement FROM events e LEFT JOIN fx_checks f ON e.id=f.event
        WHERE NOT cancelled AND substr(stamp,1,4)=? AND (kind='Justering' OR
        (kind='Sälj' AND (currency!='SEK' OR legacy IS NOT NULL))) ORDER BY instant,id""",
        (str(year),),
    ):
        reason = None
        if r["kind"] == "Justering":
            reason = "Äldre saldojustering. Kontrollera om beloppet avser en avgift som redan har bokförts."
        elif r["currency"] != "SEK" and not r["settlement"]:
            if len(r["stamp"]) < 10:
                questions.append(
                    dict(r, reason="Ange försäljningsdagen för att kontrollera 30-dagarsregeln.")
                )
                continue
            deadline = date.fromisoformat(r["stamp"][:10]) + timedelta(days=30)
            reason = f"Växlade du till SEK senast {deadline}? Öppna försäljningen och kontrollera växlingsdatum och faktiskt belopp."
        elif r["id"] not in checked and r["legacy"] and not Decimal(r["fee_value"] or 0) and (r["fee_atoms"] or r["fee_atoms"] is None):
            reason = "Samlad Excel-avgift. Öppna försäljningen om du har underlag för att dela upp avgiften."
        if reason:
            questions.append(dict(r, reason=reason))
    return questions
