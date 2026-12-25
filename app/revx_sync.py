"""One-worker read-only Revolut preview. Journal databases and backups never receive keys."""

import json
from decimal import Decimal
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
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
    atomic(vault(db), salt + nonce + raw)


def atomic(db, content):
    db.parent.mkdir(exist_ok=True, parents=True)
    f = tempfile.NamedTemporaryFile(dir=db.parent, delete=False)
    try:
        with f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, db)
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
    return RUNS.setdefault(
        db, dict(job=None, progress="", error="", last=0, cache=None, balances={}, asof="")
    )


def clear(db, remove=False, history=False):
    with LOCK:
        RUNS.pop(db, None)
        if remove or history:
            try:
                if remove:
                    vault(db).unlink(missing_ok=True)
                cachefile(db).unlink(missing_ok=True)
            except OSError:
                state(db)["disabled"] = True
                raise


def public(private):
    return (
        private.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )


# Earliest possible BTC history. Do not stop at an empty month.
BEGIN = 1230768000000
WINDOW = 29 * revx.DAY
CACHE = b"K4Flow Revolut history v1"


def cachefile(db):
    return db.parent / ".revolut-history-v1"


def box(private):
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=CACHE).derive(
        private.private_bytes_raw()
    )
    return AESGCM(key)


def save_history(db, private, cache):
    nonce = os.urandom(12)
    raw = json.dumps(cache, default=str, separators=(",", ":")).encode()
    atomic(cachefile(db), nonce + box(private).encrypt(nonce, raw, CACHE))


def read_history(db, private, s):
    if s["cache"] is not None:
        return s["cache"]
    path = cachefile(db)
    try:
        if path.is_symlink():
            raise ValueError
        raw = path.read_bytes()
        data = json.loads(box(private).decrypt(raw[:12], raw[12:], CACHE))
        for r in data["items"].values():
            for field in ("value", "quantity", "debit"):
                if r[field] is not None:
                    r[field] = Decimal(r[field])
            r["fees"] = [(Decimal(q), c) for q, c in r["fees"]]
            for field in ("differences", "explained"):
                r[field] = [(side, Decimal(a), Decimal(b), c) for side, a, b, c in r[field]]
    except FileNotFoundError:
        data = dict(items={}, retry={}, skipped=0, unsupported=0, latest=0, backfill=None)
    except Exception:
        raise revx.Error("Den sparade Revolut-historiken kan inte läsas. Kontrollera appdata.") from None
    s["cache"] = data
    return data


def summary(cache):
    if not cache or not cache["latest"]:
        return None
    return dict(
        records=sorted(cache["items"].values(), key=lambda r: r["stamp"], reverse=True),
        skipped=cache["skipped"],
        unsupported=cache["unsupported"],
        retry=len(cache["retry"]),
        incomplete=cache["backfill"] is not None,
        asof=datetime.fromtimestamp(cache["latest"] / 1000, revx.TZ).strftime("%Y-%m-%d %H:%M"),
    )


def view(db, password):
    with LOCK:
        s = state(db)
        display = dict(
            progress=s["progress"],
            busy=s["job"] is not None,
            error=s["error"],
            balances=s["balances"],
            asof=s["asof"],
            result=None,
        )
        try:
            data, private = load(db, password)
            if data and data["key"]:
                display["result"] = summary(read_history(db, private, s))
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


def act(db, password, form):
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
            cachefile(db).unlink(missing_ok=True)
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
            launch(db, password, data, private, key=key)
            return "Testar anslutningen. Nyckeln sparas först när Revolut godkänt läsningen av saldon."
        if not data["key"]:
            raise revx.Error(STALE)
        if action == "recheck":
            uid = form.get("uid")
            if uid not in read_history(db, private, state(db))["items"]:
                raise revx.Error(STALE)
            launch(db, password, data, private, recheck=uid)
            return "Kontrollerar posten hos Revolut."
        if action == "refresh":
            launch(db, password, data, private)
            return "Synkroniserar Revolut."
        if action == "auto":
            data.update(auto=not data["auto"], version=secrets.token_hex(16))
            store(db, password, data)
            if data["auto"]:
                launch(db, password, data, private)
                return "Automatisk hämtning är på."
            return "Automatisk hämtning är av."
        raise revx.Error(STALE)


def launch(db, password, data, private, key=None, recheck=None):
    s = state(db)
    previous = s["last"]
    job = object()
    s.update(
        job=job, progress="Kontrollerar anslutningen", error="", last=time.monotonic()
    )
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
            if recheck:
                progress("Hämtar aktuella uppgifter för vald post")
                detail = client.get("transactions/" + recheck)
                record = revx.normalize(detail, detail)
                revx.require(
                    record["id"] == recheck
                    and isinstance(record["destination"], str)
                    and len(record["destination"]) <= 256
                )
                with LOCK:
                    check()
                    cache = read_history(db, private, s)
                    old = cache["items"][recheck]
                    revx.require(
                        old["kind"] == record["kind"]
                        and old["asset"] == record["asset"]
                    )
                    for field in ("differences", "explained"):
                        record[field] = old[field]
                    retry = dict(cache["retry"])
                    retry.pop(recheck, None)
                    if record["status"] == "pending":
                        retry[recheck] = detail
                    updated = dict(
                        cache, items={**cache["items"], recheck: record}, retry=retry
                    )
                    save_history(db, private, updated)
                    s["cache"] = updated
                return
            balances = client.balances()
            with LOCK:
                if not active():
                    return
                if key:
                    data.update(key=key, version=secrets.token_hex(16))
                    store(db, password, data)
                s.update(
                    balances=balances,
                    asof=datetime.now(revx.TZ).strftime("%Y-%m-%d %H:%M"),
                )
                cache = read_history(db, private, s)
            stop = time.time_ns() // 1000000
            if cache["latest"] > stop:
                raise revx.Error(
                    "Serverns klocka ligger före senaste synk. Kontrollera tiden."
                )

            def fetch(lo, hi, latest, backfill, pending=None):
                nonlocal cache
                check()
                page = revx.history(
                    client, lo, hi, progress, known=cache["items"], retry=pending
                )
                items = dict(cache["items"])
                items.update((r["id"], r) for r in page["records"])
                retry = dict(cache["retry"])
                for uid in pending or {}:
                    retry.pop(uid, None)
                retry.update(page["retry"])
                updated = dict(
                    items=items,
                    retry=retry,
                    latest=latest,
                    backfill=backfill,
                    skipped=cache["skipped"] + page["skipped"],
                    unsupported=cache["unsupported"] + page["unsupported"],
                )
                with LOCK:
                    check()
                    save_history(db, private, updated)
                    s["cache"] = cache = updated

            if not cache["latest"]:
                first = max(BEGIN, stop - WINDOW)
                fetch(first, stop, stop, first if first > BEGIN else None)
            else:
                pending = cache["retry"]
                while cache["latest"] < stop or pending:
                    # Include the boundary again for same-millisecond arrivals. IDs prevent duplicates.
                    first = cache["latest"]
                    end = min(first + WINDOW, stop)
                    fetch(first, end, end, cache["backfill"], pending)
                    pending = None
            while cache["backfill"] is not None:
                end = cache["backfill"]
                first = max(BEGIN, end - WINDOW)
                fetch(first, end, cache["latest"], first if first > BEGIN else None)
        except revx.Error as exc:
            error = str(exc)
        except Exception:
            error = (
                "Hämtningen kunde inte slutföras. Kontrollera anslutningen och appdata."
            )
        finally:
            with LOCK:
                if active():
                    s.update(
                        job=None,
                        progress="",
                        error=error,
                        last=previous if recheck else time.monotonic(),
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
            launch(db, password, data, private)


def start(db, password):
    def loop():
        while True:
            try:
                tick(db, password)
            except (revx.Error, OSError):
                pass
            time.sleep(60)

    threading.Thread(target=loop, daemon=True, name="Revolut timer").start()
