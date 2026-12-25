"""Read-only end-of-day comparisons based on the journal's own running balance."""
from calendar import monthrange
from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from . import balances, wallet_history, wallets
from .ledger import ASSETS, report
from .wallet_history import TZ


def analyze(db, asset, year, rows, movements, *, until=None, file_fees=None):
    timeline = []
    report(rows, year, timeline=timeline)
    if until:
        timeline = [t for t in timeline if t[0]["stamp"][:10] <= until]
    months = {r["stamp"] for r, *_ in timeline if len(r["stamp"]) == 7}

    def period(day):
        return day[:7] if day[:7] in months else day[:10]

    start = None
    if timeline and timeline[0][0]["kind"] == "Startsaldo":
        start = period(timeline[0][0]["stamp"])
    ledger, chain = defaultdict(list), defaultdict(list)
    for entry in timeline:
        ledger[period(entry[0]["stamp"])].append(entry)
    for day, txid, amount in movements:
        if int(day[:4]) <= year:
            chain[period(day)].append((txid, amount))
    first_seen = min(chain, default=None)
    items = {r["txid"]: r for r in db.execute("""SELECT i.*, e.kind AS booked_kind
        FROM inbox i LEFT JOIN events e ON i.event=e.id AND NOT e.cancelled
        WHERE i.asset=? AND NOT i.stale""", (asset,))}
    observed = booked = Decimal(0)
    first = current = None
    changes = []
    years = {}
    digits = ASSETS[asset]
    for day in sorted(ledger.keys() | chain.keys()):
        old = observed - booked
        observed += sum(v for _, v in chain[day])
        if ledger[day]:
            booked = ledger[day][-1][1]
        if start and day < start:
            continue
        diff = observed - booked
        years[int(day[:4])] = dict(total=observed, journal=booked, diff=diff)
        if not diff:
            current = None
        if diff == (0 if day == start else old):
            continue
        hints = []
        delta = diff if day == start else diff - old
        if day == start and diff:
            hints.append("Kontrollera startsaldot och vilka plånböcker som ingick den dagen.")
        fees = []
        for r, _, fee, units in ledger[day]:
            if fee:
                fees.append(fee)
            if r["legacy"] and r["kind"] == "Avgift" and units:
                fees.append(units)
        if fees.count(delta) > 1:
            hints.append("Möjlig dubbel avgift. Samma avgift återkommer och motsvarar ökningen av skillnaden. Jämför med originalet.")
        elif delta > 0 and delta in fees:
            hints.append("Skillnaden ökade med en bokförd avgift. Kontrollera om den redan ingick i beloppet.")
        if diff and abs(diff) <= Decimal(1).scaleb(-digits):
            hints.append("Mycket liten skillnad. Jämför decimalerna med originalet för att upptäcka eventuell avrundning.")
        observations = []
        own_count = 0
        for txid, amount in chain[day]:
            i = items.get(txid)
            own = bool(i and not i["conflict"] and (
                i["ignored"] == 2 or i["booked_kind"] == "Egen flytt"
                or (i["ignored"] and i["kind"] == "transfer" and not i["atoms"])))
            own_count += own
            observations.append(dict(txid=txid if i else None, units=amount, own=own))
            network_fee = file_fees.get(txid, 0) if file_fees is not None else (i["fee"] if i else 0)
            if network_fee and delta == -Decimal(network_fee).scaleb(-digits):
                hints.append("Skillnaden motsvarar en nätverksavgift. Kontrollera om avgiften saknas i journalen.")
            if i and i["conflict"]:
                hints.append("En kopplad händelse har ändrats. Kontrollera kopplingen.")
            elif diff and (not i or (not i["event"] and not i["ignored"])):
                hints.append("En händelse saknar koppling. Kontrollera om den redan finns i journalen eller är en egen flytt.")
        outside = not first_seen or day < first_seen
        if diff and not chain[day] and ledger[day]:
            if outside:
                hints.append("Journalpost före första synliga rörelsen. Äldre plånböcker kan ligga utanför jämförelsen. Det här är ingen ny inkorgspost.")
            else:
                hints.append("Bara journalen ändrades. Affären kan ha skett i en annan plånbok eller på en handelsplats. Jämför datumen innan du gör någon ändring.")
        if not diff:
            hints = ["Saldona stämmer igen."]
        if own_count and diff:
            hints.append("Redan granskad egen överföring. Om bara den ena plånboken bevakas ändras det synliga saldot. Registrera inte överföringen som ett nytt köp.")
        if not hints:
            hints.append("Jämför datum, antal och avgifter. Kontrollera att samma konton ingår.")
        only_own = bool(own_count and own_count == len(observations) and not ledger[day])
        point = dict(day=day, outside=outside, own_count=own_count, only_own=only_own,
                     diff=diff, total=observed, journal=booked,
                     hints=list(dict.fromkeys(hints)), observations=observations,
                     entries=[r for r,*_ in ledger[day]])
        if diff:
            first = first or point
            current = current or point
        changes.append(point)
    adjustments=defaultdict(Decimal)
    for r,_,_,quantity in timeline:
        if r["kind"]=="Justering":
            adjustments[int(r["stamp"][:4])]+=quantity
    for y,quantity in adjustments.items():
        if y in years:
            years[y].update(adjusted=quantity,before=years[y]["journal"]+quantity,
                            gap=quantity-years[y]["diff"])
    return dict(first=first, current=current, changes=changes, annual=years,
                total=observed, journal=booked, diff=observed-booked, start=start,
                months=bool(months), first_seen=first_seen, outside_count=sum(p["outside"] for p in changes))


def network(db, asset, year, rows, interval, *, year_view=False):
    groups = wallets.groups(db, asset)
    check = balances.watched(db, asset, groups, 0, interval)
    if not check or check.get("error"):
        return dict(error=check["error"] if check else "Lägg till en namngiven plånbok för att jämföra historiken.")
    history = wallet_history.load(db, asset, year)
    if history is None:
        return dict(error="Historiken är inte avstämd mot aktuella saldon. Synka igen och kontrollera att noden har hela historiken.")
    accounts, movements = history
    if any(r["kind"] == "Startsaldo" and int(r["stamp"][:4]) > year for r in rows):
        return dict(error="Valt år ligger före journalens startsaldo.")
    result = analyze(db, asset, year, rows, movements)
    selected_moves=[v for day,_,v in movements if day[:4]==str(year)]
    result.update(opening=sum(g["opening"] for g in accounts),received=sum(v for v in selected_moves if v>0),sent=-sum(v for v in selected_moves if v<0))
    if not year_view:
        return dict(result, groups=accounts, observed=groups[0]["observed"])
    # Compare full balances first. Only the presentation is limited to the selected year.
    selected = str(year)
    result["earlier"] = [p for p in result["changes"] if p["day"][:4] < selected]
    result["this_year"] = [p for p in result["changes"] if p["day"][:4] == selected]
    result["opening"] = sum(g["opening"] for g in accounts)
    result["moves"] = [
        dict(day=day, units=units) for day, _, units in sorted(
            (move for move in movements if move[0][:4] == selected), reverse=True
        )
    ]
    return dict(result, groups=accounts, observed=groups[0]["observed"])


def statement(db, asset, records, rows):
    moves = []
    fees = {}
    for r in records:
        if r["asset"] == asset:
            day = datetime.fromtimestamp(r["timestamp"], TZ).date().isoformat()
            net = r["atoms"] if r["kind"] == "Köp" else -r["atoms"]
            fees[r["txid"]] = r["atoms"] if r["kind"] == "Avgift" else r["fee"]
            moves.append((day, r["txid"], Decimal(net-r["fee"]).scaleb(-ASSETS[asset])))
    last = max(day for day, *_ in moves)
    if (int(last[8:]) != monthrange(int(last[:4]), int(last[5:7]))[1]
            and any(r["stamp"] == last[:7] for r in rows)):
        return dict(until=last, error="En journalpost saknar dag i filens sista månad. Välj ett utdrag som täcker hela månaden.")
    if any(r["kind"] == "Startsaldo" and r["stamp"][:10] > last for r in rows):
        return dict(until=last, error="Filens historik slutar före journalens startsaldo.")
    return dict(analyze(db, asset, int(last[:4]), rows, moves, until=last, file_fees=fees), until=last)
