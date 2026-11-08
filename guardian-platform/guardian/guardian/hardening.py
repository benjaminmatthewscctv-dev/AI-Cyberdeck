"""Production hardening for the HTTP layer (Part 9, P2). Installed by guardian.api.create_app.

One pure-ASGI middleware plus two exception handlers:

* Request size: a body larger than MAX_REQUEST_MB (default 16) is refused with 413 before the route reads it.
  The phone-app upload (/api/admin/app/releases, its own 200 MB check) and the knowledge import
  (/api/admin/import) have larger ceilings. Chunked bodies are counted as they arrive.
* CSRF: a state-changing request (POST / PUT / PATCH / DELETE) that carries a session cookie (the admin
  `guardian_session` or an account `guardian_user`) and no bearer token must come from this server's own pages:
  its Origin (or, without one, its Referer) must name the host the request was sent to, or one of the web-app
  nodes / CSRF_TRUSTED_ORIGINS. A request with neither header is a non-browser client (the phone admin app,
  scripts) and is let through: a forged cross-site request always carries Origin. The cookies are also
  SameSite=Strict, so this is the second lock on the same door.
* Security headers on every HTML page that has not set its own policy (the web app at /app sets a stricter
  one): CSP, X-Frame-Options, X-Content-Type-Options, Referrer-Policy, Permissions-Policy. JSON answers under
  /api/ get Cache-Control: no-store unless the route chose a cache policy itself.
* Errors: an unexpected exception answers {"detail": "...", "error": "internal"} with status 500. The stack
  trace goes to the server log only (with the route, never the query string or body). A validation error
  answers {"detail": "<one plain sentence>", "errors": [{loc, msg, type}]}: the submitted values are not
  echoed back (a mistyped password would otherwise come straight back in the reply).

Also here: cookie_secure(request) for the session cookies, and LoginGuard, the admin-password throttle.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from collections import defaultdict, deque
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

log = logging.getLogger("guardian.http")

MB = 1024 * 1024
SESSION_COOKIES = ("guardian_session", "guardian_user")
UNSAFE = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# no state behind these: the share target only redirects into the page, DoH only answers DNS questions
CSRF_EXEMPT = ("/app/share", "/dns-query")
BODY_CEILINGS = {"/api/admin/app/releases": 210 * MB, "/api/admin/import": 128 * MB}

# Pages Guardian serves itself: scripts and styles inline, Google Fonts for the typeface, data:/blob: images
# (QR codes, icons, downloaded configs). Nothing else off-origin; no framing, no plugins, no <base> tricks.
PAGE_CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com data:; "
            "img-src 'self' data: blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
            "frame-ancestors 'none'")
PAGE_HEADERS = {
    "content-security-policy": PAGE_CSP,
    "x-frame-options": "DENY",
    "x-content-type-options": "nosniff",
    # same-origin, not no-referrer: under no-referrer the browser sends "Origin: null" on the page's own POSTs
    "referrer-policy": "same-origin",
    "permissions-policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
}
INTERNAL = "Something went wrong on Guardian's side. Try again in a minute; if it keeps happening, restart Guardian."
CROSS_SITE = "This request came from another website, so Guardian refused it. Open the admin panel directly and try again."


def max_request_bytes() -> int:
    try:
        return max(1, int(float(os.environ.get("MAX_REQUEST_MB", "16") or 16) * MB))
    except ValueError:
        return 16 * MB


def trusted_origins() -> set[str]:
    raw = os.environ.get("CSRF_TRUSTED_ORIGINS", "")
    out = {o.strip().rstrip("/").lower() for o in raw.split(",") if o.strip()}
    try:
        from .guardian_addons.webapp import webapp_nodes
        out |= {n.lower() for n in webapp_nodes()}
    except Exception:   # noqa: BLE001 - add-ons off
        pass
    return out


def cookie_secure(request: Request) -> bool:
    """Secure cookies whenever the page came over https: Guardian's own TLS port, or the Tailscale https proxy
    (uvicorn turns its X-Forwarded-Proto into the request scheme for TRUSTED_PROXIES only)."""
    return request.url.scheme == "https"


def _headers(scope) -> dict[str, str]:
    return {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}


def _netloc(url: str) -> str | None:
    try:
        p = urlsplit(url)
    except ValueError:
        return None
    if p.scheme not in ("http", "https") or not p.netloc:
        return None
    host, port = p.hostname or "", p.port
    default = {"http": 80, "https": 443}[p.scheme]
    host = f"[{host}]" if ":" in host else host
    return f"{host}:{port}".lower() if port and port != default else host.lower()


def _host_set(h: dict[str, str]) -> set[str]:
    out = set()
    for raw in (h.get("host", ""), h.get("x-forwarded-host", "")):
        for part in raw.split(","):
            part = part.strip().lower()
            if part:
                out.add(part)
                if part.endswith(":80") or part.endswith(":443"):
                    out.add(part.rsplit(":", 1)[0])
    return out


def same_site(h: dict[str, str], trusted: set[str]) -> bool | None:
    """True: the request names this server (or a trusted node) as its source. False: another site. None: the
    browser said nothing usable (or it is not a browser).

    Sec-Fetch-Site (every current browser) is the strongest signal and is sent whatever the page's referrer
    policy. A page with Referrer-Policy: no-referrer (the web app) makes the browser send `Origin: null` even for
    its own same-origin POSTs, so "null" alone is not proof of another site; with Sec-Fetch-Site saying
    cross-site it is."""
    sfs = h.get("sec-fetch-site", "").strip().lower()
    if sfs in ("same-origin", "none"):
        return True
    host_set = _host_set(h)
    origin = h.get("origin", "").strip()
    if origin and origin.lower() != "null":
        if origin.rstrip("/").lower() in trusted:
            return True
        loc = _netloc(origin)
        return bool(loc) and loc in host_set
    if sfs in ("same-site", "cross-site"):
        return False
    referer = h.get("referer", "").strip()
    if referer:
        try:
            p = urlsplit(referer)
        except ValueError:
            return False
        if f"{p.scheme}://{p.netloc}".lower() in trusted:
            return True
        loc = _netloc(referer)
        return bool(loc) and loc in host_set
    return None


class _TooLarge(Exception):
    pass


class HardeningMiddleware:
    def __init__(self, app, limit: int | None = None, trusted: set[str] | None = None):
        self.app = app
        self.limit = limit or max_request_bytes()
        self.trusted = trusted if trusted is not None else trusted_origins()

    def ceiling(self, path: str) -> int:
        for prefix, n in BODY_CEILINGS.items():
            if path == prefix or path.startswith(prefix + "/"):
                return max(n, self.limit)
        return self.limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        method = scope.get("method", "GET").upper()
        h = _headers(scope)

        limit = self.ceiling(path)
        cl = h.get("content-length", "")
        if cl.strip().isdigit() and int(cl) > limit:
            return await self._json(send, 413, {"detail": "That is too large for Guardian to accept.", "error": "too_large"})

        if method in UNSAFE and not path.startswith(CSRF_EXEMPT) and not h.get("authorization"):
            cookie = h.get("cookie", "")
            if any(f"{c}=" in cookie for c in SESSION_COOKIES) and same_site(h, self.trusted) is False:
                log.warning("Refused a cross-site %s %s", method, path)
                return await self._json(send, 403, {"detail": CROSS_SITE, "error": "cross_site"})

        seen = 0

        async def counted_receive():
            nonlocal seen
            message = await receive()
            if message.get("type") == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    raise HTTPException(413, "That is too large for Guardian to accept.")
            return message

        is_api = path.startswith("/api/")

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                raw = list(message.get("headers") or [])
                have = {k.decode("latin-1").lower() for k, _ in raw}
                ctype = next((v.decode("latin-1").lower() for k, v in raw if k.decode("latin-1").lower() == "content-type"), "")
                add: dict[str, str] = {}
                if ctype.startswith("text/html") and "content-security-policy" not in have:
                    add.update(PAGE_HEADERS)
                if "x-content-type-options" not in have:
                    add["x-content-type-options"] = "nosniff"
                if is_api and ctype.startswith("application/json") and "cache-control" not in have:
                    add["cache-control"] = "no-store"
                for k, v in add.items():
                    if k not in have:
                        raw.append((k.encode("latin-1"), v.encode("latin-1")))
                message = {**message, "headers": raw}
            await send(message)

        await self.app(scope, counted_receive, send_with_headers)

    @staticmethod
    async def _json(send, status: int, body: dict):
        import json
        data = json.dumps(body).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode()),
                                (b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff")]})
        await send({"type": "http.response.body", "body": data})


def _plain_validation(errors: list) -> tuple[str, list[dict]]:
    clean = []
    for e in errors:
        loc = [str(x) for x in (e.get("loc") or []) if x not in ("body", "query", "path", "header")]
        clean.append({"loc": loc, "msg": str(e.get("msg", ""))[:200], "type": str(e.get("type", ""))[:60]})
    if not clean:
        return "Something in the request doesn't look right.", clean
    first = clean[0]
    field = ".".join(first["loc"]) if first["loc"] else "the request"
    return f"Something in the request doesn't look right ({field}: {first['msg']}).", clean


def install(app: FastAPI) -> None:
    """Called once from create_app; the middleware wraps everything, add-ons included."""

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        detail, errors = _plain_validation(exc.errors())
        return JSONResponse({"detail": detail, "errors": errors}, status_code=422)

    @app.exception_handler(Exception)
    async def _internal(request: Request, exc: Exception):
        route = getattr(request.scope.get("route"), "path", None) or request.url.path
        log.error("Unhandled %s on %s %s", type(exc).__name__, request.method, route,
                  exc_info=(type(exc), exc, exc.__traceback__))
        return JSONResponse({"detail": INTERNAL, "error": "internal"}, status_code=500)

    app.add_middleware(HardeningMiddleware)


class LoginGuard:
    """Admin-password throttle. Per address: 5 tries a minute, and after 10 failures in 15 minutes that address
    waits 15 minutes. Across all addresses: 30 failures in 10 minutes slows everyone to one try every 10 s
    (someone is guessing from many addresses), which never locks the owner out for long."""

    PER_MIN = 5
    LOCK_AFTER, LOCK_WINDOW, LOCK_FOR = 10, 900, 900
    GLOBAL_FAILS, GLOBAL_WINDOW, GLOBAL_GAP = 30, 600, 10

    def __init__(self, clock=time.time):
        self.clock = clock
        self.tries: dict[str, deque] = defaultdict(deque)
        self.fails: dict[str, deque] = defaultdict(deque)
        self.locked: dict[str, float] = {}
        self.all_fails: deque = deque()
        self.last_global_try = 0.0
        self.lock = threading.Lock()

    def check(self, ip: str) -> None:
        """Raises 429 when this address may not try now; otherwise counts the try."""
        now = self.clock()
        with self.lock:
            if len(self.tries) > 2000:
                for k in [k for k, w in self.tries.items() if not w or w[-1] < now - 60]:
                    self.tries.pop(k, None)
                for k in [k for k, w in self.fails.items() if not w or w[-1] < now - self.LOCK_WINDOW]:
                    self.fails.pop(k, None)
            until = self.locked.get(ip, 0)
            if until > now:
                raise HTTPException(429, f"Too many wrong passwords. Wait {int((until - now) // 60) + 1} minutes and try again.")
            self.locked.pop(ip, None)
            w = self.tries[ip]
            while w and w[0] < now - 60:
                w.popleft()
            if len(w) >= self.PER_MIN:
                raise HTTPException(429, "Too many attempts. Wait a minute and try again.")
            while self.all_fails and self.all_fails[0] < now - self.GLOBAL_WINDOW:
                self.all_fails.popleft()
            if len(self.all_fails) >= self.GLOBAL_FAILS:
                if now - self.last_global_try < self.GLOBAL_GAP:
                    raise HTTPException(429, "Too many attempts. Wait a few seconds and try again.")
                self.last_global_try = now
            w.append(now)

    def failed(self, ip: str) -> None:
        now = self.clock()
        with self.lock:
            f = self.fails[ip]
            while f and f[0] < now - self.LOCK_WINDOW:
                f.popleft()
            f.append(now)
            self.all_fails.append(now)
            if len(f) >= self.LOCK_AFTER:
                self.locked[ip] = now + self.LOCK_FOR
                f.clear()
                log.warning("Admin sign-in locked for 15 minutes after repeated wrong passwords")

    def succeeded(self, ip: str) -> None:
        with self.lock:
            self.tries.pop(ip, None)
            self.fails.pop(ip, None)
