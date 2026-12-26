"""Private originals. Metadata lives in the journal, bytes in an attached SQLite file."""

from collections import defaultdict
from datetime import datetime
import hashlib
from pathlib import Path
import re
import secrets
import sqlite3
import unicodedata
from zoneinfo import ZoneInfo
from zipfile import ZipFile, BadZipFile
from io import BytesIO

from . import imports, readers

TZ = ZoneInfo("Europe/Stockholm")
TABLES = ("originals", "original_links")
IMAGE = (".jpg", ".jpeg", ".png", ".pdf")
TYPES = {".pdf": "PDF", ".jpg": "Bild", ".jpeg": "Bild", ".png": "Bild", ".csv": "CSV", ".xlsx": "Excel"}
ERROR = "Arkivet kan inte läsas. Kontrollera sökvägen, rättigheterna och säkerhetskopian."


def schema(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS originals(
        digest TEXT PRIMARY KEY, name TEXT, size INTEGER, saved TEXT, provider TEXT,
        year TEXT, asset TEXT, applied INTEGER DEFAULT 0)"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS original_links(
        digest TEXT, kind TEXT, ref TEXT, PRIMARY KEY(digest,kind,ref))"""
    )
    db.execute("CREATE TABLE IF NOT EXISTS vault_id (id TEXT PRIMARY KEY)")


def attach(db, create=False):
    root = Path(db.execute("PRAGMA database_list").fetchone()[2]).parent / "arkiv"
    identity = db.execute("SELECT id FROM vault_id").fetchone()
    attached = next((Path(r[2]) for r in db.execute("PRAGMA database_list") if r[1] == "vault"), None)
    if attached:
        if identity and attached.name == identity[0] + ".sqlite":
            return
        db.execute("DETACH DATABASE vault")
    if not identity and not create:
        raise ValueError(ERROR)
    if root.is_symlink():
        raise ValueError(ERROR)
    if not identity:
        root.mkdir(mode=0o700, exist_ok=True)
        identity = (secrets.token_hex(16),)
        db.execute("INSERT INTO vault_id VALUES(?)", identity)
        new = True
    else:
        new = False
    if not re.fullmatch("[a-f0-9]{32}", identity[0]):
        raise ValueError(ERROR)
    path = root / (identity[0] + ".sqlite")
    if path.is_symlink() or (not new and not path.is_file()):
        raise ValueError(ERROR)
    db.execute("ATTACH DATABASE ? AS vault", (str(path),))
    if new:
        path.chmod(0o600)
        db.execute("CREATE TABLE vault.files (digest TEXT PRIMARY KEY, data BLOB NOT NULL)")
    db.execute("PRAGMA vault.secure_delete=ON")


def fingerprint(data):
    return hashlib.sha256(data).hexdigest()


def inspect(name, data):
    name = name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    suffix = Path(name).suffix.lower()
    if not name or not name.isprintable() or len(name) > 200 or suffix not in TYPES:
        raise ValueError("Välj PDF, PNG, JPG, CSV eller XLSX med ett kort filnamn.")
    if not data or len(data) > readers.MAX_BYTES:
        raise ValueError("Filen är tom eller större än 20 MB.")
    magic = {
        ".pdf": b"%PDF-",
        ".png": b"\x89PNG\r\n\x1a\n",
        ".jpg": b"\xff\xd8\xff",
        ".jpeg": b"\xff\xd8\xff",
        ".xlsx": b"PK\x03\x04",
    }
    if suffix in magic and not data.startswith(magic[suffix]):
        raise ValueError("Filens innehåll stämmer inte med filtypen.")
    if suffix == ".xlsx":
        try:
            with ZipFile(BytesIO(data)) as book:
                if "xl/workbook.xml" not in book.namelist():
                    raise ValueError("Välj en XLSX-arbetsbok.")
        except BadZipFile as exc:
            raise ValueError("Excel-filen är skadad.") from exc
    if suffix == ".csv" and (
        data.startswith(tuple(magic.values()))
        or (b"\0" in data and not data.startswith((b"\xff\xfe", b"\xfe\xff")))
    ):
        raise ValueError("Välj en CSV-textfil.")
    return name


def info(db, key):
    row = db.execute("SELECT * FROM originals WHERE digest=?", (key,)).fetchone()
    if not row:
        raise ValueError("Dokumentet finns inte längre.")
    return dict(row)


def read(db, key):
    meta = info(db, key)
    attach(db)
    row = db.execute("SELECT data FROM vault.files WHERE digest=?", (key,)).fetchone()
    if not row or len(row[0]) != meta["size"] or fingerprint(row[0]) != key:
        raise ValueError(ERROR)
    return meta["name"], row[0]


def fields(form):
    source = form.get("provider", "").strip()
    year, asset = form.get("docyear", ""), form.get("docasset", "")
    if (
        len(source) > 60
        or not source.isprintable()
        and source
        or year
        and year not in map(str, range(2009, datetime.now(TZ).year + 1))
        or asset
        and asset not in readers.PLACES
    ):
        raise ValueError("Kontrollera år, tillgång och handelsplats.")
    return source, year, asset


def save(db, name, data, form=None):
    name = inspect(name, data)
    key = fingerprint(data)
    if db.execute("SELECT 1 FROM originals WHERE digest=?", (key,)).fetchone():
        attach(db)
        row = db.execute("SELECT data FROM vault.files WHERE digest=?", (key,)).fetchone()
        if not row or fingerprint(row[0]) != key:
            db.execute("INSERT OR REPLACE INTO vault.files VALUES(?,?)", (key, data))
            db.execute("UPDATE originals SET size=? WHERE digest=?", (len(data), key))
        return key, False
    values = fields(form or {})
    attach(db, True)
    db.execute("INSERT INTO vault.files VALUES (?,?)", (key, data))
    db.execute(
        "INSERT INTO originals VALUES(?,?,?,?,?,?,?,0)",
        (key, name, len(data), datetime.now(TZ).strftime("%Y-%m-%d %H:%M"), *values),
    )
    return key, True


def link(db, key, kind, ref):
    db.execute("INSERT OR IGNORE INTO original_links VALUES(?,?,?)", (key, kind, str(ref)))


def record_import(db, key, records, applied, prior=None):
    if not key:
        return
    info(db, key)
    if prior is not None:
        for (event,) in db.execute("SELECT id FROM events WHERE id>?", (prior,)):
            link(db, key, "event", event)
    reviewed = imports.saved_reviews(db,records) if prior is None else {}
    for position,r in enumerate(records):
        when = r.get("month") or datetime.fromtimestamp(r["timestamp"], TZ).date().isoformat()
        link(db, key, "period", when[:4] + "-" + r["asset"])
        if prior is not None:
            continue
        row = dict(r)
        row.pop("origin", None)
        row.pop("line", None)
        fp = imports.digest([row["source"], row["asset"], row["ref"] or row["txid"] or imports.digest(row)])
        if db.execute(
            "SELECT 1 FROM receipts WHERE fingerprint=? AND digest=?", (fp, imports.digest(row))
        ).fetchone():
            link(db, key, "receipt", fp)
        elif position in reviewed:
            link(db, key, "incomplete", reviewed[position])
    provider = ", ".join(sorted(set(r["source"] for r in records)))[:60]
    accepted = (
        prior is not None
        or bool(applied)
        and all(r["status"] in ("Ny", "Kopplas", "Behöver granskas", "Redan inläst") for r in applied)
    )
    db.execute(
        """UPDATE originals SET provider=CASE WHEN provider='' THEN ? ELSE provider END,
                  applied=max(applied,?) WHERE digest=?""",
        (provider, int(accepted), key),
    )


def linked(db):
    # A receipt fingerprint survives replacement of a synthetic transaction id.
    rows = db.execute(
        """SELECT DISTINCT l.digest,e.id FROM original_links l
        LEFT JOIN receipts r ON l.kind='receipt' AND r.fingerprint=l.ref
        LEFT JOIN inbox i ON i.asset=r.asset AND i.txid=r.txid
        JOIN events e ON e.id=CASE WHEN l.kind='event' THEN l.ref ELSE i.event END
        WHERE NOT e.cancelled AND NOT EXISTS (SELECT 1 FROM original_links x
        WHERE x.digest=l.digest AND x.kind='exclude' AND x.ref=CAST(e.id AS TEXT))"""
    )
    result = defaultdict(set)
    for key, event in rows:
        result[event].add(key)
    return result


def event_docs(db):
    names = {r[0]: r[1] for r in db.execute("SELECT digest,name FROM originals")}
    return {event: sorted((key, names[key]) for key in keys) for event, keys in linked(db).items()}


def manage(db, key, form):
    info(db, key)
    op = form["action"]
    if op == "edit":
        db.execute("UPDATE originals SET provider=?,year=?,asset=? WHERE digest=?", (*fields(form), key))
    elif op == "delete":
        if form.get("confirm") != "yes":
            raise ValueError("Bekräfta borttagningen av originalet.")
        attach(db)
        db.execute("DELETE FROM vault.files WHERE digest=?", (key,))
        db.execute("DELETE FROM original_links WHERE digest=?", (key,))
        db.execute("DELETE FROM originals WHERE digest=?", (key,))
    elif op in ("link", "unlink"):
        event = form.get("event", "")
        if not db.execute("SELECT 1 FROM events WHERE id=? AND NOT cancelled", (event,)).fetchone():
            raise ValueError("Välj en aktiv journalpost.")
        event = str(int(event))
        db.execute(
            "DELETE FROM original_links WHERE digest=? AND ref=? AND kind IN ('event','exclude')",
            (key, event),
        )
        link(db, key, "event" if op == "link" else "exclude", event)
    else:
        raise ValueError("Välj en åtgärd.")


def catalogue(db, args):
    events = {
        r["id"]: dict(r)
        for r in db.execute(
            """SELECT id,stamp,asset,kind,sek FROM events
              WHERE NOT cancelled ORDER BY instant DESC,id DESC"""
        )
    }
    selected = args.get("event", type=int)
    if selected and selected not in events:
        raise ValueError("Journalposten finns inte längre.")
    linked_ids = linked(db)
    docs = {
        r["digest"]: dict(r, events=[], periods=set(), type=TYPES[Path(r["name"]).suffix.lower()])
        for r in db.execute("SELECT * FROM originals ORDER BY saved DESC,rowid DESC")
    }
    for row in docs.values():
        if row["year"] or row["asset"]:
            row["periods"].add((row["year"], row["asset"]))
    for key, period in db.execute("SELECT digest,ref FROM original_links WHERE kind='period'"):
        docs[key]["periods"].add(tuple(period.split("-", 1)))
    for event, entry in events.items():
        for key in linked_ids.get(event, ()):
            docs[key]["events"].append(entry)
            docs[key]["periods"].add((entry["stamp"][:4], entry["asset"]))
    year, asset = args.get("year", ""), args.get("asset", "")

    def matches(y, a):
        return (not year or year == y) and (not asset or asset == a)

    q = args.get("q", "").casefold().strip()
    provider = args.get("source", "")
    items = [
        d
        for d in docs.values()
        if (not provider or provider == d["provider"])
        and (not q or q in (d["name"] + " " + d["provider"]).casefold())
        and (not year and not asset or any(matches(y, a) for y, a in d["periods"]))
        and (not args.get("free") or not d["events"])
    ]
    missing = [
        e
        for e in events.values()
        if e["kind"] in ("Köp", "Sälj")
        and matches(e["stamp"][:4], e["asset"])
        and not linked_ids.get(e["id"])
    ]
    return dict(
        items=items,
        providers=sorted({d["provider"] for d in docs.values() if d["provider"]}),
        missing=missing,
        selected=events.get(selected),
        events=events,
        total=len(docs),
        size=sum(d["size"] for d in docs.values()),
        current=datetime.now(TZ).year,
    )


def snapshot(db, copy):
    copy.execute("CREATE TABLE original_bytes (digest TEXT PRIMARY KEY,data BLOB NOT NULL)")
    for (key,) in copy.execute("SELECT digest FROM originals"):
        try:
            copy.execute("INSERT INTO original_bytes VALUES(?,?)", (key, read(db, key)[1]))
        except ValueError as exc:
            raise ValueError(
                f"Kan inte kopiera {info(db,key)['name']}. Kontrollera arkivmappen eller reparera från en tidigare kopia."
            ) from exc


def validate(copy):
    expected = {*TABLES, "original_bytes"}
    present = {r[0] for r in copy.execute("SELECT name FROM sqlite_master WHERE type='table'")} & expected
    if not present:
        return
    if expected != present:
        raise ValueError(ERROR)
    for row in copy.execute("SELECT provider,year,asset,applied FROM originals"):
        if (
            not all(isinstance(v, str) for v in tuple(row)[:3])
            or row[3] not in (0, 1)
            or row[2] not in ("", "BTC", "SOL")
            or row[1]
            and not re.fullmatch("[0-9]{4}", row[1])
        ):
            raise ValueError(ERROR)
    if copy.execute(
        """SELECT 1 FROM original_links l LEFT JOIN originals o USING(digest)
                      WHERE o.digest IS NULL OR l.kind NOT IN ('period','event','receipt','incomplete','exclude')
                      OR (l.kind='period' AND l.ref NOT GLOB '[0-9][0-9][0-9][0-9]-???')"""
    ).fetchone():
        raise ValueError(ERROR)
    if (
        copy.execute("SELECT count(*) FROM originals").fetchone()[0]
        != copy.execute("SELECT count(*) FROM original_bytes").fetchone()[0]
    ):
        raise ValueError(ERROR)
    for key, name, size, data in copy.execute(
        "SELECT digest,name,size,data FROM originals LEFT JOIN original_bytes USING(digest)"
    ):
        if (
            not isinstance(data, bytes)
            or len(data) != size
            or fingerprint(data) != key
            or inspect(name, data) != name
        ):
            raise ValueError(ERROR)


def repair(db, copy):
    """Repair only already registered originals with a matching content hash."""
    if not copy.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='original_bytes'"
    ).fetchone():
        raise ValueError("Den här kopian saknar dokumentarkiv.")
    keys = [r[0] for r in db.execute("SELECT digest FROM originals")]
    if not keys:
        raise ValueError("Inga registrerade dokument att reparera.")
    try:
        attach(db)
    except ValueError:
        # Never change an existing file or assume an absent mount is empty.
        if not all(
            copy.execute("SELECT 1 FROM original_bytes WHERE digest=?", (key,)).fetchone() for key in keys
        ):
            raise ValueError("Välj en kopia med alla nuvarande original.") from None
        db.execute("DELETE FROM vault_id")
        attach(db, True)
    count = 0
    for key in keys:
        try:
            read(db, key)
        except ValueError:
            row = copy.execute("SELECT data FROM original_bytes WHERE digest=?", (key,)).fetchone()
            if row and fingerprint(row[0]) == key:
                db.execute("INSERT OR REPLACE INTO vault.files VALUES(?,?)", (key, row[0]))
                db.execute("UPDATE originals SET size=? WHERE digest=?", (len(row[0]), key))
                count += 1
            else:
                raise ValueError(
                    "Kopian saknar ett skadat original. Prova en annan kopia. Inget har ändrats."
                )
    return count


def clear(db):
    if db.execute("SELECT 1 FROM originals LIMIT 1").fetchone():
        attach(db)
        db.execute("DELETE FROM vault.files")
    for table in TABLES:
        db.execute("DELETE FROM " + table)


def restore_files(db, copy):
    if db.execute("SELECT 1 FROM originals LIMIT 1").fetchone():
        attach(db, True)
        db.executemany(
            "INSERT INTO vault.files VALUES(?,?)", copy.execute("SELECT digest,data FROM original_bytes")
        )


class BrokenOriginal(ValueError):
    pass


def checked_file(db, key, name):
    try:
        return read(db, key)
    except (ValueError, OSError, sqlite3.Error) as exc:
        raise BrokenOriginal(f"Exporten avbröts. Originalet ”{name}” saknas eller är skadat. "
                             "Kontrollera arkivet eller säkerhetskopian. Ingen ZIP-fil skapades.") from exc


def bundle(db, entries, event, output):
    """Write each linked original once, including shared import files."""
    links = event_docs(db)
    keys = {key: name for row in entries if event is None or row["id"] == event
            for key, name in links.get(row["id"], [])}
    if not keys:
        raise ValueError("Inga underlag.")
    with ZipFile(output, "w") as package:
        for index, key in enumerate(sorted(keys), 1):
            name, data = checked_file(db, key, keys[key])
            name = unicodedata.normalize("NFC", name)
            # Unique prefixes also protect against reserved names and case collisions.
            stem = re.sub(r'[^\w .()-]', '_', Path(name).stem)[:55]
            package.writestr(f"{index:03d}-{stem}{Path(name).suffix}", data)
    output.seek(0)
