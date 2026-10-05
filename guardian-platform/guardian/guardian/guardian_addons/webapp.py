"""Security Center as a web app, for iPhones (and anything with a browser) without an App Store build.

    GET /app                      the app: a single page that talks to this node's existing phone API
    GET /app/manifest.webmanifest lets Safari's "Add to Home Screen" open it full-screen like an app
    GET /app/icon-180.png         home-screen icon (iOS wants a PNG apple-touch-icon)
    GET /app/icon-512.png
    GET /app/sw.js                offline shell; browsers only run it over HTTPS (e.g. tailscale serve)

The page signs in the same way the Android app does: a link code minted in the admin panel (the protected
person's phone) or a circle invite code (a verifier). The code is kept in the browser's storage for this
address only. Nothing here adds an API: every call goes to the routes the Android app already uses, under the
same token checks.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response

STATIC = Path(__file__).resolve().parents[1] / "static"

# The HTTPS node URLs the web app may talk to, primary first. The home PC leads; the deck hub (and any
# other node) follow and take over only when the PC does not answer. Set GUARDIAN_WEBAPP_NODES on every
# node to the SAME ordered, comma-separated list so each one serves the same failover order and allows
# the others as cross-origin API callers. The data behind them is identical (the nodes replicate).
DEFAULT_NODES = [
    "https://laptop-r4uvue36.tail06adb8.ts.net",   # home PC: primary
    "https://deckhub.tail06adb8.ts.net",           # deck hub (Pi 5): supporting / overflow
]


def webapp_nodes() -> list[str]:
    raw = os.environ.get("GUARDIAN_WEBAPP_NODES", "")
    nodes = [u.strip().rstrip("/") for u in raw.split(",") if u.strip()]
    return nodes or list(DEFAULT_NODES)


def security_headers(nodes: list[str]) -> dict[str, str]:
    # The page loads nothing off-origin except the peer nodes' APIs on failover, so connect-src lists
    # 'self' plus every node. 'unsafe-inline' is needed for the single inline <script> and <style>;
    # everything else is locked down. frame-ancestors 'none' keeps the linked app out of any <iframe>.
    connect = " ".join(["'self'", *nodes])
    return {
        "content-security-policy": (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            f"img-src 'self' data:; connect-src {connect}; manifest-src 'self'; worker-src 'self'; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        ),
        "x-content-type-options": "nosniff",
        "x-frame-options": "DENY",
        "referrer-policy": "no-referrer",
    }


MANIFEST = {
    "name": "Security Center",
    "short_name": "Security",
    "start_url": "/app",
    "scope": "/app",
    "display": "standalone",
    "background_color": "#0f1720",
    "theme_color": "#0f1720",
    "icons": [{"src": "/app/icon-180.png", "sizes": "180x180", "type": "image/png"},
              {"src": "/app/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}],
}

# Cache only the app shell; API answers are never cached (they carry the household's state). The node list
# is cached too, so an installed app still knows its failover peers when its own node's web server is down.
SERVICE_WORKER = """
const SHELL = 'sc-shell-v2';
const FILES = ['/app', '/app/manifest.webmanifest', '/app/icon-180.png', '/app/nodes.json'];
self.addEventListener('install', e => e.waitUntil(caches.open(SHELL).then(c => c.addAll(FILES)).then(() => self.skipWaiting())));
self.addEventListener('activate', e => e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== SHELL).map(k => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener('fetch', e => {
  const u = new URL(e.request.url);
  if (e.request.method !== 'GET' || u.pathname.startsWith('/api/')) return;
  if (FILES.includes(u.pathname)) e.respondWith(fetch(e.request).then(r => { const c = r.clone(); caches.open(SHELL).then(s => s.put(e.request, c)); return r; }).catch(() => caches.match(e.request)));
});
"""


def mount_webapp(app: FastAPI) -> None:
    nodes = webapp_nodes()
    headers = security_headers(nodes)

    # A page served by one node calls its peer's API on failover, which the browser treats as cross-origin:
    # allow exactly the known node URLs (not "*"), for the token header and the methods the app uses. The
    # phone is already a tailnet client, so this does not widen who can reach the API, only which page origins
    # the browser will hand an answer back to.
    app.add_middleware(CORSMiddleware, allow_origins=nodes, allow_credentials=False,
                       allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
                       allow_headers=["authorization", "content-type"], max_age=600)

    @app.get("/app", include_in_schema=False)
    def page():
        return FileResponse(STATIC / "app.html", headers={"cache-control": "no-cache", **headers})

    @app.get("/app/nodes.json", include_in_schema=False)
    def nodes_json():
        # No secrets: just the HTTPS URLs, primary first. The page reads it to build its failover order.
        return Response(json.dumps({"primary": nodes[0], "nodes": nodes}),
                        media_type="application/json", headers={"cache-control": "no-cache"})

    @app.get("/app/manifest.webmanifest", include_in_schema=False)
    def manifest():
        return Response(json.dumps(MANIFEST), media_type="application/manifest+json")

    @app.get("/app/icon-{size}.png", include_in_schema=False)
    def icon(size: int):
        p = STATIC / f"app-icon-{size}.png"
        if size not in (180, 512) or not p.exists():
            return Response(status_code=404)
        return FileResponse(p, media_type="image/png", headers={"cache-control": "max-age=86400"})

    @app.get("/app/sw.js", include_in_schema=False)
    def sw():
        return Response(SERVICE_WORKER, media_type="text/javascript", headers={"cache-control": "no-cache", "service-worker-allowed": "/app"})
