import os
import secrets
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo
from flask import Flask, abort, redirect, render_template, request, session, url_for
from . import watch
from .ledger import ASSETS, amount, money, report
from .rates import quote

TZ = ZoneInfo("Europe/Stockholm")
app = Flask(__name__)
app.config.update(SECRET_KEY=secrets.token_bytes(32), SESSION_COOKIE_SAMESITE="Strict",
                  MAX_CONTENT_LENGTH=16384)
DB = Path(os.getenv("DATA_DIR", "data")) / "journal.sqlite"
PASSWORD = os.getenv("K4FLOW_PASSWORD", "")


def connect():
    DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS events (
      id INTEGER PRIMARY KEY, token TEXT UNIQUE, asset TEXT, stamp TEXT, kind TEXT,
      instant TEXT, atoms INTEGER, original TEXT, currency TEXT, rate TEXT, observed TEXT, sek TEXT, verified INTEGER,
      cancelled INTEGER DEFAULT 0)""")
    watch.schema(conn)
    return conn


@app.before_request
def secure():
    auth = request.authorization
    if not PASSWORD:
        return "Ange K4FLOW_PASSWORD vid start.", 503
    if not auth or auth.type != "basic" or auth.username != "k4flow" or not secrets.compare_digest(
            (auth.password or "").encode(), PASSWORD.encode()):
        return "Logga in", 401, {"WWW-Authenticate": 'Basic realm="K4Flow", charset="UTF-8"'}
    if request.method == "POST" and (not session.get("token") or
            session["token"] != request.form.get("token")):
        abort(403)


@app.after_request
def headers(response):
    response.headers.update({"Cache-Control": "no-store", "X-Frame-Options": "DENY",
                             "Referrer-Policy": "no-referrer"})
    return response


@app.template_filter()
def fmt(x, digits=None):
    value = Decimal(x)
    s = f"{money(value):,.2f}" if digits == 2 else f"{value:,f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s.replace(",", " ").replace(".", ",")


def rows(conn, asset):
    return conn.execute("SELECT * FROM events WHERE asset=? AND cancelled=0 ORDER BY instant,id",
                        (asset,)).fetchall()


def insert(conn, asset, now):
    f = request.form
    txid = f.get("txid")
    if txid:
        item = pending(conn, asset, txid)
        expected = {"in": "Köp", "out": "Sälj"}.get(item["kind"])
        if not expected or f["kind"] != expected:
            raise ValueError("Kontrollera typen före registrering.")
        local = datetime.fromtimestamp(item["timestamp"], TZ)
        stamp = local.replace(tzinfo=None)
        units = Decimal(abs(item["atoms"])).scaleb(-ASSETS[asset])
        if conn.execute("SELECT 1 FROM events WHERE asset=? AND kind='Startsaldo' AND cancelled=0 AND instant>=?",
                        (asset, local.astimezone(timezone.utc).isoformat())).fetchone():
            raise ValueError("Händelsen ligger vid eller före startsaldot. Kontrollera historiken.")
        if not units or item["fee"]:
            raise ValueError("Granska transaktioner med separat avgift manuellt.")
    else:
        stamp = datetime.strptime(f["stamp"], "%Y-%m-%dT%H:%M")
        local = stamp.replace(tzinfo=TZ)
        if local.utcoffset() != local.replace(fold=1).utcoffset():
            raise ValueError("Tiden är tvetydig eller saknas vid sommartidsbyte.")
        units = amount(f["units"], ASSETS[asset])
    if local > now or stamp.year < 2009:
        raise ValueError("Välj en tid från 2009 fram till nu.")
    value = amount(f["original"], 2)
    if f["kind"] not in ("Köp", "Sälj", "Startsaldo"):
        abort(400)
    if f["kind"] == "Startsaldo" and f["currency"] != "SEK":
        raise ValueError("Ange startsaldots omkostnadsbelopp i SEK.")
    atoms = int(units.scaleb(ASSETS[asset]))
    if atoms > 2**63 - 1:
        raise ValueError("För stort antal.")
    verified = f.get("verified", "").strip()
    if verified and f["currency"] != "SEK":
        sek = amount(verified, 2)
        rate, day = None, None
    else:
        verified = ""
        rate, day = quote(f["currency"], stamp.date())
        sek = money(rate*value)
    if txid:
        conn.execute("BEGIN IMMEDIATE")
        if dict(pending(conn, asset, txid)) != dict(item):
            raise ValueError("Transaktionen ändrades. Läs in sidan igen.")
        if candidates(conn, asset, item):
            raise ValueError("Möjlig dubblett. Kontrollera befintlig journalpost först.")
    created = conn.execute("""INSERT INTO events
      (token,asset,stamp,kind,instant,atoms,original,currency,rate,observed,sek,verified)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
      (session["token"], asset, stamp.strftime("%Y-%m-%d %H:%M"), f["kind"], local.astimezone(timezone.utc).isoformat(), atoms,
       str(value), f["currency"], str(rate) if rate else None, day.isoformat() if day else None, str(sek), bool(verified)))
    if txid:
        conn.execute("UPDATE inbox SET event=? WHERE asset=? AND txid=?", (created.lastrowid, asset, txid))
    return stamp.year


def pending(db, asset, txid):
    item = db.execute("SELECT * FROM inbox WHERE asset=? AND txid=? AND event IS NULL AND ignored=0 AND stale=0",
                      (asset, txid)).fetchone()
    if not item:
        raise ValueError("Posten är redan hanterad eller saknas.")
    return item


def candidates(db, asset, item):
    kind = {"in":"Köp","out":"Sälj"}.get(item["kind"])
    if not kind or item["fee"]:
        return []
    return db.execute("""SELECT id,stamp,sek FROM events WHERE asset=? AND kind=? AND atoms=?
        AND cancelled=0 AND abs(unixepoch(instant)-?)<=259200
        AND NOT EXISTS (SELECT 1 FROM inbox WHERE event=events.id)""",
        (asset,kind,abs(item["atoms"]),item["timestamp"])).fetchall()


def inbox_action(db, asset, f):
    if "save_addresses" in f:
        watch.configure(db, asset, f["addresses"])
        watch.WAKE.set()
    elif "refresh" in f:
        if not watch.LOCK.locked():
            watch.WAKE.set()
    elif "ignore" in f:
        db.execute("UPDATE inbox SET ignored=1-ignored WHERE asset=? AND txid=? AND event IS NULL",
                   (asset,f["ignore"]))
    elif "link" in f:
        db.execute("BEGIN IMMEDIATE")
        item = pending(db,asset,f["txid"])
        if not any(str(r["id"]) == f["link"] for r in candidates(db,asset,item)):
            raise ValueError("Kontrollera matchningen igen.")
        db.execute("UPDATE inbox SET event=? WHERE asset=? AND txid=?",(f["link"],asset,f["txid"]))
    elif "unlink" in f:
        db.execute("UPDATE inbox SET event=NULL WHERE asset=? AND txid=? AND conflict=0 AND stale=0", (asset,f["unlink"]))
    else:
        abort(400)



@app.route("/", methods=["GET", "POST"])
def index():
    now = datetime.now(TZ)
    asset = request.args.get("asset", "BTC")
    year = request.args.get("year", now.year, type=int)
    if asset not in ASSETS or not 2009 <= year <= now.year:
        abort(400)
    conn = connect()
    error = None
    try:
        if request.method == "POST":
            try:
                with conn:
                    if "inbox" in request.form:
                        inbox_action(conn, asset, request.form)
                        target = year
                    elif "cancel" in request.form:
                        conn.execute("UPDATE inbox SET event=NULL,conflict=0 WHERE asset=? AND event=?",
                                     (asset,request.form["cancel"]))
                        conn.execute("UPDATE events SET cancelled=1 WHERE asset=? AND id=?",
                                     (asset, request.form["cancel"]))
                        target = year
                    else:
                        target = insert(conn, asset, now)
                    report(rows(conn, asset), now.year)
                session.pop("token", None)
                anchor = "watch" if "inbox" in request.form else None
                return redirect(url_for("index", asset=asset, year=target, _anchor=anchor), 303)
            except ValueError as exc:
                error = str(exc)
            except sqlite3.IntegrityError:
                error = "Posten är redan registrerad. Ladda om sidan."
                session.pop("token", None)
        history = rows(conn, asset)
        inbox = watch.view(conn, asset)
        for item in inbox["items"]:
            if not item["event"] and not item["ignored"] and not item["stale"]:
                item["matches"] = candidates(conn, asset, item)
        return render_template("index.html", inbox=inbox, asset=asset, year=year, current=now.year,
            now=now.strftime("%Y-%m-%dT%H:%M"), data=report(history, year), error=error,
            token=session.setdefault("token", secrets.token_hex(24)))
    finally:
        conn.close()
