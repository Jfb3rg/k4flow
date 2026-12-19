"""Reconcile wallet observations with booked history without altering the ledger."""
import json
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Stockholm")
KINDS = {"Köp": "in", "Sälj": "out", "Mottaget": "in"}


def movement(event):
    kind = KINDS.get(event["kind"])
    if not kind or event["atoms"] is None or event["fee_atoms"] is None:
        return None
    qty, fee = event["atoms"], event["fee_atoms"]
    return kind, qty if kind == "in" else -qty - fee, fee


def link_history(db, asset, only=None):
    """Require a unique match in both directions. Never pair two lookalike trades."""
    index = defaultdict(list)
    for row in db.execute("""SELECT i.*, e.original, e.currency FROM inbox i
        LEFT JOIN evidence e ON e.asset=i.asset AND e.txid=i.txid
        WHERE i.asset=? AND i.kind IN ('in','out') AND NOT i.stale
        AND NOT i.ignored AND NOT i.conflict""", (asset,)):
        day = datetime.fromtimestamp(row["timestamp"], TZ).date().isoformat()
        index[row["kind"], row["atoms"], row["fee"], day].append(row)
    events = defaultdict(list)
    for e in db.execute("""SELECT e.*, i.txid AS linked FROM events e
        LEFT JOIN inbox i ON i.event=e.id WHERE e.asset=? AND NOT e.cancelled""", (asset,)):
        key = movement(e)
        if key:
            events[(*key, e["stamp"][:10])].append(e)
    count = 0
    for key, group in events.items():
        matches = index.get(key, [])
        for e in group:
            if not e["legacy"] or e["linked"]:
                continue
            txid = json.loads(e["legacy"])["txid"]
            if txid:
                item = next((i for i in matches if i["txid"] == txid), None)
            else:
                item = matches[0] if len(group) == len(matches) == 1 else None
            if (not item or item["event"] or (only is not None and item["txid"] not in only)
                    or (item["original"] and (item["currency"] != e["currency"]
                        or Decimal(item["original"]) != Decimal(e["original"])))):
                continue
            count += db.execute("""UPDATE inbox SET event=? WHERE asset=? AND txid=?
                AND event IS NULL""", (e["id"], asset, item["txid"])).rowcount
    return count
