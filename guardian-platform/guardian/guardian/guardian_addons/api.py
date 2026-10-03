"""API routers for the browser extension and the phone app.

Mount onto the existing Guardian FastAPI app::

    from guardian_addons.api import mount_addons
    mount_addons(app, ctx, require_auth=require_auth, check_site=ctx.detector.check)

`check_site(url) -> dict` must return at least:
    {"score": int 0-100, "action": "allow"|"warn"|"block"|"hold",
     "category": str, "reasons": [str, ...]}
That is the shape the dashboard's "Check a site" box already uses; pass the same
callable. It may be sync or async.

Endpoints (bearer token, minted from the dashboard):
    POST /api/ext/check              {url}            -> verdict + block-page text
    POST /api/ext/report             {url, signals}   -> extension found DOM evidence
    GET  /api/ext/policy                              -> allow/block overrides for local caching
    GET  /api/calls/lookup?number=   -> caller reputation
    POST /api/calls/report           {number, category, score}
    POST /api/calls/analyze          {call_id, text, final?} -> live cues (rolling per call_id)
    POST /api/calls/escalate         {call_id, number?, score, summary} -> trusted-contact alert
    GET  /api/calls/hot              -> numbers hitting many users right now (hashed)
Dashboard-session endpoints (existing require_auth):
    GET  /api/devices/tokens, POST /api/devices/tokens {name, kind}, DELETE /api/devices/tokens/{id}
"""
from __future__ import annotations

import asyncio
import inspect
import os
import time
from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

from .callers import CATEGORIES, CallerStore, normalize
from .cues import CallState, analyze
from .tokens import Device, TokenStore

CALL_STATE_TTL = 2 * 3600


# ---------------------------------------------------------------- models
class CheckBody(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    context: Optional[str] = None            # "navigation" | "form" | "download"


class ReportBody(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    signals: list[str] = Field(default_factory=list, max_length=20)
    title: Optional[str] = Field(default=None, max_length=200)


class CallerReportBody(BaseModel):
    number: str = Field(min_length=3, max_length=32)
    category: str
    score: int = Field(default=0, ge=0, le=100)


class AnalyzeBody(BaseModel):
    call_id: str = Field(min_length=4, max_length=64)
    text: str = Field(default="", max_length=4000)
    final: bool = False


class EscalateBody(BaseModel):
    call_id: str = Field(min_length=4, max_length=64)
    number: Optional[str] = None
    score: int = Field(ge=0, le=100)
    summary: str = Field(max_length=300)


class TokenBody(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    kind: str


# ---------------------------------------------------------------- helpers
async def _maybe_await(v):
    return await v if inspect.isawaitable(v) else v


def block_page_text(verdict: dict) -> dict:
    """Plain-language copy for the block page. Never shows the raw URL for known threats."""
    cat = verdict.get("category", "")
    reasons = verdict.get("reasons") or []
    headline = {
        "credential_harvest": "This page is pretending to be a sign-in page",
        "known_threat": "This site is on a list of known scams",
        "remote_control": "This page wants to install remote-control software",
        "tech_support": "This is a fake tech-support page",
        "gift_card": "This page is asking for gift cards",
    }.get(cat, "This site looks like a scam")
    return {"headline": headline,
            "reasons": reasons[:3],
            "advice": "Close this tab. If you were expecting this site, ask your trusted contact to check it."}


# ---------------------------------------------------------------- mount
def mount_addons(app: FastAPI, ctx: Any, *, require_auth: Callable, check_site: Callable,
                 notify: Optional[Callable[[str, str], Any]] = None,
                 conn=None) -> None:
    """Attach add-on routes to the existing app.

    ctx        : the app context (needs ctx.db.conn or pass conn=)
    require_auth: the dashboard's session dependency (for token management)
    check_site : callable(url) -> verdict dict
    notify     : callable(title, message) -> sends a trusted-contact push (ctx.notifier.send)
    """
    sqlite_conn = conn or getattr(getattr(ctx, "db", None), "conn", None)
    if sqlite_conn is None:
        raise RuntimeError("mount_addons needs a sqlite connection: pass conn=")
    tokens = TokenStore(sqlite_conn)
    callers = CallerStore(sqlite_conn, os.environ.get("CALLER_SALT", "change-me-in-env"))
    notify = notify or (lambda title, msg: None)
    calls: dict[str, tuple[float, CallState]] = {}
    app.state.addons = {"tokens": tokens, "callers": callers, "calls": calls}

    async def device(authorization: str | None = Header(default=None)) -> Device:
        tok = authorization.split(" ", 1)[1].strip() if authorization and " " in authorization else None
        d = tokens.lookup(tok)
        if not d:
            raise HTTPException(401, "This device is not linked to Security Center")
        return d

    def _gc():
        now = time.time()
        for k in [k for k, (t, _) in calls.items() if now - t > CALL_STATE_TTL]:
            calls.pop(k, None)

    # ------------------------------------------------ extension
    ext = APIRouter(prefix="/api/ext", tags=["extension"])

    @ext.post("/check")
    async def ext_check(body: CheckBody, d: Device = Depends(device)):
        cats = getattr(app.state, "categories", None)
        if cats is not None:
            from urllib.parse import urlsplit
            from .. import domains as _d
            host = _d.normalize(urlsplit(body.url if "://" in body.url else "https://" + body.url).hostname or "")
            cat = cats.match(host) if host else None
            if cat and sqlite_conn.execute("SELECT 1 FROM overrides WHERE domain=? AND action='allow' AND device_id IS NULL", (host,)).fetchone() is None:
                label = {"ads": "the household's ad and tracker block list", "adult": "the household's adult-content block list"}[cat]
                return {"score": 0, "action": "block", "category": f"list_{cat}", "reasons": [f"On {label}"],
                        "page": {"headline": "Blocked by a household list", "reasons": [f"On {label}"],
                                 "advice": "Ask the person who looks after Security Center if you need this site."}}
        verdict = await _maybe_await(check_site(body.url))
        verdict = dict(verdict or {})
        verdict.setdefault("score", 0)
        verdict.setdefault("action", "allow")
        verdict.setdefault("category", "")
        verdict.setdefault("reasons", [])
        out = {"score": verdict["score"], "action": verdict["action"],
               "category": verdict["category"], "reasons": verdict["reasons"][:5]}
        if verdict.get("shadow_would"):
            out["shadow_would"] = verdict["shadow_would"]     # shadow mode: tell the extension what it would have done
        if verdict["action"] in ("block", "hold"):
            out["page"] = block_page_text(verdict)
        return out

    @ext.post("/report")
    async def ext_report(body: ReportBody, d: Device = Depends(device)):
        # DOM evidence from the extension. Hard signals bump straight to a hold so the
        # trusted contact sees it; soft ones are logged for the pipeline.
        hard = {"password_form_offdomain", "remote_control_download", "fake_browser_lock"}
        found = [s for s in body.signals if s in hard]
        add_event = getattr(getattr(ctx, "db", None), "add_event", None)
        if found and callable(add_event):
            from urllib.parse import urlsplit
            host = urlsplit(body.url).hostname or body.url
            try:
                add_event(d.id, d.name, host, host, "credential_harvest" if "password_form_offdomain" in found
                          else "remote_control", 90, [_signal_label(s) for s in found], "pending")
                notify("Security Center", f"{d.name}: a page was held for review ({_signal_label(found[0]).lower()}).")
            except TypeError:
                pass
        return {"ok": True, "held": bool(found)}

    @ext.get("/policy")
    async def ext_policy(d: Device = Depends(device)):
        rows = []
        try:
            rows = sqlite_conn.execute(
                "SELECT domain, action FROM overrides WHERE device_id IS NULL AND (expires_at IS NULL OR expires_at>?)",
                (time.time(),)).fetchall()
        except Exception:
            pass
        return {"allow": [r[0] for r in rows if r[1] == "allow"],
                "block": [r[0] for r in rows if r[1] == "block"],
                "ttl": 900}

    # ------------------------------------------------ calls
    cr = APIRouter(prefix="/api/calls", tags=["calls"])

    @cr.get("/lookup")
    async def call_lookup(number: str = Query(min_length=3, max_length=32), d: Device = Depends(device)):
        n = normalize(number)
        if not n:
            raise HTTPException(400, "That does not look like a phone number")
        return callers.lookup(n)

    @cr.post("/report")
    async def call_report(body: CallerReportBody, d: Device = Depends(device)):
        if body.category not in CATEGORIES:
            raise HTTPException(400, "Unknown category")
        callers.report(body.number, d.id, body.category, body.score)
        return {"ok": True}

    @cr.post("/analyze")
    async def call_analyze(body: AnalyzeBody, d: Device = Depends(device)):
        _gc()
        key = f"{d.id}:{body.call_id}"
        _, st = calls.get(key) or (0, CallState())
        new = st.feed(body.text)
        calls[key] = (time.time(), st)
        snap = st.snapshot()
        snap["new_cues"] = [c.as_dict() for c in new]
        if body.final:
            calls.pop(key, None)
        return snap

    @cr.post("/escalate")
    async def call_escalate(body: EscalateBody, d: Device = Depends(device)):
        # Alert names the device and the risk, never the number: same privacy rule as site holds.
        level = "danger" if body.score >= 75 else "warning"
        msg = f"{d.name} is on a call that looks like a scam ({body.summary[:120]}). Call them now."
        notify("Security Center", msg)
        circle = getattr(app.state, "circle", None)
        if circle is not None:                      # verifiers see the alert in their app, not only as a push
            circle.add_request(d, "call", body.summary, body.score, alert=True)
        add_event = getattr(getattr(ctx, "db", None), "add_event", None)
        if callable(add_event):
            try:
                add_event(d.id, d.name, "phone-call", "phone-call", "scam_call", body.score,
                          [body.summary[:120]], "blocked")
            except TypeError:
                pass
        if body.number:
            callers.report(body.number, d.id, "scam", body.score)
        return {"ok": True, "level": level}

    @cr.get("/hot")
    async def call_hot(d: Device = Depends(device)):
        return {"numbers": callers.hot_numbers()}

    # ------------------------------------------------ token management (dashboard session)
    tk = APIRouter(prefix="/api/devices/tokens", tags=["tokens"], dependencies=[Depends(require_auth)])

    @tk.get("")
    def list_tokens():
        return [t.__dict__ for t in tokens.list()]

    @tk.post("")
    def create_token(body: TokenBody):
        try:
            dev, token = tokens.mint(body.name, body.kind)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"device_id": dev.id, "name": dev.name, "kind": dev.kind, "token": token}

    @tk.delete("/{device_id}")
    def delete_token(device_id: int):
        if not tokens.revoke(device_id):
            raise HTTPException(404, "No such device")
        return {"ok": True}

    app.include_router(ext)
    app.include_router(cr)
    app.include_router(tk)


def _signal_label(key: str) -> str:
    return {"password_form_offdomain": "Fake sign-in form",
            "remote_control_download": "Remote-control software download",
            "fake_browser_lock": "Fake virus warning locking the browser",
            "urgency_text": "Pressure to act now",
            "gift_card_text": "Asks for gift cards"}.get(key, key)


__all__ = ["mount_addons", "analyze"]
