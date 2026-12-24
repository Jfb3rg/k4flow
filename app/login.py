"""One local Basic Auth login. The password stays in the container environment."""
import os
import re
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
    finally:
        Path(tmp.name).unlink(missing_ok=True)
