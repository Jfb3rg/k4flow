"""Local single-user login. The password stays in the container environment."""

import os
import re
import secrets
import threading
import time
import tempfile
from pathlib import Path

NAME = re.compile(r"[a-zA-Z0-9._-]{1,48}")


def username(db):
    try:
        name = (db.parent / ".login-name").read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return "k4flow"
    if not NAME.fullmatch(name):
        raise ValueError("Ogiltigt namn i appdata.")
    return name


def change(db, name):
    if not NAME.fullmatch(name):
        raise ValueError("Använd 1–48 tecken med A–Z, a–z, siffror, punkt, bindestreck eller understreck.")
    tmp = tempfile.NamedTemporaryFile(dir=db.parent, delete=False)
    try:
        with tmp:
            tmp.write(name.encode("ascii"))
        os.replace(tmp.name, db.parent / ".login-name")
        with LOCK:
            ACTIVE.clear()
    finally:
        Path(tmp.name).unlink(missing_ok=True)


# One Gunicorn worker. Revoked and expired browser sessions cannot be replayed.

LOCK = threading.Lock()
ACTIVE = {}
FAILURES = {}
LIFETIME = 12 * 3600


def valid(sid, name):
    with LOCK:
        owner, until = ACTIVE.get(sid, (None, 0))
        if time.monotonic() >= until:
            ACTIVE.pop(sid, None)
            return False
        return owner == name


def revoke(sid):
    with LOCK:
        ACTIVE.pop(sid, None)


def authenticate(address, user, password, expected, secret, *, browser=True):
    now = time.monotonic()
    with LOCK:
        for ip, (_, end) in list(FAILURES.items()):
            if now >= end:
                del FAILURES[ip]
        count, end = FAILURES.get(address, (0, now + 60))
        if count >= 8:
            raise TimeoutError
        correct = secrets.compare_digest(password.encode(), secret.encode())
        if not (secrets.compare_digest(user.encode(), expected.encode()) and correct and secret):
            FAILURES[address] = (count + 1, end)
            return None
        FAILURES.pop(address, None)
        if not browser:
            return True
        for key, (_, expires) in list(ACTIVE.items()):
            if now >= expires:
                del ACTIVE[key]
        sid = secrets.token_urlsafe(32)
        ACTIVE[sid] = (expected, now + LIFETIME)
        return sid
