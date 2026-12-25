"""Storage for the user's own decisions about Revolut transactions. No keys and no bookings here.

The event column has no foreign key. A cancelled, changed or missing journal entry is found by
comparing event_hash, so an outdated decision never stops a backup or a restore.
"""

import re

from .revx import IDENT

CHOICES = ("own", "sale", "payment", "gift", "unknown", "keep", "correct")
WALLET = 80
HASH = re.compile("[a-f0-9]{64}")


def schema(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS revx_links(
        uid TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, choice TEXT NOT NULL,
        wallet TEXT NOT NULL, event INTEGER UNIQUE, event_hash TEXT NOT NULL)"""
    )


def check(uid, fingerprint, choice, wallet, event, event_hash):
    """Raise ValueError unless the row can be saved. Call before writing: backups use the same rules."""
    if (
        not all(isinstance(v, str) for v in (uid, fingerprint, choice, wallet, event_hash))
        or not IDENT.fullmatch(uid)
        or not HASH.fullmatch(fingerprint)
        or choice not in CHOICES
        or len(wallet) > WALLET
        or (wallet and not wallet.isprintable())
    ):
        raise ValueError("Ogiltigt val för Revolut-transaktionen.")
    if event is None:
        valid = event_hash == ""
    else:
        valid = type(event) is int and event > 0 and HASH.fullmatch(event_hash)
    if not valid:
        raise ValueError("Ogiltig journalkoppling för Revolut-transaktionen.")


def validate(copy):
    uids, events = set(), set()
    try:
        for row in copy.execute("SELECT uid,fingerprint,choice,wallet,event,event_hash FROM revx_links"):
            check(*row)
            # The column comparison in backups does not see a missing UNIQUE.
            if row[0] in uids or row[4] in events:
                raise ValueError
            uids.add(row[0])
            if row[4] is not None:
                events.add(row[4])
    except ValueError:
        raise ValueError("Kontrollera Revolut-valen i säkerhetskopian.") from None
