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
    for row in db.execute("""SELECT i.*, e.original, e.currency, e.source AS provider FROM inbox i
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
                if item and (item["provider"] or "").startswith("Exodus · Från "):
                    continue
            if (not item or item["event"] or (only is not None and item["txid"] not in only)
                    or (item["original"] and (item["currency"] != e["currency"]
                        or Decimal(item["original"]) != Decimal(e["original"])))):
                continue
            count += db.execute("""UPDATE inbox SET event=? WHERE asset=? AND txid=?
                AND event IS NULL""", (e["id"], asset, item["txid"])).rowcount
    return count


HINT_WINDOW = 86400  # the receipt may arrive up to a day after the send
HINT_SKEW = 900  # tolerate a receipt stamped slightly before the send


def _sent(item):
    """Amount that left or reached a wallet, net of the sender's fee. None if unusable."""
    atoms, fee = item.get("atoms"), item.get("fee")
    if not isinstance(atoms, int) or not isinstance(fee, int) or fee < 0:
        return None
    if item["kind"] == "in":
        return atoms if atoms > 0 else None
    if item["kind"] == "out":
        # Outgoing rows carry the signed net change, fee included.
        amount = -atoms - fee
        return amount if atoms < 0 and amount > 0 else None
    return None


def _in_window(outgoing, incoming):
    delay = incoming["timestamp"] - outgoing["timestamp"]
    return -HINT_SKEW <= delay <= HINT_WINDOW


def transfer_hints(items):
    """Suggest only. Matching quantities do not prove common ownership."""
    seen = defaultdict(list)  # every live lookalike, booked or not, can make a pair ambiguous
    for item in items:
        if item["stale"] or item["kind"] not in ("in", "out"):
            continue
        info = item["imported"]
        eligible = not (item["event"] or item["ignored"] or item["conflict"]
                        or (info and info["original"]))
        if eligible and info and (info["source"] or "").startswith("Exodus · Från "):
            item["origin"] = info["source"].split("Från ", 1)[1]
        amount = _sent(item)
        if amount is not None and isinstance(item.get("timestamp"), int):
            seen[amount].append((item, eligible))
    for group in seen.values():
        outs = [r for r in group if r[0]["kind"] == "out"]
        ins = [r for r in group if r[0]["kind"] == "in"]
        for outgoing, out_ok in outs:
            near = [r for r in ins if _in_window(outgoing, r[0])]
            # Require a unique counterpart both ways within the window.
            if len(near) != 1 or not out_ok:
                continue
            incoming, in_ok = near[0]
            if not in_ok or incoming is outgoing:
                continue
            if sum(_in_window(r[0], incoming) for r in outs) != 1:
                continue
            # Different chain IDs cannot be one transfer.
            if not any(r["txid"].startswith("fil-") for r in (incoming, outgoing)):
                continue
            for a, b in ((incoming, outgoing), (outgoing, incoming)):
                a["other_time"] = b["time"]
