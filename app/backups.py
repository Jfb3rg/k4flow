"""Local, single-worker SQLite snapshots. Never replace a live database file."""

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import threading
from contextlib import closing
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo

from .ledger import ASSETS, report
from . import archive

TABLES = ("events", "watches", "inbox", "evidence", "receipts", "quotes", "price_retry")
NEW_TABLES = ("wallets", "incomplete")
NAME = re.compile(
    r"k4flow-v[12]-(auto|manuell|skydd)-(\d{8}-\d{6}-\d{6})-([a-f0-9]{64})\.sqlite"
)
TZ = ZoneInfo("Europe/Stockholm")
AUTO_ERROR = False
FILES = threading.Lock()
WORKER = threading.Lock()
MUTATION = threading.Lock()
RESETTING = threading.Event()
RESET_WAIT = 30


EXTERNAL = Path("/backups")


def external_selected(path):
    try:
        (path.parent / ".external-backups").lstat()
    except FileNotFoundError:
        return False
    return True


def destination(path, external):
    if external:
        if EXTERNAL.is_symlink() or not EXTERNAL.is_dir():
            raise OSError("Backupmappen saknas")
        return EXTERNAL
    directory = path.parent / "backups"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


def folder(path):
    return destination(path, external_selected(path))


def select_folder(path, choice):
    global AUTO_ERROR
    if choice not in ("external", "local"):
        raise ValueError("Välj en giltig backupplats.")
    with FILES:
        directory = destination(path, choice == "external")
        with tempfile.TemporaryFile(dir=directory) as probe:
            probe.write(b"K4Flow")
            probe.flush()
            os.fsync(probe.fileno())
        marker = path.parent / ".external-backups"
        if choice == "external":
            if not external_selected(path):
                marker.touch(mode=0o600, exist_ok=False)
        else:
            marker.unlink(missing_ok=True)
        AUTO_ERROR = False


def checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def listing(path):
    entries = []
    for p in folder(path).iterdir():
        m = NAME.fullmatch(p.name)
        if m and not p.is_symlink() and p.is_file():
            try:
                dt = datetime.strptime(m[2], "%Y%m%d-%H%M%S-%f")
            except ValueError:
                continue
            entries.append(dict(name=p.name, kind=m[1], date=dt))
    return sorted(entries, key=lambda r: r["date"], reverse=True)


def checked(path, name):
    match = NAME.fullmatch(name)
    if not match:
        raise ValueError("Ogiltigt filnamn.")
    file = folder(path) / name
    if file.is_symlink() or not file.is_file() or checksum(file) != match[3]:
        raise ValueError("Kopian saknas eller kontrollsumman stämmer inte.")
    return file


def optional_tables(copy):
    return tuple(name for name in ("sync_control", "year_activity", "year_marks", "cash_charges", "event_notes", "revisions", *archive.TABLES) if copy.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def validate(copy, db):
    if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise ValueError("Kopian är skadad.")
    version = copy.execute("PRAGMA user_version").fetchone()[0]
    if version not in (1, 2):
        raise ValueError("Kopian har fel formatversion.")
    for table in TABLES + (NEW_TABLES if version == 2 else ()) + optional_tables(copy):

        def columns(conn):
            return [tuple(r) for r in conn.execute(f"PRAGMA table_info({table})")]

        # Before 0.6.2 events lacked the nullable Excel source column.
        if table == "events" and columns(copy) == columns(db)[:-1] and columns(db)[-1][1] == "legacy":
            continue
        if not columns(copy) or columns(copy) != columns(db):
            raise ValueError("Kopians tabeller passar inte denna version.")
    if "sync_control" in optional_tables(copy):
        from .wallets import field
        valid={(a,field(spec)) for a,raw in copy.execute("SELECT asset,addresses FROM watches") for spec in raw.split()}
        if any((a,key) not in valid or paused not in (0,1) or queued!=0
               for a,key,paused,queued in copy.execute("SELECT * FROM sync_control")):
            raise ValueError("Kontrollera kopians synkinställningar.")
    if "year_activity" in optional_tables(copy):
        from . import declarations
        declarations.validate(copy)
    archive.validate(copy)
    from . import edits
    if "event_notes" in optional_tables(copy):
        for note in copy.execute("SELECT * FROM event_notes"):
            if note["tag"] not in edits.TAGS or not all(isinstance(note[k],str) for k in ("wallet","note")):
                raise ValueError("Kontrollera journalens anteckningar i kopian.")
    if "revisions" in optional_tables(copy):
        try:
            for log in copy.execute("SELECT * FROM revisions"):
                changes = json.loads(log["payload"])
                if log["asset"] not in ASSETS or log["action"] not in edits.ACTIONS or not isinstance(changes,list) or not changes:
                    raise ValueError
                for old,new in changes:
                    for item in ([old,new] if old is not None else [new]):
                        if item["asset"]!=log["asset"] or item["id"]!=new["id"] or item["tag"] not in edits.TAGS:
                            raise ValueError
                        if not set(edits.FIELDS).issubset(item):
                            raise ValueError
                        edits.defaults(item)
        except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError):
            raise ValueError("Kontrollera ändringshistoriken i kopian.") from None
    if "cash_charges" in optional_tables(copy):
        from .charges import CATEGORIES
        from .ledger import amount
        for row in copy.execute("""SELECT c.*,e.kind FROM cash_charges c LEFT JOIN events e ON e.id=c.event"""):
            if (row["kind"] not in ("Köp", "Sälj") or row["category"] not in CATEGORIES
                    or row["currency"] not in ("SEK", "EUR", "USD")):
                raise ValueError("Kontrollera avgifterna i säkerhetskopian.")
            amount(str(row["amount"]), 2)
    if copy.execute("""SELECT 1 FROM inbox i LEFT JOIN events e ON i.event=e.id
                       WHERE i.event IS NOT NULL AND (e.id IS NULL OR e.cancelled OR i.asset!=e.asset)""").fetchone():
        raise ValueError("Kopian har en bruten koppling till journalen.")
    from .watch import addresses

    for row in copy.execute("SELECT asset,addresses FROM watches"):
        if row["asset"] not in ASSETS or addresses(
            row["asset"], row["addresses"]
        ) != set(row["addresses"].split()):
            raise ValueError("Kontrollera kopians adresser.")
    if copy.execute(
        "SELECT 1 FROM events WHERE asset NOT IN ('BTC','SOL') OR atoms<0 OR fee_atoms<0"
    ).fetchone():
        raise ValueError("Ogiltig journalpost.")
    for asset in ASSETS:
        report(
            copy.execute(
                "SELECT * FROM events WHERE asset=? AND cancelled=0 ORDER BY instant,id",
                (asset,),
            ),
            9999,
        )


def validate_plan(at, days):
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", at):
        raise ValueError("Ange en giltig tid.")
    if not re.fullmatch(r"[0-9]{1,3}", days) or not 1 <= int(days) <= 365:
        raise ValueError("Välj 1–365 dagar.")
    return at, int(days)


def schedule(path):
    try:
        raw = (path.parent / ".backup-plan").read_text()
    except FileNotFoundError:
        return "00:00", 14
    at, _, days = raw.partition(",")
    return validate_plan(at, days)


def save_schedule(path, at, days):
    at, keep = validate_plan(at, days)
    with FILES:
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as tmp:
            tmp.write(f"{at},{keep}")
        try:
            os.replace(tmp.name, path.parent / ".backup-plan")
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def start_timer(connect, path):
    def tick():
        global AUTO_ERROR
        while True:
            try:
                with closing(connect()) as db:
                    create(db, path, "auto")
                AUTO_ERROR = False
            except Exception:
                AUTO_ERROR = True
            threading.Event().wait(60)

    threading.Thread(target=tick, name="daily-backup", daemon=True).start()


def create(db, path, kind="manuell"):
    with FILES:
        now = datetime.now(TZ)
        if kind == "auto":
            at, keep = schedule(path)
            if now.strftime("%H:%M") < at:
                return
            previous = [r for r in listing(path) if r["kind"] == "auto"]
            if previous and previous[0]["date"].date() == now.date():
                return
            if not any(
                db.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone()
                for t in ("events", "watches", "inbox", "incomplete", "year_marks", "year_activity", "originals")
            ):
                return
        with tempfile.TemporaryDirectory(dir=folder(path)) as tmp:
            part = Path(tmp) / "snapshot"
            with closing(sqlite3.connect(part)) as copy:
                copy.row_factory = sqlite3.Row
                db.backup(copy)
                archive.snapshot(db,copy)
                copy.execute("PRAGMA secure_delete=ON")
                copy.execute("DELETE FROM previews")
                from . import syncstate
                for table in syncstate.TEMP:
                    copy.execute(f"DELETE FROM {table}")
                copy.execute("UPDATE sync_control SET queued=0")
                copy.execute("DELETE FROM wallet_moves")
                copy.execute("PRAGMA user_version=2")
                copy.commit()
                copy.execute("VACUUM")
                validate(copy, db)
            part.chmod(0o600)
            name = f"k4flow-v2-{kind}-{now:%Y%m%d-%H%M%S-%f}-{checksum(part)}.sqlite"
            os.replace(part, folder(path) / name)
        if kind == "auto":
            # Keep the pre-0.5 count policy until the user saves a day limit.
            by_age = (path.parent / ".backup-plan").is_file()
            for rank, old in enumerate(previous, 1):
                expired = (now.date() - old["date"].date()).days >= keep
                if (by_age and expired) or (not by_age and rank >= keep):
                    (folder(path) / old["name"]).unlink(missing_ok=True)
        return name


def repair_archive(db,path,name):
    with FILES:
        file = checked(path,name)
        with closing(sqlite3.connect(file.resolve().as_uri()+"?mode=ro&immutable=1",uri=True)) as copy:
            copy.row_factory=sqlite3.Row
            copy.execute("PRAGMA trusted_schema=OFF")
            validate(copy,db)
            with db:
                db.execute("BEGIN IMMEDIATE")
                return archive.repair(db,copy)


def restore(db, path, name):
    from . import dropfolder
    if not WORKER.acquire(False):
        raise ValueError("Bakgrundsarbete pågår. Försök igen om en stund.")
    try:
        file = checked(path, name)
        with closing(
            sqlite3.connect(file.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
        ) as copy:
            copy.row_factory = sqlite3.Row
            copy.execute("PRAGMA trusted_schema=OFF")
            validate(copy, db)
            create(db, path, "skydd")
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("DELETE FROM previews")
                from . import syncstate
                paused=set(db.execute("SELECT asset,account FROM sync_control WHERE paused").fetchall())
                for table in (*syncstate.TEMP,"sync_control"):
                    db.execute(f"DELETE FROM {table}")
                db.execute("DELETE FROM wallet_moves")
                db.execute("DELETE FROM last_reset")
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='alerts'"
                ).fetchone():
                    db.execute("DELETE FROM alerts")
                version = copy.execute("PRAGMA user_version").fetchone()[0]
                dropfolder.reset(db)
                archive.clear(db)
                db.execute("DELETE FROM cash_charges")
                db.execute("DELETE FROM year_activity")
                db.execute("DELETE FROM year_marks")
                db.execute("DELETE FROM revisions")
                db.execute("DELETE FROM event_notes")
                for table in TABLES + NEW_TABLES + optional_tables(copy):
                    db.execute(f"DELETE FROM {table}")
                    if version == 1 and table in NEW_TABLES:
                        continue
                    rows = copy.execute(f"SELECT * FROM {table}")
                    params = ",".join("?" for _ in rows.description)
                    if table == "events" and "legacy" not in [c[0] for c in rows.description]:
                        params += ",NULL"
                    db.executemany(f"INSERT INTO {table} VALUES ({params})", rows)
                # Restoring a pre-pause snapshot must not silently restart requests.
                from .wallets import field
                restored={(a,field(spec)) for a,raw in db.execute("SELECT asset,addresses FROM watches")
                          for spec in raw.split()}
                db.executemany("INSERT OR REPLACE INTO sync_control VALUES(?,?,1,0)",
                               [tuple(r) for r in paused if tuple(r) in restored])
                archive.restore_files(db,copy)
    finally:
        WORKER.release()


def reset(db, path, keep_wallets):
    """Snapshot first. The web mutation lock also excludes concurrent form posts."""
    from . import dropfolder
    # Signal before waiting so network workers yield between requests.
    # MUTATION serializes all reset requests, including during this wait.
    RESETTING.set()
    acquired = False
    try:
        acquired = WORKER.acquire(timeout=RESET_WAIT)
        if not acquired:
            raise ValueError("Synken kunde inte pausas inom 30 sekunder. Inget har rensats.")
        create(db, path, "skydd")
        with db:
            db.execute("BEGIN IMMEDIATE")
            dropfolder.reset(db)
            archive.clear(db)
            from . import syncstate
            for table in TABLES + NEW_TABLES + syncstate.TEMP + ("sync_control","previews", "year_activity", "year_marks", "cash_charges", "wallet_moves", "revisions", "event_notes"):
                if keep_wallets and table in ("wallets", "watches","sync_control"):
                    continue
                db.execute(f"DELETE FROM {table}")
            db.execute("DELETE FROM last_reset")
            db.execute("INSERT INTO last_reset VALUES (?,?)",
                       (datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"), int(keep_wallets)))
            if keep_wallets:
                db.execute("UPDATE watches SET success=NULL,failed=0")
                db.execute("UPDATE wallets SET atoms=NULL,observed=NULL")
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='alerts'").fetchone():
                db.execute("DELETE FROM alerts")
    finally:
        RESETTING.clear()
        if acquired:
            WORKER.release()
