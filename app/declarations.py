"""Local declaration notes, kept separately from personal review marks and the ledger."""

from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP, localcontext
import json
import re

from .imports import TZ
from .ledger import ASSETS, k4_groups

RULE = "SE-K4-D · 1.0"
ACTIONS = {
    "mark": "Klarmarkerat",
    "open": "Återöppnat",
    "file": "Inlämning antecknad",
    "review": "Ändring efter inlämning granskad",
    "undo_file": "Anteckning om inlämning borttagen",
}


def schema(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS year_activity(
        id INTEGER PRIMARY KEY AUTOINCREMENT, year INTEGER NOT NULL, stamp TEXT NOT NULL,
        action TEXT NOT NULL, fingerprint TEXT NOT NULL, rules TEXT NOT NULL,
        filed TEXT, amounts TEXT NOT NULL, baseline TEXT NOT NULL)"""
    )


def groups(portfolio):
    return [(coin, *row) for coin, data in portfolio.items() for row in k4_groups(data)]


def entry_quantity(qty):
    with localcontext() as ctx:
        ctx.prec = 48
        if qty > Decimal("999999999999.99999999"):
            return None
        rounded = qty.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)
        return rounded if rounded < 10**12 else None


def record(db, year, action, fingerprint, filed=None, rows=(), baseline=None):
    payload = json.dumps([[asset, label, *map(str, values)] for asset, label, *values in rows])
    db.execute(
        """INSERT INTO year_activity(year,stamp,action,fingerprint,rules,filed,amounts,baseline)
         VALUES(?,?,?,?,?,?,?,?)""",
        (
            year,
            datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),
            action,
            fingerprint,
            RULE,
            filed,
            payload,
            json.dumps(baseline or {}),
        ),
    )


def unpack(payload):
    rows = json.loads(payload)
    if not isinstance(rows, list) or len(rows) > 6:
        raise ValueError
    parsed = []
    seen = set()
    for coin, label, *vals in rows:
        if (
            coin not in ASSETS
            or label not in ("Vinst", "Förlust", "Noll")
            or (coin, label) in seen
            or len(vals) != 5
            or any(not isinstance(v, str) or len(v) > 96 for v in vals)
        ):
            raise ValueError
        nums = list(map(Decimal, vals))
        if any(not v.is_finite() or v < 0 or abs(v.adjusted()) > 96 for v in nums):
            raise ValueError
        seen.add((coin, label))
        parsed.append((coin, label, *nums))
    return parsed


def validate(copy):
    try:
        for row in copy.execute("SELECT * FROM year_activity"):
            year = row["year"]
            stamp = datetime.strptime(row["stamp"], "%Y-%m-%d %H:%M:%S")
            if (
                not 2009 <= year <= stamp.year
                or row["action"] not in ACTIONS
                or not row["rules"]
                or not re.fullmatch("[a-f0-9]{64}", row["fingerprint"])
            ):
                raise ValueError
            baseline = json.loads(row["baseline"])
            if not isinstance(baseline, dict) or any(
                not re.fullmatch(
                    r"[0-9]{4} · (Journal|Avgifter|Klassificeringar|Inkorg|Ofullständiga importer)", key
                )
                or not isinstance(n, int)
                or n < 1
                or not re.fullmatch("[a-f0-9]{64}", fp)
                for key, (n, fp) in baseline.items()
            ):
                raise ValueError
            amounts = unpack(row["amounts"])
            if row["action"] == "file":
                day = date.fromisoformat(row["filed"])
                if day.year <= year or day > stamp.date():
                    raise ValueError
            elif row["filed"] is not None or amounts:
                raise ValueError
    except (ValueError, TypeError, KeyError, ArithmeticError, OverflowError):
        raise ValueError("Kontrollera deklarationshistoriken i säkerhetskopian.") from None


def annotate(db, states):
    for y, state in states.items():
        state.update(filed=None, changed=False, reviewed=False, revision=0)
    for r in db.execute("SELECT id,year,action,filed,fingerprint,rules FROM year_activity ORDER BY id"):
        if r["year"] not in states:
            continue
        state = states[r["year"]]
        state["revision"] = r["id"]
        if r["action"] == "file":
            state.update(
                filed=r["filed"],
                reviewed=False,
                changed=r["fingerprint"] != state["fingerprint"] or r["rules"] != RULE,
            )
        elif r["action"] == "review" and state["filed"]:
            state["reviewed"] = (
                r["fingerprint"] == state["fingerprint"] and r["rules"] == RULE and state["changed"]
            )
        elif r["action"] == "undo_file":
            state.update(filed=None, changed=False, reviewed=False)
    for state in states.values():
        if state["reviewed"]:
            state["changed"] = False


def submit(db, year, state, form, portfolio, today, baseline=None):
    if form.get("snapshot") != state["fingerprint"] or form.get("revision") != str(state["revision"]):
        raise ValueError("Underlaget eller årsstatusen har ändrats. Ladda om och granska igen.")
    action = form.get("action")
    if form.get("confirm") != "yes":
        raise ValueError("Bekräfta ditt val.")
    if action == "undo_file" and state["filed"]:
        record(db, year, action, state["fingerprint"])
        return
    if action == "review" and state["filed"] and state["changed"] and state["done"]:
        record(db, year, action, state["fingerprint"])
        return
    if action != "file" or not state["done"] or year >= today.year:
        raise ValueError("Klarmarkera ett avslutat inkomstår först.")
    try:
        day = date.fromisoformat(form.get("filed", ""))
    except ValueError:
        raise ValueError("Ange inlämningsdatum.") from None
    if day.year <= year or day > today:
        raise ValueError("Välj ett datum efter inkomstårets slut och senast i dag.")
    if state["filed"] and day.isoformat() < state["filed"]:
        raise ValueError("Ta först bort den felaktiga anteckningen om du vill ange ett tidigare datum.")
    if day.isoformat() == state["filed"] and not (state["changed"] or state["reviewed"]):
        raise ValueError("Samma inlämning är redan antecknad.")
    record(db, year, action, state["fingerprint"], day.isoformat(), groups(portfolio), baseline)


def history(db, year):
    from . import edits

    items = []
    for r in db.execute("SELECT * FROM year_activity WHERE year=? ORDER BY id DESC", (year,)):
        items.append(
            dict(
                id=r["id"],
                baseline=json.loads(r["baseline"]),
                stamp=r["stamp"],
                label=ACTIONS[r["action"]],
                filed=r["filed"],
                rules=r["rules"],
                rows=unpack(r["amounts"]),
            )
        )
    for coin in ASSETS:
        for r in edits.logbook(db, coin):
            dates = {int(p["stamp"][:4]) for pair in r["changes"] for p in pair if p}
            for pair in r["changes"]:
                for item in pair:
                    if item and item.get("link"):
                        for field in ("timestamp", "trade_time"):
                            stamp = item["link"].get(field)
                            if stamp:
                                dates.add(datetime.fromtimestamp(stamp, TZ).year)
            if dates and min(dates) <= year:
                items.append(
                    dict(
                        stamp=r["stamp"],
                        label=edits.ACTIONS[r["action"]],
                        coin=coin,
                        periods=sorted(dates),
                        count=len(r["changes"]),
                    )
                )
    return sorted(items, key=lambda row: row["stamp"], reverse=True)


def comparison(activity, current):
    previous = max((row for row in activity if row.get("filed")), key=lambda row: row["id"], default=None)
    if previous:
        before = previous["baseline"]
        previous["differences"] = [
            (key, before.get(key, [0])[0], current.get(key, [0])[0])
            for key in sorted(before.keys() | current.keys())
            if before.get(key) != current.get(key)
        ]
    return previous
