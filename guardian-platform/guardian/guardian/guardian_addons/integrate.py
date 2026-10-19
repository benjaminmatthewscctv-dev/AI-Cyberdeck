"""Glue between the add-on routers and the real Guardian app objects.

Called from guardian.api.create_app when ADDONS is not "0".
"""
from __future__ import annotations

import asyncio
import base64
import logging
import os
import time
import socket
from typing import Callable

import httpx
from fastapi import FastAPI, Header, HTTPException, Request, Response

from .api import mount_addons
from .ingest import mount_ingest
from .accounts import mount_accounts
from .partner import mount_partner
from .shadow import ShadowStore, mount_shadow, shadow_enabled

log = logging.getLogger("guardian.addons")
# which addresses each linked phone used (feature-layer device id = token hash); read by assurance.py
DEVICE_IPS_SCHEMA = ("CREATE TABLE IF NOT EXISTS device_ips (device TEXT NOT NULL, ip TEXT NOT NULL, "
                     "ts INTEGER NOT NULL, PRIMARY KEY (device, ip));")


def install(app: FastAPI, ctx, require_auth: Callable) -> None:
    from .. import domains   # guardian.domains
    s = ctx.settings
    shadow = ShadowStore(ctx.db.conn_shared, ctx.db)
    if shadow_enabled():
        shadow.install(ctx.detector)          # resolver scores but never blocks
        log.warning("SHADOW MODE: nothing will be blocked; would-be blocks land in Security Center")

    async def check_site(url: str) -> dict:
        v = await _check_site(url)
        if shadow.active and v["action"] != "allow" and v.get("category") != "override":
            host = domains.normalize(url.strip().split("://")[-1].split("/")[0].split(":")[0])
            shadow.record(host=host, registered=domains.registered_domain(host) or host, would=v["action"],
                          score=v["score"], category=v.get("category"), reasons=v.get("reasons", []),
                          source="extension")
            return {**v, "action": "allow", "shadow_would": v["action"]}
        return v

    async def _check_site(url: str) -> dict:
        raw = url.strip()
        host = domains.normalize(raw.split("://")[-1].split("/")[0].split(":")[0])
        if domains.should_skip(host):
            return {"score": 0, "action": "allow", "category": "", "reasons": []}
        reg = domains.registered_domain(host)
        override = ctx.db.override_for(domains.parents(host, reg), None)
        if override:
            return {"score": 100 if override == "block" else 0, "action": override, "category": "override",
                    "reasons": ["On your block list"] if override == "block" else []}
        known = app.state.clusters.domain_in_cluster(reg) if getattr(app.state, "clusters", None) else None
        if known:
            return {"score": 100, "action": "hold", "category": "known_threat",
                    "reasons": [f"Part of a scam operation already seen: {known['label']}"], "cluster": known["cluster_id"]}
        a = await ctx.detector.assess(host, reg, budget=6)
        if a.score >= s.block_threshold:
            action = "hold" if a.category in _escalate() else "block"
        elif a.score >= s.strict_threshold:
            action = "warn"
        else:
            action = "allow"
        return {"score": a.score, "action": action, "category": a.category or "", "reasons": list(a.reasons or [])}

    def notify(title: str, message: str) -> None:
        n = ctx.notifier
        if not getattr(n, "enabled", False):
            return
        params = {"title": title, "priority": "high", "tags": "warning"}
        if s.dashboard_url:
            params["click"] = s.dashboard_url
        headers = {"Authorization": f"Bearer {s.ntfy_token}"} if getattr(s, "ntfy_token", None) else {}

        async def _send():
            try:
                await n.client.post(s.ntfy_url, content=message.encode(), params=params, headers=headers, timeout=5)
            except httpx.HTTPError as exc:
                log.warning("Notification failed: %s", exc)
        try:
            asyncio.get_running_loop().create_task(_send())
        except RuntimeError:
            pass

    mount_addons(app, ctx, require_auth=require_auth, check_site=check_site, notify=notify, conn=ctx.db.conn_shared)
    stores = mount_ingest(app, conn=ctx.db.conn_shared, require_auth=require_auth, notify=notify,
                          http=getattr(ctx.detector, "api_client", None) or getattr(ctx.notifier, "client", None),
                          household_key=os.environ.get("GUARDIAN_HOUSEHOLD_KEY") or s.session_secret)
    app.state.clusters = stores["clusters"]
    app.state.ingest = stores["ingest"]
    mount_shadow(app, shadow, require_auth)
    acct = mount_accounts(app, conn=ctx.db.conn_shared, session_secret=s.session_secret,
                          base_url=s.dashboard_url or (f"https://{s.public_host}" if s.public_host else ""),
                          http=getattr(ctx.detector, "api_client", None), notify=notify, require_admin=require_auth)
    app.state.accounts = acct["accounts"]
    app.state.partner = mount_partner(app, conn=ctx.db.conn_shared, feeds=ctx.feeds, clusters=stores["clusters"], require_auth=require_auth,
                                      block_threshold=s.block_threshold, public_host=s.public_host,
                                      ingest_store=stores["ingest"], corpus_getter=lambda: stores["ingest"].blob_get("corpus"))
    _mount_doh(app, s)
    from .circle import mount_circle
    mount_circle(app, conn=ctx.db.conn_shared, db=ctx.db, tokens=app.state.addons["tokens"], require_auth=require_auth, notify=notify,
                 node=os.environ.get("GUARDIAN_NODE_NAME", "guardian"))
    from .categories import mount_categories
    mount_categories(app, conn=ctx.db.conn_shared, settings=s, require_auth=require_auth)
    from .corrections import mount_corrections
    from .netwatch import mount_netwatch
    mount_corrections(app, conn=ctx.db.conn_shared, tokens=app.state.addons["tokens"], require_auth=require_auth)
    mount_netwatch(app, conn=ctx.db.conn_shared, settings=s, require_auth=require_auth, notify=notify)
    from .admin import mount_admin
    mount_admin(app, ctx, require_auth)
    from .quicksetup import mount_quicksetup
    mount_quicksetup(app, ctx, require_auth)           # Part 5: setup checklist, browser link, write-only settings, restart
    from .webapp import mount_webapp
    mount_webapp(app)                                  # the iPhone/browser app at /app

    # everyday features: "is this legit?" checker, family dashboard, payment pause, family safe word,
    # weekly local brief, "I got scammed" recovery, breach alerts, and habit-based anomaly detection.
    # Rules answer on their own; the optional AI node (AI_NODE_URL) only adds depth in the background.
    from ..guardian_features.api import mount_features
    from ..guardian_features.ai import AINode
    from .tokens import TokenStore
    _tokens = app.state.addons["tokens"]
    _callers = app.state.addons["callers"]

    _ip_seen: dict[tuple[str, str], float] = {}

    def _note_ip(device: str, request: Request | None) -> None:
        """Remember which network address a linked phone talks to Guardian from (at most every 10 minutes per
        address), so the certificate can match it to the DNS lookups Guardian answered from that address."""
        ip = getattr(getattr(request, "client", None), "host", None) if request is not None else None
        feats = getattr(app.state, "features", None)
        if not ip or feats is None or ip in ("127.0.0.1", "::1"):
            return
        now = time.time()
        if now - _ip_seen.get((device, ip), 0) < 600:
            return
        _ip_seen[(device, ip)] = now
        try:
            feats.store.ensure(DEVICE_IPS_SCHEMA)
            feats.store.x("INSERT INTO device_ips(device, ip, ts) VALUES(?,?,?) ON CONFLICT(device, ip) DO UPDATE SET ts=excluded.ts",
                          (device, ip, int(now)))
        except Exception:  # noqa: BLE001 - bookkeeping must never fail a request
            log.debug("device ip note failed", exc_info=True)

    async def device_auth(request: Request, authorization: str = Header(default="")) -> str:
        tok = authorization.split(" ", 1)[1].strip() if authorization.startswith("Bearer ") else None
        if not _tokens.lookup(tok):
            raise HTTPException(401, "This device is not linked to Security Center")
        device = TokenStore._hash(tok)                 # stable per-phone key, identical on both nodes, not the token
        _note_ip(device, request)
        return device

    def features_notify(device: str, category: str, message: str, escalate: bool = False) -> None:
        notify("Security Center", message)             # reuse the trusted-contact push (always high priority)

    _conn = ctx.db.conn_shared

    def contact_of(household: str) -> dict | None:
        """The first verifier in the trusted circle: who the overlay tells the person to call."""
        row = _conn.execute("SELECT d.name FROM api_devices d JOIN circle_members m ON m.token_hash=d.token_hash "
                            "WHERE d.revoked=0 AND m.role='verifier' ORDER BY m.ts LIMIT 1").fetchone()
        return {"name": row[0]} if row else None

    def household_devices(household: str) -> list[str]:
        """Feature-layer ids (token hashes) of every linked phone, for parent-wide alerts."""
        return [r[0] for r in _conn.execute("SELECT token_hash FROM api_devices WHERE revoked=0 AND kind='phone'").fetchall()]

    def roles_of(household: str) -> dict:
        """Feature-layer id -> circle role, for default member types and the 'people' coverage layer."""
        rows = _conn.execute("SELECT d.token_hash, COALESCE(m.role, 'owner') FROM api_devices d LEFT JOIN circle_members m "
                             "ON m.token_hash=d.token_hash WHERE d.revoked=0 AND d.kind='phone'").fetchall()
        return {r[0]: r[1] for r in rows}

    def linked_devices(household: str) -> list[dict]:
        """Every linked phone, extension and desktop agent with when it last called in (the certificate's C1)."""
        rows = _conn.execute("SELECT token_hash, kind, name, last_seen FROM api_devices WHERE revoked=0").fetchall()
        return [{"device": r[0], "kind": r[1], "name": r[2], "last_seen": r[3]} for r in rows]

    def dns_status() -> dict:
        """How many DNS listeners are up right now (main.py parks the handler on app.state after start-up)."""
        h = getattr(app.state, "dns_handler", None)
        live = getattr(h, "listeners", None) if h is not None else None
        return {"bound": sum(1 for ok in live.values() if ok) if live is not None else None,
                "expected": len([b for b in str(getattr(s, "dns_bind", "")).split(",") if b.strip()])}

    def holds_stats(days: int) -> dict:
        """Held sites decided by the circle in the last N days (for the transparency report)."""
        since = time.time() - days * 86400
        rows = _conn.execute("SELECT status, COUNT(*) FROM events WHERE ts>=? AND status IN ('approved','denied') GROUP BY status",
                             (since,)).fetchall()
        d = {r[0]: r[1] for r in rows}
        return {"decided": sum(d.values()), "approved": d.get("approved", 0), "denied": d.get("denied", 0)}

    _circle = getattr(app.state, "circle", None)
    extra_deps = {"contact_of": contact_of, "household_devices": household_devices, "roles_of": roles_of,
                  "linked_devices": linked_devices, "dns_status": dns_status, "holds_stats": holds_stats,
                  "watch": getattr(app.state, "watch", None),
                  "circle_ask": (lambda h, kind, summary, score: _circle.ask_by_hash(h, kind, summary, score)) if _circle else None,
                  "caregiver_log": (lambda h, action, target=None: _circle.log_caregiver(h, action, target)) if _circle else None,
                  "categories": getattr(app.state, "categories", None), "settings": s,
                  # Part 6 home tunnel: each phone becomes a named device in the core devices table (DNS attribution)
                  "guardian_db": ctx.db, "registry": ctx.registry}
    features = mount_features(
        app, require_auth=require_auth, device_auth=device_auth,
        check_site=check_site, lookup_caller=_callers.lookup, notify=features_notify,
        db_path=os.path.join(str(s.data_dir), "features.db"), ai=AINode(),
        extra_deps=extra_deps)
    app.state.features = features

    @app.on_event("startup")
    async def _features_start():               # noqa: ANN202 — the background scanner needs a running loop
        features.start()

    @app.on_event("shutdown")
    async def _features_stop():                # noqa: ANN202
        await features.stop()


def _escalate() -> set[str]:
    try:
        from ..pipeline import ESCALATE
        return set(ESCALATE)
    except Exception:
        return {"credential_harvest", "remote_control", "tech_support", "impersonation"}


def _mount_doh(app: FastAPI, s) -> None:
    """DNS-over-HTTPS (RFC 8484) at /dns-query. Never an open resolver:

    * /dns-query/<device token>   any network; the query runs as that linked device
    * /dns-query                  only for clients inside ALLOWED_CLIENT_NETS (the real client IP,
                                  forwarded by the proxy), same rule as UDP/53

    Answers come from the in-process DNSHandler (same code path as port 53). If the app was built
    without one (tests), it falls back to the UDP socket, still gated by the client-network check."""
    from ..pipeline import Device as _Device
    from .tokens import TokenStore
    target = (s.dns_bind if s.dns_bind not in ("0.0.0.0", "") else "127.0.0.1", s.dns_port)
    sem = asyncio.Semaphore(64)

    def forward(msg: bytes) -> bytes:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(3)
            sock.sendto(msg, target)
            data, _ = sock.recvfrom(4096)
        return data

    def client_allowed(ip: str) -> bool:
        try:
            import ipaddress
            addr = ipaddress.ip_address(ip.split("%")[0])
        except ValueError:
            return False
        if getattr(addr, "ipv4_mapped", None):
            addr = addr.ipv4_mapped
        return any(addr in net for net in s.allowed_client_nets)

    def device_for(token: str | None):
        if not token:
            return None
        tokens: TokenStore | None = (getattr(app.state, "addons", None) or {}).get("tokens")
        d = tokens.lookup(token) if tokens else None
        return _Device(None, d.name, s.default_device_mode) if d else None

    async def respond(request: Request, raw: bytes, token: str | None) -> Response:
        if not raw or len(raw) > 4096:
            return Response(status_code=400)
        client_ip = request.client.host if request.client else "0.0.0.0"
        device = device_for(token)
        if token and device is None:
            return Response(status_code=401)
        if device is None and not client_allowed(client_ip):
            return Response(status_code=403)
        handler = getattr(app.state, "dns_handler", None)
        async with sem:
            try:
                if handler is not None:
                    data = await asyncio.wait_for(handler.handle(raw, client_ip, device=device), 6)
                else:
                    data = await asyncio.get_running_loop().run_in_executor(None, forward, raw)
            except (socket.timeout, OSError, asyncio.TimeoutError):
                return Response(status_code=502)
        if not data:
            return Response(status_code=400)
        return Response(bytes(data), media_type="application/dns-message", headers={"cache-control": "max-age=30"})

    @app.get("/dns-query")
    @app.get("/dns-query/{token}")
    async def doh_get(request: Request, token: str | None = None):
        q = request.query_params.get("dns", "")
        try:
            raw = base64.urlsafe_b64decode(q + "=" * (-len(q) % 4))
        except Exception:
            return Response(status_code=400)
        return await respond(request, raw, token)

    @app.post("/dns-query")
    @app.post("/dns-query/{token}")
    async def doh_post(request: Request, token: str | None = None):
        return await respond(request, await request.body(), token)
