"""Optional read-only import folder. Clean, unambiguous rows go to the inbox only.

Files are never written, moved or followed through symlinks. A file is read only
after its metadata is unchanged across two scans. Anything ambiguous (conflicts,
review rows, partial months, legacy worksheets, links to existing inbox rows) is
left for a manual import and causes no inbox writes. Nothing is logged.
"""

import hashlib
import os
import stat
import threading
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import backups, imports, readers

TZ = ZoneInfo("Europe/Stockholm")
EXTERNAL = Path("/imports")
CHOICES = ("off", "local", "external")
SUFFIXES = (".csv", ".xlsx")
LEGACY = ("Krypto-K4", "BTC-Declaration")
INTERVAL = 30
MAX_FILES = 20
HISTORY = 50
# Status codes stored in history; the UI maps them to text.
IMPORTED, MANUAL, UNREADABLE, EMPTY = "imported", "manual", "unreadable", "empty"

_STATE = threading.Lock()
_PENDING = {}  # (folder, name) -> signature seen on the previous scan
_DONE = {}     # (folder, name) -> signature already handled


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS dropfolder_settings (
        key TEXT PRIMARY KEY, value TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS dropfolder_files (
        digest TEXT PRIMARY KEY, name TEXT, status TEXT, rows INTEGER DEFAULT 0,
        seen TEXT)""")


def _setting(db, key, default=None):
    row = db.execute("SELECT value FROM dropfolder_settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def _put(db, key, value):
    db.execute("""INSERT INTO dropfolder_settings VALUES(?,?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (key, value))


def _now():
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


def choice(db):
    value = _setting(db, "choice", "off")
    return value if value in CHOICES else "off"


def directory(path, selected):
    if selected == "external":
        return EXTERNAL
    if selected == "local":
        return Path(path).parent / "import"
    return None


def _usable(folder):
    try:
        info = folder.lstat()
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and os.access(folder, os.R_OK | os.X_OK)


def _clear_memory():
    with _STATE:
        _PENDING.clear()
        _DONE.clear()


def configure(db, path, selected):
    """Save 'off', 'local' or 'external'. Raises ValueError for an unusable folder."""
    if selected not in CHOICES:
        raise ValueError("Välj en giltig importmapp.")
    folder = directory(path, selected)
    if selected == "local" and not folder.exists() and not folder.is_symlink():
        folder.mkdir(mode=0o700)
    if folder is not None and not _usable(folder):
        raise ValueError("Importmappen saknas eller kan inte läsas.")
    with db:
        db.execute("BEGIN IMMEDIATE")
        _put(db, "choice", selected)
        _put(db, "error", "")
    _clear_memory()


def view(db, path):
    selected = choice(db)
    folder = directory(path, selected)
    recent = [dict(r) if hasattr(r, "keys") else dict(zip(("name", "status", "rows", "seen"), r))
              for r in db.execute("""SELECT name,status,rows,seen FROM dropfolder_files
                                    ORDER BY seen DESC, rowid DESC LIMIT 10""")]
    return {
        "choice": selected,
        "folder": str(folder) if folder else "",
        "available": bool(folder and _usable(folder)),
        "external_available": _usable(EXTERNAL),
        "last_scan": _setting(db, "last_scan", ""),
        "error": _setting(db, "error", "") or "",
        "latest": recent[0] if recent else None,
        "recent": recent,
        "imported_rows": db.execute(
            "SELECT coalesce(sum(rows),0) FROM dropfolder_files WHERE status=?", (IMPORTED,)
        ).fetchone()[0],
    }


def reset(db):
    """Clear configuration and history. Call inside the caller's restore/reset."""
    schema(db)
    db.execute("DELETE FROM dropfolder_settings")
    db.execute("DELETE FROM dropfolder_files")
    _clear_memory()


def _signature(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _candidates(folder):
    found = []
    with os.scandir(folder) as entries:
        for entry in entries:
            name = entry.name
            if name.startswith((".", "~$")) or not name.lower().endswith(SUFFIXES):
                continue
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                found.append((name, _signature(info)))
    return sorted(found)


def _read(folder, name, signature):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(os.path.join(folder, name), flags)
    with os.fdopen(fd, "rb") as f:
        before = os.fstat(f.fileno())
        if not stat.S_ISREG(before.st_mode) or _signature(before) != signature:
            return None
        data = f.read(readers.MAX_BYTES + 1)
        if _signature(os.fstat(f.fileno())) != signature or len(data) != signature[2]:
            return None
    return data


def _clean(rows):
    return all(r["status"] == "Ny" for r in rows)


def _ingest(db, name, digest, data):
    """Return status, rows. Runs with MUTATION and WORKER held."""
    try:
        records = readers.parse(data, name)
    except Exception:
        records = None
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM dropfolder_files WHERE digest=?", (digest,)).fetchone():
            return None, 0
        dry = None
        if records is None:
            status = UNREADABLE
        elif (len(records) > 5000 or any(
                r.get("source") in LEGACY or r.get("kind") == "Justering" or r.get("month")
                or r.get("both") or r.get("precision") or r.get("review") for r in records)):
            status = MANUAL
        else:
            status = None
            try:
                dry = imports.preview(db, records, False)
            except Exception:
                pass
        fresh = [rec for rec, row in zip(records or (), dry or ())
                 if row["status"] == "Ny"]
        if status is not None:
            count = 0
        elif (dry is None or len(dry) != len(records) or not fresh
                or any(row["status"] not in ("Ny", "Redan inläst") for row in dry)):
            status, count = (EMPTY if dry and not fresh and all(
                row["status"] == "Redan inläst" for row in dry) else MANUAL), 0
        else:
            if len(fresh) != len(records) and not _clean(imports.preview(db, fresh, False)):
                status, count = MANUAL, 0
            else:
                saved = imports.preview(db, fresh, True)
                if len(saved) != len(fresh) or not _clean(saved):
                    raise RuntimeError("unclean")
                status, count = IMPORTED, len(saved)
        db.execute("INSERT INTO dropfolder_files VALUES(?,?,?,?,?)",
                   (digest, name, status, count, _now()))
        db.execute("""DELETE FROM dropfolder_files WHERE rowid NOT IN (
            SELECT rowid FROM dropfolder_files ORDER BY seen DESC, rowid DESC LIMIT ?)
            AND status!=?""", (HISTORY, IMPORTED))
    return status, count


def scan(db, path):
    """One pass. Returns the number of files handled. Never raises for folder problems."""
    schema(db)
    selected = choice(db)
    folder = directory(path, selected)
    if folder is None or backups.RESETTING.is_set():
        return 0
    if not _usable(folder):
        with db:
            _put(db, "error", "folder")
        return 0
    try:
        listed = _candidates(folder)
    except OSError:
        with db:
            _put(db, "error", "folder")
        return 0
    handled = 0
    ready = []
    with _STATE:
        present = {(str(folder), n) for n, _ in listed}
        for table in (_PENDING, _DONE):
            for key in [k for k in table if k not in present]:
                del table[key]
        for name, sig in listed:
            key = (str(folder), name)
            if _DONE.get(key) == sig:
                continue
            if _PENDING.get(key) == sig:
                ready.append((name, sig))
            else:
                _PENDING[key] = sig
    error = ""
    for name, sig in ready[:MAX_FILES]:
        if backups.RESETTING.is_set():
            break
        failure = "size" if sig[2] > readers.MAX_BYTES else "blank" if not sig[2] else None
        try:
            data = b"" if failure else _read(folder, name, sig)
        except OSError:
            failure, data = "unreadable", b""
        if data is None:
            with _STATE:
                _PENDING.pop((str(folder), name), None)
            continue
        digest = hashlib.sha256(os.fsencode(name) + repr(sig).encode() if failure else data).hexdigest()
        if db.execute("SELECT 1 FROM dropfolder_files WHERE digest=?", (digest,)).fetchone():
            with _STATE:
                _DONE[(str(folder), name)] = sig
            continue
        if not backups.MUTATION.acquire(False):
            break
        try:
            if not backups.WORKER.acquire(False):
                break
            try:
                if backups.RESETTING.is_set() or choice(db) != selected:
                    break
                if failure:
                    with db:
                        db.execute("INSERT OR IGNORE INTO dropfolder_files VALUES(?,?,?,0,?)",
                                   (digest, name, failure, _now()))
                else:
                    _ingest(db, name, digest, data)
                handled += 1
            except Exception:
                error = "import"
                with db:
                    db.execute("INSERT OR IGNORE INTO dropfolder_files VALUES(?,?,?,0,?)",
                               (digest, name, MANUAL, _now()))
            finally:
                backups.WORKER.release()
        finally:
            backups.MUTATION.release()
        with _STATE:
            _DONE[(str(folder), name)] = sig
            _PENDING.pop((str(folder), name), None)
    with db:
        _put(db, "last_scan", _now())
        _put(db, "error", error)
    return handled


def start(connect, path, interval=INTERVAL, *, stop=None):
    if stop is None:
        stop = threading.Event()

    def tick():
        while not stop.is_set():
            try:
                with closing(connect()) as db:
                    scan(db, path)
            except Exception:
                pass
            stop.wait(interval)

    thread = threading.Thread(target=tick, name="import-folder", daemon=True)
    thread.start()
    return thread
