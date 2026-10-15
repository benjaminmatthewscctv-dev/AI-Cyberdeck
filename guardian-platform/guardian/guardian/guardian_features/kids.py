"""Kids: gaming scams and surprise purchases (area 5).

Two things catch children: "free Robux / V-Bucks" sites that take their login or a parent's card,
and in-app purchases that pile up before anyone notices. This module:

  * marks a phone as a child's phone (POST /api/f/kids/profile) and, when the first child is set
    up, switches on the household DNS category `gaming_scams` (guardian_addons.categories: a bundled
    host list plus a hostname pattern). It goes off again when the last child profile is removed.
  * takes purchase notifications from the child's phone (Google Play / app store receipts are
    parsed on the phone; only app name, amount and currency arrive) and tells the parents' phones
    when a purchase is over the family limit — loudly when it is three times the limit.
  * gives the child a calm card ("This looks like a scam, here's why") for the app to show.

What is kept: the profile (label, limit), a count of purchases per week, and for a purchase that
was over the limit the app name and amount (so the parent can recognise it). Nothing else.

NOT built, on purpose: reading the child's messages for grooming or scam patterns. That needs a
privacy review first — see docs/kids-privacy.md for what it would read and who would see it.

Routes (bearer device token = the child's phone):
    POST /api/f/kids/profile    {child: bool, label?, purchase_limit?}
    GET  /api/f/kids/profile
    POST /api/f/kids/purchase   {app, amount, currency?}
    GET  /api/f/kids/card
"""
from __future__ import annotations

import logging
import time

from fastapi import Body, Depends

from .common import call, household_for

log = logging.getLogger("guardian.features.kids")

SCHEMA = """
CREATE TABLE IF NOT EXISTS kid_profiles (
    device TEXT PRIMARY KEY, household TEXT NOT NULL, label TEXT, purchase_limit REAL NOT NULL, ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS kid_purchases (
    id INTEGER PRIMARY KEY AUTOINCREMENT, device TEXT NOT NULL, household TEXT NOT NULL, ts INTEGER NOT NULL,
    amount REAL NOT NULL, currency TEXT, over_limit INTEGER NOT NULL, app TEXT);
CREATE TABLE IF NOT EXISTS kid_settings (
    household TEXT NOT NULL, key TEXT NOT NULL, value TEXT, ts INTEGER NOT NULL, PRIMARY KEY (household, key));
"""

CATEGORY = "gaming_scams"
DEFAULT_LIMIT = 20.0
ESCALATE_MULTIPLIER = 3

CARD = {
    "title": "This looks like a scam. Here's why.",
    "lines": [
        "Nobody gives away free Robux, V-Bucks, skins or gems. Sites that promise them want your login or a parent's card.",
        "A real game never asks for your password on a different website.",
        "'Only 5 left' and 'claim in the next 10 minutes' are there to rush you. Real deals don't disappear.",
        "If someone in a game or chat asks you to keep a secret from your parents, that is the biggest warning sign of all.",
        "It is never too late to tell a grown-up. You will not be in trouble for asking.",
    ],
}


def _money(amount: float, currency: str | None) -> str:
    sym = {"USD": "$", "GBP": "£", "EUR": "€", "CAD": "C$", "AUD": "A$"}.get((currency or "USD").upper())
    return f"{sym}{amount:,.2f}" if sym else f"{amount:,.2f} {currency}"


def set_profile(store, household: str, device: str, child: bool, label: str | None, limit: float | None) -> dict:
    now = int(time.time())
    if not child:
        store.x("DELETE FROM kid_profiles WHERE device=?", (device,))
        return {"child": False}
    lim = float(limit) if limit not in (None, "") else None
    if lim is None:
        r = store.q("SELECT purchase_limit FROM kid_profiles WHERE device=?", (device,))
        lim = r[0]["purchase_limit"] if r else DEFAULT_LIMIT
    lim = max(0.0, min(lim, 100000.0))
    lab = (label or "").strip()[:40] or None
    store.x("""INSERT INTO kid_profiles(device,household,label,purchase_limit,ts) VALUES(?,?,?,?,?)
               ON CONFLICT(device) DO UPDATE SET household=excluded.household, purchase_limit=excluded.purchase_limit,
               label=COALESCE(excluded.label, kid_profiles.label), ts=excluded.ts""", (device, household, lab, lim, now))
    if lab:
        store.touch_device(device, label=lab)
    return {"child": True, "label": lab, "purchase_limit": lim}


def get_profile(store, device: str) -> dict:
    r = store.q("SELECT household, label, purchase_limit FROM kid_profiles WHERE device=?", (device,))
    if not r:
        return {"child": False, "label": None, "purchase_limit": None}
    return {"child": True, "label": r[0]["label"], "purchase_limit": r[0]["purchase_limit"]}


def children(store, household: str) -> list[str]:
    return [r["device"] for r in store.q("SELECT device FROM kid_profiles WHERE household=?", (household,))]


def sync_category(store, household: str, categories) -> dict:
    """Gaming-scam blocking follows whether the household has any child profile. With the category
    store at hand it is switched directly; without it the wish is recorded for the integrator."""
    want = bool(children(store, household))
    store.x("INSERT OR REPLACE INTO kid_settings(household,key,value,ts) VALUES(?,?,?,?)",
            (household, "gaming_scams_wanted", "1" if want else "0", int(time.time())))
    if categories is None:
        return {"gaming_scams": None, "wanted": want}
    try:
        on = CATEGORY in categories.enabled
        if want != on:
            categories.set_enabled(CATEGORY, want)
        return {"gaming_scams": want, "wanted": want}
    except Exception:  # noqa: BLE001
        log.exception("could not switch the %s category", CATEGORY)
        return {"gaming_scams": None, "wanted": want}


def gaming_scams_wanted(store, household: str) -> bool:
    r = store.q("SELECT value FROM kid_settings WHERE household=? AND key='gaming_scams_wanted'", (household,))
    return bool(r) and r[0]["value"] == "1"


def parent_devices(store, deps: dict, household: str, child: str) -> list[str]:
    """Every non-child device in the household: the integrator's list if given, else device_meta."""
    kids = set(children(store, household))
    fn = deps.get("household_devices")
    devs: list[str] = []
    if fn:
        try:
            devs = [str(d) for d in (fn(household) or [])]
        except Exception:  # noqa: BLE001
            log.exception("household_devices failed")
    if not devs:
        devs = [r["device"] for r in store.q("SELECT device FROM device_meta ORDER BY last_seen DESC")]
    return [d for d in devs if d != child and d not in kids]


def purchase(store, household: str, device: str, app: str, amount: float, currency: str | None) -> dict:
    """Record a purchase; say whether it is over the limit and build the two messages."""
    prof = store.q("SELECT label, purchase_limit FROM kid_profiles WHERE device=?", (device,))
    if not prof:
        return {"alert": False, "escalate": False, "message": "This phone is not set up as a child's phone, so purchases are not watched.",
                "parent_message": None}
    label = prof[0]["label"] or "Your child"
    limit = float(prof[0]["purchase_limit"])
    over = amount > limit
    escalate = over and amount >= limit * ESCALATE_MULTIPLIER
    app_short = (app or "an app").strip()[:60]
    store.x("INSERT INTO kid_purchases(device,household,ts,amount,currency,over_limit,app) VALUES(?,?,?,?,?,?,?)",
            (device, household, int(time.time()), amount, (currency or "USD").upper()[:3], int(over), app_short if over else None))
    money, lim = _money(amount, currency), _money(limit, currency)
    if not over:
        return {"alert": False, "escalate": False, "message": f"A purchase of {money} was noted. That is within the family limit of {lim}.",
                "parent_message": None}
    parent = (f"{label} just spent {money} in {app_short}. That is over the family limit of {lim}"
              + (" by a lot. Worth a quick chat, and a look at the card on the account." if escalate else ". A quick check-in is enough."))
    return {"alert": True, "escalate": escalate,
            "message": f"A purchase of {money} in {app_short} was over the family limit of {lim}, so your parents have been told. "
                       "Nothing is wrong; it is just so there are no surprises on the bill.",
            "parent_message": parent}


def summary(store, household: str, categories=None) -> dict:
    """Family dashboard contribution: one tile per child.
    categories (optional): the CategoryStore, for the week's blocked gaming-scam count."""
    week = int(time.time()) - 7 * 86400
    blocked = 0
    if categories is not None:
        try:
            blocked = int(categories.totals(7).get(CATEGORY, 0))
        except Exception:  # noqa: BLE001
            blocked = 0
    tiles = []
    for r in store.q("SELECT device, label, purchase_limit FROM kid_profiles WHERE household=? ORDER BY ts", (household,)):
        p = store.q("SELECT COUNT(*) n, SUM(over_limit) a FROM kid_purchases WHERE device=? AND ts>=?", (r["device"], week))[0]
        tiles.append({"device": r["device"], "label": r["label"] or "Child", "purchase_limit": r["purchase_limit"],
                      "week": {"blocked_gaming": blocked, "purchases": p["n"] or 0, "alerts": p["a"] or 0}})
    return {"kids": tiles, "gaming_scams_wanted": gaming_scams_wanted(store, household)}


def mount(r, deps: dict):
    store, notify, device_auth = deps["store"], deps["notify"], deps["device_auth"]
    categories = deps.get("categories")
    store.ensure(SCHEMA)

    @r.post("/api/f/kids/profile")
    async def kids_profile_set(body: dict = Body(...), device: str = Depends(device_auth)):
        household = household_for(deps, device)
        store.touch_device(device)
        limit = body.get("purchase_limit")
        try:
            limit = float(limit) if limit not in (None, "") else None
        except (TypeError, ValueError):
            limit = None
        out = set_profile(store, household, device, bool(body.get("child", True)), body.get("label"), limit)
        out.update(sync_category(store, household, categories))
        return out

    @r.get("/api/f/kids/profile")
    async def kids_profile_get(device: str = Depends(device_auth)):
        out = get_profile(store, device)
        household = household_for(deps, device)
        out["gaming_scams"] = (CATEGORY in categories.enabled) if categories is not None else None
        out["gaming_scams_wanted"] = gaming_scams_wanted(store, household)
        return out

    @r.post("/api/f/kids/purchase")
    async def kids_purchase(body: dict = Body(...), device: str = Depends(device_auth)):
        household = household_for(deps, device)
        try:
            amount = float(body.get("amount", 0))
        except (TypeError, ValueError):
            amount = 0.0
        res = purchase(store, household, device, str(body.get("app", "")), max(0.0, amount), body.get("currency"))
        if res["alert"]:
            for parent in parent_devices(store, deps, household, device):
                await call(notify, parent, "purchase", res["parent_message"], escalate=res["escalate"])
        return {"alert": res["alert"], "message": res["message"]}

    @r.get("/api/f/kids/card")
    async def kids_card(device: str = Depends(device_auth)):
        return dict(CARD)

    return {"routes": ["/api/f/kids/profile", "/api/f/kids/purchase", "/api/f/kids/card"]}
