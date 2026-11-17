"""Mount every feature onto the existing Guardian FastAPI app.

    from guardian_features.api import mount_features
    features = mount_features(
        app,
        require_auth=require_auth,              # dashboard (adult child / admin) dependency
        device_auth=device_auth,                # bearer-token dependency -> device id (from guardian_addons.tokens)
        check_site=ctx.detector.check,          # same callable the add-ons use
        lookup_caller=callers.lookup,           # optional, caller reputation
        notify=notify,                          # async notify(device, category, message, escalate=False)
        db_path=DATA_DIR / "features.db",
    )
    # in the app lifespan:  features.start()  /  await features.stop()

Endpoints for phones & the extension (bearer token):
    POST /api/f/check            {content, kind?}                  Is this legit?
    POST /api/f/marketplace      {text, price?, typical?}          listing / rental check
    GET  /api/f/pay/questions                                      payment pause questions
    POST /api/f/pay/assess       {answers, method, amount}         go / slow_down / stop
    GET  /api/f/safeword                                           is one set?
    POST /api/f/safeword/verify  {word}                            caller said this — right?
    POST /api/f/events           {events:[{kind, ts?}], tz?}       habit events (categories only)
    GET  /api/f/recovery/options
    POST /api/f/recovery         {picks:[...]}                     build checklist
    POST /api/f/recovery/step    {plan, step, done}
    POST /api/f/region           {region, label?}                  e.g. "Huntsville, AL"
    GET  /api/f/brief                                              this week's local brief
    POST /api/f/breach/watch     {email}                           start watching, returns current leaks
Dashboard (session auth):
    GET  /family                 family protection page
    GET  /api/f/family           summary JSON
    GET  /api/f/anomalies
    POST /api/f/safeword         {word}                            set / change
    GET  /api/f/ai/status        AI node reachable? queue depth
    POST /api/f/brief/refresh    {region}
"""
from __future__ import annotations

import importlib
import inspect
import logging
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException
from fastapi.responses import HTMLResponse

from . import brief as brief_mod
from . import family, marketplace, payment_pause, recovery, safeword
from .ai import AINode
from .breach import BreachWatch
from .checker import Checker
from .habits import KINDS, Habits
from .scanner import Scanner
from .store import Store

log = logging.getLogger("guardian.features")
WEB = Path(__file__).parent / "web"
# The six protection areas (Oct 2026): quishing/screenshots (vision), documents & tax season (docs), remote-access
# interrupt (computers), account takeover / SIM swap (accounts), kids gaming scams (kids), home devices (devices).
# Each module owns its tables and routes: mount(router, deps) and an optional summary(store, household) for /api/f/family.
# assurance (courts, canary drill, seal card) goes last: it reads the other areas' tables and must see them mounted.
AREA_MODULES = ("vision", "docs", "computers", "accounts", "kids", "netaudit", "devices", "downloads", "reach",
                "moneywatch", "bankhook", "mailbox", "people",
                # Guardian 2: approvals before purchases happen (agents first so their limits exist when purchases mounts)
                "agents", "advisor", "budget", "purchases", "cards",
                # Part 6: Guardian's own home WireGuard tunnel for phones away from home
                "tunnel",
                # Part 9 P1: HTTPS for the app without Tailscale (DuckDNS certificate; main.py serves it on HTTPS_PORT)
                "certs",
                # Part 7: "My exposure" self-check (after mailbox, which it asks to confirm an email; before assurance)
                "exposure",
                # Part 8B: household-only lookups (the consent layer for checking another member's exposure)
                "covered",
                # Part 8: Identity Shield tools (header forensics, numbers, strings, aliases, link/file enrichers)
                "shield_tools",
                # Part 8: Identity Shield (step-up keys, verify-a-contact, vault, ledger; before assurance, which reads it)
                "identity",
                # Part 8B: Email Trail - who has my email (after mailbox, exposure, shield_tools and identity it uses)
                "trail",
                # Part 8B: Scam watch - lookalike watch + safe-look report (after shield_tools and identity it uses)
                "scamwatch", "assurance")


async def _call(fn, *a, **k):
    r = fn(*a, **k)
    return await r if inspect.isawaitable(r) else r


class Features:
    def __init__(self, store, ai, habits, scanner, checker, breach, workers=()):
        self.store, self.ai, self.habits = store, ai, habits
        self.scanner, self.checker, self.breach = scanner, checker, breach
        self.workers = list(workers)

    def start(self):
        self.scanner.start()
        for w in self.workers:
            w.start()

    async def stop(self):
        await self.scanner.stop()
        for w in self.workers:
            await _call(w.stop)


def mount_features(app: FastAPI, *, require_auth: Callable, device_auth: Callable,
                   check_site: Callable | None = None, lookup_caller: Callable | None = None,
                   notify: Callable | None = None, household_of: Callable[[str], str] | None = None,
                   db_path: str | Path = "data/features.db", ai: AINode | None = None,
                   breach: BreachWatch | None = None, tz_offset_hours: int = -6,
                   extra_deps: dict | None = None) -> Features:
    store = Store(db_path)
    ai = ai if ai is not None else AINode()
    habits = Habits(store, tz_offset_hours)
    checker = Checker(ai, check_site, lookup_caller)
    breach = breach or BreachWatch(store)
    household_of = household_of or (lambda device: "home")

    async def _notify(device: str, category: str, message: str, escalate: bool = False):
        if notify:
            try:
                await _call(notify, device, category, message, escalate=escalate)
            except Exception:  # noqa: BLE001
                log.exception("notify failed")
        else:
            # the message itself can name a person, a site or an amount: only its category goes to the log
            log.info("notify [%s]%s (%d characters, no alert channel)", category, " (escalate)" if escalate else "",
                     len(message or ""))

    # Every escalate=True push is tried by the assurance court first (VERIFIED as is, CONDITIONAL with "Possible: ",
    # REFUTED recorded and not pushed). Without the assurance module, _notify is simply unchanged.
    try:
        from . import assurance as _assurance
        _notify = _assurance.escalate_through_court(_notify, store, ai)
    except ImportError:
        pass

    async def _push_brief(region: str, body: str):
        for r in store.q("SELECT device FROM device_meta WHERE region=?", (region,)):
            await _notify(r["device"], "weekly_brief", body)

    scanner = Scanner(store, ai, _notify, breach, lambda region: brief_mod.build_brief(store, ai, region),
                      _push_brief)
    r = APIRouter()
    deps: dict[str, Any] = {}          # filled below, before any request is served; routes read it at call time
    mounted: dict[str, Any] = {}
    workers: list[Any] = []          # area modules with background timers (start/stop with the app)

    # ---------------- device endpoints ----------------
    @r.post("/api/f/check")
    async def check(body: dict = Body(...), device: str = Depends(device_auth)):
        content = str(body.get("content", "")).strip()
        if not content:
            raise HTTPException(400, "Nothing to check")
        store.touch_device(device)
        tags = None
        try:                                           # a teen's or child's phone also gets the teen cue pack
            from . import kids as _kids
            tags = _kids.cue_tags(store, deps, household_of(device), device) or None
        except Exception:  # noqa: BLE001 - cues are an extra, never a reason to fail a check
            tags = None
        v = await checker.check(content, body.get("kind"), tags=tags)
        store.log_check(device, "check", v)
        if 25 <= v["score"] < 70 and not v.get("ai"):
            scanner.enqueue(device, "check", content, v["score"])
            v["deeper_look"] = "We'll take a closer look and let you know if anything changes."
        v.pop("hard", None)
        return v

    @r.post("/api/f/marketplace")
    async def market(body: dict = Body(...), device: str = Depends(device_auth)):
        text = str(body.get("text", ""))
        v = await marketplace.check_listing(ai, text, _num(body.get("price")), _num(body.get("typical")))
        store.touch_device(device)
        store.log_check(device, "marketplace", v)
        if 25 <= v["score"] < 70 and not v.get("ai"):
            scanner.enqueue(device, "marketplace", text, v["score"])
        v.pop("hard", None)
        return v

    @r.get("/api/f/pay/questions")
    async def pay_q(device: str = Depends(device_auth)):
        return {"questions": [{"id": q["id"], "text": q["text"]} for q in payment_pause.QUESTIONS],
                "methods": list(payment_pause.METHOD_RISK), "amounts": list(payment_pause.AMOUNT_RISK)}

    @r.post("/api/f/pay/assess")
    async def pay(body: dict = Body(...), device: str = Depends(device_auth)):
        a = payment_pause.assess({k: bool(v) for k, v in (body.get("answers") or {}).items()},
                                 str(body.get("method", "other")), str(body.get("amount", "100_999")),
                                 armed_reason=payment_pause.armed_reason(store, household_of(device)))
        store.touch_device(device)
        store.log_check(device, "payment_pause", {"score": a["score"], "level": a["decision"], "category": a["category"]})
        if a["notify_contact"]:
            await _notify(device, a["category"], "A payment was paused because it had the signs of a scam. "
                          "Please give them a call.", escalate=True)
        a.pop("hard", None)
        return a

    @r.get("/api/f/safeword")
    async def sw_status(device: str = Depends(device_auth)):
        return safeword.status(store, household_of(device))

    @r.post("/api/f/safeword/verify")
    async def sw_verify(body: dict = Body(...), device: str = Depends(device_auth)):
        res = safeword.verify(store, household_of(device), str(body.get("word", "")))
        if not res["match"] and not res.get("message", "").startswith("No safe"):
            await _notify(device, "family_emergency", "Someone calling claimed to be family but didn't know "
                          "the safe word. Please check in.", escalate=True)
        return res

    @r.post("/api/f/events")
    async def events(body: dict = Body(...), device: str = Depends(device_auth)):
        found = []
        for e in (body.get("events") or [])[:200]:
            kind = e.get("kind")
            if kind not in KINDS:
                continue
            a = habits.record(device, kind, e.get("ts"), body.get("tz"))
            if a:
                found.append(a)
                await _notify(device, "unusual_activity", "Unusual activity: " + "; ".join(a["reasons"]) +
                              ". Consider a quick call to check in.", escalate=a["score"] >= 70)
        return {"anomalies": found}

    @r.get("/api/f/recovery/options")
    async def rec_opts(device: str = Depends(device_auth)):
        return {"options": recovery.options()}

    @r.post("/api/f/recovery")
    async def rec(body: dict = Body(...), device: str = Depends(device_auth)):
        plan = recovery.build(store, device, list(body.get("picks") or []))
        if plan["steps"]:
            await _notify(device, "recovery", "They started 'I got scammed' recovery steps in Guardian. "
                          "A call from you would help right now.", escalate=True)
        return plan

    @r.post("/api/f/recovery/step")
    async def rec_step(body: dict = Body(...), device: str = Depends(device_auth)):
        return recovery.mark(store, device, str(body.get("plan", "")), str(body.get("step", "")),
                             bool(body.get("done", True)))

    @r.post("/api/f/region")
    async def region(body: dict = Body(...), device: str = Depends(device_auth)):
        reg = str(body.get("region", "")).strip()[:60]
        store.touch_device(device, region=reg or None, label=(str(body["label"])[:40] if body.get("label") else None))
        return {"ok": True, "region": reg}

    @r.get("/api/f/brief")
    async def get_brief(device: str = Depends(device_auth)):
        reg = store.device_region(device)
        if not reg:
            return {"body": "Set your town in Guardian settings to get a local scam brief each week."}
        return await brief_mod.build_brief(store, ai, reg)

    @r.post("/api/f/breach/watch")
    async def watch(body: dict = Body(...), device: str = Depends(device_auth)):
        email = str(body.get("email", "")).strip().lower()
        if "@" not in email:
            raise HTTPException(400, "Enter an email address")
        breach.watch(device, email)
        found = await breach.lookup(email)
        if found is None:
            return {"watching": True, "available": False,
                    "message": "Leak alerts aren't switched on for this Guardian yet."}
        store.x("UPDATE breach_watch SET known=?, last_check=strftime('%s','now') WHERE email=?",
                (Store.dumps(sorted(b["name"] for b in found)), email))
        return {"watching": True, "available": True, "breaches": found}

    # ---------------- dashboard endpoints ----------------
    @r.get("/family", response_class=HTMLResponse)
    async def family_page(_: Any = Depends(require_auth)):
        return HTMLResponse((WEB / "family.html").read_text(encoding="utf-8"))

    @r.get("/api/f/family")
    async def fam(_: Any = Depends(require_auth)):
        out = family.summary(store, habits, "home")
        for name, mod in mounted.items():
            if hasattr(mod, "summary"):
                try:
                    out[name] = mod.summary(store, "home")
                except Exception:  # noqa: BLE001 - one area's summary must never blank the dashboard
                    log.exception("family summary: %s", name)
        per_member = (out.get("accounts") or {}).get("members") or {}
        for m in out["members"]:
            m["account"] = per_member.get(m["device"])
        return out

    @r.get("/api/f/anomalies")
    async def anomalies(_: Any = Depends(require_auth)):
        return {"anomalies": habits.recent_anomalies(days=30)}

    @r.post("/api/f/safeword")
    async def sw_set(body: dict = Body(...), _: Any = Depends(require_auth)):
        return safeword.set_word(store, str(body.get("household", "home")), str(body.get("word", "")))

    @r.get("/api/f/ai/status")
    async def ai_status(_: Any = Depends(require_auth)):
        return {"configured": ai.configured, "online": await ai.health(), "queue": scanner.pending()}

    @r.post("/api/f/brief/refresh")
    async def brief_refresh(body: dict = Body(...), _: Any = Depends(require_auth)):
        return await brief_mod.build_brief(store, ai, str(body.get("region", "")), force=True)

    # ---------------- the six protection areas ----------------
    deps.update({"store": store, "ai": ai, "checker": checker, "habits": habits, "breach": breach, "notify": _notify,
                 "device_auth": device_auth, "require_auth": require_auth, "household_of": household_of,
                 "check_site": check_site, "scanner": scanner, "app": app, **(extra_deps or {})})
    # Part 8 step-up for modules that mount before identity: deps["require_presence"](action) -> a FastAPI dependency,
    # deps["identity_ledger"](member=, actor=, action=, target=, status=, presence=, detail=) -> the action ledger
    try:
        from . import identity as _identity
        deps.setdefault("require_presence", lambda action: _identity.require_presence(deps, action))
        deps.setdefault("identity_ledger", lambda **kw: _identity.record_action(
            store, household_of(kw["member"]) if kw.get("member") else "home", **kw))
    except ImportError:
        pass
    for name in AREA_MODULES:
        try:
            mod = importlib.import_module(f".{name}", __package__)
        except ImportError:
            continue
        if hasattr(mod, "mount"):
            handle = mod.mount(r, deps)
            mounted[name] = mod
            if handle is not None and hasattr(handle, "start") and hasattr(handle, "stop"):
                workers.append(handle)

    # the household's tier: money routes refused unless the money app is switched on (common.require_money_app)
    from .common import gate_money_routes
    gate_money_routes(r)
    app.include_router(r)
    return Features(store, ai, habits, scanner, checker, breach, workers)


def _num(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None
