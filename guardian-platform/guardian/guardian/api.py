"""Security Center API and dashboard. Keep port 8080 on your LAN / VPN only."""
from __future__ import annotations

import hashlib
import hmac
import os
import ipaddress
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import domains
from .notify import CATEGORY_LABELS
from .pipeline import ESCALATE

STATIC = Path(__file__).parent / "static"
COOKIE = "guardian_session"
SESSION_TTL = 7 * 86400


@dataclass
class Context:
    settings: object
    db: object
    detector: object
    registry: object
    wg: object
    feeds: object
    notifier: object


class LoginBody(BaseModel):
    password: str


class DecisionBody(BaseModel):
    duration: str = Field("day", pattern="^(day|always)$")


class WireguardDeviceBody(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    tunnel: str = Field("dns_only", pattern="^(dns_only|lan|full)$")
    mode: str = Field("standard", pattern="^(standard|strict)$")


class LanDeviceBody(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    ip: str
    mode: str = Field("standard", pattern="^(standard|strict)$")


class DevicePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=60)
    mode: str | None = Field(None, pattern="^(standard|strict)$")


class OverrideBody(BaseModel):
    domain: str = Field(min_length=3, max_length=253)
    action: str = Field(pattern="^(allow|block)$")


class CheckBody(BaseModel):
    domain: str = Field(min_length=3, max_length=2048)


def _sign(secret: str, payload: str) -> str:
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def create_app(ctx: Context) -> FastAPI:
    app = FastAPI(title="Guardian Security Center", docs_url=None, redoc_url=None)
    s = ctx.settings
    attempts: dict[str, deque] = defaultdict(deque)

    def make_token() -> str:
        expires = str(int(time.time()) + SESSION_TTL)
        return f"{expires}.{_sign(s.session_secret, expires)}"

    def require_auth(request: Request) -> None:
        token = request.cookies.get(COOKIE, "")
        expires, _, sig = token.partition(".")
        try:
            good = expires.isdigit() and int(expires) > time.time() and hmac.compare_digest(sig, _sign(s.session_secret, expires))
        except (TypeError, ValueError):      # non-ASCII cookie values must be a 401, not a 500
            good = False
        if good:
            return
        # An owner/contact account session (guardian_addons.accounts) is as good as the admin password.
        ok = getattr(app.state, "account_session_ok", None)
        if ok and ok(request):
            return
        raise HTTPException(401, "Sign in to continue")

    def event_view(e: dict) -> dict:
        # Non-scam blocks keep the address private unless SHOW_ALL_BLOCKED_DOMAINS is on.
        hidden = (e["status"] == "blocked" and e["category"] is not None
                  and e["category"] not in ESCALATE and not s.show_all_blocked_domains)
        if e["category"]:
            label = CATEGORY_LABELS.get(e["category"], "Suspicious site")
        else:
            label = "On your block list"
        return {
            "id": e["id"], "ts": e["ts"], "device": e["device_name"], "status": e["status"],
            "category": e["category"], "label": label, "score": e["score"],
            "reasons": [] if hidden else e["reasons"], "domain": None if hidden else e["host"],
        }

    # -- pages ----------------------------------------------------------
    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/health")
    def health():
        return {"ok": True}

    # -- auth -----------------------------------------------------------
    @app.post("/api/login")
    def login(body: LoginBody, request: Request, response: Response):
        ip = request.client.host if request.client else "?"
        now = time.time()
        if len(attempts) > 2000:
            for k in [k for k, w in attempts.items() if not w or w[-1] < now - 60]:
                attempts.pop(k, None)
        window = attempts[ip]
        while window and window[0] < now - 60:
            window.popleft()
        if len(window) >= 5:
            raise HTTPException(429, "Too many attempts. Wait a minute and try again.")
        window.append(now)
        if not hmac.compare_digest(body.password.encode(), s.admin_password.encode()):
            raise HTTPException(401, "That password doesn't match")
        window.clear()
        response.set_cookie(COOKIE, make_token(), max_age=SESSION_TTL, httponly=True, samesite="strict")
        return {"ok": True}

    @app.post("/api/logout")
    def logout(response: Response):
        response.delete_cookie(COOKIE)
        return {"ok": True}

    # -- overview -------------------------------------------------------
    @app.get("/api/overview", dependencies=[Depends(require_auth)])
    async def overview():
        stats = ctx.db.stats(7)
        today = stats[0] if stats and stats[0]["day"] == time.strftime("%Y-%m-%d") else {"queries": 0, "stopped": 0}
        handshakes = await ctx.wg.peer_status()
        devices = []
        for d in ctx.db.list_devices():
            full = ctx.db.get_device(d["id"])
            last = handshakes.get(full.get("wg_public_key") or "", None)
            devices.append({**d, "last_seen_s": last})
        return {
            "today": {"checked": today["queries"], "stopped": today["stopped"]},
            "week": stats,
            "pending": [event_view(e) for e in ctx.db.list_events("pending", 20)],
            "recent": [event_view(e) for e in ctx.db.list_events(None, 40) if e["status"] != "pending"],
            "devices": devices,
            "remote_access": {"active": ctx.wg.active, "message": ctx.wg.status_message,
                              "public_host": s.public_host, "port": s.wg_port},
            "alerts_on": ctx.notifier.enabled,
            "ai_review_on": ctx.detector.judge.enabled,
            "feeds": {"known_bad": len(ctx.feeds.bad_hosts), "updated_at": ctx.feeds.updated_at},
        }

    @app.get("/api/admin/events", dependencies=[Depends(require_auth)])
    def admin_events(status: str | None = None, q: str = "", limit: int = 200):
        """The full detection log for the admin app: every block/hold newest first, filterable by status and text
        (/api/overview only carries the latest 40). Same privacy rule as the dashboard: non-scam blocks keep the
        address private unless SHOW_ALL_BLOCKED_DOMAINS is on (event_view)."""
        if status and status not in ("pending", "blocked", "approved", "denied"):
            raise HTTPException(400, "status is pending, blocked, approved or denied")
        limit = max(1, min(int(limit), 500))
        rows = [event_view(e) for e in ctx.db.list_events(status, limit)]
        needle = q.strip().lower()[:253]
        if needle:
            rows = [r for r in rows
                    if needle in " ".join(str(x) for x in (r["domain"], r["device"], r["category"], r["label"]) if x).lower()]
        return {"events": rows, "total": len(rows)}

    # -- holds ----------------------------------------------------------
    @app.post("/api/events/{event_id}/approve", dependencies=[Depends(require_auth)])
    def approve(event_id: int, body: DecisionBody):
        e = ctx.db.get_event(event_id)
        if not e:
            raise HTTPException(404, "That alert no longer exists")
        if e["status"] in ("approved", "denied"):
            raise HTTPException(409, "That alert was already decided")
        ttl = 86400 if body.duration == "day" else None
        if e["device_id"] is None and body.duration == "always":
            # An unregistered device has no id, so a permanent allow would be household-wide. Cap it.
            ttl = 86400
        ctx.db.add_override(e["registered_domain"], "allow", e["device_id"], ttl)
        ctx.db.decide_event(event_id, "approved")
        return {"ok": True}

    @app.post("/api/events/{event_id}/deny", dependencies=[Depends(require_auth)])
    def deny(event_id: int):
        e = ctx.db.get_event(event_id)
        if not e:
            raise HTTPException(404, "That alert no longer exists")
        if e["status"] in ("approved", "denied"):
            raise HTTPException(409, "That alert was already decided")
        ctx.db.add_override(e["registered_domain"], "block", e["device_id"], None)
        ctx.db.decide_event(event_id, "denied")
        return {"ok": True}

    # -- devices --------------------------------------------------------
    @app.post("/api/devices/wireguard", dependencies=[Depends(require_auth)])
    async def add_wireguard(body: WireguardDeviceBody):
        try:
            result = await ctx.wg.create_peer(body.name.strip(), body.tunnel, body.mode)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(400, str(exc))
        ctx.registry.reload()
        result["warning"] = None if s.public_host else (
            "PUBLIC_HOST isn't set, so this config can't find your server from outside the house yet.")
        return result

    @app.post("/api/devices/lan", dependencies=[Depends(require_auth)])
    def add_lan(body: LanDeviceBody):
        try:
            ip = str(ipaddress.ip_address(body.ip.strip()))
        except ValueError:
            raise HTTPException(400, "Enter an IP address like 192.168.1.40")
        if any(d["ip"] == ip for d in ctx.db.list_devices()):
            raise HTTPException(400, "A device with that IP address is already listed")
        device_id = ctx.db.add_device(body.name.strip(), ip, "lan", body.mode)
        ctx.registry.reload()
        return {"device_id": device_id}

    @app.patch("/api/devices/{device_id}", dependencies=[Depends(require_auth)])
    def patch_device(device_id: int, body: DevicePatch):
        if not ctx.db.get_device(device_id):
            raise HTTPException(404, "Device not found")
        ctx.db.update_device(device_id, **body.model_dump(exclude_none=True))
        ctx.registry.reload()
        return {"ok": True}

    @app.delete("/api/devices/{device_id}", dependencies=[Depends(require_auth)])
    async def delete_device(device_id: int):
        d = ctx.db.get_device(device_id)
        if not d:
            raise HTTPException(404, "Device not found")
        await ctx.wg.remove_peer(d)
        ctx.registry.reload()
        return {"ok": True}

    # -- manual lists ---------------------------------------------------
    @app.get("/api/overrides", dependencies=[Depends(require_auth)])
    def list_overrides():
        return ctx.db.list_overrides()

    @app.post("/api/overrides", dependencies=[Depends(require_auth)])
    def add_override(body: OverrideBody):
        domain = domains.normalize(body.domain.split("://")[-1].split("/")[0].split("@")[-1].split(":")[0])
        if domains.should_skip(domain):
            raise HTTPException(400, "Enter a web address like example.com")
        return {"id": ctx.db.add_override(domain, body.action, None, None)}

    @app.delete("/api/overrides/{override_id}", dependencies=[Depends(require_auth)])
    def delete_override(override_id: int):
        ctx.db.delete_override(override_id)
        return {"ok": True}

    # -- manual check ---------------------------------------------------
    @app.post("/api/check", dependencies=[Depends(require_auth)])
    async def check(body: CheckBody):
        raw = body.domain.strip()
        host = domains.normalize(raw.split("://")[-1].split("/")[0].split(":")[0])
        if domains.should_skip(host):
            raise HTTPException(400, "Enter a web address like example.com")
        a = await ctx.detector.assess(host, force_deep=True, budget=15)
        verdict = "blocked" if a.score >= s.block_threshold else (
            "blocked in strict mode" if a.score >= s.strict_threshold else "allowed")
        return {"domain": host, "verdict": verdict, "label": CATEGORY_LABELS.get(a.category or "", None),
                **a.to_dict()}

    if os.environ.get("ADDONS", "1") != "0":
        from .guardian_addons.integrate import install as install_addons
        install_addons(app, ctx, require_auth)

    return app
