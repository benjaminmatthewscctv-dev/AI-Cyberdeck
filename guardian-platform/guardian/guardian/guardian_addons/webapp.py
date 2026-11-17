"""Harbor as a web app, for iPhones (and anything with a browser) without an App Store build.

    GET /app                      the app: a single page that talks to this node's existing phone API
    GET /app/manifest.webmanifest lets Safari's "Add to Home Screen" open it full-screen like an app
    GET /app/icon-180.png         home-screen icon (iOS wants a PNG apple-touch-icon)
    GET /app/icon-512.png
    GET /app/sw.js                offline shell; browsers only run it over HTTPS (e.g. tailscale serve)
    GET /app/money                the money app (Part 11): the same page with only the money tab, its own manifest
    GET /app/money/manifest.webmanifest   so it installs as its own home-screen app

The page signs in the same way the Android app does: a link code minted in the admin panel (the protected
person's phone) or a circle invite code (a verifier). The code is kept in the browser's storage for this
address only. Nothing here adds an API: every call goes to the routes the Android app already uses, under the
same token checks.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

STATIC = Path(__file__).resolve().parents[1] / "static"

# The HTTPS node URLs the web app may talk to, primary first. With more than one node, set
# GUARDIAN_WEBAPP_NODES on every node to the SAME ordered, comma-separated list so each serves the same
# failover order and allows the others as cross-origin API callers (the nodes replicate, so the data behind
# them is identical). Since 2026-10-11 the home PC is the only host (the deck hub was repurposed).
DEFAULT_NODES = [
    "https://laptop-r4uvue36.tail06adb8.ts.net",   # home PC: the host
]


def webapp_nodes() -> list[str]:
    raw = os.environ.get("GUARDIAN_WEBAPP_NODES", "")
    nodes = [u.strip().rstrip("/") for u in raw.split(",") if u.strip()]
    return nodes or list(DEFAULT_NODES)


def security_headers(nodes: list[str]) -> dict[str, str]:
    # The page loads nothing off-origin except the peer nodes' APIs on failover, so connect-src lists
    # 'self' plus every node. 'unsafe-inline' is needed for the single inline <script> and <style>;
    # everything else is locked down. frame-ancestors 'none' keeps the linked app out of any <iframe>.
    # Pwned Passwords is the one outside address: the page sends only the first 5 characters of a password's SHA-1
    # fingerprint (k-anonymity) and compares the rest itself, so the password never leaves the page.
    connect = " ".join(["'self'", *nodes, "https://api.pwnedpasswords.com"])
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
    "name": "Harbor",
    "short_name": "Security",
    "start_url": "/app",
    "scope": "/app",
    "display": "standalone",
    "background_color": "#0f1720",
    "theme_color": "#0f1720",
    "icons": [{"src": "/app/icon-180.png", "sizes": "180x180", "type": "image/png"},
              {"src": "/app/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}],
    # Share sheet -> Harbor: a shared link/text or an image opens the Check tab pre-filled. The
    # browser POSTs the shared item to /app/share (multipart so an image can ride along); the server
    # forwards text/url into the Check tab and the page sends an image on to /api/f/check/image.
    "share_target": {
        "action": "/app/share",
        "method": "POST",
        "enctype": "multipart/form-data",
        "params": {"title": "title", "text": "text", "url": "url",
                   "files": [{"name": "image", "accept": ["image/*"]}]},
    },
}

# Cache only the app shell; API answers are never cached (they carry the household's state). The node list
# is cached too, so an installed app still knows its failover peers when its own node's web server is down.
# Part 11: /app is the protection app, /app/money the money app: one page (app.html), told which app it is by
# <html data-app="money">, with only that app's tabs. The money app's manifest has its own name and start page.
def money_manifest() -> dict:
    from .. import brand
    m = {k: v for k, v in MANIFEST.items() if k != "share_target"}    # sharing a link goes to the protection app
    m.update({"name": brand.name("money"), "short_name": "Money", "start_url": "/app/money", "scope": "/app/money"})
    return m


def money_page() -> str:
    from .. import brand
    html = (STATIC / "app.html").read_text(encoding="utf-8")
    html = html.replace('<html lang="en">', '<html lang="en" data-app="money">', 1)
    html = html.replace('href="/app/manifest.webmanifest"', 'href="/app/money/manifest.webmanifest"', 1)
    html = re.sub(r"<title>[^<]*</title>", lambda _: f"<title>{brand.name('money')}</title>", html, count=1)
    html = re.sub(r'(<meta name="apple-mobile-web-app-title" content=")[^"]*', lambda m: m.group(1) + "Money", html, count=1)
    return html


SERVICE_WORKER = """
const SHELL = 'sc-shell-v3';
const FILES = ['/app', '/app/manifest.webmanifest', '/app/money', '/app/money/manifest.webmanifest', '/app/icon-180.png', '/app/nodes.json'];
self.addEventListener('install', e => e.waitUntil(caches.open(SHELL).then(c => c.addAll(FILES)).then(() => self.skipWaiting())));
self.addEventListener('activate', e => e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== SHELL).map(k => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener('fetch', e => {
  const u = new URL(e.request.url);
  if (e.request.method !== 'GET' || u.pathname.startsWith('/api/')) return;
  if (FILES.includes(u.pathname)) e.respondWith(fetch(e.request).then(r => { const c = r.clone(); caches.open(SHELL).then(s => s.put(e.request, c)); return r; }).catch(() => caches.match(e.request)));
});
"""


def _parse_share(content_type: str, body: bytes) -> tuple[dict, bool]:
    """Best-effort parse of a Web Share Target POST into (text fields, has_image). Handles multipart/form-data
    and application/x-www-form-urlencoded without needing python-multipart. Never raises."""
    from urllib.parse import parse_qs
    fields: dict[str, str] = {}
    has_image = False
    ct = (content_type or "").lower()
    try:
        if "multipart/form-data" in ct and "boundary=" in ct:
            boundary = content_type.split("boundary=", 1)[1].strip().strip('"')
            marker = ("--" + boundary).encode()
            for part in body.split(marker):
                if not part or part in (b"--", b"--\r\n", b"\r\n"):
                    continue
                head, _, content = part.partition(b"\r\n\r\n")
                head_s = head.decode("utf-8", "ignore").lower()
                if "content-disposition" not in head_s:
                    continue
                name = ""
                m = re.search(r'name="([^"]*)"', head.decode("utf-8", "ignore"))
                if m:
                    name = m.group(1)
                is_file = 'filename="' in head.decode("utf-8", "ignore")
                if is_file or "content-type: image/" in head_s:
                    if "image/" in head_s or name in ("image", "images", "file"):
                        has_image = True
                    continue
                if name:
                    fields[name] = content.rstrip(b"\r\n").decode("utf-8", "ignore")
        elif "application/x-www-form-urlencoded" in ct or (body and b"=" in body):
            for k, v in parse_qs(body.decode("utf-8", "ignore")).items():
                fields[k] = v[0] if v else ""
    except Exception:  # noqa: BLE001 - a malformed share must not 500
        pass
    return fields, has_image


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

    @app.get("/app/money", include_in_schema=False)
    def money_app():
        return HTMLResponse(money_page(), headers={"cache-control": "no-cache", **headers})

    @app.get("/app/money/manifest.webmanifest", include_in_schema=False)
    def money_app_manifest():
        return Response(json.dumps(money_manifest()), media_type="application/manifest+json")

    @app.get("/app/share", include_in_schema=False)
    def share_landing():
        # The share-target landing is the same single page; it reads ?text= / ?url= and opens the Check tab.
        return FileResponse(STATIC / "app.html", headers={"cache-control": "no-cache", **headers})

    @app.post("/app/share", include_in_schema=False)
    async def share_target(request: Request):
        """Web Share Target. A shared link or text is forwarded into the Check tab via a 303 redirect to
        /app/share?text=...&url=...; a shared image lands on the Check tab, which uploads it to
        /api/f/check/image. The image bytes are not stored server-side. The body is parsed here (no
        python-multipart dependency) for both multipart/form-data and urlencoded shares."""
        from urllib.parse import urlencode
        fields, has_image = _parse_share(request.headers.get("content-type", ""), await request.body())
        text = str(fields.get("text") or fields.get("title") or "")[:4000]
        url = str(fields.get("url") or "")[:2048]
        params = {}
        if has_image:
            params["share"] = "image"
        if url:
            params["url"] = url
        if text:
            params["text"] = text
        q = ("?" + urlencode(params)) if params else ""
        return RedirectResponse(url="/app/share" + q, status_code=303, headers=headers)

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
