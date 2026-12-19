import os
import secrets
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo
from flask import Flask, abort, redirect, render_template, request, session, url_for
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
    stamp = datetime.strptime(f["stamp"], "%Y-%m-%dT%H:%M")
    local = stamp.replace(tzinfo=TZ)
    if local.utcoffset() != local.replace(fold=1).utcoffset():
        raise ValueError("Tiden är tvetydig eller saknas vid sommartidsbyte.")
    if local > now or stamp.year < 2009:
        raise ValueError("Välj en tid från 2009 fram till nu.")
    units = amount(f["units"], ASSETS[asset])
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
    conn.execute("""INSERT INTO events
      (token,asset,stamp,kind,instant,atoms,original,currency,rate,observed,sek,verified)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
      (session["token"], asset, stamp.strftime("%Y-%m-%d %H:%M"), f["kind"], local.astimezone(timezone.utc).isoformat(), atoms,
       str(value), f["currency"], str(rate) if rate else None, day.isoformat() if day else None, str(sek), bool(verified)))
    return stamp.year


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
                    if "cancel" in request.form:
                        conn.execute("UPDATE events SET cancelled=1 WHERE asset=? AND id=?",
                                     (asset, request.form["cancel"]))
                        target = year
                    else:
                        target = insert(conn, asset, now)
                    report(rows(conn, asset), now.year)
                session.pop("token", None)
                return redirect(url_for("index", asset=asset, year=target), 303)
            except ValueError as exc:
                error = str(exc)
            except sqlite3.IntegrityError:
                error = "Posten är redan registrerad. Ladda om sidan."
                session.pop("token", None)
        history = rows(conn, asset)
        return render_template("index.html", asset=asset, year=year, current=now.year,
            now=now.strftime("%Y-%m-%dT%H:%M"), data=report(history, year), error=error,
            token=session.setdefault("token", secrets.token_hex(24)))
    finally:
        conn.close()
