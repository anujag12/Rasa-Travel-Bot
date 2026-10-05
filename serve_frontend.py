"""Serve frontend/ on http://localhost:8080 with caching off.

Python's stock `http.server` sends no cache headers, so a browser can keep an old app.js
after it changes. Run:  python serve_frontend.py   # http://localhost:8080/index.html
"""
import functools
import http.server
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "frontend"


class NoCacheHandler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


if __name__ == "__main__":
    port = int(os.environ.get("FRONTEND_PORT", "8080"))
    handler = functools.partial(NoCacheHandler, directory=str(ROOT))
    print(f"Serving {ROOT} at http://localhost:{port}/index.html")
    http.server.ThreadingHTTPServer(("", port), handler).serve_forever()
