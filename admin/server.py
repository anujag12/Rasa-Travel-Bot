"""Admin portal for human-handover requests: list, search, set a status, add notes, export, erase.

    python admin/server.py        # http://localhost:8090, needs ADMIN_PASSWORD in .env

Standard library only (plus python-dotenv). Security:
  * No default password: it refuses to start without ADMIN_PASSWORD.
  * Listens on 127.0.0.1 unless ADMIN_HOST is set.
  * Constant-time password check; 5 wrong tries lock that address out for 60 s.
  * Random session cookie: HttpOnly, SameSite=Strict, 8 hours.
  * Changes need a custom header, as a second guard against cross-site requests.
  * Only the chat page's own origins may frame it (CSP frame-ancestors).
  * The page uses textContent only, never innerHTML, and sends a strict CSP.
  * CSV export neutralises spreadsheet formulas (=, +, -, @).
"""

import csv
import hmac
import io
import json
import os
import re
import secrets
import sys
import time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

import handover_store  # noqa: E402

STATIC_DIR = Path(__file__).resolve().parent
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/admin.js": ("admin.js", "application/javascript; charset=utf-8"),
    "/admin.css": ("admin.css", "text/css; charset=utf-8"),
}

SESSION_COOKIE = "goeco_admin"
SESSION_TTL = 8 * 3600
MAX_FAILED_LOGINS = 5
LOCKOUT_SECONDS = 60
MAX_BODY_BYTES = 20_000

SESSIONS = {}        # token -> expiry timestamp
FAILED_LOGINS = {}   # ip -> (count, first_failure_time)

# The chat page shows this portal in an overlay, so it may frame it, but no other site
# (clickjacking). Add origins with ADMIN_FRAME_ORIGINS="https://chat.example.com ...".
FRAME_ORIGINS = "http://localhost:8080 http://127.0.0.1:8080 " + os.environ.get("ADMIN_FRAME_ORIGINS", "")

CSP = (
    "default-src 'self'; style-src 'self' https://fonts.googleapis.com; "
    "font-src https://fonts.gstatic.com; img-src 'self' data:; "
    f"frame-ancestors {FRAME_ORIGINS.strip()}; base-uri 'none'; form-action 'self'"
)


def get_password() -> str:
    password = os.environ.get("ADMIN_PASSWORD", "")
    if not password:
        sys.exit(
            "ADMIN_PASSWORD is not set. Add a line like ADMIN_PASSWORD=<a long password> to .env "
            "(see .env.example) - the admin portal will not start without one."
        )
    return password


ADMIN_PASSWORD = None  # set in main(), so importing this module for tests needs no env


def csv_safe(value) -> str:
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


class Handler(BaseHTTPRequestHandler):
    server_version = "GoEcoAdmin"

    # ---- helpers -------------------------------------------------------
    def log_message(self, fmt, *args):  # quieter; never logs request bodies
        sys.stderr.write("[admin] %s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, status, body=b"", content_type="application/json", extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in (extra_headers or []):
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, payload, extra_headers=None):
        self._send(status, json.dumps(payload).encode(), extra_headers=extra_headers)

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            return None
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def _authed(self) -> bool:
        raw = self.headers.get("Cookie")
        if not raw:
            return False
        jar = cookies.SimpleCookie()
        try:
            jar.load(raw)
        except cookies.CookieError:
            return False
        morsel = jar.get(SESSION_COOKIE)
        if not morsel:
            return False
        expiry = SESSIONS.get(morsel.value)
        if not expiry or expiry < time.time():
            SESSIONS.pop(morsel.value, None)
            return False
        return True

    def _csrf_ok(self) -> bool:
        # A custom header cannot be sent cross-site without a CORS preflight (never approved
        # here), so it shows the request came from this page's own script.
        return self.headers.get("X-Requested-With") == "goeco-admin"

    def _client_ip(self) -> str:
        return self.client_address[0]

    def _handover_id(self, path):
        m = re.fullmatch(r"/api/handovers/(\d+)", path)
        return int(m.group(1)) if m else None

    # ---- routing -------------------------------------------------------
    def do_GET(self):
        url = urlparse(self.path)
        path = url.path

        if path in STATIC_FILES:
            name, ctype = STATIC_FILES[path]
            return self._send(200, (STATIC_DIR / name).read_bytes(), ctype)

        if path == "/api/me":
            return self._json(200, {"authenticated": self._authed()})

        if not path.startswith("/api/"):
            return self._json(404, {"error": "not found"})
        if not self._authed():
            return self._json(401, {"error": "login required"})

        params = parse_qs(url.query)
        if path == "/api/handovers":
            status = (params.get("status") or [None])[0]
            query = (params.get("q") or [""])[0].strip()[:100] or None
            return self._json(200, {
                "handovers": handover_store.list_handovers(status=status, query=query),
                "counts": handover_store.status_counts(),
            })

        if path == "/api/impact":
            return self._json(200, handover_store.impact_summary())

        if path == "/api/export.csv":
            return self._export_csv()

        hid = self._handover_id(path)
        if hid is not None:
            record = handover_store.get_handover(hid)
            return self._json(200, record) if record else self._json(404, {"error": "not found"})
        return self._json(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        if not self._csrf_ok():
            return self._json(400, {"error": "bad request"})

        if path == "/api/login":
            return self._login()
        if path == "/api/logout":
            raw = self.headers.get("Cookie") or ""
            for token in SESSIONS.copy():
                if token in raw:
                    SESSIONS.pop(token, None)
            return self._json(200, {"ok": True}, [("Set-Cookie", self._cookie_header("", 0))])
        return self._json(404, {"error": "not found"})

    def do_PATCH(self):
        if not self._authed():
            return self._json(401, {"error": "login required"})
        if not self._csrf_ok():
            return self._json(400, {"error": "bad request"})
        hid = self._handover_id(urlparse(self.path).path)
        body = self._read_json()
        if hid is None or body is None:
            return self._json(400, {"error": "bad request"})
        status = body.get("status")
        notes = body.get("notes")
        if status is not None and status not in handover_store.STATUSES:
            return self._json(400, {"error": "invalid status"})
        if notes is not None and not isinstance(notes, str):
            return self._json(400, {"error": "invalid notes"})
        if not handover_store.update_handover(hid, status=status, notes=notes):
            return self._json(404, {"error": "not found"})
        return self._json(200, handover_store.get_handover(hid))

    def do_DELETE(self):
        if not self._authed():
            return self._json(401, {"error": "login required"})
        if not self._csrf_ok():
            return self._json(400, {"error": "bad request"})
        hid = self._handover_id(urlparse(self.path).path)
        if hid is None or not handover_store.delete_handover(hid):
            return self._json(404, {"error": "not found"})
        return self._json(200, {"ok": True})

    # ---- actions -------------------------------------------------------
    def _cookie_header(self, token, max_age):
        return f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}"

    def _login(self):
        ip = self._client_ip()
        count, first = FAILED_LOGINS.get(ip, (0, 0))
        if count >= MAX_FAILED_LOGINS and time.time() - first < LOCKOUT_SECONDS:
            return self._json(429, {"error": "Too many attempts - wait a minute and try again."})
        if count >= MAX_FAILED_LOGINS:
            FAILED_LOGINS.pop(ip, None)
            count, first = 0, 0

        body = self._read_json() or {}
        supplied = body.get("password")
        if isinstance(supplied, str) and hmac.compare_digest(supplied.encode(), ADMIN_PASSWORD.encode()):
            FAILED_LOGINS.pop(ip, None)
            token = secrets.token_urlsafe(32)
            SESSIONS[token] = time.time() + SESSION_TTL
            return self._json(200, {"ok": True}, [("Set-Cookie", self._cookie_header(token, SESSION_TTL))])

        FAILED_LOGINS[ip] = (count + 1, first or time.time())
        return self._json(401, {"error": "Incorrect password."})

    def _export_csv(self):
        buf = io.StringIO()
        writer = csv.writer(buf)
        columns = [
            "id", "created_at", "status", "user_email", "origin", "destination", "extra_stops",
            "travel_dates", "budget", "sustainability_level", "transport_mode",
            "last_user_message", "notes",
        ]
        writer.writerow(columns)
        for record in handover_store.list_handovers():
            writer.writerow([csv_safe(record.get(c)) for c in columns])
        self._send(200, buf.getvalue().encode(), "text/csv; charset=utf-8", [
            ("Content-Disposition", 'attachment; filename="handover-requests.csv"'),
        ])


def main():
    global ADMIN_PASSWORD
    ADMIN_PASSWORD = get_password()
    host = os.environ.get("ADMIN_HOST", "127.0.0.1")
    port = int(os.environ.get("ADMIN_PORT", "8090"))
    handover_store.status_counts()  # creates the table on first run
    print(f"Admin portal running at http://{host}:{port}  (handover db: {handover_store.DB_PATH})")
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
