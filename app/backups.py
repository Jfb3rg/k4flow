"""Local, single-worker SQLite snapshots. Never replace a live database file."""

import hashlib
import json
import os
import re
import sqlite3
import shutil
import tempfile
import threading
from contextlib import closing, contextmanager
from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .ledger import ASSETS, report
from . import archive, backup_crypto

TABLES = ("events", "watches", "inbox", "evidence", "receipts", "quotes", "price_retry")
NEW_TABLES = ("wallets", "incomplete")
NAME = re.compile(
    r"k4flow-v[12]-(auto|manuell|skydd)-(\d{8}-\d{6}-\d{6})-([a-f0-9]{64})\.(sqlite|k4enc)"
)
TZ = ZoneInfo("Europe/Stockholm")
AUTO_ERROR = False
FILES = threading.RLock()
WORKER = threading.Lock()
MUTATION = threading.Lock()
RESETTING = threading.Event()
RESET_WAIT = 30


EXTERNAL = Path("/backups")


class UpgradeBlocked(ValueError):
    pass


def work_area(path):
    return tempfile.TemporaryDirectory(dir=path.parent, prefix=".k4flow-work-")


def cleanup(path):
    # Called once before the single worker starts. Only remove our private
    # temporary directories, never follow named links or delete backup files.
    for entry in path.parent.glob(".k4flow-work-*"):
        if (
            re.fullmatch(r"\.k4flow-work-[a-z0-9_]{8}", entry.name)
            and not entry.is_symlink()
            and entry.is_dir()
            and entry.stat().st_uid == os.getuid()
        ):
            shutil.rmtree(entry)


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
    if directory.is_symlink():
        raise OSError("Kontrollera backupmappen.")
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
                size=p.stat().st_size
            except (ValueError,FileNotFoundError):
                continue
            entries.append(dict(name=p.name, kind=m[1], date=dt, encrypted=m[4]=="k4enc", size=size))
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
    return tuple(name for name in ("fee_reviews","event_checks","flow_files","revx_links", "fee_confirmations", "past_accounts", "adjustment_reviews", "swaps", "fx_checks", "sync_control", "year_activity", "year_marks", "cash_charges", "event_notes", "revisions", "doc_facts","review_log",*archive.TABLES) if copy.execute(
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
    if "swaps" in optional_tables(copy):
        from . import exchanges
        if "fx_checks" not in optional_tables(copy):
            raise ValueError("Kopians växlingsuppgifter saknas.")
        exchanges.validate(copy)
    elif "fx_checks" in optional_tables(copy):
        raise ValueError("Kopians byten saknas.")
    extra={"fee_confirmations","past_accounts","adjustment_reviews"}.intersection(optional_tables(copy))
    if extra:
        from . import past
        if len(extra)!=3:
            raise ValueError("Kopians tidigare konton eller granskningar saknas.")
        past.validate(copy)
    review_tables = {"event_checks","fee_reviews"}.intersection(optional_tables(copy))
    if review_tables:
        if len(review_tables)!=2 or not extra:
            raise ValueError("Kopians verifieringar är ofullständiga.")
        from . import verification
        verification.validate(copy)
    if "flow_files" in optional_tables(copy):
        from . import flows
        flows.load(copy)
    if "revx_links" in optional_tables(copy):
        from . import revx_links
        revx_links.validate(copy)
    archive.validate(copy)
    observations = {"doc_facts","review_log"}.intersection(optional_tables(copy))
    if observations:
        from . import inspection
        if len(observations)!=2:
            raise ValueError("Kopians dokumentanalys är ofullständig.")
        inspection.validate(copy)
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
                        if "fx" in item:
                            from . import exchanges
                            value = item["fx"]
                            evidence = {"fx_later": True} if value=="later" else {"fx_date": value}
                            if not value or exchanges.settlement(evidence,item["kind"],item["currency"],item["stamp"],
                                item["verified"],datetime.now(TZ).date()) != value:
                                raise ValueError
        except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError):
            raise ValueError("Kontrollera ändringshistoriken i kopian.") from None
    if "cash_charges" in optional_tables(copy):
        from .charges import CATEGORIES
        from .ledger import amount
        for row in copy.execute("""SELECT c.*,e.kind FROM cash_charges c LEFT JOIN events e ON e.id=c.event"""):
            if (row["kind"] not in ("Köp", "Sälj") or row["category"] not in CATEGORIES
                    or row["currency"] not in ("SEK", "EUR", "USD", "NOK", "DKK")):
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


def limits(weeks, months):
    if (
        not all(re.fullmatch(r"[0-9]{1,3}", v) for v in (weeks, months))
        or int(weeks) > 52
        or int(months) > 120
    ):
        raise ValueError("Välj 0–52 veckor och 0–120 månader.")
    return int(weeks), int(months)


def plan(path):
    try:
        fields = (path.parent / ".backup-plan").read_text().split(",")
    except FileNotFoundError:
        return "00:00", 14, 0, 0
    if len(fields) == 2:
        fields.extend(("0", "0"))
    if len(fields) != 4:
        raise ValueError("Kontrollera schemat.")
    return (*validate_plan(*fields[:2]), *limits(*fields[2:]))


def schedule(path):
    return plan(path)[:2]


def expired_entries(previous, today, days, weeks, months):
    # The current day already represents its week and month. Keep one
    # representative from each of the requested preceding calendar periods.
    monday = today - timedelta(days=today.weekday())
    seen_weeks, seen_months = set(), set()
    for entry in previous:
        day = entry["date"].date()
        if day >= today or entry["kind"] != "auto":
            continue
        week = (monday - day).days
        week = (week + 6) // 7
        month = (today.year - day.year) * 12 + today.month - day.month
        retain = (
            (today - day).days < days
            or (0 < week <= weeks and week not in seen_weeks)
            or (0 < month <= months and month not in seen_months)
        )
        seen_weeks.add(week)
        seen_months.add(month)
        if not retain:
            yield entry


def save_schedule(path, at, days, weeks="0", months="0"):
    at, keep = validate_plan(at, days)
    w, m = limits(weeks, months)
    with FILES:
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as tmp:
            tmp.write(f"{at},{keep},{w},{m}")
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


def create(db, path, kind="manuell", *, phrase=""):
    with FILES:
        now = datetime.now(TZ)
        if kind == "auto":
            at, keep, weeks, months = plan(path)
            if now.strftime("%H:%M") < at:
                return
            previous = [r for r in listing(path) if r["kind"] == "auto"]
            if any(entry["date"].date() == now.date() for entry in previous):
                return
            if not any(
                db.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone()
                for t in (
                    "events",
                    "watches",
                    "inbox",
                    "incomplete",
                    "year_marks",
                    "year_activity",
                    "originals",
                    "flow_files",
                    "revx_links",
                )
            ):
                return
        if db.in_transaction:
            raise ValueError("Vänta tills journalen har sparats.")
        secret = (
            backup_crypto.password(phrase)
            if phrase
            else backup_crypto.mounted() if backup_crypto.enabled(path) else None
        )
        target = folder(path)
        # Keep plaintext off the external volume when encryption is active.
        with tempfile.TemporaryDirectory(dir=target) as tmp, work_area(path) as local:
            stage = Path(tmp)
            part = (Path(local) if secret else stage) / "snapshot"
            with closing(sqlite3.connect(part)) as copy:
                copy.row_factory = sqlite3.Row
                # The copied journal pins the list of content hashes. Each
                # original is verified against that list, without holding a
                # read lock on the live journal throughout the archive scan.
                db.backup(copy)
                archive.snapshot(db, copy)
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
            suffix = "sqlite"
            if secret:
                encrypted = stage / "encrypted"
                backup_crypto.encrypt(part, encrypted, secret)
                verified = Path(local) / "verify"
                backup_crypto.decrypt(encrypted, verified, secret)
                if checksum(part) != checksum(verified):
                    raise ValueError("Kunde inte verifiera den krypterade kopian.")
                part, suffix = encrypted, "k4enc"
            part.chmod(0o600)
            name = f"k4flow-v2-{kind}-{now:%Y%m%d-%H%M%S-%f}-{checksum(part)}.{suffix}"
            with part.open("rb") as saved:
                os.fsync(saved.fileno())
            os.replace(part, target / name)
        if kind == "auto":
            expired = (
                expired_entries(previous, now.date(), keep, weeks, months)
                if (path.parent / ".backup-plan").is_file()
                else previous[keep - 1 :]
            )
            for old in expired:
                (target / old["name"]).unlink(missing_ok=True)
        return name


@contextmanager
def opened(db, path, name, phrase=""):
    with FILES, work_area(path) as tmp:
        file = checked(path, name)
        if name.endswith(".k4enc"):
            plain = Path(tmp) / "copy"
            backup_crypto.decrypt(
                file, plain, backup_crypto.password(phrase) if phrase else backup_crypto.mounted()
            )
            file = plain
        with closing(sqlite3.connect(file.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as copy:
            copy.row_factory = sqlite3.Row
            copy.execute("PRAGMA trusted_schema=OFF")
            validate(copy, db)
            yield copy


def repair_archive(db, path, name, phrase=""):
    with opened(db, path, name, phrase) as copy, db:
        db.execute("BEGIN IMMEDIATE")
        return archive.repair(db, copy)


def install(db, copy, *, trial=False):
    from . import dropfolder

    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM previews")
        from . import syncstate

        paused = set(db.execute("SELECT asset,account FROM sync_control WHERE paused").fetchall())
        for table in (*syncstate.TEMP, "sync_control"):
            db.execute(f"DELETE FROM {table}")
        db.execute("DELETE FROM wallet_moves")
        db.execute("DELETE FROM last_reset")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='alerts'").fetchone():
            db.execute("DELETE FROM alerts")
        version = copy.execute("PRAGMA user_version").fetchone()[0]
        if not trial:
            dropfolder.reset(db)
        archive.clear(db)
        db.execute("DELETE FROM doc_facts")
        db.execute("DELETE FROM review_log")
        # Copies made before 0.23.2 have no decisions. Old ones must not follow a replaced journal.
        db.execute("DELETE FROM fee_reviews")
        db.execute("DELETE FROM event_checks")
        db.execute("DELETE FROM flow_files")
        db.execute("DELETE FROM revx_links")
        db.execute("DELETE FROM fee_confirmations")
        db.execute("DELETE FROM past_accounts")
        db.execute("DELETE FROM adjustment_reviews")
        db.execute("DELETE FROM swaps")
        db.execute("DELETE FROM fx_checks")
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

        restored = {
            (a, field(spec))
            for a, raw in db.execute("SELECT asset,addresses FROM watches")
            for spec in raw.split()
        }
        db.executemany(
            "INSERT OR REPLACE INTO sync_control VALUES(?,?,1,0)",
            [tuple(r) for r in paused if tuple(r) in restored],
        )
        archive.restore_files(db, copy)


def restore(db, path, name, phrase=""):
    if not WORKER.acquire(False):
        raise ValueError("Bakgrundsarbete pågår. Försök igen om en stund.")
    try:
        with opened(db, path, name, phrase) as copy:
            create(db, path, "skydd")
            install(db, copy)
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
            for table in TABLES + NEW_TABLES + syncstate.TEMP + ("doc_facts","review_log","fee_reviews","event_checks","flow_files","revx_links","fee_confirmations","past_accounts","adjustment_reviews","swaps","fx_checks","sync_control","previews", "year_activity", "year_marks", "cash_charges", "wallet_moves", "revisions", "event_notes"):
                if keep_wallets and table in ("past_accounts","wallets", "watches","sync_control"):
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


def protect(db, path):
    try:
        create(db, path, "skydd")
    except (OSError, sqlite3.Error, ValueError, ArithmeticError, TypeError) as exc:
        raise ValueError(
            "Ingen ändring gjordes. Kontrollera backupmappen, krypteringen och dokumentarkivet. Skyddskopian kunde inte skapas."
        ) from exc


def before_migration(db, path, initialize):
    """Upgrade an isolated copy first. Keep the original untouched on failure."""
    # The clone must see the same sibling arkiv/ directory for read-only snapshotting.
    with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
        with closing(sqlite3.connect(tmp.name)) as clone:
            db.backup(clone)
        with closing(initialize(Path(tmp.name))) as upgraded:
            protect(upgraded, path)


def trial(db, path, name, phrase=""):
    from .web import initialize

    with opened(db, path, name, phrase) as copy, work_area(path) as tmp:
        location = Path(tmp) / "journal.sqlite"
        with closing(initialize(location)) as target:
            install(target, copy, trial=True)
        with closing(initialize(location)) as restored:
            if restored.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Provåterställningen misslyckades.")
            docs = 0
            for (key,) in restored.execute("SELECT digest FROM originals"):
                archive.read(restored, key)
                docs += 1
            balances = {}
            for asset in ASSETS:
                events = restored.execute(
                    "SELECT * FROM events WHERE asset=? AND cancelled=0 ORDER BY instant,id", (asset,)
                )
                balances[asset] = report(events, 9999)["qty"]
            count = restored.execute("SELECT count(*) FROM events WHERE NOT cancelled").fetchone()[0]
            return count, docs, balances


def documents(db, path, name, phrase=""):
    from zipfile import ZipFile, ZIP_DEFLATED
    from .reports import path_for

    result = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
    try:
        with opened(db, path, name, phrase) as copy, ZipFile(result, "w", compression=ZIP_DEFLATED) as z:
            if "originals" not in optional_tables(copy):
                raise ValueError("Den här kopian saknar dokumentarkiv.")
            index = []
            for row in copy.execute("SELECT * FROM originals ORDER BY saved,digest"):
                entry = dict(row)
                key = row["digest"]
                entry["file"] = path_for(len(index) + 1, row["name"])
                data = copy.execute("SELECT data FROM original_bytes WHERE digest=?", (key,)).fetchone()[0]
                z.writestr(entry["file"], data)
                entry["links"] = [
                    dict(r)
                    for r in copy.execute("SELECT kind,ref FROM original_links WHERE digest=?", (key,))
                ]
                index.append(entry)
            if not index:
                raise ValueError("Kopian innehåller inga sparade original.")
            z.writestr("Dokumentregister.json", json.dumps(index, ensure_ascii=False, indent=2))
        result.seek(0)
        return result
    except BaseException:
        result.close()
        raise
