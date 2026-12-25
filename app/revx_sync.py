"""One-worker read-only Revolut preview. Journal databases and backups never receive keys."""

import json
import os
import re
import secrets
import tempfile
import threading
import time
from datetime import datetime
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from . import revx

HEADER = b"K4Flow Revolut v1"
LOCK = threading.RLock()
RUNS = {}
STORAGE = "Kunde inte läsa Revolut-anslutningen. Kontrollera K4FLOW_PASSWORD och appdata eller koppla bort och skapa en ny nyckel."
STALE = "Anslutningen har ändrats. Ladda om sidan."
API = re.compile("[a-zA-Z0-9]{64}")


def vault(db):
    return db.parent / ".revolut-v1"


def cipher(password, salt):
    return AESGCM(Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(password.encode()))


def store(db, password, data):
    if not password:
        raise revx.Error(STORAGE)
    salt = os.urandom(16)
    nonce = os.urandom(12)
    raw = cipher(password, salt).encrypt(nonce, json.dumps(data).encode(), HEADER)
    db.parent.mkdir(exist_ok=True, parents=True)
    f = tempfile.NamedTemporaryFile(dir=db.parent, delete=False)
    try:
        with f:
            f.write(salt + nonce + raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, vault(db))
    finally:
        if os.path.exists(f.name):
            os.unlink(f.name)


def load(db, password):
    try:
        path = vault(db)
        if path.is_symlink():
            raise ValueError
        with path.open("rb") as f:
            raw = f.read(4097)
        if len(raw) > 4096:
            raise ValueError
        data = json.loads(cipher(password, raw[:16]).decrypt(raw[16:28], raw[28:], HEADER))
        private = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(data["private"]))
        return data, private
    except FileNotFoundError:
        return None, None
    except Exception:
        raise revx.Error(STORAGE) from None


def state(db):
    return RUNS.setdefault(db, dict(job=None, progress="", error="", last=0, years={}, balances={}, asof=""))


def clear(db, remove=False):
    with LOCK:
        RUNS.pop(db, None)
        if remove:
            try:
                vault(db).unlink(missing_ok=True)
            except OSError:
                state(db)["disabled"] = True
                raise


def public(private):
    return (
        private.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )


def view(db, password, year):
    with LOCK:
        s = state(db)
        display = dict(
            progress=s["progress"],
            busy=s["job"] is not None,
            error=s["error"],
            balances=s["balances"],
            asof=s["asof"],
            result=s["years"].get(year),
            years=sorted(s["years"], reverse=True),
        )
        try:
            data, private = load(db, password)
        except revx.Error:
            return dict(display, broken=True, error=STORAGE, version="broken")
        return dict(
            display,
            broken=False,
            version=data["version"] if data else "",
            public=public(private) if private and not data["key"] else "",
            connected=bool(data and data["key"]),
            auto=bool(data and data["auto"]),
        )


def act(db, password, year, form):
    with LOCK:
        action = form.get("action")
        try:
            data, private = load(db, password)
            version = data["version"] if data else ""
        except revx.Error:
            if action != "disconnect":
                raise
            version = "broken"
        if form.get("version") != version:
            raise revx.Error(STALE)
        if action == "disconnect":
            if form.get("confirm") != "yes":
                raise revx.Error("Bekräfta bortkopplingen.")
            clear(db, True)
            return "Bortkopplad lokalt. Ta även bort nyckeln i Revolut X."
        if action == "generate" and not data:
            private = Ed25519PrivateKey.generate()
            store(
                db,
                password,
                dict(
                    private=private.private_bytes_raw().hex(),
                    key="",
                    auto=False,
                    version=secrets.token_hex(16),
                ),
            )
            return "Din publika nyckel är klar."
        if not data:
            raise revx.Error(STALE)
        if action == "stop":
            s = state(db)
            s.update(job=None, progress="", error="", last=time.monotonic())
            return "Hämtningen avbröts."
        if state(db)["job"] is not None:
            raise revx.Error("En hämtning pågår redan.")
        if action == "connect" and not data["key"]:
            key = form.get("api_key", "").strip()
            if not API.fullmatch(key):
                raise revx.Error("Klistra in hela API-nyckeln från Revolut X (64 bokstäver och siffror).")
            if form.get("readonly") != "yes":
                raise revx.Error("Bekräfta att nyckeln bara får läsa.")
            launch(db, password, data, private, year, key)
            return "Testar anslutningen. Nyckeln sparas först när Revolut godkänt läsningen av saldon."
        if not data["key"]:
            raise revx.Error(STALE)
        if action == "refresh":
            launch(db, password, data, private, year)
            return "Hämtar historik för " + str(year) + "."
        if action == "auto":
            data.update(auto=not data["auto"], version=secrets.token_hex(16))
            store(db, password, data)
            if data["auto"]:
                launch(db, password, data, private, datetime.now(revx.TZ).year)
                return "Automatisk hämtning av innevarande år är på."
            return "Automatisk hämtning är av."
        raise revx.Error(STALE)


def launch(db, password, data, private, year, key=None):
    s = state(db)
    job = object()
    s.update(job=job, progress=f"Kontrollerar anslutningen · {year}", error="", last=time.monotonic())
    client = revx.Client(key or data["key"], private)

    def active():
        return RUNS.get(db) is s and s["job"] is job

    def progress(label):
        with LOCK:
            if not active():
                raise revx.Error(STALE)
            s["progress"] = label

    def check():
        with LOCK:
            if not active():
                raise revx.Error(STALE)

    client.check = check

    def run():
        error = ""
        try:
            balances = client.balances()
            with LOCK:
                if not active():
                    return
                if key:
                    data.update(key=key, version=secrets.token_hex(16))
                    store(db, password, data)
                s.update(balances=balances, asof=datetime.now(revx.TZ).strftime("%Y-%m-%d %H:%M"))
            result = revx.history(client, year, progress)
            result["asof"] = datetime.now(revx.TZ).strftime("%Y-%m-%d %H:%M")
            with LOCK:
                if not active():
                    return
                s["years"][year] = result
        except revx.Error as exc:
            error = str(exc)
        except Exception:
            error = "Hämtningen kunde inte slutföras. Kontrollera anslutningen och appdata."
        finally:
            with LOCK:
                if active():
                    s.update(
                        job=None,
                        progress="",
                        error=(str(year) + " · " + error if error else ""),
                        last=time.monotonic(),
                    )

    threading.Thread(target=run, daemon=True, name="Revolut").start()


def tick(db, password):
    with LOCK:
        if not vault(db).is_file():
            return
        s = state(db)
        if s.get("disabled") or s["job"] is not None or (s["last"] and time.monotonic() - s["last"] < 3600):
            return
        s["last"] = time.monotonic()
        data, private = load(db, password)
        if data and data["auto"] and data["key"]:
            launch(db, password, data, private, datetime.now(revx.TZ).year)


def start(db, password):
    def loop():
        while True:
            try:
                tick(db, password)
            except (revx.Error, OSError):
                pass
            time.sleep(60)

    threading.Thread(target=loop, daemon=True, name="Revolut timer").start()
