"""Remote-access interrupt (area 4) — the server side.

The sentinel on each family computer (and the phone, for accessibility grants) reports when a
remote-control tool starts, when the screen is being shared, or when it sees outright danger.
The server scores the event with fixed rules, tells the trusted contact, and — when it looks like
a live scam — arms the household payment pause for 24 hours so no money can leave in the meantime.

Scoring (rules only; no AI in this path, it has to answer in milliseconds):
    remote_tool, unsigned ............ 60     accessibility_grant (phone) ..... 60 (same as unsigned)
    remote_tool, signed .............. 40     screen_share .................... 50
    + a call is active on the phone .. +25    + a suspicious site within 10 min +25
    danger, or money_site in the context ..... 100
    ended / user_started / cleared ........... 0 and the machine is marked cleared
Interrupt (full-screen overlay on the PC) when the score reaches 70.

What is stored: machine name, event kind, tool label, the score and the flags. No window titles,
no site names, no call numbers.

Routes (bearer device token unless noted):
    POST /api/f/computers/event            {machine, kind, tool?, signed?, context?}
    GET  /api/f/computers                  device or admin -> {computers: [...]}
    POST /api/f/computers/{machine}/clear
    GET  /api/f/pay/status                 {armed_until, reason}
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any

from fastapi import Body, Depends, HTTPException

from . import payment_pause
from .common import call, device_or_admin, household_for

log = logging.getLogger("guardian.features.computers")

SCHEMA = """
CREATE TABLE IF NOT EXISTS computer_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, household TEXT NOT NULL, device TEXT, machine TEXT NOT NULL,
    kind TEXT NOT NULL, tool TEXT, signed INTEGER, score INTEGER NOT NULL, flags TEXT, ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS computers (
    household TEXT NOT NULL, machine TEXT NOT NULL, last_ts INTEGER NOT NULL, last_kind TEXT NOT NULL,
    last_tool TEXT, score INTEGER NOT NULL DEFAULT 0, cleared INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (household, machine));
"""

ACTIVE_KINDS = {"remote_tool", "screen_share", "danger", "accessibility_grant", "extension_risky"}
CALM_KINDS = {"ended", "cleared", "user_started"}
KINDS = ACTIVE_KINDS | CALM_KINDS
INTERRUPT_AT = 70
ARM_HOURS = 24
DEDUPE_S = 10 * 60
SUSPICIOUS_WINDOW_MIN = 10

BASE = {"remote_tool": 60, "accessibility_grant": 60, "screen_share": 50, "danger": 100, "extension_risky": 45}
SIGNED_REMOTE = 40

_PLAIN_KIND = {
    "remote_tool": "a remote-control program ({tool}) started",
    "accessibility_grant": "an app ({tool}) was given control of the phone",
    "screen_share": "the screen started being shared",
    "extension_risky": "a browser add-on ({tool}) that can read every website was installed",
    "danger": "a scam is in progress",
}


def score_event(kind: str, signed: bool | None, context: dict | None) -> tuple[int, list[str]]:
    """Fixed rules. Returns (score 0-100, plain-English reasons)."""
    ctx = context or {}
    reasons: list[str] = []
    if kind in CALM_KINDS:
        return 0, reasons
    if kind == "danger":
        return 100, ["The computer reported a scam in progress."]
    score = BASE[kind]
    if kind == "remote_tool" and signed:
        score = SIGNED_REMOTE
        reasons.append("A known remote-control program started.")
    elif kind == "remote_tool":
        reasons.append("An unknown remote-control program started.")
    elif kind == "accessibility_grant":
        reasons.append("An app was given control of the phone (accessibility).")
    else:
        reasons.append("The screen is being shared.")
    if ctx.get("call_active"):
        score += 25
        reasons.append("A phone call is going on at the same time.")
    mins = ctx.get("suspicious_site_min")
    try:
        if mins is not None and int(mins) <= SUSPICIOUS_WINDOW_MIN:
            score += 25
            reasons.append("A suspicious website was opened a few minutes before.")
    except (TypeError, ValueError):
        pass
    if ctx.get("money_site"):
        score = 100
        reasons.append("A bank or payment site is open while someone else may be controlling the computer.")
    return min(100, score), reasons


def plain_message(kind: str, machine: str, tool: str | None, score: int, contact_name: str) -> str:
    what = _PLAIN_KIND.get(kind, kind.replace("_", " ")).format(tool=tool or "an unknown program")
    where = f"on the computer '{machine}'" if kind != "accessibility_grant" else f"on the phone '{machine}'"
    if score >= INTERRUPT_AT:
        return (f"Stop: {what} {where}. If you did not ask for this yourself, end it now and call "
                f"{contact_name}. Do not read out any codes or move any money.")
    if score > 0:
        return (f"Heads up: {what} {where}. If this is not you, close it and call {contact_name}.")
    return f"The remote session {where} was ended."


def _contact(deps: dict, household: str) -> dict:
    fn = deps.get("contact_of")
    out: dict[str, Any] = {"name": "a family member", "phone": ""}
    if not fn:
        return out
    try:
        c = fn(household)
    except Exception:  # noqa: BLE001
        log.exception("contact_of failed")
        return out
    if not c:
        return out
    if isinstance(c, str):
        return {"name": c, "phone": ""}
    name = str(c.get("name") or "").strip() if isinstance(c, dict) else str(getattr(c, "name", "") or "")
    phone = str(c.get("phone") or "").strip() if isinstance(c, dict) else str(getattr(c, "phone", "") or "")
    return {"name": name or out["name"], "phone": phone}


def record_event(store, household: str, device: str | None, body: dict) -> dict:
    """Store one event and update the machine row. Returns the scored event (no notify here)."""
    machine = str(body.get("machine", "")).strip()[:80]
    kind = str(body.get("kind", "")).strip()
    if not machine:
        raise HTTPException(400, "Which computer? 'machine' is missing")
    if kind not in KINDS:
        raise HTTPException(400, "Unknown event kind")
    tool = (str(body["tool"]).strip()[:80] or None) if body.get("tool") is not None else None
    signed = bool(body["signed"]) if body.get("signed") is not None else None
    context = body.get("context") if isinstance(body.get("context"), dict) else {}
    score, reasons = score_event(kind, signed, context)
    now = int(time.time())
    flags = {k: context.get(k) for k in ("call_active", "suspicious_site_min", "money_site") if k in context}
    store.x("INSERT INTO computer_events(household,device,machine,kind,tool,signed,score,flags,ts) VALUES(?,?,?,?,?,?,?,?,?)",
            (household, device, machine, kind, tool, signed, score, json.dumps(flags), now))
    cleared = 1 if kind in CALM_KINDS else 0
    store.x("""INSERT INTO computers(household,machine,last_ts,last_kind,last_tool,score,cleared) VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(household,machine) DO UPDATE SET last_ts=excluded.last_ts, last_kind=excluded.last_kind,
               last_tool=excluded.last_tool, score=excluded.score, cleared=excluded.cleared""",
            (household, machine, now, kind, tool, score, cleared))
    return {"machine": machine, "kind": kind, "tool": tool, "signed": signed, "score": score,
            "reasons": reasons, "ts": now, "interrupt": score >= INTERRUPT_AT}


def recently_notified(store, household: str, machine: str, kind: str, tool: str | None, now: int) -> bool:
    """Same machine + kind + tool inside the dedupe window (the event just stored excluded)."""
    rows = store.q("""SELECT COUNT(*) n FROM computer_events WHERE household=? AND machine=? AND kind=?
                      AND COALESCE(tool,'')=? AND ts>=? AND score>0""",
                   (household, machine, kind, tool or "", now - DEDUPE_S))
    return rows[0]["n"] > 1


def clear(store, household: str | None, machine: str) -> dict:
    where, args = ("household=? AND machine=?", (household, machine)) if household else ("machine=?", (machine,))
    rows = store.q(f"SELECT household FROM computers WHERE {where}", args)
    if not rows:
        raise HTTPException(404, "No computer by that name")
    now = int(time.time())
    for r in rows:
        store.x("UPDATE computers SET cleared=1, score=0, last_kind='cleared', last_ts=? WHERE household=? AND machine=?",
                (now, r["household"], machine))
        store.x("INSERT INTO computer_events(household,device,machine,kind,tool,signed,score,flags,ts) VALUES(?,?,?,?,?,?,?,?,?)",
                (r["household"], None, machine, "cleared", None, None, 0, "{}", now))
    return {"ok": True, "machine": machine, "cleared": True}


def list_computers(store, household: str | None) -> list[dict]:
    sql = "SELECT machine, last_ts, last_kind, last_tool, score, cleared FROM computers"
    rows = store.q(sql + " WHERE household=? ORDER BY last_ts DESC", (household,)) if household else \
        store.q(sql + " ORDER BY last_ts DESC")
    return [{"machine": r["machine"], "last_event": r["last_ts"], "last_kind": r["last_kind"],
             "tool": r["last_tool"], "score": r["score"], "cleared": bool(r["cleared"]),
             "status": "attention" if r["score"] >= INTERRUPT_AT and not r["cleared"] else
             "watch" if r["score"] > 0 and not r["cleared"] else "ok"} for r in rows]


def summary(store, household: str) -> dict:
    """Family dashboard contribution."""
    return {"computers": list_computers(store, household),
            "payment_pause_armed_until": payment_pause.armed_until(store, household)}


def mount(r, deps: dict):
    store, notify = deps["store"], deps["notify"]
    device_auth, require_auth = deps["device_auth"], deps["require_auth"]
    store.ensure(SCHEMA)
    store.ensure(payment_pause.SCHEMA)
    either = device_or_admin(device_auth, require_auth)

    @r.post("/api/f/computers/event")
    async def computer_event(body: dict = Body(...), device: str = Depends(device_auth)):
        household = household_for(deps, device)
        ev = record_event(store, household, device, body)
        contact = _contact(deps, household)
        message = plain_message(ev["kind"], ev["machine"], ev["tool"], ev["score"], contact["name"])
        if ev["score"] >= INTERRUPT_AT:
            payment_pause.arm(store, household, ARM_HOURS)
        if ev["score"] > 0 and not recently_notified(store, household, ev["machine"], ev["kind"], ev["tool"], ev["ts"]):
            await call(notify, device, "remote_access", message, escalate=ev["score"] >= INTERRUPT_AT)
        return {"score": ev["score"], "interrupt": ev["interrupt"], "message": message, "contact": contact,
                "reasons": ev["reasons"], "machine": ev["machine"], "kind": ev["kind"]}

    @r.get("/api/f/computers")
    async def computers(device: str | None = Depends(either)):
        household = household_for(deps, device) if device else None
        return {"computers": list_computers(store, household),
                "armed_until": payment_pause.armed_until(store, household or "home")}

    @r.post("/api/f/computers/{machine}/clear")
    async def computer_clear(machine: str, device: str | None = Depends(either)):
        household = household_for(deps, device) if device else None
        return clear(store, household, machine[:80])

    @r.get("/api/f/pay/status")
    async def pay_status(device: str | None = Depends(either)):
        return payment_pause.status(store, household_for(deps, device))

    return {"routes": ["/api/f/computers/event", "/api/f/computers", "/api/f/computers/{machine}/clear",
                       "/api/f/pay/status"]}
