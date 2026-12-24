"""No addresses, amounts or endpoint URLs in messages or logs."""

import json
import os
from urllib.request import HTTPRedirectHandler, Request, build_opener


from .backups import RESETTING


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def channels():
    return {k: os.getenv(k) for k in ("NTFY_URL", "HA_WEBHOOK") if os.getenv(k)}


def deliver(channel, url, count, failed):
    text = f"K4Flow · {count} händelser att granska."
    if failed:
        text += " Synkfel."
    if channel == "HA_WEBHOOK":
        body = json.dumps({"count": count, "sync_error": failed}).encode()
        mime = "application/json"
    else:
        body = text.encode()
        mime = "text/plain; charset=utf-8"
    if not url.startswith(("https://", "http://")):
        raise ValueError()
    req = Request(url, data=body, headers={"Content-Type": mime})
    with build_opener(NoRedirect()).open(req, timeout=5) as response:
        if not 200 <= response.status < 300:
            raise OSError()


def notify(db):
    configured = channels()
    if not configured:
        return
    db.execute(
        "CREATE TABLE IF NOT EXISTS alerts(channel TEXT PRIMARY KEY, state TEXT, error INTEGER)"
    )
    open_ids = [
        r[0]
        for r in db.execute("""SELECT entry_id FROM inbox_status WHERE NOT network_only AND (conflict=1
        OR (stale=1 AND event IS NOT NULL) OR (stale=0 AND event IS NULL AND ignored=0)) ORDER BY entry_id""")
    ]
    open_ids.extend("import-" + r[0] for r in db.execute(
        "SELECT id FROM incomplete WHERE done=0 ORDER BY id"))
    count = len(open_ids)
    failed = bool(db.execute("SELECT 1 FROM watches WHERE failed=1").fetchone())
    state = json.dumps([open_ids, failed])
    for channel, url in configured.items():
        if RESETTING.is_set():
            return
        old = db.execute(
            "SELECT state FROM alerts WHERE channel=?", (channel,)
        ).fetchone()
        if old and old[0] == state:
            continue
        error = 0
        previous, had_error = json.loads(old[0]) if old and old[0] else ([], False)
        if set(open_ids).difference(previous) or (failed and not had_error):
            try:
                deliver(channel, url, count, failed)
            except Exception:
                error = 1
        with db:
            db.execute(
                "INSERT OR REPLACE INTO alerts VALUES(?,?,?)",
                (channel, None if error else state, error),
            )
