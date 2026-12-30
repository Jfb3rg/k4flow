#!/bin/bash
set -euo pipefail
image=$1
name=k4flow-smoke-$$
parent=$(mktemp -d)
folder=$parent/appdata
mkdir "$folder"
# The bind mount is owned by UID 99, as on Unraid.
cleanup() {
    docker rm -fv "$name" >/dev/null 2>&1 || true
    docker run --rm --user 0:0 -v "$parent:/smoke" --entrypoint python "$image" -c 'import shutil; shutil.rmtree("/smoke/appdata")'
    rm -f "$parent/cookies"
    rmdir "$parent"
}
trap cleanup EXIT
docker run --rm --user 0:0 -v "$folder:/data" --entrypoint python "$image" -c 'import os; os.chown("/data",99,100); os.chmod("/data",0o755)'
export K4FLOW_PASSWORD="$(openssl rand -hex 24)"
docker run -d --name "$name" -p 127.0.0.1::8080 -v "$folder:/data" -e K4FLOW_PASSWORD -e MARKET_PRICES=0 "$image"
ready() {
    local url=http://$(docker port "$name" 8080/tcp)
    curl -fsS --retry 12 --retry-delay 1 --retry-all-errors "$url/health"
    test "$(curl -s -o /dev/null -w '%{http_code}' "$url/")" = 401
    local token
    token=$(curl -fsS -c "$parent/cookies" "$url/logga-in" | sed -n 's/.*name="signin_token" value="\([^"]*\)".*/\1/p')
    test -n "$token"
    curl -fsS -b "$parent/cookies" -c "$parent/cookies" --data "signin_token=$token&username=k4flow&password=$K4FLOW_PASSWORD" "$url/logga-in" >/dev/null
    curl -fsS -b "$parent/cookies" "$url/" | grep "Saldoavstämning" >/dev/null
}
ready
docker exec "$name" python -c 'import shutil; assert all(shutil.which(x) for x in ("tesseract", "pdfinfo", "pdftotext", "pdftoppm", "prlimit"))'
docker exec "$name" tesseract --list-langs | grep -Fx swe
docker exec "$name" python -c 'import sqlite3; db=sqlite3.connect("/data/journal.sqlite"); db.execute("CREATE TABLE smoke (id INTEGER)")'
docker restart "$name"
ready
docker exec "$name" python -c 'import sqlite3; sqlite3.connect("/data/journal.sqlite").execute("SELECT id FROM smoke")'
# Exercise the packaged native libraries as the unprivileged application user.
docker exec -i "$name" python - <<'PY'
from importlib.util import find_spec
from pathlib import Path
from app import documents, k4pdf
from app.ledger import report
import pyvips

protection = documents.file_guard.protection()
print("Filskydd", protection)
assert protection in ("full", "network")
assert find_spec("PIL") is None and find_spec("reportlab") is None
thumb = documents.thumbnail(Path("app/static/ikon.png").read_bytes())
assert pyvips.Image.jpegload_buffer(thumb).width == 240
pdf = k4pdf.document({"BTC": report([], 2025)}, 2025, "test", 0, False, 0, 0)
page, count = documents.preview_page(pdf, 1)
assert count == 1 and page.startswith(b"\x89PNG")
PY
