from tempfile import TemporaryFile
import json
import os
import secrets
import sqlite3
import threading
from contextlib import closing
from datetime import date, datetime, timezone
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import urlencode

from flask import (
    Flask,
    g,
    abort,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)

from . import verification, ramp, inspection, own_moves
from . import charges, documents, manage, columns, dropfolder, tax, years, balances, reconcile, legacy, dashboard, history, review, wallets, excel, imports, prices, watch, backups, alerts
from . import privacy, revx, revx_sync, past, exchanges, overlap, backup_crypto, declarations, syncstate, matching, diagnostics, login, edits, archive
from .ledger import ASSETS, amount, money, report, k4_view
from .rates import quote

TZ = ZoneInfo("Europe/Stockholm")


class JournalApp(Flask):
    def log_exception(self, exc_info):
        # URLs, exception messages and tracebacks may contain private input.
        self.logger.error("Internt fel i %s (%s)", request.endpoint, exc_info[0].__name__)


app = JournalApp(__name__)
app.jinja_env.filters["postref"] = imports.digest
app.jinja_env.globals["public_btc_node"] = not os.getenv("BTC_API")
app.jinja_env.globals["version"] = (Path(__file__).resolve().parent.parent / "VERSION").read_text().strip()
app.config.update(
    SECRET_KEY=secrets.token_bytes(32),
    SESSION_COOKIE_SAMESITE="Strict",
    SESSION_COOKIE_NAME="k4flow_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=os.getenv("K4FLOW_HTTPS") == "1",
    MAX_CONTENT_LENGTH=9 * 1024 * 1024,
)
DB = Path(os.getenv("DATA_DIR", "data")) / "journal.sqlite"
PASSWORD = os.getenv("K4FLOW_PASSWORD", "")


SCHEMA = threading.Lock()
GENERATION = secrets.token_hex(16)


def connect():
    with SCHEMA:
        return initialize()


def initialize(location=None):
    path = DB if location is None else location
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS events (
      id INTEGER PRIMARY KEY, token TEXT UNIQUE, asset TEXT, stamp TEXT, kind TEXT,
      instant TEXT, atoms INTEGER, original TEXT, currency TEXT, rate TEXT, observed TEXT, sek TEXT, verified INTEGER,
      cancelled INTEGER DEFAULT 0, fee_atoms INTEGER DEFAULT 0, fee_value TEXT DEFAULT '0',
      source TEXT DEFAULT 'Manuellt', legacy TEXT)""")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(events)")}
    if location is None and not {"fee_atoms", "fee_value", "source", "legacy"}.issubset(columns):
        try:
            backups.before_migration(conn, path, initialize)
        except (OSError, sqlite3.Error, ValueError, ArithmeticError, TypeError) as exc:
            conn.close()
            raise backups.UpgradeBlocked(
                "Databasuppgraderingen pausades innan journalen ändrades. "
                "K4Flow kunde inte skapa en skyddskopia. Kontrollera ledigt utrymme, skrivbehörighet, "
                "monteringen av backupmapp och arkiv samt eventuell lösenfrasfil. Ladda sedan om sidan."
            ) from exc
    for name, spec in [
        ("fee_atoms", "INTEGER DEFAULT 0"),
        ("fee_value", "TEXT DEFAULT '0'"),
        ("source", "TEXT DEFAULT 'Manuellt'"),
        ("legacy", "TEXT"),
    ]:
        if name not in columns:
            conn.execute(f"ALTER TABLE events ADD COLUMN {name} {spec}")
    conn.execute("CREATE TABLE IF NOT EXISTS last_reset (stamp TEXT, kept INTEGER)")
    conn.execute("CREATE TABLE IF NOT EXISTS year_marks (year INTEGER PRIMARY KEY, fingerprint TEXT, marked TEXT)")
    declarations.schema(conn)
    edits.schema(conn)
    archive.schema(conn)
    inspection.schema(conn)
    charges.schema(conn)
    exchanges.schema(conn)
    from . import flows
    flows.schema(conn)
    past.schema(conn)
    verification.schema(conn)
    dropfolder.schema(conn)
    watch.schema(conn)
    prices.schema(conn)
    imports.schema(conn)
    return conn


@app.errorhandler(backups.UpgradeBlocked)
def upgrade_blocked(exc):
    return str(exc), 503


@app.get("/health")
def health():
    if not PASSWORD:
        return "", 503
    try:
        with closing(connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.rollback()
        return "", 204
    except (OSError, sqlite3.Error, backups.UpgradeBlocked):
        return "", 503


@app.route("/logga-in", methods=["GET","POST"])
def sign_in():
    error, status = None, 200
    if request.method == "POST":
        if not session.get("signin_token") or session["signin_token"] != request.form.get("signin_token"):
            error, status = "Sidan har gått ut. Försök igen.", 403
        else:
            try:
                sid = login.authenticate(request.remote_addr, request.form.get("username","").strip(),
                                         request.form.get("password",""), g.username, PASSWORD)
                if sid:
                    target = session.get("return_to","/")
                    login.revoke(session.get("sid"))
                    session.clear()
                    session.update(sid=sid, generation=GENERATION, logout_token=secrets.token_hex(24))
                    return redirect(target, 303)
                error, status = "Kontrollera användarnamn och lösenord.", 401
            except TimeoutError:
                error, status = "För många försök. Vänta en minut och försök igen.", 429
    return render_template("login.html", error=error,
        token=session.setdefault("signin_token",secrets.token_hex(24))), status


@app.post("/logga-ut")
def sign_out():
    if not session.get("logout_token") or session["logout_token"] != request.form.get("logout_token"):
        abort(403)
    login.revoke(session.get("sid"))
    session.clear()
    return redirect(url_for("sign_in"), 303)


def reset_session():
    sid = session.get("sid")
    session.clear()
    session["generation"] = GENERATION
    if sid:
        session.update(sid=sid, logout_token=secrets.token_hex(24))


@app.before_request
def secure():
    if request.endpoint in ("health","static"):
        return None
    auth = request.authorization
    try:
        g.username = login.username(DB)
    except (OSError, ValueError):
        return "Kontrollera filen .login-name i appdata. Inloggning är tillfälligt avstängd.", 503
    if not PASSWORD:
        return "Ange K4FLOW_PASSWORD vid start.", 503
    if request.method == "POST" and request.headers.get("Sec-Fetch-Site") == "cross-site":
        abort(403)
    if request.endpoint in ("sign_in","sign_out"):
        return
    # Keep explicit non-browser HTTP clients working. Never challenge a browser.
    browser = "Sec-Fetch-Mode" in request.headers or "Mozilla/" in request.user_agent.string
    if not login.valid(session.get("sid"),g.username):
        allowed = False
        if not browser and auth and auth.type == "basic":
            try:
                allowed = login.authenticate(request.remote_addr, auth.username or "", auth.password or "",
                                             g.username, PASSWORD, browser=False)
            except TimeoutError:
                return "För många försök. Vänta en minut.", 429
        if not allowed:
            if request.method=="GET" and "text/html" in request.headers.get("Accept",""):
                if request.endpoint in ("index","inspection_view","receipt_hub","overview","copies","editor","match_history",
                                         "broker_purchases","revolut","wallet_flows","swaps","reports_view","declaration","archive_view","balance_history","manage_wallets","k4_pdf","download"):
                    # Session cookies are signed, not encrypted. Retain navigation only.
                    query = urlencode([(k, v) for k, v in request.args.items()
                                       if (k == "asset" and v in ASSETS)
                                       or (k == "year" and len(v) == 4 and v.isascii() and v.isdigit())
                                       or (k in ("event", "id") and len(v) <= 18 and v.isascii() and v.isdigit())])
                    session["return_to"] = url_for(request.endpoint) + ("?" + query if query else "")
                return redirect(url_for("sign_in"),303)
            if request.method=="POST" and "text/html" in request.headers.get("Accept",""):
                return render_template("login.html", error="Logga in på nytt. Åtgärden har inte utförts.",
                    token=session.setdefault("signin_token",secrets.token_hex(24))), 401
            return "Logga in i K4Flow.", 401
    if request.method == "POST" and (
        not session.get("token") or session["token"] != request.form.get("token")
    ):
        abort(403)
    if request.method == "POST":
        try:
            for field, value in request.form.items(multi=True):
                if field not in ("phrase", "repeat_phrase"):
                    privacy.check(value, wallet=field in ("addresses", "receiving"))
            for _, upload in request.files.items(multi=True):
                privacy.check(upload.filename)
        except ValueError:
            return privacy.WARNING, 400
        if (request.endpoint == "broker_purchases" and "apply" not in request.form) or request.endpoint in ("deposit_check","identify","classify_original","reports_view") or (request.endpoint=="document_upload" and not request.form.get("keep_original")):
            # Read-only requests still need a valid session and generation.
            if session.get("generation") != GENERATION or backups.RESETTING.is_set():
                abort(409)
            return
        if not backups.MUTATION.acquire(False):
            abort(409)
        g.writing = True
        if session.get("generation") != GENERATION:
            abort(409)
    elif session.get("generation") != GENERATION:
        reset_session()


@app.teardown_request
def release_write(error):
    if g.pop("writing", False):
        backups.MUTATION.release()


@app.after_request
def headers(response):
    response.headers.update(
        {
            "Cache-Control": "no-store",
            "X-Frame-Options": "DENY",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": (
                "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' blob: data:; connect-src 'self'; object-src 'none'; frame-src 'none'; "
                "frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
            ),
            "Cross-Origin-Resource-Policy": "same-origin",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
            "Referrer-Policy": "no-referrer",
        }
    )
    if app.config["SESSION_COOKIE_SECURE"] and request.is_secure:
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    return response


@app.template_filter()
def price_time(value):
    return datetime.fromtimestamp(value, TZ).strftime("%Y-%m-%d %H:%M")


@app.template_filter()
def fmt(x, digits=None):
    value = Decimal(x)
    s = f"{money(value):,.2f}" if digits == 2 else f"{value:,f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s.replace(",", " ").replace(".", ",")


def rows(conn, asset):
    return conn.execute(
        "SELECT * FROM events WHERE asset=? AND cancelled=0 ORDER BY instant,id",
        (asset,),
    ).fetchall()


def transfer_snapshot(item):
    return imports.digest([item[k] for k in ("asset", "txid", "timestamp", "kind", "atoms", "fee")])


def verify_transfer(item, form):
    if (item["kind"] not in ("in", "out") or item["conflict"]
            or form.get("snapshot") != transfer_snapshot(item)):
        raise ValueError("Händelsen har ändrats. Kontrollera överföringen igen.")


def check_outgoing(conn,asset,kind,amount,fee,stamp,item=None):
    if kind not in ("Sälj","Egen flytt","Avgift"):
        return
    txid=item["txid"] if item else None
    network_time=item["timestamp"] if item else None
    if item and kind=="Egen flytt":
        amount=abs(item["atoms"]+item["fee"])
    hit=list(overlap.movement(conn,asset,kind,amount,fee,stamp,txid,network_time=network_time))
    if not hit:
        return
    signature=imports.digest([session["token"],asset,kind,amount,fee,stamp,network_time,txid,hit])
    g.separate=signature
    if request.form.get("separate")==signature:
        return
    digits=ASSETS[asset]
    messages=[]
    for place,when,previous,units,old_fee,_ in hit:
        quantity=f" · {fmt(Decimal(units).scaleb(-digits))} {asset}" if units else ""
        messages.append(f"{place} · {when} · {previous}{quantity} · avgift {fmt(Decimal(old_fee).scaleb(-digits))} {asset}.")
    raise ValueError("Möjlig överlappning. "+" ".join(messages)+" Kontrollera om det är samma händelse innan du fortsätter.")


def bitpanda_check(db, item):
    from . import broker_api
    if not broker_api.configured()["Bitpanda"] or not broker_api.recent_deposit(item):
        return None
    if item["txid"].startswith("fil-") and not db.execute(
        "SELECT 1 FROM evidence WHERE asset=? AND txid=? AND source LIKE 'Bitpanda%'",
        (item["asset"], item["txid"])
    ).fetchone():
        return None
    try:
        records, _, more = broker_api.fetch("Bitpanda")
        g.panda_more = more
        return records
    except broker_api.Error:
        return False


def insert(conn, asset, now):
    f = request.form
    txid = f.get("txid")
    kind = f["kind"]
    receipt = kind in verification.RECEIPTS
    if receipt:
        if (f["currency"] != "SEK" or not verification.zero(f.get("original",""))
            or any(f.get(k,"").strip() for k in ("fee","fee_value","verified","cash_charge","estimate"))):
            raise ValueError("Ange 0 kr i SEK utan avgifter för en kostnadsfri insättning.")
        kind = "Mottaget"
    fee_atoms = 0
    source = "Manuellt"
    if txid:
        item = pending(conn, asset, txid)
        expected = {
            "in": "Köp",
            "out": "Sälj",
            "fee": "Avgift",
            "transfer": "Egen flytt",
            "opening": "Startsaldo",
        }.get(item["kind"])
        if kind == "Egen flytt" and item["kind"] == "out":
            verify_transfer(item, f)
            expected = kind
        if not expected or (f["kind"] != expected and not (receipt and expected=="Köp")):
            raise ValueError("Kontrollera typen före registrering.")
        evidence = conn.execute(
            "SELECT * FROM evidence WHERE asset=? AND txid=?", (asset, txid)
        ).fetchone()
        if receipt and (item["fee"] or (evidence and Decimal(evidence["original"] or 0))):
            raise ValueError("En inkomst med belopp eller avgift behöver granskas separat.")
        source = evidence["source"] if evidence else "Kedja"
        local = datetime.fromtimestamp(
            evidence["timestamp"] if evidence and kind != "Egen flytt" else item["timestamp"], TZ
        )
        stamp = local.replace(tzinfo=None)
        fee_atoms = item["fee"]
        units = (Decimal(0) if kind == "Egen flytt" else
                 Decimal(abs(item["atoms"] + fee_atoms)).scaleb(-ASSETS[asset]))
        if conn.execute(
            "SELECT 1 FROM events WHERE asset=? AND kind='Startsaldo' AND cancelled=0 AND instant>=?",
            (asset, local.astimezone(timezone.utc).isoformat()),
        ).fetchone():
            raise ValueError(
                "Händelsen ligger vid eller före startsaldot. Kontrollera historiken."
            )
        if not units and kind not in ("Avgift", "Egen flytt"):
            raise ValueError("Antal saknas.")
    else:
        stamp = datetime.strptime(f["stamp"], "%Y-%m-%dT%H:%M")
        local = stamp.replace(tzinfo=TZ)
        if local.utcoffset() != local.replace(fold=1).utcoffset():
            raise ValueError("Tiden är tvetydig eller saknas vid sommartidsbyte.")
        units = (
            amount(f["units"], ASSETS[asset])
            if kind not in ("Avgift", "Egen flytt")
            else Decimal(0)
        )
        if f.get("fee", "").strip():
            fee_atoms = int(amount(f["fee"], ASSETS[asset]).scaleb(ASSETS[asset]))
    if local > now or stamp.year < 2009:
        raise ValueError("Välj en tid från 2009 fram till nu.")
    if kind in ("Avgift", "Egen flytt") and not fee_atoms:
        raise ValueError(
            "En flytt utan avgift ändrar inte innehavet. Ignorera den i inkorgen."
        )
    if fee_atoms and kind not in ("Sälj", "Avgift", "Egen flytt"):
        raise ValueError("Ange separat nätverksavgift för sälj, flytt eller avgift.")
    if fee_atoms and not f.get("fee_value", "").strip():
        raise ValueError("Bekräfta avgiftens värde i SEK.")
    fee_value = amount(f["fee_value"], 10) if fee_atoms else Decimal(0)
    value = fee_value if kind in ("Egen flytt", "Avgift") else (Decimal(0) if receipt else amount(f["original"], 2))
    if receipt:
        source += " · " + f["kind"]
    if not receipt and f["kind"] not in ("Köp", "Sälj", "Startsaldo", "Avgift", "Egen flytt"):
        abort(400)
    if kind in ("Startsaldo", "Avgift", "Egen flytt") and f["currency"] != "SEK":
        raise ValueError("Ange startsaldots omkostnadsbelopp i SEK.")
    atoms = int(units.scaleb(ASSETS[asset]))
    if atoms + fee_atoms > 2**63 - 1:
        raise ValueError("För stort antal.")
    if f["currency"] in ("NOK", "DKK") and kind != "Köp":
        raise ValueError("NOK och DKK stöds för köp.")
    value = charges.sale_amount(f, kind, f["currency"], value, fee_value, fee_atoms)
    verified = f.get("verified", "").strip()
    fx = exchanges.settlement(f, kind, f["currency"], stamp.isoformat(), verified, now.date())
    if verified and f["currency"] != "SEK":
        sek = amount(verified, 2)
        rate, day = None, date.fromisoformat(fx) if fx and fx!='later' else None
    else:
        verified = ""
        rate, day = quote(f["currency"], stamp.date())
        sek = value if kind=="Sälj" and f["currency"]=="SEK" else money(rate * value)
    if txid and (f.get("estimate") or fee_atoms):
        suggestion = prices.suggest(conn, dict(item))
        if suggestion and (
            f.get("estimate")
            and sek == suggestion["total"]
            or fee_atoms
            and fee_value == suggestion["fee"]
        ):
            source += " · uppskattning " + suggestion["source"]
    if txid:
        records = bitpanda_check(conn, item) if kind == "Köp" else None
        conn.execute("BEGIN IMMEDIATE")
        latest = conn.execute(
            "SELECT * FROM evidence WHERE asset=? AND txid=?", (asset, txid)
        ).fetchone()
        if latest != evidence or dict(pending(conn, asset, txid)) != dict(item):
            raise ValueError("Transaktionen ändrades. Läs in sidan igen.")
        if records is not None:
            from . import broker_api
            warning = ("Kunde inte kontrollera Bitpanda. Kontrollera om insättningen är en egen överföring."
                       if records is False else broker_api.deposit_warnings(conn, records).get(txid))
            if warning:
                signature = imports.digest([session["token"], asset, txid, warning, atoms, str(value), f["currency"]])
                if f.get("separate") != signature:
                    g.separate = signature
                    raise ValueError(warning)
        if kind == "Egen flytt":
            if conn.execute("""SELECT 1 FROM events WHERE asset=? AND NOT cancelled
                    AND kind IN ('Egen flytt','Avgift') AND (fee_atoms=? OR (kind='Avgift' AND atoms=?))
                    AND abs(unixepoch(instant)-?)<=259200""",
                    (asset, fee_atoms, fee_atoms, item["timestamp"])).fetchone() and f.get("distinct_fee") != "1":
                g.check_fee = True
                raise ValueError("Samma avgiftsantal finns inom tre dygn. Kontrollera att det är en annan avgift.")
        elif candidates(conn, asset, item):
            raise ValueError(
                "Möjlig dubblett. Kontrollera befintlig journalpost först."
            )
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    check_outgoing(conn,asset,kind,atoms,fee_atoms,int(local.timestamp()),item if txid else None)
    if not txid and kind=="Sälj" and f.get("distinct_trade")!="yes" and exchanges.near_trade(conn,asset,kind,atoms,int(local.timestamp())):
        raise ValueError(exchanges.NEAR_TRADE)
    if fee_atoms and f.get("distinct_fee") != "1":
        adjusted = conn.execute("""SELECT 1 FROM events WHERE asset=? AND NOT cancelled
             AND kind='Justering' AND substr(stamp,1,4)=? LIMIT 1""", (asset, str(stamp.year))).fetchone()
        repeated = conn.execute("""SELECT 1 FROM events WHERE asset=? AND NOT cancelled
             AND fee_atoms=? AND kind=? AND atoms=? AND abs(unixepoch(instant)-?)<60 LIMIT 1""",
             (asset, fee_atoms, kind, atoms, int(local.timestamp()))).fetchone()
        if adjusted or repeated:
            g.check_fee = True
            raise ValueError("Kontrollera att avgiften inte redan ingår i årets justering eller en tidigare avgift.")
    route = own_moves.manual_route(f, asset, item if txid else None) if kind == "Egen flytt" else None
    if route:
        source = route[0] + " · " + source
    created = conn.execute(
        """INSERT INTO events
      (token,asset,stamp,kind,instant,atoms,original,currency,rate,observed,sek,verified,fee_atoms,fee_value,source)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            session["token"],
            asset,
            stamp.strftime("%Y-%m-%d %H:%M"),
            kind,
            local.astimezone(timezone.utc).isoformat(),
            atoms,
            str(value),
            f["currency"],
            str(rate) if rate else None,
            day.isoformat() if day else None,
            str(sek),
            bool(verified),
            fee_atoms,
            str(fee_value),
            source,
        ),
    )
    if route:
        conn.execute("INSERT INTO event_notes VALUES(?,?,?,?)", (created.lastrowid, route[1], "", route[2]))
    inspection.record(conn,"Journalpost skapad",created.lastrowid)
    if fx:
        exchanges.set_fx(conn, created.lastrowid, fx)
    charges.save(conn, created.lastrowid, f, kind, value, source)
    if txid:
        conn.execute(
            "UPDATE inbox SET event=? WHERE asset=? AND txid=?",
            (created.lastrowid, asset, txid),
        )
    return stamp.year


def pending(db, asset, txid):
    item = db.execute(
        "SELECT * FROM inbox WHERE asset=? AND txid=? AND event IS NULL AND ignored=0 AND stale=0",
        (asset, txid),
    ).fetchone()
    if not item:
        raise ValueError("Posten är redan hanterad eller saknas.")
    return item


def candidates(db, asset, item):
    kind = {
        "in": "Köp",
        "out": "Sälj",
        "fee": "Avgift",
        "transfer": "Egen flytt",
        "opening": "Startsaldo",
    }.get(item["kind"])
    if not kind:
        return []
    evidence = db.execute("SELECT * FROM evidence WHERE asset=? AND txid=?",
                          (asset, item["txid"])).fetchone()
    stamp = evidence["timestamp"] if evidence else item["timestamp"]
    matches = []
    for row in db.execute(
        """SELECT id,stamp,sek,currency,original,legacy,abs(unixepoch(instant)-?) AS seconds
        FROM events WHERE asset=? AND (kind=? OR (kind='Mottaget' AND ?='Köp')) AND atoms=? AND fee_atoms=?
        AND cancelled=0 AND ((length(stamp)>7 AND (abs(unixepoch(instant)-?)<=259200 OR abs(unixepoch(instant)-?)<=259200))
          OR stamp=?)
        AND NOT EXISTS (SELECT 1 FROM inbox WHERE event=events.id)""",
        (stamp, asset, kind, kind, abs(item["atoms"] + item["fee"]), item["fee"], item["timestamp"], stamp,
         datetime.fromtimestamp(stamp, TZ).strftime("%Y-%m")),
    ):
        ref = json.loads(row["legacy"]).get("txid") if row["legacy"] else None
        if ref and ref != item["txid"] and not item["txid"].startswith("fil-"):
            continue
        same = bool(evidence and evidence["original"] and kind in ("Köp", "Sälj")
                    and evidence["currency"] == row["currency"]
                    and Decimal(evidence["original"]) == Decimal(row["original"]))
        matches.append(dict(row, same=same, month=len(row["stamp"]) == 7))
    return sorted(matches, key=lambda m: (not m["same"], m["seconds"], m["id"]))


def inbox_action(db, asset, f):
    if "save_wallets" in f:
        db.execute("BEGIN IMMEDIATE")
        wallets.save(db, asset, f)
        state=syncstate.controls(db,asset)
        names=wallets.labels(db,asset)
        paused={name for spec,name in names.items() if wallets.field(spec) in state and state[wallets.field(spec)]["paused"]}
        for spec,name in names.items():
            if name in paused:
                db.execute("INSERT OR REPLACE INTO sync_control VALUES(?,?,1,0)",(asset,wallets.field(spec)))
            else:
                db.execute("UPDATE wallets SET atoms=NULL,observed=NULL WHERE asset=? AND spec=?",(asset,spec))
    elif "resolve" in f:
        imports.resolve(db, asset, f)
    elif "save_addresses" in f:
        raw = f["addresses"]
        if len(raw) > 8192 or len(raw.replace(",", " ").split()) > 40:
            raise ValueError("Ange högst 40 adresser eller kontonycklar.")
        watch.addresses(asset, raw)
        cards = watch.discovery.preview(raw) if asset == "BTC" else []
        entries = raw.replace(",", " ").split()
        if cards:
            signature = imports.digest(entries)
            g.key_cards = cards
            if not f.get("confirm_keys") or session.get("checked") != signature:
                session["checked"] = signature
                return
            skipped = set()
            for card in cards:
                index = card["index"]
                choice = f.get(f"format_{index}")
                if choice == "skip":
                    skipped.add(index)
                    continue
                if choice not in card["options"]:
                    raise ValueError("Välj ett format eller Hoppa över för varje konto.")
                entries[index] = choice + ":" + entries[index].split(":")[-1]
            raw = "\n".join(value for i, value in enumerate(entries) if i not in skipped)
            if not raw:
                raise ValueError("Välj minst ett konto eller en adress. Bevakningen är oförändrad.")
            if skipped:
                current = db.execute("SELECT addresses FROM watches WHERE asset=?", (asset,)).fetchone()
                removed = set(current[0].split()) - watch.addresses(asset, raw) if current else set()
                if removed:
                    g.removal = imports.digest(sorted(removed))
                    if f.get("remove_previous") != g.removal:
                        raise ValueError(f"{len(removed)} tidigare bevakade adresser eller konton saknas. "
                                         "Kontrollera listan och bekräfta borttagningen nedan.")
        elif f.get("confirm_keys") or "recheck" in f:
            raise ValueError("Listan ändrades. Kontrollera adresserna igen.")
        watch.configure(db, asset, raw)
        session.pop("checked", None)
        session["watch_saved"] = asset
        g.key_cards = []
        watch.WAKE.set()
    elif "refresh" in f:
        if not watch.LOCK.locked():
            watch.WAKE.set()
    elif "own_transfer" in f:
        db.execute("BEGIN IMMEDIATE")
        item = pending(db, asset, f["txid"])
        verify_transfer(item, f)
        if item["fee"]:
            raise ValueError("Kontrollera nätverksavgiften innan du fortsätter.")
        if item["kind"]=="out":
            check_outgoing(db,asset,"Egen flytt",0,0,item["timestamp"],item)
        db.execute("UPDATE inbox SET ignored=? WHERE asset=? AND txid=?",
                   (watch.OWN_TRANSFER, asset, item["txid"]))
    elif "confirm_transfer" in f:
        changed = db.execute(
            """UPDATE inbox SET ignored=1 WHERE asset=? AND txid=? AND kind='transfer'
               AND atoms=0 AND fee=0 AND event IS NULL AND stale=0 AND conflict=0 AND ignored=0""",
            (asset, f["confirm_transfer"]),
        )
        if not changed.rowcount:
            raise ValueError("Flytten har ändrats eller är redan hanterad. Granska igen.")
    elif "ignore" in f:
        db.execute(
            "UPDATE inbox SET ignored=NOT ignored WHERE asset=? AND txid=? AND event IS NULL",
            (asset, f["ignore"]),
        )
    elif "link" in f:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        item = pending(db, asset, f["txid"])
        if not any(str(r["id"]) == f["link"] for r in candidates(db, asset, item)):
            raise ValueError("Kontrollera matchningen igen.")
        db.execute(
            "UPDATE inbox SET event=? WHERE asset=? AND txid=?",
            (f["link"], asset, f["txid"]),
        )
    elif "unlink" in f:
        db.execute(
            "UPDATE inbox SET event=NULL WHERE asset=? AND txid=? AND conflict=0 AND stale=0",
            (asset, f["unlink"]),
        )
    else:
        abort(400)


PROBE_LIMIT = threading.BoundedSemaphore(2)


@app.post("/btc/identifiera")
def identify():
    raw = request.form.get("addresses", "")
    entries = raw.replace(",", " ").split()
    if not entries or len(raw) > 8192 or session.get("checked") != imports.digest(entries):
        abort(409)
    try:
        if "receiving" in request.form:
            address = request.form["receiving"].strip()
            if not 14 <= len(address) <= 90 or not address.isalnum():
                abort(400)
            watch.addresses("BTC", address)
            if not PROBE_LIMIT.acquire(False):
                abort(429)
            try:
                return {"matches": watch.discovery.match_receiving(entries, address)}
            finally:
                PROBE_LIMIT.release()
        index = int(request.form["index"])
        purpose = int(request.form["purpose"])
        step = int(request.form["step"])
        if not 0 <= index < len(entries):
            abort(400)
        if not PROBE_LIMIT.acquire(False):
            return {"error": "K4Flow är upptaget."}, 429, {"Retry-After": "2"}
        try:
            state = watch.discovery.probe(entries[index], purpose, step,
                                          os.getenv("BTC_API") or "https://mempool.space/api")
        finally:
            PROBE_LIMIT.release()
    except ValueError:
        abort(400)
    except watch.discovery.chains.ChainError as exc:
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else {}
        if exc.status == 429:
            return {"error": "BTC-noden begränsar antalet anrop (HTTP 429)."}, 429, headers
        if exc.status:
            return {"error": f"BTC-noden svarade med HTTP {exc.status}.",
                    "permanent": 400 <= exc.status < 500 and exc.status != 408}, 502, headers
        return {"error": "Inget giltigt svar från BTC-noden."}, 503, headers
    return {"state": state}


@app.get("/kurs")
def exchange_rate():
    currency = request.args.get("currency")
    try:
        day = date.fromisoformat(request.args.get("day", ""))
    except ValueError:
        abort(400)
    if currency not in ("USD", "EUR", "NOK", "DKK") or not date(2009, 1, 1) <= day <= datetime.now(TZ).date():
        abort(400)
    try:
        rate, observed = quote(currency, day)
    except ValueError as exc:
        return {"error": str(exc)}, 503
    return {"rate": format(rate, "f"), "observed": observed.isoformat()}


@app.get("/synk/<asset>")
def sync_status(asset):
    if asset not in ASSETS:
        abort(404)
    with closing(connect()) as db:
        return syncstate.view(db,asset)


@app.route("/floden", methods=["GET", "POST"])
def wallet_flows():
    from . import flows

    now = datetime.now(TZ)
    year = selected_year()
    action = request.form.get("action")
    target = url_for("wallet_flows", year=year)
    token = session.setdefault("token", secrets.token_hex(24))
    with closing(connect()) as db:
        try:
            if request.method == "POST":
                if action == "cancel":
                    session.pop("flow_preview", None)
                    return redirect(target, 303)
                if action in ("upload", "remove"):
                    if action == "upload":
                        files = request.files.getlist("files")
                        if not 1 <= len(files) <= 4:
                            raise ValueError("Välj en till fyra filer.")
                        incoming = {}
                        for file in files:
                            wallet, payload = flows.parse(file.read(), file.filename)
                            if wallet in incoming:
                                raise ValueError("Välj bara ett utdrag per källa.")
                            flows.unpack(wallet, payload)
                            incoming[wallet] = payload
                    db.execute("BEGIN IMMEDIATE")
                    old = flows.load(db)
                    if request.form.get("sources") != imports.digest(old):
                        raise ValueError(edits.STALE)
                    if action == "remove":
                        if request.form.get("remove") != "yes":
                            raise ValueError("Bekräfta borttagningen av utdraget.")
                        db.execute(
                            "DELETE FROM flow_files WHERE wallet=?",
                            (request.form.get("wallet"),),
                        )
                        session["flow_notice"] = (
                            "Utdraget togs bort. Journalen är oförändrad."
                        )
                    else:
                        for wallet, payload in incoming.items():
                            if (
                                wallet in old
                                and old[wallet] != flows.unpack(wallet, payload)
                                and request.form.get("replace") != "yes"
                            ):
                                raise ValueError(
                                    "Utdrag finns redan för "
                                    + wallet
                                    + ". Bekräfta ersättning om det nya utdraget är komplett."
                                )
                            db.execute(
                                "INSERT OR REPLACE INTO flow_files VALUES (?,?)",
                                (wallet, payload),
                            )
                        session["flow_notice"] = (
                            "Utdrag inlästa. Inga affärer har bokförts. Välj inkomstår för att se matchningarna."
                        )
                    db.commit()
                    session.pop("flow_preview", None)
                    return redirect(target, 303)
                if action == "prices":
                    info = revx_sync.view(DB, PASSWORD)
                    plan = flows.analyse(
                        db, (info["result"] or {}).get("records", []), year
                    )
                    left = flows.fetch_prices(db, plan["fees"])
                    session["flow_notice"] = (
                        f"Kontrollera kursförslagen. {left} avgifter saknar ännu värde i kronor."
                    )
                    return redirect(target + "#split", 303)
                if action != "review":
                    abort(400)
                with revx_sync.LOCK:
                    info = revx_sync.view(DB, PASSWORD)
                    if info["busy"]:
                        raise ValueError("Vänta tills Revolut är färdigsynkat.")

                    def stage():
                        db.execute("BEGIN IMMEDIATE")
                        plan = flows.analyse(
                            db, (info["result"] or {}).get("records", []), year
                        )
                        return flows.stage(db, plan, request.form, now)

                    preview = stage()
                    if request.form.get("confirm") != "yes":
                        db.rollback()
                        session["flow_preview"] = preview["signature"]
                        return render_template(
                            "flow_confirm.html",
                            year=year,
                            preview=preview,
                            units=edits.units,
                            token=token,
                        )
                    signature = session.pop("flow_preview", None)
                    if (
                        signature != preview["signature"]
                        or request.form.get("checked") != "yes"
                    ):
                        raise ValueError(edits.STALE)
                    if preview["overlaps"] and request.form.get("separate") != "yes":
                        raise ValueError(
                            "Kontrollera överlappningen och bekräfta att händelserna är separata."
                        )
                    db.rollback()
                    backups.protect(db, DB)
                    if stage()["signature"] != signature:
                        raise ValueError(edits.STALE)
                    db.commit()
                session["export_error"] = not excel.refresh(db, DB)
                session.pop("token", None)
                session["flow_notice"] = (
                    "Journalen uppdaterades. Se Ändringshistorik för att ångra."
                )
                return redirect(target, 303)
            info = revx_sync.view(DB, PASSWORD)
            db.execute("BEGIN")
            plan = flows.analyse(db, (info["result"] or {}).get("records", []), year)
            return render_template(
                "flows.html",
                p=plan,
                year=year,
                token=token,
                info=info,
                units=edits.units,
                sources=imports.digest(plan["files"]),
                notice=session.pop("flow_notice", None),
                error=session.pop("flow_error", None),
            )
        except (
            ValueError,
            ArithmeticError,
            KeyError,
            TypeError,
            sqlite3.Error,
            OSError,
            OverflowError,
        ) as exc:
            msg = (
                str(exc)
                if isinstance(exc, ValueError)
                else "Kontrollera filerna och journalen."
            )
            if request.method == "GET":
                return msg, 400, {"Content-Type": "text/plain; charset=utf-8"}
            session["flow_error"] = msg[:400]
            return redirect(target, 303)


@app.route("/revolut", methods=["GET", "POST"])
def revolut():
    from . import revx_review as review

    active = request.args.get("filter", "all")
    if active not in review.FILTERS:
        active = "all"
    if request.method == "POST":
        try:
            if request.form.get("action") == "cancel_review":
                if session.get("rev_preview") == request.form.get("preview"):
                    session.pop("rev_preview", None)
                session["rev_notice"] = "Förhandsgranskningen avbröts. Inget sparades."
            elif request.form.get("action") == "review":
                with closing(connect()) as db, revx_sync.LOCK:
                    info = revx_sync.view(DB, PASSWORD)
                    if (
                        info["busy"]
                        or not info["result"]
                        or info["version"] != request.form.get("version")
                    ):
                        raise ValueError(
                            "Kontrollera anslutningen och vänta tills synkroniseringen är klar."
                        )
                    confirm = request.form.get("confirm") == "yes"

                    def stage():
                        db.execute("BEGIN IMMEDIATE")
                        records = review.prepare(db, info["result"]["records"])
                        row = next(
                            (r for r in records if r["id"] == request.form.get("uid")),
                            None,
                        )
                        if not row:
                            raise ValueError(edits.STALE)
                        return row, review.stage(
                            db, row, request.form, datetime.now(TZ)
                        )

                    row, preview = stage()
                    if not confirm:
                        db.rollback()
                        session.pop("rev_error", None)
                        session["rev_preview"] = preview["signature"]
                        return render_template(
                            "revx_confirm.html",
                            r=row,
                            preview=preview,
                            units=edits.units,
                        )
                    signature = session.pop("rev_preview", None)
                    if signature != preview["signature"]:
                        raise ValueError(edits.STALE)
                    if (
                        preview.get("fee_check")
                        and request.form.get("checked") != "yes"
                    ):
                        raise ValueError("Kontrollera avgiften mot tidigare poster.")
                    if preview["changes"]:
                        db.rollback()
                        backups.protect(db, DB)
                        row, preview = stage()
                        if signature != preview["signature"]:
                            raise ValueError(edits.STALE)
                        if (
                            preview["overlaps"]
                            and request.form.get("separate") != "yes"
                        ):
                            raise ValueError("Bekräfta att händelserna är separata.")
                    db.commit()
                    if preview["changes"]:
                        session["export_error"] = not excel.refresh(db, DB)
                    session["rev_notice"] = "Sparat. " + preview["title"]
                    session.pop("token", None)
            else:
                session["rev_notice"] = revx_sync.act(DB, PASSWORD, request.form)
        except (revx.Error, ValueError) as exc:
            session["rev_error"] = str(exc)
        except OSError:
            session["rev_error"] = revx_sync.STORAGE
        except (sqlite3.Error, ArithmeticError, OverflowError, KeyError, TypeError):
            session["rev_error"] = (
                "Kontrollera uppgifterna och journalen innan du försöker igen."
            )
        return redirect(
            url_for(
                "revolut",
                filter=active if active != "all" else None,
                _anchor="history" if request.form.get("action") in ("review", "cancel_review") else None,
            ),
            303,
        )
    info = revx_sync.view(DB, PASSWORD)
    records = []
    if info["result"]:
        with closing(connect()) as db:
            db.execute("BEGIN")
            records = review.prepare(db, info["result"]["records"])
    counts = {key: sum(key in r["groups"] for r in records) for key in review.FILTERS}
    return render_template(
        "revolut.html",
        info=info,
        records=records,
        active=active,
        filters=review.FILTERS,
        counts=counts,
        labels=review.LABELS,
        kinds=revx.KINDS,
        states=revx.STATES,
        notice=session.pop("rev_notice", None),
        error=session.pop("rev_error", None),
        token=session.setdefault("token", secrets.token_hex(24)),
    )


@app.route("/planbocker", methods=["GET", "POST"])
def manage_wallets():
    year = selected_year()
    asset = request.args.get("asset", "BTC")
    if asset not in ASSETS:
        abort(400)
    error = None
    with closing(connect()) as db:
        if request.method == "POST":
            try:
                action=request.form.get("action")
                if action in ("past_save","past_remove"):
                    with db:
                        db.execute("BEGIN IMMEDIATE")
                        session["wallet_notice"]=past.change(db,asset,request.form)
                    return redirect(url_for("manage_wallets",asset=asset,year=year,_anchor="past"),303)
                if action in ("sync","pause","resume"):
                    data=manage.current(db,asset)
                    if imports.digest(data)!=request.form.get("revision"):
                        raise ValueError("Plånböckerna har ändrats. Ladda om sidan.")
                    session["wallet_notice"]=syncstate.change(db,asset,data,action,request.form.get("target"))
                    watch.WAKE.set()
                    return redirect(url_for("manage_wallets", asset=asset,year=year),303)
                cards = manage.change(db, asset, request.form, session)
                if cards:
                    return render_template("confirm_keys.html", cards=cards, managed=True,
                                           token=session["token"])
                session.pop("token", None)
                session["wallet_notice"] = "Bevakningen har uppdaterats. Journalen finns kvar."
                return redirect(url_for("manage_wallets", asset=asset, year=year), 303)
            except ValueError as exc:
                error = str(exc)
        data = manage.current(db, asset)
        groups = {}
        for field in wallets.fields(db, asset, data):
            groups.setdefault(field["name"], []).append(field)
        former=past.accounts(db,asset)
        return render_template("manage.html",former=former,past_snapshot=imports.digest(former),current=datetime.now(TZ).year, year=year, asset=asset, groups=groups, error=error, sync=syncstate.view(db,asset),
                               notice=session.pop("wallet_notice", None), revision=imports.digest(data),
                               token=session.setdefault("token", secrets.token_hex(24)))


@app.route("/", methods=["GET", "POST"])
def index():
    now = datetime.now(TZ)
    asset = request.args.get("asset", "BTC")
    year = request.args.get("year", now.year, type=int)
    if asset not in ASSETS or not 2009 <= year <= now.year:
        abort(400)
    single = request.args.get("scope", "year" if "year" in request.args else "all") == "year"
    focus = request.args.get("review")
    if focus not in review.LABELS:
        focus = None
    conn = connect()
    error = None
    try:
        if request.method == "POST":
            try:
                with conn:
                    log_action = None
                    if "inbox" in request.form:
                        if "link" in request.form or "unlink" in request.form:
                            log_action = "link" if "link" in request.form else "unlink"
                            conn.execute("BEGIN IMMEDIATE")
                            original_rows = edits.states(conn,asset)
                        inbox_action(conn, asset, request.form)
                        target = year
                    elif "cancel" in request.form:
                        conn.execute("BEGIN IMMEDIATE")
                        original_rows = edits.states(conn,asset)
                        row = original_rows.get(request.form.get("cancel",type=int))
                        if not row or row["cancelled"]:
                            raise ValueError(edits.STALE)
                        log_action = "cancel"
                        edits.cancel(conn,row)
                        exchanges.validate(conn,fx=False)
                        target = year
                    else:
                        target = insert(conn, asset, now)
                    report(rows(conn, asset), now.year)
                    if log_action:
                        edits.save_log(conn,asset,log_action,original_rows,edits.states(conn,asset))
                if "save_wallets" in request.form and "inbox" in request.form:
                    watch.WAKE.set()
                    session["watch_saved"] = asset
                if g.get("key_cards"):
                    return render_template("confirm_keys.html", cards=g.key_cards,
                                           error=None, token=session["token"])
                if "inbox" not in request.form:
                    session["export_error"] = not excel.refresh(conn, DB)
                session.pop("token", None)
                if focus and ("inbox" in request.form or request.form.get("txid")):
                    return redirect(url_for("index", asset=asset, year=year, review=focus, _anchor="watch"), 303)
                anchor = "watch" if "inbox" in request.form or request.form.get("txid") else None
                return redirect(
                    url_for("index", asset=asset, year=year if anchor else target, scope="year" if single else ("all" if anchor else None), _anchor=anchor), 303
                )
            except ValueError as exc:
                error = str(exc)
            except sqlite3.IntegrityError:
                error = "Posten är redan registrerad. Ladda om sidan."
                session.pop("token", None)
        if g.get("key_cards"):
            return render_template("confirm_keys.html", cards=g.key_cards,
                                   error=error, token=session["token"])
        conn.execute("BEGIN")
        portfolio = {coin: k4_view(report(rows(conn, coin), year)) for coin in ASSETS}
        inbox = watch.view(conn, asset)
        journal_transfers = {i["event"]: i for i in inbox["items"]
                             if i["event"] and not i["stale"] and not i["conflict"]}
        inbox["fields"] = wallets.fields(conn, asset, inbox["addresses"])
        inbox["groups"] = wallets.groups(conn, asset)
        if year == now.year:
            inbox["comparison"] = balances.watched(conn, asset, inbox["groups"], portfolio[asset]["qty"], watch.INTERVAL)
        inbox["incomplete"] = imports.incomplete(conn, asset)
        inbox["count"] += len(inbox["incomplete"])
        reconcile.transfer_hints(inbox["items"])
        if single and not focus:
            inbox["network"] = [i for i in inbox["network"] if i["time"][:4] == str(year)]
            inbox["items"] = [i for i in inbox["items"] if i["trade_day"][:4] == str(year)]
            inbox["incomplete"] = [i for i in inbox["incomplete"] if i["when"][:4] == str(year)]
            inbox["count"] = sum(watch.unresolved(i) for i in inbox["items"]) + len(inbox["incomplete"])
        all_incomplete = inbox["incomplete"]
        if focus:
            ids = review.groups(conn, asset, year)[focus]
            inbox["items"] = [item for item in inbox["items"] if item["txid"] in ids]
            if focus != "incomplete":
                inbox["incomplete"] = []
        suggestions = {}
        for row in all_incomplete:
            if row["original"] and not row.get("both"):
                for hit in row["hits"]:
                    suggestions.setdefault(hit["txid"], []).append(row)
        from . import broker_api
        panda_enabled = broker_api.configured()["Bitpanda"]
        for item in inbox["items"]:
            item["snapshot"] = transfer_snapshot(item)
            item["check_panda"] = (panda_enabled and broker_api.recent_deposit(item)
                                   and (not item["txid"].startswith("fil-") or
                                        item["imported"] and item["imported"]["source"].startswith("Bitpanda")))
            item["suggestions"] = suggestions.get(item["txid"], [])
            if not item["event"] and not item["ignored"] and not item["stale"]:
                item["matches"] = candidates(conn, asset, item)
        checks=verification.states(conn)
        fee_lines={}
        for line in charges.annual(conn,{asset:portfolio[asset]},checks=checks)["lines"]:
            if line.get("snapshot"):
                fee_lines.setdefault(line["event"],[]).append(line)
        return render_template(
            "index.html", panda_pairs=broker_api.booked_pairs(conn,asset,year), price_notice=session.pop("price_notice",False), comparisons=prices.comparisons(conn,asset,year), market_enabled=dashboard.enabled(),
            paired=exchanges.linked(conn), fx_labels=exchanges.labels(conn),
            cash_fees={r["event"]:r for r in conn.execute("SELECT * FROM cash_charges")},
            estimates=tax.overview(portfolio), year_states=years.states(conn, now.year),
            auto_error=backups.AUTO_ERROR,
            inbox=inbox, journal_transfers=journal_transfers, single=single, focus=focus, focus_label=review.LABELS.get(focus),
            watch_saved=session.pop("watch_saved", None) == asset,
            asset=asset,
            year=year,
            current=now.year,
            now=now.strftime("%Y-%m-%dT%H:%M"),
            originals=archive.event_docs(conn), upload_notice=session.pop("upload_notice",None), scan_journal=session.pop("scan_journal",[]),
            pending=[r for r in conn.execute("SELECT id,stamp,kind,asset FROM events WHERE NOT cancelled AND kind!='Justering' ORDER BY instant DESC,id DESC")
                     if not checks[r["id"]]["verified"]],
            checks=checks, receipt_types=verification.RECEIPTS, fee_lines=fee_lines,
            annotations={r["event"]:r for r in conn.execute("SELECT * FROM event_notes")},
            data=portfolio[asset],
            portfolio=portfolio,
            error=error,
            token=session.setdefault("token", secrets.token_hex(24)),
        )
    finally:
        conn.close()


def selected_year():
    now = datetime.now(TZ)
    raw = request.args.get("year", str(now.year))
    if not raw.isdecimal() or len(raw) != 4 or not 2009 <= int(raw) <= now.year:
        abort(400)
    return int(raw)


@app.post("/arsstatus")
def year_status():
    year = selected_year()
    try:
        with closing(connect()) as db, db:
            years.update(db, year, request.form)
    except ValueError as exc:
        session["year_error"] = str(exc)
    session.pop("token", None)
    if request.form.get("page") == "declaration":
        return redirect(url_for("declaration",year=year,_anchor="year-status"),303)
    if request.form.get("page") == "index":
        asset = request.form.get("asset")
        return redirect(url_for("index", year=year, asset=asset if asset in ASSETS else "BTC",
                                _anchor="year-status"), 303)
    return redirect(url_for("overview", year=year, _anchor="year-status"), 303)


@app.route("/deklaration",methods=["GET","POST"])
def declaration():
    from . import annual_checks
    year=selected_year()
    today=datetime.now(TZ).date()
    with closing(connect()) as db,db:
        db.execute("BEGIN IMMEDIATE" if request.method=="POST" else "BEGIN")
        capture={}
        states=years.states(db,today.year,capture)
        baseline={key:value for key,value in capture.items() if int(key[:4])<=year}
        history={c:rows(db,c) for c in ASSETS}
        portfolio={c:k4_view(report(history[c],year)) for c in ASSETS}
        if request.method=="POST":
            try:
                if request.form.get("action") in ("review_adjustment","reopen_adjustment"):
                    session["adjustment_message"]=past.mark(db,year,request.form)
                    return redirect(url_for("declaration",year=year,_anchor="fee-review"),303)
                declarations.submit(db,year,states[year],request.form,portfolio,today,baseline)
                session["filing_message"]="Anteckningen har uppdaterats lokalt."
            except ValueError as exc:
                if request.form.get("action") in ("review_adjustment","reopen_adjustment"):
                    session["adjustment_error"]=str(exc)
                    return redirect(url_for("declaration",year=year,_anchor="fee-review"),303)
                session["filing_error"]=str(exc)
            return redirect(url_for("declaration",year=year,_anchor="filing"),303)
        comparisons={}
        checklist=annual_checks.build(db,year,portfolio,comparisons=comparisons)
        adjustments={key:value for asset in ASSETS for key,value in past.reviews(db,asset,year).items()}
        former={asset:past.accounts(db,asset) for asset in ASSETS}
        activity=declarations.history(db,year)
        checks=exchanges.review(db,year)
        last_mark = db.execute(
            "SELECT rules FROM year_activity WHERE year=? AND action='mark' ORDER BY id DESC LIMIT 1",
            (year,),
        ).fetchone()
        old_mark = not last_mark or last_mark["rules"] != declarations.RULE
        previous=declarations.comparison(activity,baseline) if states[year]["filed"] else None
        visible={year,today.year,today.year-1}
        visible.update(int(r["stamp"][:4]) for records in history.values() for r in records)
        visible.update(y for y,state in states.items() if state["revision"] or state["date"])
        issues=review.checks(db,year,portfolio)
    return render_template("declaration.html",year=year,current=today.year,today=today.isoformat(),
        year_states=states,visible=sorted(visible.intersection(states),reverse=True),
        portfolio=portfolio,estimates=tax.overview(portfolio),checklist=checklist,
        issues=issues,checks=checks,former=former,adjustments=adjustments,comparisons=comparisons,activity=activity,previous=previous,rules=declarations.RULE,old_mark=old_mark,
        k4=declarations.groups(portfolio),entry_quantity=declarations.entry_quantity,
        token=session.setdefault("token",secrets.token_hex(24)))


@app.post("/granska-post/<int:event>")
def verify_entry(event):
    with closing(connect()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT asset,stamp FROM events WHERE id=? AND NOT cancelled",(event,)).fetchone()
        if not row:
            abort(404)
        try:
            session["edit_notice"]=verification.apply(db,event,request.form)
            inspection.record(db, "Verifiering borttagen" if request.form["action"]=="undo" else "Post verifierad",event)
        except ValueError as exc:
            session["edit_notice"]=str(exc)
        return redirect(url_for("index",asset=row["asset"],year=row["stamp"][:4],post=event,_anchor=f"affar-{event}"),303)


@app.post("/bekrafta-avgift")
def verify_fee():
    year=selected_year()
    with closing(connect()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        records={c:k4_view(report(rows(db,c),year)) for c in ASSETS}
        key=request.form.get("snapshot")
        line=next((x for x in charges.annual(db,records)["lines"] if key and x.get("snapshot")==key),None)
        if not line:
            session["fee_notice"]="Underlaget har ändrats. Kontrollera avgiften igen."
        elif request.form.get("action")=="undo" and line["status"]==charges.CONFIRMED:
            verification.record_fee(db,line,undo=True)
            inspection.record(db,"Avgiftsbekräftelse borttagen",line["event"])
            session["fee_notice"]="Bekräftelsen togs bort."
        elif request.form.get("confirm")=="yes" and request.form.get("action")=="verify":
            try:
                verification.check_documents(db,line["event"])
                verification.record_fee(db,line)
                inspection.record(db,"Avgift bekräftad",line["event"])
                session["fee_notice"]="Avgiften är bekräftad. Beräkningen är oförändrad."
            except ValueError as exc:
                session["fee_notice"]=str(exc)
        else:
            session["fee_notice"]="Ingen ändring gjordes."
    if request.form.get("journal") and line:
        session["edit_notice"]=session.pop("fee_notice")
        return redirect(url_for("index",asset=line["asset"],year=year,post=line["event"],_anchor=f"affar-{line['event']}"),303)
    return redirect(url_for("overview",year=year,_anchor="fees"),303)


@app.get("/oversikt")
def overview():
    year = selected_year()
    now = datetime.now(TZ)
    with closing(connect()) as db:
        db.execute("BEGIN")
        history = {c: rows(db, c) for c in ASSETS}
        by_year = {c: 0 for c in ASSETS}
        for item in db.execute("""SELECT i.*,coalesce(e.timestamp,i.timestamp) AS stamp
              FROM inbox_status i LEFT JOIN evidence e USING(asset,txid) WHERE NOT i.network_only"""):
            if item["asset"] in ASSETS and watch.unresolved(item) and datetime.fromtimestamp(item["stamp"], TZ).year == year:
                by_year[item["asset"]] += 1
        for item in db.execute("SELECT asset,payload FROM incomplete WHERE done=0"):
            raw = json.loads(item["payload"])
            period = raw.get("month") or datetime.fromtimestamp(raw["timestamp"], TZ).date().isoformat()
            if item["asset"] in ASSETS and period[:4] == str(year):
                by_year[item["asset"]] += 1
        portfolio = {c: k4_view(report(history[c], year)) for c in ASSETS}
        groups = {c: wallets.groups(db, c) for c in ASSETS} if year == now.year else {}
        comparisons = {c: balances.watched(db, c, groups[c], portfolio[c]["qty"], watch.INTERVAL) for c in groups}
        year_states = years.states(db, now.year)
        annual_charges = charges.annual(db, portfolio)
        issues = review.checks(db, year, portfolio)
        for coin, n in db.execute("SELECT asset,count(*) FROM incomplete WHERE done=0 GROUP BY asset"):
            issues.append((coin, f"Ofullständiga importrader · alla år · {n}", "incomplete"))
    charts = dashboard.series(history, portfolio, year, now.month if year == now.year else 12)
    return render_template("overview.html", estimates=tax.overview(portfolio), charts=charts, year=year, current=now.year,
                           charges=annual_charges, year_states=year_states, token=session.setdefault("token", secrets.token_hex(24)),
                           portfolio=portfolio, by_year=by_year, pending=any(by_year.values()), issues=issues, groups=groups, comparisons=comparisons,
                           enabled=dashboard.enabled(), auto_error=backups.AUTO_ERROR)


@app.get("/historik")
def historical_market():
    year = selected_year()
    now = datetime.now(TZ)
    months = 12 if year < now.year else now.month-1
    if not months or not dashboard.enabled():
        return render_template("history.html", bars=[])
    with closing(connect()) as db:
        db.execute("BEGIN")
        events = {c: rows(db, c) for c in ASSETS}
    portfolio = {c: report(events[c], year) for c in ASSETS}
    charts = dashboard.series(events, portfolio, year, months)
    return render_template("history.html", bars=history.chart(charts, history.prices(year)))


@app.get("/marknad")
def market_view():
    quotes = dashboard.spot()
    with closing(connect()) as db:
        db.execute("BEGIN")
        portfolio = {c: report(rows(db, c), datetime.now(TZ).year) for c in ASSETS}
    return render_template("market.html", market=dashboard.valuation(portfolio, quotes))


@app.post("/prisuppdatering")
def price_update():
    asset = request.args.get("asset","BTC")
    if asset not in ASSETS or not dashboard.enabled():
        abort(400)
    year = selected_year()
    watch.WAKE.set()
    session["price_notice"] = True
    return redirect(url_for("index", asset=asset, year=year, _anchor="kurser"),303)


@app.get("/k4.pdf")
def k4_pdf():
    year = selected_year()
    now = datetime.now(TZ)
    with closing(connect()) as db:
        db.execute("BEGIN")
        mark = years.states(db, now.year)[year]
        if not mark["done"]:
            session["year_error"] = f"Klarmarkera {year} innan du hämtar K4-underlaget."
            return redirect(url_for("overview", year=year, _anchor="year-status"), 303)
        portfolio = {c: report(rows(db, c), year) for c in ASSETS}
        from . import reports
        pdf=reports.k4_document(db,year,portfolio,mark,now.year)
    return send_file(BytesIO(pdf), mimetype="application/pdf", download_name=f"K4Flow-K4-D-{year}.pdf",
                     as_attachment=True)


@app.route("/rapporter",methods=["GET","POST"])
def reports_view():
    from . import reports
    year=selected_year()
    asset=request.args.get("asset","")
    if asset and asset not in ASSETS:
        abort(400)
    error=None
    with closing(connect()) as db:
        db.execute("BEGIN")
        data=reports.snapshot(db,year,asset,datetime.now(TZ).year)
        if request.method=="POST":
            kind=request.form.get("format")
            if kind not in reports.MIME and kind != "annual":
                abort(400)
            try:
                if request.form.get("revision")!=data["revision"]:
                    raise ValueError("Underlaget har ändrats. Granska den uppdaterade sidan och välj filer igen.")
                keys=request.form.getlist("original") if kind=="zip" else []
                stream=reports.export(db,data,kind,keys)
                title={"csv":"Journal","pdf":"Årsrapport","xlsx":"Beräkningar","zip":"Deklarationspaket","annual":"Årsunderlag"}[kind]
                if kind == "annual":
                    kind = "zip"
                return send_file(stream,mimetype=reports.MIME[kind],as_attachment=True,
                                 download_name=f"K4Flow-{title}-{year}-{data['scope']}.{kind}")
            except (OSError,sqlite3.Error,ValueError,ArithmeticError) as exc:
                error=str(exc) if isinstance(exc,ValueError) and str(exc).startswith(
                    ("Underlaget har","Välj högst","Dokumenturvalet","Exporten avbröts.")) else (
                    "Exporten avbröts. Kontrollera valda original och lagringsutrymme. Inget paket har lämnats ut.")
    return render_template("reports.html",**data,error=error,token=session.setdefault("token",secrets.token_hex(24)),
                           k4=declarations.groups(data["portfolio"])), 409 if error else 200


@app.get("/utkast.xlsx")
def download():
    year = selected_year() if "year" in request.args else None
    with closing(connect()) as db:
        db.execute("BEGIN")
        if year:
            from . import reports
            snapshot=reports.snapshot(db,year,"",datetime.now(TZ).year)
            data=excel.workbook(db,year,portfolio=snapshot["portfolio"],sections=snapshot["sections"])
        else:
            data = excel.workbook(db, year)
    return send_file(
        BytesIO(data), download_name=f"K4Flow-{year or 'utkast'}.xlsx", as_attachment=True
    )


@app.errorhandler(413)
def too_large(error):
    if request.endpoint == "archive_view":
        return "Filerna är för stora. Välj högst 8 MB totalt per uppladdning.", 413
    return error


@app.route("/arkiv",methods=["GET","POST"])
def archive_view():
    error = None
    with closing(connect()) as db:
        if request.method=="POST":
            try:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if request.form.get("action")=="upload":
                        files = request.files.getlist("original")
                        if not 1<=len(files)<=20:
                            raise ValueError("Välj 1–20 filer.")
                        if request.form.get("journal"):
                            target=request.form.get("event",type=int)
                            if "event" in request.args and request.args.get("event",type=int) != target:
                                raise ValueError(verification.STALE)
                            check=verification.states(db).get(target)
                            if not check or request.form.get("snapshot")!=check["key"]:
                                raise ValueError(verification.STALE)
                        added = total = 0
                        keys = set()
                        images = set()
                        for file in files:
                            data = file.read()
                            total += len(data)
                            if total > 8 * 1024 * 1024:
                                raise ValueError("Välj högst 8 MB totalt per uppladdning.")
                            key,new = archive.save(db,file.filename,data,request.form)
                            keys.add(key)
                            if file.filename.lower().endswith(archive.IMAGE):
                                images.add(key)
                            added += new
                            if request.form.get("event"):
                                archive.manage(db,key,dict(action="link",event=request.form["event"]))
                                inspection.record(db,"Original kopplat",int(request.form["event"]),key)
                        message = f"Sparade {added} nya dokument. Redan i arkivet: {len(files)-added}."
                        if request.form.get("event"):
                            message += f" Kopplade till journalposten: {len(keys)}."
                    else:
                        if request.form.get("action") == "suggested":
                            target = request.form.get("event",type=int)
                            check = verification.states(db).get(target)
                            if not check or request.form.get("snapshot") != check["key"]:
                                raise ValueError(verification.STALE)
                            if any(request.form["digest"] in keys for keys in archive.linked(db).values()):
                                raise ValueError("Originalet är redan kopplat. Uppdatera arkivet.")
                            archive.manage(db,request.form["digest"],dict(action="link",event=str(target)))
                            inspection.record(db,"Förslag godkänt",target,request.form["digest"])
                            updated = verification.states(db)[target]["key"]
                        else:
                            archive.manage(db,request.form["digest"],request.form)
                            action = request.form["action"]
                            key = request.form["digest"]
                            if action == "delete":
                                db.execute("DELETE FROM doc_facts WHERE digest=?",(key,))
                                db.execute("DELETE FROM review_log WHERE digest=? AND label LIKE 'Matchningsförslag%'",(key,))
                                inspection.record(db,"Original borttaget")
                            elif action in ("link","unlink","edit"):
                                inspection.record(db,{"link":"Original kopplat","unlink":"Original bortkopplat",
                                                      "edit":"Dokumentuppgifter ändrade"}[action],
                                                  request.form.get("event",type=int),key)
                        message = "Arkivet har uppdaterats."
                if request.form.get("action") == "suggested" and request.form.get("inline"):
                    return {"linked": target, "snapshot": updated}
                if request.form.get("action")=="upload" and not request.form.get("journal"):
                    session["match_uploads"] = sorted(images)
                if request.form.get("journal") and request.form["action"]=="upload":
                    session["upload_notice"] = dict(event=target, message=message)
                    if request.form["journal"] == "review":
                        return redirect(url_for("inspection_view",year=check["year"],_anchor=f"post-{target}"),303)
                    session["scan_journal"]=sorted(images)
                    return redirect(url_for("index",asset=check["asset"],year=check["year"],post=target,_anchor=f"affar-{target}"),303)
                session["archive_notice"] = message
                return redirect(url_for("archive_view",event=request.args.get("event",type=int),
                                        via="review" if request.args.get("via")=="review" else None),303)
            except (ValueError,KeyError,OSError,sqlite3.Error) as exc:
                error = str(exc) if isinstance(exc,ValueError) else archive.ERROR
                if request.form.get("action") == "suggested" and request.form.get("inline"):
                    return {"error": error}, 409
        db.execute("BEGIN")
        try:
            view = archive.catalogue(db,request.args)
            selected = view["selected"]
            picking = bool(selected and request.args.get("pick") == "1")
            if selected:
                view["items"] = [d for d in view["items"] if (selected in d["events"]) != picking]
                view["items"].sort(key=lambda d: d["type"] not in ("Bild", "PDF"))
        except ValueError:
            abort(404)
        return render_template("archive.html",**view,picking=picking,facts=inspection.observations(db),auto_match=session.pop("match_uploads",[]),error=error,notice=session.pop("archive_notice",None),
                               token=session.setdefault("token",secrets.token_hex(24)))


@app.get("/arkiv/<key>")
def original_download(key):
    try:
        with closing(connect()) as db:
            db.execute("BEGIN")
            name,data = archive.read(db,key)
    except (ValueError,sqlite3.Error,OSError):
        return archive.ERROR,404
    return send_file(BytesIO(data),download_name=name,mimetype="application/octet-stream",as_attachment=True)


@app.get("/arkiv/<key>/visa/<int:page>")
def original_preview(key, page):
    try:
        with closing(connect()) as db:
            db.execute("BEGIN")
            name, data = archive.read(db, key)
        suffix = Path(name).suffix.lower()
        if suffix not in archive.IMAGE or page < 1:
            abort(404)
        archive.inspect(name, data)
        count = 1
        small = request.args.get("mini") == "1"
        if suffix == ".pdf":
            data, count = documents.preview_page(data, page, small)
            suffix = ".png"
        elif page != 1:
            abort(404)
        elif small:
            data, suffix = documents.thumbnail(data), ".jpg"
    except documents.LargeThumbnail:
        return "Visa originalstorlek.", 413
    except documents.PreviewBusy:
        return "Försök igen om en stund.", 503, {"Retry-After": "2"}
    except (ValueError, sqlite3.Error, OSError):
        abort(404)
    response = send_file(BytesIO(data), mimetype="image/png" if suffix == ".png" else "image/jpeg")
    response.headers["X-Page-Count"] = str(count)
    return response


@app.get("/underlag/<asset>/<int:year>.zip")
@app.get("/underlag/<asset>/<int:year>/<int:event>.zip")
def journal_bundle(asset, year, event=None):
    if asset not in ASSETS or not 2009 <= year <= datetime.now(TZ).year:
        abort(404)
    label = f"-post-{event}" if event is not None else ""
    output = TemporaryFile()
    try:
        with closing(connect()) as db:
            db.execute("BEGIN")
            entries = report(rows(db, asset), year)["entries"]
            archive.bundle(db, entries, event, output)
        return send_file(output, mimetype="application/zip", as_attachment=True,
                         download_name=f"K4Flow-{asset}-{year}{label}.zip")
    except archive.BrokenOriginal as exc:
        output.close()
        return str(exc), 409, {"Content-Type": "text/plain; charset=utf-8"}
    except (ValueError, sqlite3.Error, OSError):
        output.close()
        return archive.ERROR, 404
    except Exception:
        output.close()
        raise


def import_file():
    key = request.form.get("archived")
    if key:
        with closing(connect()) as db:
            name,data = archive.read(db,key)
    else:
        file = request.files["file"]
        name,data = file.filename,file.read()
    return name,data,key


def keep_original(name,data,key):
    if request.form.get("keep_original") or key:
        with closing(connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            if not key:
                key,new = archive.save(db,name,data)
            if archive.info(db,key)["applied"]:
                raise ValueError("Originalet är redan importerat. Se Dokumentarkiv för tidigare kopplingar.")
    return key


@app.get("/underlag")
def receipt_hub():
    from .receipt_queue import Queue, AUTO
    year = selected_year()
    with closing(connect()) as db:
        db.execute("BEGIN")
        queue = Queue(db)
        events = {r["id"]: dict(r) for r in db.execute(
            "SELECT id,stamp,asset,kind,sek,original,currency FROM events WHERE NOT cancelled ORDER BY instant DESC,id DESC")}
        linked = {k: (event, label) for k, event, label in db.execute(
            "SELECT digest,event,label FROM review_log WHERE label LIKE ? ORDER BY id", (AUTO+"%",))}
        grouped = {}
        pending, done = [], []
        for key, f in queue.files.items():
            if not f["preview"]:
                continue
            if queue.links[key]:
                for event in queue.links[key]:
                    grouped.setdefault(event, []).append(f)
                if key in linked and linked[key][0] in queue.links[key]:
                    event, label = linked[key]
                    done.append(dict(file=f, reason=label, hits=[event]))
                continue
            hits, reason, safe = queue.evaluate(key)
            pending.append(dict(file=f, reason="Kontrollera mot originalet" if safe else reason, hits=hits))
        recent = []
        for key, saved in db.execute("SELECT digest,saved FROM originals ORDER BY saved DESC,rowid DESC"):
            if queue.files[key]["preview"]:
                recent.append((queue.files[key], saved, sorted(queue.links[key])))
                if len(recent) == 6:
                    break
        pending.sort(key=lambda i: not i["hits"])
        return render_template("receipt_hub.html", year=year, events=events, checks=queue.checks,
                               legacy=[k for k,f in queue.files.items() if f["preview"] and f["analyzed"] and not f.get("fx_read")],
                               recent=recent, grouped=grouped, pending=pending, done=done, token=session.setdefault("token",secrets.token_hex(24)))


@app.post("/underlag")
def receipt_action():
    from .receipt_queue import AUTO
    year = selected_year()
    try:
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            action = request.form.get("action")
            if action == "upload":
                f = request.files["original"]
                if not f.filename or not f.filename.lower().endswith(archive.IMAGE):
                    raise ValueError("Välj JPG, PNG eller PDF.")
                data = f.read()
                if len(data) > 8 * 1024 * 1024:
                    raise ValueError("Välj högst 8 MB per fil.")
                key, new = archive.save(db, f.filename, data)
                return dict(digest=key, new=new)
            event = request.form.get("event",type=int)
            key = request.form["digest"]
            state = verification.states(db).get(event)
            if not state or request.form.get("snapshot") != state["key"]:
                raise ValueError(verification.STALE)
            links = archive.linked(db)
            if action == "link" and not any(key in keys for keys in links.values()):
                archive.manage(db,key,dict(action=action,event=event))
                inspection.record(db,"Förslag godkänt",event,key)
            elif (action == "unlink" and key in links[event] and
                  db.execute("SELECT 1 FROM review_log WHERE digest=? AND event=? AND label LIKE ?",
                             (key,event,AUTO+"%")).fetchone()):
                archive.manage(db,key,dict(action=action,event=event))
                inspection.record(db,"Original bortkopplat",event,key)
            else:
                raise ValueError("Kopplingen har ändrats. Ladda om sidan.")
        return redirect(url_for("receipt_hub",year=year,_anchor="results"),303)
    except (ValueError, KeyError, OSError, sqlite3.Error) as exc:
        message = str(exc) if isinstance(exc, ValueError) else archive.ERROR
        return {"error": message}, 409


@app.post("/borskop/kontroll")
def deposit_check():
    from . import broker_api
    asset = request.form.get("asset")
    if asset not in ASSETS:
        abort(400)
    with closing(connect()) as db:
        item = db.execute("SELECT * FROM inbox WHERE asset=? AND txid=?",
                          (asset, request.form.get("txid"))).fetchone()
        records = bitpanda_check(db, item) if item else None
        if records is False:
            return {"error": "Kunde inte kontrollera Bitpanda."}
        unique = []
        for row in records or []:
            if row.get("withdrawal"):
                hits = broker_api.deposit_hits(db, row)
                if len(hits) == 1 and not hits[0]["event"]:
                    unique.append(imports.digest(hits[0]["txid"]))
        plans = {}
        if item and records and not g.get("panda_more"):
            plans = own_moves.preview_offers(db, records, item["txid"])
        cards = {}
        for plan in plans.values():
            html = render_template("own_move.html", plan=plan, token=session["token"])
            for key in (plan["txid"], plan["target"]):
                cards[imports.digest(key)] = html
        return {"cards": cards, "unique": [key for key in unique if unique.count(key) == 1],
                "warnings": {imports.digest(key): message for key, message in
                             broker_api.deposit_warnings(db, records or []).items()}}


@app.post("/borskop/flytt")
def book_own_move():
    from . import broker_api
    try:
        records, _, more = broker_api.fetch("Bitpanda")
        if more:
            raise ValueError(own_moves.STALE)
        with closing(connect()) as db, db:
            backups.protect(db, DB)
            db.execute("BEGIN IMMEDIATE")
            event, asset, year = own_moves.apply(db, records, request.form)
        with closing(connect()) as db:
            session["export_error"] = not excel.refresh(db, DB)
        session.pop("token", None)
        session["edit_notice"] = "Egen flytt sparad. Insättningen räknas inte som ett nytt köp."
        return redirect(url_for("index", asset=asset, year=year, post=event, _anchor=f"affar-{event}"), 303)
    except (ValueError, broker_api.Error, sqlite3.Error, ArithmeticError, OSError) as exc:
        error = str(exc) if isinstance(exc, (ValueError, broker_api.Error)) else own_moves.STALE
        return render_template("broker_purchases.html", year=selected_year(), services=broker_api.configured(),
                               service="Bitpanda", error=error, token=session["token"]), 409


@app.route("/borskop", methods=["GET", "POST"])
def broker_purchases():
    from . import broker_api
    year = selected_year()
    service = request.form.get("service", "")
    plans = {}
    rows, skipped, more, error = [], 0, False, ""
    key = None
    if request.method == "POST":
        try:
            if service not in broker_api.SERVICES:
                abort(400)
            if "apply" in request.form:
                key = session.get("broker_preview")
                with closing(connect()) as db, db:
                    if not key or key != request.form["apply"]:
                        abort(409)
                    saved = db.execute("SELECT payload FROM previews WHERE id=? AND created>=unixepoch()-1800",
                                       (key,)).fetchone()
                    if not saved:
                        raise broker_api.Error("Förhandsvisningen har löpt ut. Hämta köpen igen.")
                    records, signature = json.loads(saved[0])
                    if any(row["source"] != service for row in records):
                        abort(409)
                    backups.protect(db, DB)
                    db.execute("BEGIN IMMEDIATE")
                    result = broker_api.confirm(db, records, request.form.get("row", -1, type=int), signature)
                    db.execute("DELETE FROM previews WHERE id=?", (key,))
                session.pop("broker_preview", None)
                return redirect(url_for("index", asset=result["asset"], year=result["when"][:4],
                                        _anchor="post-" + imports.digest(result["target"])), 303)
            if request.form.get("action") != "fetch":
                abort(400)
            if service == "NBX" and request.form.get("nbx_ack") != "1":
                raise broker_api.Error("Bekräfta först att NBX-nyckeln har handelsbehörighet.")
            records, skipped, more = broker_api.fetch(service)
            if service == "Bitpanda" and records and not more:
                with closing(connect()) as preview_db:
                    own_moves.preview_offers(preview_db, records)
            if not backups.MUTATION.acquire(False):
                abort(409)
            g.writing = True
            if session.get("generation") != GENERATION or backups.RESETTING.is_set():
                abort(409)
            with closing(connect()) as db, db:
                db.execute("DELETE FROM previews WHERE id=? OR created<unixepoch()-1800",
                           (session.pop("broker_preview", None),))
                if records:
                    rows = broker_api.preview(db, records)
                    if service == "Bitpanda" and not more:
                        plans = own_moves.offers(db, records)
                    key = secrets.token_hex(24)
                    db.execute("INSERT INTO previews(id,payload) VALUES (?,?)",
                               (key, json.dumps([records, imports.digest(rows)])))
                    session["broker_preview"] = key
        except broker_api.Error as exc:
            error = str(exc)
        except (ValueError, sqlite3.Error, ArithmeticError, OSError):
            error = "Kunde inte kontrollera köpen. Kontrollera journalen och backupmappen."
    return render_template("broker_purchases.html", year=year, services=broker_api.configured(),
                           service=service, rows=rows, skipped=skipped, more=more, error=error, plans=plans,
                           key=key, token=session.setdefault("token", secrets.token_hex(24)))


@app.post("/arkiv/tolka")
def classify_original():
    from . import readers
    key = request.form["digest"]
    try:
        with closing(connect()) as db:
            db.execute("BEGIN")
            name,data = archive.read(db,key)
        candidates = []
        existing = []
        observation = None
        persist = request.form.get("analyze") == "1"
        central = persist and request.form.get("central") == "1"
        automatic = None
        retry_delivery = False
        retry_last = False
        if name.lower().endswith(archive.IMAGE):
            from . import receipt_match
            try:
                text = documents.extract(data)
            except documents.Unreadable:
                if not persist:
                    raise
                text = ""
            if persist:
                from . import doc_analysis
                observation = inspection.clean(doc_analysis.analyze(text) if text else {"unreadable":True})
                if request.form.get("fx_refresh") == "1" and not text:
                    return {"error":"Kunde inte läsa originalet. Tidigare analys behålls."},400
            try:
                provider, rows = receipt_match.archive_fields(text)
            except ValueError:
                if not persist:
                    raise
                provider, rows = observation["provider"], []
            support = picture = None
            if central:
                from . import exodus_support
                central = not exodus_support.SKIP.match(name)
            if central:
                picture = exodus_support.picture(name, data, text, observation)
                if picture:
                    retry_last = picture["role"] == exodus_support.BOOST
                    retry_delivery = retry_last or picture["role"] in (exodus_support.QUOTE, exodus_support.SENT)
                    observation.pop("unreadable", None)
                    observation.update(provider="Exodus",role="Skickat",asset="BTC")
                    if retry_delivery:
                        observation.update(status="Pågår", sek="", units=str(picture.get("units","")),
                                           fee_sek=str(picture.get("quoted") or ""), fee_units="")
                from . import ramp_support
                shot = ramp_support.capture(name)
                if shot and observation["status"] not in ("Slutförd", "Avvisad"):
                    retry_delivery = True
                    with closing(connect()) as reader:
                        reader.execute("BEGIN")
                        support = ramp_support.prepare(reader,key,shot,text,observation)
            if persist and observation["provider"] != "Okänd":
                provider = observation["provider"]
            with closing(connect()) as db, db:
                if persist:
                    if not backups.MUTATION.acquire(False):
                        abort(409)
                    g.writing = True
                    if session.get("generation") != GENERATION or backups.RESETTING.is_set():
                        abort(409)
                db.execute("BEGIN IMMEDIATE" if persist else "BEGIN")
                existing = sorted(event for event,keys in archive.linked(db).items() if key in keys)
                if not existing and (rows or central) and (not persist or observation["status"] not in ("Avvisad","Pågår")):
                    checks = verification.states(db)
                    for hit in receipt_match.suggest(db,text):
                        event = hit["id"]
                        amount_sek = db.execute("SELECT sek FROM events WHERE id=?", (event,)).fetchone()[0]
                        candidates.append(dict(hit, sek=fmt(amount_sek, 2), snapshot=checks[event]["key"],
                                               verified=checks[event]["verified"]))
                if persist:
                    if central and not picture and not existing and candidates:
                        from .receipt_queue import ramp_delivery
                        retry_delivery = ramp_delivery(db,key,text,observation,candidates) or retry_delivery
                    inspection.save(db,key,observation,candidates)
                    if central and not picture and not existing and candidates:
                        from .receipt_queue import auto_link
                        automatic = auto_link(db,key,candidates)
                    if picture and not existing:
                        automatic = exodus_support.link(db,key,picture,candidates)
                    if support and not existing and not automatic:
                        automatic = ramp_support.link(db,key,shot,support,candidates)
            if observation and observation.get("unreadable"):
                return {"error":"Kontrollera originalet manuellt."},400
            dates = [r["stamp"][:4] for r in rows if r["stamp"]]
        else:
            rows = readers.parse(data,name)
            provider = ", ".join(sorted({r["source"] for r in rows}))[:60]
            dates = [(r.get("month") or datetime.fromtimestamp(r["timestamp"],TZ).date().isoformat())[:4] for r in rows]
        return dict(automatic=automatic, retry_last=retry_last, retry_delivery=retry_delivery and not automatic, analysis={k:v for k,v in (observation or {}).items() if k!="refs"},
                    matches=candidates,existing=existing,provider=provider,count=len(rows),years=sorted(set(dates)),
                    assets=sorted({r["asset"] for r in rows if r["asset"]}))
    except (ValueError,TypeError,KeyError,ArithmeticError,OverflowError,OSError,sqlite3.Error):
        return {"error":"Kunde inte tolka automatiskt. Kontrollera originalet."},400


@app.post("/dokument")
def document_upload():
    try:
        name,data,key = import_file()
        text = documents.extract(data)
        proposals = documents.suggestions(text)
        key = keep_original(name,data,key)
        if key and request.form.get("keep_original"):
            from . import doc_analysis
            with closing(connect()) as db, db:
                inspection.save(db,key,doc_analysis.analyze(text),[])
        session.pop("ramp_preview", None)
        if proposals and proposals[0].get("ramp"):
            row = proposals[0]
            with closing(connect()) as db:
                db.execute("BEGIN")
                target = ramp.match(db, row, key)
            if target:
                preview = dict(row=row, key=key, target=target, nonce=secrets.token_hex(16))
                session["ramp_preview"] = preview
                return render_template("ramp.html", token=session["token"], **preview)
        session["document_key"] = key
    except (ValueError,OSError,sqlite3.Error,KeyError) as exc:
        return render_template("preview.html", error=str(exc) if isinstance(exc,ValueError) else archive.ERROR)
    return render_template("documents.html", rows=proposals, token=session["token"],original_key=key,
                           provider="Ramp" if proposals and proposals[0].get("ramp") else documents.provider(text))


@app.post("/ramp/avgift")
def ramp_fee():
    preview = session.pop("ramp_preview", None)
    if not preview or request.form.get("nonce") != preview["nonce"] or request.form.get("checked") != "yes":
        return render_template("preview.html", error=verification.STALE), 409
    try:
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            ramp.apply(db, preview)
            db.commit()
            session["export_error"] = not excel.refresh(db, DB)
    except (ValueError, OSError, sqlite3.Error) as exc:
        return render_template("preview.html", error=str(exc) if isinstance(exc, ValueError) else archive.ERROR)
    target = preview["target"]
    session["edit_notice"] = "Ramp-avgiften ingår i köpet. Antal och totalbelopp är oförändrade."
    return redirect(url_for("index", asset="BTC", year=target["stamp"][:4], post=target["event"],
                            _anchor=f"affar-{target['event']}"), 303)


@app.post("/kolumner")
def column_names():
    try:
        return columns.describe(request.files["file"].read(), request.form)
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError) as exc:
        return {"error": str(exc) if isinstance(exc, ValueError) else "Kontrollera filen."}, 400


@app.post("/import")
def upload():
    from .readers import parse

    token = session["token"]
    error = None
    preview = []
    migration = None
    original_key = None
    try:
        if "document_review" in request.form and "apply" not in request.form:
            try:
                original_key = request.form.get("original_key") or None
                if original_key!=session.get("document_key"):
                    raise ValueError("Dokumentet har ändrats. Läs in originalet igen.")
                records = documents.confirmed(request.form)
            except ValueError as exc:
                count = request.form.get("count", 0, type=int)
                fields = ("asset", "kind", "stamp", "units", "value", "fee", "currency", "skip")
                proposals = [{k: request.form.get(f"{k}_{i}", "") for k in fields}
                             for i in range(min(count, 100))]
                return render_template("documents.html", rows=proposals, error=str(exc),
                                       provider=request.form.get("provider"), original_key=original_key, token=token)
        elif "apply" not in request.form:
            name,data,original_key = import_file()
            records = columns.parse(data, request.form) if "mapped" in request.form else parse(data, name)
            if "check_balance" not in request.form:
                original_key = keep_original(name,data,original_key)
        with closing(connect()) as db, db:
            if "check_balance" in request.form and "apply" not in request.form:
                checks = balances.exodus(records)
                db.execute("BEGIN")
                for coin, check in checks.items():
                    if "error" not in check:
                        journal = report(rows(db, coin), datetime.now(TZ).year)["qty"]
                        check.update(journal=journal, diff=check["total"] - journal,
                                     history=balances.exodus_history(db, coin, records),
                                     analysis=diagnostics.statement(db, coin, records, rows(db, coin)))
                return render_template("preview.html", checks=checks)
            if "apply" not in request.form:
                db.execute("DELETE FROM previews WHERE created < unixepoch()-1800")
            if "apply" in request.form:
                key = session.get("preview")
                saved = db.execute(
                    "SELECT payload FROM previews WHERE id=? AND created >= unixepoch()-1800", (key,)
                ).fetchone()
                if not saved or key != request.form["apply"]:
                    raise ValueError(
                        "Förhandsgranskningen har löpt ut. Läs in filen igen."
                    )
                records, signature, original_key = json.loads(saved[0])
                if original_key and archive.info(db,original_key)["applied"]:
                    raise ValueError("Originalet är redan importerat.")
                preview = imports.preview(db, records)
                if imports.digest(preview) != signature:
                    raise ValueError("Underlaget ändrades. Läs in filen igen.")
                backups.protect(db,DB)
                db.execute("BEGIN IMMEDIATE")
                if imports.digest(imports.preview(db, records)) != signature:
                    raise ValueError("Underlaget ändrades. Läs in filen igen.")
                historical = request.form.get("historical")
                applied,prior = [],None
                if historical:
                    prior = db.execute("SELECT coalesce(max(id),0) FROM events").fetchone()[0]
                    legacy.apply(legacy.plan(db, records), db, request.form.get("duplicates"))
                else:
                    applied = imports.preview(db, records, True)
                    if request.form.get("batch"):
                        imports.book_verified(db, applied)
                archive.record_import(db,original_key,records,applied,prior)
                if historical or request.form.get("batch"):
                    for asset in ASSETS:
                        report(rows(db, asset), datetime.now(TZ).year)
                db.execute("DELETE FROM previews WHERE id=?", (key,))
                session.pop("preview", None)
                session.pop("token", None)
                db.commit()
                if historical or request.form.get("batch"):
                    session["export_error"] = not excel.refresh(db, DB)
                watch.WAKE.set()
                if historical:
                    return redirect(url_for("overview"), 303)
                return redirect(
                    url_for("index", asset=records[0]["asset"], _anchor="watch"), 303
                )
            preview = imports.preview(db, records)
            migration = legacy.plan(db, records)
            key = secrets.token_hex(24)
            db.execute(
                "INSERT INTO previews(id,payload) VALUES (?,?)",
                (key, json.dumps([records, imports.digest(preview), original_key], default=str)),
            )
            session["preview"] = key
    except (
        ValueError,
        TypeError,
        KeyError,
        OverflowError,
        OSError,
        ArithmeticError,
        sqlite3.Error,
    ) as exc:
        error = (
            str(exc)
            if isinstance(exc, ValueError)
            else "Kontrollera filformat och belopp."
        )
    return render_template(
        "preview.html",
        records=preview, migration=migration, original_key=original_key,
        token=token,
        error=error,
        key=session.get("preview"),
        assets=ASSETS,
    )


@app.route("/kopior", methods=["GET", "POST"])
def copies():
    global GENERATION
    year = selected_year()
    error = session.pop("reset_error", None)
    with closing(connect()) as db:
        if request.method == "POST":
            try:
                if "login_name" in request.form:
                    name = request.form["login_name"].strip()
                    if name != request.form.get("repeat_name", "").strip():
                        raise ValueError("Användarnamnen måste vara likadana.")
                    login.change(DB, name)
                    session.clear()
                    session["generation"] = GENERATION
                    session["notice"] = "Användarnamnet är sparat."
                elif "import_folder" in request.form:
                    dropfolder.configure(db, DB, request.form["import_folder"],request.form.get("folder_archive")=="yes")
                    session["notice"] = "Inställningen för importmappen är sparad."
                elif "schedule" in request.form:
                    backups.save_schedule(DB, request.form.get("at", ""), request.form.get("days", ""),
                                          request.form.get("weeks","0"), request.form.get("months","0"))
                    session["notice"] = "Schemat är sparat. Äldre automatiska kopior rensas efter nästa lyckade dagliga kopia."
                elif "destination" in request.form:
                    try:
                        backups.select_folder(DB, request.form["destination"])
                    except OSError:
                        raise ValueError("Kan inte skriva till vald mapp. Kontrollera sökväg och rättigheter i Unraid. Valet är oförändrat.")
                    session["notice"] = "Skrivtest godkänt. Nya kopior sparas på vald plats."
                elif "encryption" in request.form:
                    with backups.FILES:
                        backup_crypto.configure(DB, request.form["encryption"])
                    session["notice"] = "Krypteringsvalet gäller nya kopior. Tidigare kopior är oförändrade."
                elif "trial" in request.form:
                    name = request.form["trial"]
                    count, docs, balances = backups.trial(db, DB, name, request.form.get("phrase", ""))
                    stamp = datetime.strptime(backups.NAME.fullmatch(name)[2], "%Y%m%d-%H%M%S-%f")
                    session["notice"] = (
                        f"Provåterställning godkänd · {stamp:%Y-%m-%d %H:%M:%S} · "
                        f"{count} {'journalpost' if count==1 else 'journalposter'} · {docs} original · {fmt(balances['BTC'])} BTC · "
                        f"{fmt(balances['SOL'])} SOL. Din journal är oförändrad."
                    )
                elif "documents" in request.form:
                    name = request.form["documents"]
                    stream = backups.documents(db, DB, name, request.form.get("phrase", ""))
                    return send_file(
                        stream,
                        mimetype="application/zip",
                        as_attachment=True,
                        download_name=f"K4Flow-original-{backups.NAME.fullmatch(name)[2]}.zip",
                    )
                elif "repair_archive" in request.form:
                    if request.form.get("confirm") != "REPARERA":
                        raise ValueError("Kontrollera mappen och skriv REPARERA.")
                    count = backups.repair_archive(
                        db, DB, request.form["repair_archive"], request.form.get("phrase", "")
                    )
                    session["notice"] = f"Arkivet kontrollerat. Reparerade original: {count}."
                elif "create" in request.form:
                    phrase = request.form.get("phrase", "")
                    repeat = request.form.get("repeat_phrase", "")
                    if (phrase or repeat) and backup_crypto.password(phrase) != backup_crypto.password(
                        repeat
                    ):
                        raise ValueError("Lösenfraserna måste vara likadana.")
                    if request.form.get("create") == "encrypted" and not phrase:
                        raise ValueError("Ange en lösenfras.")
                    backups.create(db, DB, phrase=phrase)
                    session["notice"] = "Säkerhetskopian är skapad och kontrollerad."
                elif "reconcile" in request.form:
                    with db:
                        db.execute("BEGIN IMMEDIATE")
                        linked = sum(reconcile.link_history(db, coin) for coin in ASSETS)
                    session["notice"] = f"{linked} nya kopplingar till Krypto-K4. Journalen är oförändrad."
                elif "reset" in request.form:
                    if request.form.get("confirm") != "RENSA" or request.form.get("scope") not in ("all", "history"):
                        raise ValueError("Välj vad du vill rensa och skriv RENSA för att bekräfta.")
                    keep = request.form["scope"] == "history"
                    backups.reset(db, DB, keep)
                    rev_error=""
                    try:
                        revx_sync.clear(DB,remove=not keep,history=True)
                    except OSError:
                        rev_error=" Revolut-data kunde inte rensas helt. Återkalla den hos Revolut X före omstart."
                    GENERATION = secrets.token_hex(16)
                    reset_session()
                    session["export_error"] = not excel.refresh(db, DB)
                    session["notice"] = "Journal och importer rensade. Importmappen är avstängd. En skyddskopia finns nedan. " + (
                        "Bevakningen hämtar plånbokshändelserna på nytt." if keep else "Även plånböcker och bevakningar är rensade.") + rev_error
                    if keep:
                        watch.WAKE.set()
                elif request.form.get("confirm") == "ÅTERSTÄLL":
                    backups.restore(db, DB, request.form["restore"],request.form.get("phrase",""))
                    revx_sync.clear(DB)
                    GENERATION = secrets.token_hex(16)
                    reset_session()
                    session["export_error"] = not excel.refresh(db, DB)
                    session["notice"] = (
                        "Journalen återställdes. Importmappen är avstängd. Den tidigare versionen finns som skyddskopia."
                    )
                else:
                    raise ValueError("Skriv ÅTERSTÄLL för att bekräfta.")
                session.pop("token", None)
                return redirect(url_for("copies", year=request.args.get("year")), 303)
            except ValueError as exc:
                error = str(exc)
            except (OSError, sqlite3.Error, ArithmeticError, TypeError):
                error = (
                    "Kunde inte slutföra åtgärden. Kontrollera fil och lagringsutrymme."
                )
            if "reset" in request.form:
                session["reset_error"] = f"Rensningen avbröts. {error}"
                session.pop("token", None)
                return redirect(url_for("copies", year=request.args.get("year")), 303)
        try:
            files = backups.listing(DB)
        except OSError:
            files = []
            error = error or "Vald backupmapp kan inte läsas. Kontrollera monteringen eller byt plats."
        try:
            plan = backups.plan(DB)
        except (ValueError, OSError):
            plan = ("", "", "", "")
            error = error or "Schemat kan inte läsas. Spara ett nytt schema."
        encrypted = backup_crypto.enabled(DB)
        key_error = False
        if encrypted:
            try:
                backup_crypto.mounted()
            except (OSError,ValueError):
                key_error=True
        failed = []
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='alerts'").fetchone():
            failed = [
                r[0] for r in db.execute("SELECT channel FROM alerts WHERE error=1")
            ]
        return render_template(
            "copies.html", file_protection=documents.file_guard.protection(),
            year=year, files=files, username=g.username, folder=dropfolder.view(db, DB),
            resetting=backups.RESETTING.is_set(),
            last_reset=db.execute("SELECT * FROM last_reset").fetchone(),
            counts=db.execute("""SELECT (SELECT COUNT(*) FROM events WHERE NOT cancelled),
                (SELECT COUNT(*) FROM inbox_status WHERE NOT network_only), (SELECT COUNT(*) FROM incomplete WHERE NOT done),
                (SELECT COUNT(*) FROM watches WHERE addresses!=''),
                (SELECT COUNT(*) FROM inbox_status WHERE network_only)""").fetchone(),
            plan=plan, encrypted=encrypted, key_error=key_error,
            legacy_plan=not (DB.parent / ".backup-plan").is_file(),
            market_enabled=dashboard.enabled(),
            sync_seconds=watch.INTERVAL,
            external=backups.external_selected(DB),
            error=error,
            auto_error=backups.AUTO_ERROR,
            token=session.setdefault("token", secrets.token_hex(24)),
            notice=session.pop("notice", None),
            channels=alerts.channels().keys(),
            failed=failed,
        )


@app.get("/kopior/<name>")
def download_copy(name):
    try:
        file = backups.checked(DB, name)
    except (ValueError, OSError):
        abort(404)
    return send_file(
        file.resolve(), as_attachment=True, download_name=name, conditional=False
    )


@app.route("/matchning", methods=["GET", "POST"])
def match_history():
    year = selected_year()
    asset = request.args.get("asset", "BTC")
    if asset not in ASSETS:
        abort(400)
    error = None
    with closing(connect()) as db:
        if request.method == "POST":
            keys = request.form.getlist("pair")
            try:
                if len(keys)>1:
                    if len(set(keys))!=len(keys) or not set(keys).issubset({r[0] for r in matching.scan(db,asset)["ready"]}):
                        raise ValueError("Förslagen har ändrats. Inget sparades. Granska igen.")
                    backups.protect(db,DB)
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    original_rows = edits.states(db,asset)
                    matching.apply(db, asset, keys)
                    edits.save_log(db,asset,"link",original_rows,edits.states(db,asset))
                session.pop("token", None)
                session["matched"] = len(keys)
                return redirect(url_for("match_history", asset=asset, year=year), 303)
            except ValueError as exc:
                error = str(exc)
            except (sqlite3.IntegrityError, sqlite3.OperationalError):
                return render_template("matching.html", year=year, asset=asset, ready=[], review=[],
                                       duplicates=[], notice=None,
                                       error="Databasen kunde inte uppdateras. Inget sparades. Öppna Matchning igen om en stund."), 409
        db.execute("BEGIN")
        return render_template("matching.html", year=year, asset=asset, error=error,
                               notice=session.pop("matched", None),
                               token=session.setdefault("token", secrets.token_hex(24)),
                               **matching.scan(db, asset))


@app.route("/byten", methods=["GET", "POST"])
def swaps():
    year = selected_year()
    now = datetime.now(TZ)
    error = None
    with closing(connect()) as db:
        if request.method == "POST":
            try:
                backups.protect(db, DB)
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    message = exchanges.apply(db, year, request.form, now)
                session.pop("token", None)
                session["export_error"] = not excel.refresh(db, DB)
                session["swap_message"] = message
                return redirect(url_for("swaps", year=year), 303)
            except ValueError as exc:
                error = str(exc)
            except sqlite3.IntegrityError:
                error = exchanges.STALE
        db.execute("BEGIN")
        return render_template("swaps.html", year=year, current=now.year, error=error,
                               message=session.pop("swap_message", None), data=exchanges.view(db,year),
                               token=session.setdefault("token",secrets.token_hex(24)))


@app.get("/avstamning")
def balance_history():
    asset = request.args.get("asset", "BTC")
    if asset not in ASSETS:
        abort(400)
    year = selected_year()
    with closing(connect()) as db:
        db.execute("BEGIN")
        events = rows(db, asset)
        try:
            journal = report(events, year)
            analysis = diagnostics.network(db, asset, year, events, watch.INTERVAL, year_view=True)
        except ValueError as exc:
            journal = None
            analysis = dict(error=f"Kontrollera journalen. {exc}")
        return render_template("reconciliation.html", asset=asset, year=year,
                               current=datetime.now(TZ).year, analysis=analysis,
                               journal=journal)


@app.route("/andra", methods=["GET","POST"])
def editor():
    asset, year = request.args.get("asset","BTC"), selected_year()
    if asset not in ASSETS:
        abort(400)
    key = request.args.get("id", type=int)
    now = datetime.now(TZ)
    error = preview = None
    with closing(connect()) as db:
        if request.method == "POST":
            try:
                db.execute("BEGIN IMMEDIATE")
                rates = session.get("edit_rates", {}) if "confirm" in request.form else {}
                result = edits.preview(
                    db, asset, edits.states(db, asset), request.form, now, candidates, rates
                )
                if "confirm" in request.form:
                    if request.form["confirm"] != "yes" or result["signature"] != session.get("edit_preview"):
                        raise ValueError(edits.STALE)
                    if result["overlaps"] and request.form.get("separate")!="yes":
                        raise ValueError("Kontrollera överlappningen och bekräfta att händelserna är separata.")
                    if len(result["changes"]) > 1 or request.form.get("action") in (
                        "batch",
                        "undo",
                        "cancel",
                        "merge",
                        "split",
                    ):
                        db.rollback()
                        backups.protect(db, DB)
                        db.execute("BEGIN IMMEDIATE")
                        result = edits.preview(db,asset,edits.states(db,asset),request.form,now,candidates,rates)
                        if result["signature"] != session.get("edit_preview"):
                            raise ValueError(edits.STALE)
                    db.commit()
                    session.pop("edit_preview",None)
                    session.pop("edit_rates",None)
                    session.pop("token",None)
                    session["export_error"] = not excel.refresh(db,DB)
                    session["edit_notice"] = "Sparat. Du kan ångra ändringen i Ändringshistorik."
                    target = next((r for _,r in result["changes"] if not r["cancelled"]),None)
                    return redirect(url_for("index",asset=asset,year=target["stamp"][:4] if target else year,
                                            _anchor="journal"),303)
                preview = result
                session["edit_preview"] = result["signature"]
                session["edit_rates"] = rates
            except ValueError as exc:
                error = str(exc)
            except (KeyError, TypeError, ArithmeticError, OverflowError, sqlite3.Error):
                error = "Kontrollera uppgifterna och försök igen. Inget sparades."
            finally:
                db.rollback()
        db.execute("BEGIN")
        data = edits.states(db,asset)
        row = data.get(key)
        if key and not row:
            abort(404)
        logs = edits.logbook(db,asset)
        if row:
            logs = [entry for entry in logs if any(new["id"]==key for _,new in entry["changes"])]
        options, duplicates = [], []
        if row and not row["cancelled"] and not preview:
            for other in data.values():
                if row["kind"] in ("Köp","Sälj") and other["kind"]==row["kind"] and not other["cancelled"]:
                    try:
                        if edits.portions.duplicate(row,other):
                            duplicates.append(other)
                    except ValueError:
                        continue
            if not row["link"]:
                for item in edits.links(db,asset):
                    if item["conflict"] or item["ignored"] or item["event"] or item["stale"]:
                        continue
                    if row["atoms"] != abs(item["atoms"]+item["fee"]) or row["fee_atoms"] != item["fee"]:
                        continue
                    if any(m["id"]==key for m in candidates(db,asset,item)):
                        options.append(dict(item,time=datetime.fromtimestamp(item["timestamp"],TZ).strftime("%Y-%m-%d %H:%M")))
        values = edits.defaults(row) if row else {}
        if request.form.get("action")=="edit" and error and error!=edits.STALE:
            values.update({k:request.form[k] for k in values if k in request.form})
            values["fx_later"]=request.form.get("fx_later","")
        return render_template("editor.html",asset=asset,year=year,row=row,values=values,
            entries=[r for r in reversed(list(data.values())) if int(r["stamp"][:4])==year],
            logs=logs, options=options, duplicates=duplicates, helper=edits, error=error, preview=preview,
            names=sorted(set(wallets.labels(db,asset).values()) | {a["name"] for a in past.accounts(db,asset)}), revision=edits.revision(db,asset,data),
            token=session.setdefault("token",secrets.token_hex(24)))


@app.get("/granskning")
def inspection_view():
    year = selected_year()
    page = min(100000,max(0,request.args.get("sida",0,type=int)))
    with closing(connect()) as db:
        db.execute("BEGIN")
        portfolio = {c:k4_view(report(rows(db,c),year)) for c in ASSETS}
        view = inspection.build(db,year,portfolio)
        log, more = inspection.history(db,page)
        states = years.states(db,datetime.now(TZ).year)
        periods = {year,datetime.now(TZ).year}
        totals = {}
        checks = verification.states(db)
        for data in checks.values():
            y = data["year"]
            periods.add(y)
            counters = totals.setdefault(y,[0,0])
            if data["kind"]!="Justering":
                counters[0] += int(data["verified"])
                counters[1] += 1
        origin = request.args.get("origin", 0, type=int)
        return render_template("inspection.html",**view,year=year,periods=sorted(periods,reverse=True),
                               origin=origin if year < origin <= datetime.now(TZ).year else None,
                               totals=totals,marks=states,log=log,page=page,more=more,
                               checks=checks,upload_notice=session.pop("upload_notice",None),
                               token=session.setdefault("token",secrets.token_hex(24)))
