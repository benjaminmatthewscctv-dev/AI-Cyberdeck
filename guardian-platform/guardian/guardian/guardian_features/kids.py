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

Message patterns (#25, built after the privacy review in docs/kids-privacy.md): the PHONE matches chat
notifications against KID_PATTERNS (mirrored from GET /api/f/kids/patterns) and posts only the ids of
the patterns that matched plus the app name — never the text, never who sent it. It may only scan when a
parent has switched `patterns_consent` on for that child (from the parent's own phone or the family
page). The child sees the calm card; the parents get the category, the app and the time. The alert is
loud (escalate) only for a photo request, or for a move-to-private-chat together with secrecy.
Switching consent off deletes every pattern hit kept for that child.

Teen cue pack (#24): checker.TEEN_CUES score only when `cue_tags()` says the phone belongs to a teen or
child; api.py's /api/f/check passes `tags=kids.cue_tags(...)`, and POST /api/f/kids/check does it here.

Routes (bearer device token = the child's phone unless noted):
    POST /api/f/kids/profile    {child: bool, label?, purchase_limit?}            the child's phone
    POST /api/f/kids/profile    {patterns: bool, device: <child>}                 a parent's phone or the admin
    GET  /api/f/kids/profile
    POST /api/f/kids/purchase   {app, amount, currency?}
    GET  /api/f/kids/card
    GET  /api/f/kids/patterns                                                      -> {patterns, consent}
    POST /api/f/kids/pattern    {pattern_ids: [...], app}                          ids only, never text
    POST /api/f/kids/check      {content, kind?}                                   the checker with the teen pack on
"""
from __future__ import annotations

import logging
import time

from fastapi import Body, Depends, HTTPException

from .common import call, device_or_admin, household_for

log = logging.getLogger("guardian.features.kids")

SCHEMA = """
CREATE TABLE IF NOT EXISTS kid_profiles (
    device TEXT PRIMARY KEY, household TEXT NOT NULL, label TEXT, purchase_limit REAL NOT NULL, ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS kid_purchases (
    id INTEGER PRIMARY KEY AUTOINCREMENT, device TEXT NOT NULL, household TEXT NOT NULL, ts INTEGER NOT NULL,
    amount REAL NOT NULL, currency TEXT, over_limit INTEGER NOT NULL, app TEXT);
CREATE TABLE IF NOT EXISTS kid_settings (
    household TEXT NOT NULL, key TEXT NOT NULL, value TEXT, ts INTEGER NOT NULL, PRIMARY KEY (household, key));
CREATE TABLE IF NOT EXISTS kid_pattern_hits (
    id INTEGER PRIMARY KEY AUTOINCREMENT, device TEXT NOT NULL, household TEXT NOT NULL, ts INTEGER NOT NULL,
    categories TEXT NOT NULL, app TEXT, escalated INTEGER NOT NULL DEFAULT 0);
"""
# columns added to kid_profiles after the first release (store.ensure cannot ALTER; see _ensure)
PROFILE_COLUMNS = {"patterns_consent": "INTEGER NOT NULL DEFAULT 0", "patterns_consent_ts": "INTEGER",
                   "patterns_consent_by": "TEXT"}

CATEGORY = "gaming_scams"
DEFAULT_LIMIT = 20.0
ESCALATE_MULTIPLIER = 3
PATTERN_HITS_KEEP_DAYS = 30

# #25 — what the phone looks for. The phone matches these phrases (case-insensitive, whole words) inside chat
# notifications and sends back only the ids. `escalate` marks the categories that wake the parents loudly on their own.
KID_PATTERNS = [
    {"id": "move_private", "category": "move_to_private", "label": "Wants to move the chat somewhere private",
     "phrases": ["add me on snap", "add me on snapchat", "add me on discord", "add me on telegram", "add me on whatsapp", "add me on kik",
                 "dm me on insta", "let's talk somewhere private", "lets talk somewhere private", "talk in private", "let's go private",
                 "message me on", "text me instead", "get off this app"],
     "kid_line": "Someone asking to move to another app wants to get away from the game's safety tools. Stay where you are.",
     "escalate": False},
    {"id": "secrecy", "category": "secrecy", "label": "Asks to keep it secret",
     "phrases": ["don't tell your parents", "dont tell your parents", "don't tell your mom", "don't tell your dad", "don't tell anyone",
                 "dont tell anyone", "our secret", "our little secret", "keep this between us", "this stays between us", "delete this chat",
                 "delete our messages", "you'll get in trouble if"],
     "kid_line": "Anyone who asks you to keep a secret from your parents is the biggest warning sign there is.",
     "escalate": False},
    {"id": "photo_request", "category": "photo_request", "label": "Asks for a photo or the camera",
     "phrases": ["send a pic", "send me a pic", "send a photo", "send me a photo", "send a selfie", "turn on your camera", "turn your camera on",
                 "show me your face", "show me what you look like", "video call me", "what do you look like", "send a picture of yourself",
                 "pic for pic", "pics for robux", "photo for robux"],
     "kid_line": "Never send a photo or turn on your camera for someone you only know online, whatever they offer.",
     "escalate": True},
    {"id": "currency_ask", "category": "currency_or_gift_card", "label": "Asks for game currency codes or gift cards",
     "phrases": ["robux code", "roblox gift card", "robux gift card", "giftcard code", "gift card code", "send me the code",
                 "redeem code for me", "v-bucks code", "vbucks code", "fortnite gift card", "steam code", "steam gift card",
                 "google play card", "itunes card", "apple gift card", "nitro gift", "send me robux", "give me your robux"],
     "kid_line": "Nobody honest asks you for gift card numbers or game codes. That is how they take money from you or your parents.",
     "escalate": False},
]
PATTERN_BY_ID = {p["id"]: p for p in KID_PATTERNS}
PATTERN_LABELS = {p["category"]: p["label"] for p in KID_PATTERNS}
CONSENT_TEXT = ("Guardian will match chat notifications on this phone against a short list of scam and grooming phrases. "
                "The matching happens on the phone. Only the kind of phrase, the app and the time are kept; the words and who "
                "sent them never leave the phone. The child's app shows that this is on. Switching it off deletes everything kept.")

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
    r = store.q("SELECT household, label, purchase_limit, patterns_consent FROM kid_profiles WHERE device=?", (device,))
    if not r:
        return {"child": False, "label": None, "purchase_limit": None, "patterns_consent": False}
    return {"child": True, "label": r[0]["label"], "purchase_limit": r[0]["purchase_limit"],
            "patterns_consent": bool(r[0]["patterns_consent"])}


def _ensure(store) -> None:
    store.ensure(SCHEMA)
    cols = {r["name"] for r in store.q("PRAGMA table_info(kid_profiles)")}
    for col, decl in PROFILE_COLUMNS.items():
        if col not in cols:
            store.x(f"ALTER TABLE kid_profiles ADD COLUMN {col} {decl}")


# ---------------- #25 message patterns (consent, ids only) ----------------
def patterns_consent(store, device: str) -> bool:
    r = store.q("SELECT patterns_consent FROM kid_profiles WHERE device=?", (device,))
    return bool(r) and bool(r[0]["patterns_consent"])


def set_patterns_consent(store, child: str, on: bool, by: str | None) -> dict:
    """The parent's decision for one child. Off deletes every pattern hit kept for that child."""
    if not store.q("SELECT 1 FROM kid_profiles WHERE device=?", (child,)):
        raise HTTPException(404, "That phone is not set up as a child's phone yet")
    store.x("UPDATE kid_profiles SET patterns_consent=?, patterns_consent_ts=?, patterns_consent_by=? WHERE device=?",
            (int(bool(on)), int(time.time()), (by or "admin")[:80], child))
    if not on:
        store.x("DELETE FROM kid_pattern_hits WHERE device=?", (child,))
    return {"device": child, "patterns_consent": bool(on),
            "message": ("Message patterns are on for this phone. The child's Guardian app will show that it is on."
                        if on else "Message patterns are off for this phone and everything kept has been deleted.")}


def patterns_payload(store, device: str) -> dict:
    return {"patterns": [{k: p[k] for k in ("id", "category", "label", "phrases")} for p in KID_PATTERNS],
            "consent": patterns_consent(store, device),
            "rule": "Match on the phone. Post only pattern ids and the app name. Never post the message or the sender.",
            "notice": "Guardian is watching for scam patterns in chat notifications on this phone. It does not read your messages."}


def pattern_hit(store, household: str, device: str, pattern_ids: list, app: str | None) -> dict:
    """The phone saw one or more patterns. Store category + app + time; build the kid card and the parents' line."""
    ids = [str(i) for i in (pattern_ids or []) if str(i) in PATTERN_BY_ID]
    if not ids:
        raise HTTPException(400, "Send the ids of the patterns that matched")
    prof = store.q("SELECT label FROM kid_profiles WHERE device=?", (device,))
    label = (prof[0]["label"] if prof and prof[0]["label"] else None) or "Your child"
    cats = list(dict.fromkeys(PATTERN_BY_ID[i]["category"] for i in ids))
    escalate = any(PATTERN_BY_ID[i]["escalate"] for i in ids) or ({"move_to_private", "secrecy"} <= set(cats))
    app_short = (app or "a chat app").strip()[:40]
    now = int(time.time())
    store.x("INSERT INTO kid_pattern_hits(device,household,ts,categories,app,escalated) VALUES(?,?,?,?,?,?)",
            (device, household, now, ",".join(cats), app_short, int(escalate)))
    store.x("DELETE FROM kid_pattern_hits WHERE ts<?", (now - PATTERN_HITS_KEEP_DAYS * 86400,))
    when = time.strftime("%I:%M %p", time.localtime(now)).lstrip("0")
    kinds = " and ".join(PATTERN_LABELS[c].lower() for c in cats)
    parent = (f"{label}'s phone saw a message in {app_short} at {when} with the signs of a scam: {kinds}. "
              + ("Please check in with them soon, calmly." if escalate else "Nothing to do right now; Guardian showed them why it looks wrong."))
    card = {"title": "Something about that message looks like a scam. Here's why.",
            "lines": [PATTERN_BY_ID[i]["kid_line"] for i in ids] + [CARD["lines"][-1]]}
    return {"ok": True, "categories": cats, "escalate": escalate, "card": card, "parent_message": parent,
            "told_parents": True}


# ---------------- #24 teen cue pack ----------------
def cue_tags(store, deps: dict, household: str, device: str) -> set[str]:
    """{"teen"} when the phone belongs to a teen or a child (member profile type, or a kids profile), else empty."""
    if store.q("SELECT 1 FROM kid_profiles WHERE device=?", (device,)):
        return {"teen"}
    try:
        r = store.q("SELECT type FROM member_profiles WHERE device=?", (device,))
    except Exception:  # noqa: BLE001 - assurance not mounted on this node
        r = []
    return {"teen"} if r and r[0]["type"] in ("teen", "child") else set()


def teens(store, household: str) -> list[dict]:
    """The Teen tile: every member profiled as a teen, with this week's checks and how many were flagged."""
    try:
        rows = store.q("SELECT device, label FROM member_profiles WHERE household=? AND type='teen' ORDER BY updated", (household,))
    except Exception:  # noqa: BLE001
        return []
    week = int(time.time()) - 7 * 86400
    out = []
    for r in rows:
        c = store.q("SELECT COUNT(*) n, SUM(score>=40) f FROM checks WHERE device=? AND ts>=?", (r["device"], week))[0]
        meta = store.q("SELECT label FROM device_meta WHERE device=?", (r["device"],))
        out.append({"device": r["device"], "label": r["label"] or (meta[0]["label"] if meta and meta[0]["label"] else "Teen"),
                    "week": {"flagged": int(c["f"] or 0), "checks": int(c["n"] or 0)}})
    return out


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
    for r in store.q("SELECT device, label, purchase_limit, patterns_consent FROM kid_profiles WHERE household=? ORDER BY ts", (household,)):
        p = store.q("SELECT COUNT(*) n, SUM(over_limit) a FROM kid_purchases WHERE device=? AND ts>=?", (r["device"], week))[0]
        h = store.q("SELECT COUNT(*) n FROM kid_pattern_hits WHERE device=? AND ts>=?", (r["device"], week))[0]
        tile = {"device": r["device"], "label": r["label"] or "Child", "purchase_limit": r["purchase_limit"],
                "week": {"blocked_gaming": blocked, "purchases": p["n"] or 0, "alerts": p["a"] or 0}}
        if r["patterns_consent"]:
            tile["patterns"] = {"on": True, "week": h["n"] or 0}
        tiles.append(tile)
    return {"kids": tiles, "teens": teens(store, household), "gaming_scams_wanted": gaming_scams_wanted(store, household)}


def mount(r, deps: dict):
    store, notify, device_auth = deps["store"], deps["notify"], deps["device_auth"]
    categories = deps.get("categories")
    _ensure(store)
    either = device_or_admin(device_auth, deps["require_auth"])

    @r.post("/api/f/kids/profile")
    async def kids_profile_set(body: dict = Body(...), me: str | None = Depends(either)):
        if "patterns" in body:
            # the parent's consent for message patterns: from a parent's phone or the family page, never the child's
            child = str(body.get("device") or me or "")
            if not child:
                raise HTTPException(400, "Say which child's phone this is for")
            if me is not None and child == me:
                raise HTTPException(403, "Message patterns are switched on by a parent, from the parent's phone or the family page")
            if me is not None and store.q("SELECT 1 FROM kid_profiles WHERE device=?", (me,)):
                raise HTTPException(403, "A child's phone cannot switch message patterns on for another child")
            out = set_patterns_consent(store, child, bool(body.get("patterns")), me)
            out["consent_text"] = CONSENT_TEXT
            return out
        if me is None:
            raise HTTPException(400, "A child profile is set up from the child's phone")
        device = me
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

    @r.get("/api/f/kids/patterns")
    async def kids_patterns(device: str = Depends(device_auth)):
        return patterns_payload(store, device)

    @r.post("/api/f/kids/pattern")
    async def kids_pattern(body: dict = Body(...), device: str = Depends(device_auth)):
        if not patterns_consent(store, device):
            raise HTTPException(403, "Message patterns are not switched on for this phone. The phone must not scan until a parent turns them on.")
        household = household_for(deps, device)
        res = pattern_hit(store, household, device, body.get("pattern_ids") or [], body.get("app"))
        for parent in parent_devices(store, deps, household, device):
            await call(notify, parent, "kids_pattern", res["parent_message"], escalate=res["escalate"])
        return {"ok": True, "categories": res["categories"], "escalate": res["escalate"], "card": res["card"],
                "told_parents": True}

    @r.post("/api/f/kids/check")
    async def kids_check(body: dict = Body(...), device: str = Depends(device_auth)):
        content = str(body.get("content", "")).strip()
        if not content:
            raise HTTPException(400, "Nothing to check")
        checker = deps.get("checker")
        if checker is None:
            from .checker import Checker
            checker = Checker(None)
        household = household_for(deps, device)
        tags = cue_tags(store, deps, household, device)
        v = await checker.check(content, body.get("kind"), tags=tags)
        store.touch_device(device)
        store.log_check(device, "check", v)
        v.pop("hard", None)
        v["teen_cues"] = "teen" in tags
        return v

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

    return {"routes": ["/api/f/kids/profile", "/api/f/kids/purchase", "/api/f/kids/card", "/api/f/kids/patterns",
                       "/api/f/kids/pattern", "/api/f/kids/check"]}
