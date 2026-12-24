"""Find possible outgoing duplicates without treating a missing fee as proof of a separate sale."""

from datetime import datetime
import json
from decimal import Decimal
from .ledger import ASSETS
from zoneinfo import ZoneInfo

WINDOW = 3 * 86400
TZ = ZoneInfo("Europe/Stockholm")


def chain_id(value):
    return value if value and not value.startswith("fil-") else None


def distinct(a, b):
    return bool(chain_id(a) and chain_id(b) and a != b)


def comparison_units(asset, units, precision, key):
    # Only for comparison against a wallet. Keep original decimals in the ledger.
    if units is None and key in precision:
        return int(Decimal(precision[key]).scaleb(ASSETS[asset]).to_integral_value())
    return units or 0


def movement(
    db,
    asset,
    kind,
    amount,
    fee,
    timestamp,
    txid=None,
    *,
    network_time=None,
    pending=False,
    exclude=-1,
    month=None
):
    """Yield all competing entries. Amount excludes the fee, and can be unknown for a transfer."""
    if kind not in ("Sälj", "Egen flytt", "Avgift"):
        return
    times = (timestamp, network_time or timestamp)
    months = [datetime.fromtimestamp(t, TZ).strftime("%Y-%m") for t in times]
    for r in db.execute(
        """
        SELECT e.id,e.kind,e.stamp,e.atoms,e.fee_atoms,e.legacy,i.txid,i.timestamp,i.atoms AS net,
               i.fee,i.stale,i.conflict,unixepoch(e.instant) AS instant
        FROM events e LEFT JOIN inbox i ON i.event=e.id AND i.asset=e.asset
        WHERE e.id!=? AND NOT e.cancelled AND e.asset=? AND e.kind IN ('Sälj','Egen flytt','Avgift')
        AND (e.kind='Sälj' OR ?='Sälj')
        AND (e.atoms IS NULL OR e.fee_atoms IS NULL OR e.atoms=? OR (e.atoms+e.fee_atoms)=? OR e.kind!='Sälj' OR ?=0)
        AND (unixepoch(e.instant) BETWEEN ? AND ? OR i.timestamp BETWEEN ? AND ?
             OR e.stamp IN (?,?) OR substr(e.stamp,1,7)=? OR (? IS NOT NULL AND i.timestamp IS NOT NULL))
        ORDER BY e.id""",
        (
            exclude,
            asset,
            kind,
            amount,
            amount + fee,
            amount,
            min(times) - WINDOW,
            max(times) + WINDOW,
            min(times) - WINDOW,
            max(times) + WINDOW,
            *months,
            month,
            month,
        ),
    ):
        source = json.loads(r["legacy"]) if r["legacy"] else {}
        ref = source.get("txid")
        precision = source.get("precision", {})
        units = comparison_units(asset, r["atoms"], precision, "atoms")
        linked = None if r["stale"] or r["conflict"] else r["txid"]
        if distinct(txid, ref or linked):
            continue
        distance = min(
            abs(t - old) for t in times for old in (r["instant"], r["timestamp"]) if old is not None
        )
        same_month = (
            month
            and (
                r["stamp"][:7] == month
                or (r["timestamp"] and datetime.fromtimestamp(r["timestamp"], TZ).strftime("%Y-%m") == month)
            )
        ) or r["stamp"] in months
        if not same_month and distance > WINDOW:
            continue
        old_fee = (
            comparison_units(asset, r["fee_atoms"], precision, "fee")
            or (units if r["kind"] == "Avgift" else 0)
        ) or 0
        if kind == r["kind"] == "Sälj" and old_fee == fee and not (txid or linked):
            continue
        old_amount = (
            units
            if r["kind"] == "Sälj"
            else (
                abs(r["net"] + r["fee"])
                if r["net"] is not None
                else r["atoms"] if r["kind"] == "Egen flytt" else 0
            )
        )
        same_amount = amount and old_amount and (amount == old_amount or amount + fee == old_amount + old_fee)
        # Identical fees alone are common, so require close times if the
        # transferred amount is unavailable (e.g. a manually entered fee).
        if same_amount or (fee and fee == old_fee and distance < 60 and (not amount or not old_amount)):
            yield ("Journalpost " + str(r["id"]), r["stamp"], r["kind"], old_amount, old_fee, r["txid"])

    if kind != "Sälj" or not amount:
        return
    # An outgoing transfer without a fee may be confirmed without any journal row.
    # Batch bookings also need to stop for a pending chain row with a different fee.
    for r in db.execute(
        """SELECT txid,timestamp,atoms,fee,ignored FROM inbox
           WHERE asset=? AND kind='out' AND event IS NULL AND NOT stale
           AND (ignored=2 OR (? AND NOT ignored AND fee!=?)) AND (atoms=? OR atoms+fee=?)
           ORDER BY timestamp,txid""",
        (asset, pending, fee, -amount - fee, -amount),
    ):
        if (
            r["txid"] == txid
            or distinct(txid, r["txid"])
            or (
                min(abs(t - r["timestamp"]) for t in times) > WINDOW
                and datetime.fromtimestamp(r["timestamp"], TZ).strftime("%Y-%m") != month
            )
        ):
            continue
        yield (
            "Inkorgen",
            datetime.fromtimestamp(r["timestamp"], TZ).strftime("%Y-%m-%d %H:%M"),
            "Egen flytt" if r["ignored"] else "Utgående",
            abs(r["atoms"] + r["fee"]),
            r["fee"],
            r["txid"],
        )


def import_warning(db, row):
    if row["kind"] != "Sälj" or not row["eligible"]:
        return False
    return any(
        movement(
            db,
            row["asset"],
            row["kind"],
            row["atoms"],
            row["fee"],
            row["timestamp"],
            row["target"],
            pending=True,
        )
    )


def prior(previous, key, txid, row):
    """Keep the last row per ID and the most recent row without a reliable ID."""
    bucket = previous.setdefault(key, {})
    ref = chain_id(txid)
    candidates = [bucket[k] for k in ((ref, None) if ref else ("",)) if k in bucket]
    bucket[ref] = bucket[""] = row
    return candidates
