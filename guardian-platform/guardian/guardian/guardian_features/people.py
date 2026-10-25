"""People: who is pretending to be you, who may help without deciding, how the family practises, and what
Guardian keeps (items #7, #23, #27, #32 of the 360 review).

  * Profile-cloning watch (#7)   The person gives their own display name and town, with a tick of consent.
                                 Once a week the community early-warning feed (guardian_addons.watch, when
                                 WATCH_COMMUNITY=1) and an optional web-search hook (deps["search"]) are read
                                 for posts that pair the name with the town or with "fake / impersonating"
                                 wording. A hit goes to the trusted circle as a request: "Is this really you?"
                                 Only the headline and link of a hit are kept, for 30 days.
  * Caregiver role (#23)         A caregiver may read alerts, documents, payees and computers but never decide a
                                 hold, add or remove a payee, change a member's type or add an authorised person.
                                 `caregiver_guard(deps, action)` is the dependency other modules attach to those
                                 writes: a caregiver gets a calm 403 and the attempt is logged; anyone else passes.
                                 Every caregiver action is written to `caregiver_actions` (and forwarded to the
                                 circle's own log through deps["caregiver_log"] when the integrator wires it).
                                 Pattern alert: a caregiver's phone posting three or more "new recipient" money
                                 events in a week tells every verifier.
  * Family drills (#27)          Three scripts a verifier reads or shows IN PERSON. Guardian never sends a scam
                                 message to anyone. A drill can only start for a member who switched drills on
                                 from their own phone; the outcome is recorded; a quarterly reminder is offered
                                 for the weekly brief (drill_reminder).
  * Transparency report (#32)    The last 30 days in numbers (blocked by category, holds decided, alerts pushed
                                 vs refuted, checks by kind, drills, purchase approvals by level once Guardian 2
                                 is installed) and a plain table of what Guardian stores and for how long —
                                 including the Guardian 2 purchase records (13 months), approval tokens (1 day),
                                 agent tokens (until revoked) and card controls (until the card is removed).

Routes (bearer device token unless noted; "either" = a linked phone or the admin session):
    POST   /api/f/people/watch          {display_name, town, consent: true}        own name only
    GET    /api/f/people/watch
    DELETE /api/f/people/watch
    POST   /api/f/people/watch/scan     (either) run the weekly look now
    GET    /api/f/people/caregiver_log  (verifier / owner / admin) the caregiver's actions
    GET    /api/f/drill/scripts         (either)
    GET    /api/f/drill/consent         own flag
    POST   /api/f/drill/consent         {on}                                       own phone only
    POST   /api/f/drill/start           {script, member}                           verifier or admin
    POST   /api/f/drill/result          {script, member, outcome}                  verifier or admin
    GET    /api/f/drill/status          (either)
    GET    /api/f/transparency          (either)

Integrator notes: add "people" to AREA_MODULES; attach `people.caregiver_guard(deps, "...")` to the hold decision,
member-type and authorised-people routes (payees are done inside docs.py); pass `watch`, `search`, `circle_ask`,
`caregiver_log` in extra_deps when available (all optional).
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from fastapi import Body, Depends, HTTPException

from .common import _DENIED, call, device_or_admin, household_for, soft

log = logging.getLogger("guardian.features.people")

SCHEMA = """
CREATE TABLE IF NOT EXISTS people_watch (
    device TEXT PRIMARY KEY, household TEXT NOT NULL, display_name TEXT NOT NULL, town TEXT NOT NULL,
    consent_ts INTEGER NOT NULL, last_scan INTEGER NOT NULL DEFAULT 0, hits INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS people_watch_hits (
    id INTEGER PRIMARY KEY AUTOINCREMENT, device TEXT NOT NULL, household TEXT NOT NULL, ts INTEGER NOT NULL,
    source TEXT, title TEXT, link TEXT);
CREATE TABLE IF NOT EXISTS caregiver_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, household TEXT NOT NULL, device TEXT NOT NULL,
    action TEXT NOT NULL, target TEXT, refused INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS drill_consent (
    device TEXT PRIMARY KEY, household TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0, ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS family_drills (
    id INTEGER PRIMARY KEY AUTOINCREMENT, household TEXT NOT NULL, member TEXT NOT NULL, verifier TEXT,
    script TEXT NOT NULL, started INTEGER NOT NULL, outcome TEXT, result_ts INTEGER);
"""

DAY = 86400
WATCH_EVERY_S = 7 * DAY
HITS_KEEP_DAYS = 30
ACTIONS_KEEP_DAYS = 90
LEDGER_KEEP_DAYS = 30
CHECKS_KEEP_DAYS = 90
PURCHASE_KEEP_MONTHS = 13                  # Guardian 2: a year of budgets plus the month to compare against
PURCHASE_KEEP_DAYS = 395
TOKEN_KEEP_DAYS = 1
QUARTER_S = 91 * DAY
CAREGIVER_NEW_RECIPIENTS = 3
CAREGIVER = "caregiver"

# what a caregiver is barred from; the strings are what other modules pass as `action`
BARRED = ("decide_hold", "add_payee", "remove_payee", "set_member_type", "add_authorised", "remove_authorised")
CAREGIVER_REFUSED = "A caregiver can see this but not change it. Ask one of the family's verifiers to do it."

IMPERSONATION_RE = re.compile(r"\b(fake|imperson\w*|pretend\w*|catfish\w*|clone[ds]?|cloned|hacked|not (really )?(me|them|him|her)|"
                              r"someone (is )?using (my|their|his|her)|scam\w*|fraud\w*|is this (really )?you)\b", re.I)

_mounted: dict[str, Any] = {}


def _q(store, sql: str, args: tuple = ()) -> list:
    """A read that tolerates another module's table not being there (that area is not set up on this node)."""
    try:
        return store.q(sql, args)
    except Exception:  # noqa: BLE001 - sqlite3.OperationalError and friends
        return []


def _dep(deps: dict, name: str, *args, default=None):
    fn = (deps or {}).get(name)
    if not fn:
        return default
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001
        log.exception("%s failed", name)
        return default


def _label(store, device: str) -> str:
    r = store.q("SELECT label FROM device_meta WHERE device=?", (device,))
    return (r[0]["label"] if r and r[0]["label"] else None) or "a family member"


# ====================================================================== roles + the caregiver guard (#23)
def roles(deps: dict, household: str) -> dict:
    return {str(k): str(v) for k, v in (_dep(deps, "roles_of", household, default=None) or {}).items()}


def role_of(deps: dict, device: str | None, household: str | None = None) -> str:
    """'admin' for the dashboard session, else the circle role (owner when the circle does not know the phone)."""
    if device is None:
        return "admin"
    household = household or household_for(deps, device)
    return roles(deps, household).get(device, "owner")


def verifiers(deps: dict, household: str) -> list[str]:
    return [d for d, r in roles(deps, household).items() if r == "verifier"]


def caregivers(deps: dict, household: str) -> list[str]:
    return [d for d, r in roles(deps, household).items() if r == CAREGIVER]


def log_action(store, deps: dict, household: str, device: str, action: str, target: str | None = None,
               refused: bool = False) -> None:
    store.x("INSERT INTO caregiver_actions(ts,household,device,action,target,refused) VALUES(?,?,?,?,?,?)",
            (int(time.time()), household, device, action[:40], (target or "")[:120] or None, int(refused)))
    fn = deps.get("caregiver_log")
    if fn:
        try:
            fn(device, action + (" (refused)" if refused else ""), target)
        except Exception:  # noqa: BLE001
            log.exception("caregiver_log hook failed")


def caregiver_guard(deps: dict, action: str = "change"):
    """A dependency for a route a caregiver must never change. It only ever blocks: a caller that is not a
    linked device (an admin session, say) passes through to the route's own auth; a caregiver gets a calm 403
    and the attempt is logged; everyone else passes. Returns the device id (or None)."""
    store, sd = deps["store"], soft(deps["device_auth"])
    store.ensure(SCHEMA)                       # the log table must exist even when this module is not mounted

    async def dep(device=Depends(sd)):
        if device is _DENIED:
            return None
        device = str(device)
        household = household_for(deps, device)
        if role_of(deps, device, household) == CAREGIVER:
            log_action(store, deps, household, device, action, refused=True)
            raise HTTPException(403, CAREGIVER_REFUSED)
        return device
    dep.__name__ = f"caregiver_guard_{action}"
    return dep


def caregiver_logged(deps: dict, action: str):
    """A dependency for a read a caregiver IS allowed: it passes everyone and writes the caregiver's action down."""
    store, sd = deps["store"], soft(deps["device_auth"])
    store.ensure(SCHEMA)

    async def dep(device=Depends(sd)):
        if device is _DENIED:
            return None
        device = str(device)
        household = household_for(deps, device)
        if role_of(deps, device, household) == CAREGIVER:
            log_action(store, deps, household, device, action)
        return device
    dep.__name__ = f"caregiver_logged_{action}"
    return dep


def caregiver_log(store, household: str, days: int = 30, limit: int = 200) -> list[dict]:
    rows = store.q("SELECT ts, device, action, target, refused FROM caregiver_actions WHERE household=? AND ts>=? "
                   "ORDER BY ts DESC, id DESC LIMIT ?", (household, int(time.time()) - days * DAY, limit))
    return [{"ts": r["ts"], "device": r["device"], "who": _label(store, r["device"]), "action": r["action"],
             "target": r["target"], "refused": bool(r["refused"])} for r in rows]


def caregiver_money_pattern(store, deps: dict, household: str, days: int = 7) -> list[dict]:
    """[{device, new_recipients}] for every caregiver phone with >= 3 'new recipient' money events this week.
    Reads moneywatch's table when it exists; nothing otherwise."""
    cg = caregivers(deps, household)
    if not cg:
        return []
    since = int(time.time()) - days * DAY
    out = []
    for d in cg:
        n = _q(store, "SELECT COUNT(*) n FROM money_events WHERE device=? AND kind='new_recipient' AND ts>=?", (d, since))
        count = int(n[0]["n"]) if n else 0
        if count >= CAREGIVER_NEW_RECIPIENTS:
            out.append({"device": d, "new_recipients": count})
    return out


async def alert_caregiver_pattern(store, deps: dict, household: str) -> int:
    """Tell every verifier once a week per caregiver. Returns how many alerts went out."""
    sent = 0
    now = int(time.time())
    for hit in caregiver_money_pattern(store, deps, household):
        key = f"caregiver_new_recipients:{hit['device']}"
        prev = store.q("SELECT ts FROM alert_dedupe WHERE device=? AND reason=?", (household, key))
        if prev and now - int(prev[0]["ts"]) < 7 * DAY:
            continue
        store.x("INSERT OR REPLACE INTO alert_dedupe(device,reason,ts) VALUES(?,?,?)", (household, key, now))
        who = _label(store, hit["device"])
        msg = (f"The caregiver's phone ({who}) has sent money to {hit['new_recipients']} new people this week. "
               "That may be fine, but it is worth looking at the account together.")
        for v in verifiers(deps, household):
            await call(deps["notify"], v, "caregiver_pattern", msg, escalate=True)
            sent += 1
    return sent


# ====================================================================== profile-cloning watch (#7)
def set_watch(store, household: str, device: str, display_name: str, town: str) -> dict:
    name = " ".join((display_name or "").split())[:60]
    town = " ".join((town or "").split())[:60]
    if len(name) < 2 or len(town) < 2:
        raise ValueError("Enter the name you use online and your town, so we know what to look for")
    store.x("""INSERT INTO people_watch(device,household,display_name,town,consent_ts) VALUES(?,?,?,?,?)
               ON CONFLICT(device) DO UPDATE SET household=excluded.household, display_name=excluded.display_name,
               town=excluded.town, consent_ts=excluded.consent_ts, last_scan=0""",
            (device, household, name, town, int(time.time())))
    return {"watching": True, "display_name": name, "town": town, "term": f"{name} {town}"}


def clear_watch(store, device: str) -> None:
    store.x("DELETE FROM people_watch WHERE device=?", (device,))
    store.x("DELETE FROM people_watch_hits WHERE device=?", (device,))


def watch_status(store, deps: dict, device: str) -> dict:
    r = store.q("SELECT * FROM people_watch WHERE device=?", (device,))
    search_available = callable(deps.get("search"))
    if not r:
        return {"watching": False, "consent": False, "search_available": search_available,
                "how": "Give the name you use online and your town. Once a week Guardian looks for posts that pair "
                       "them with 'fake' or 'impersonating' and asks your circle: is this really you?"}
    w = r[0]
    since = int(time.time()) - HITS_KEEP_DAYS * DAY
    hits = store.q("SELECT ts, source, title, link FROM people_watch_hits WHERE device=? AND ts>=? ORDER BY ts DESC LIMIT 20",
                   (device, since))
    return {"watching": True, "consent": True, "display_name": w["display_name"], "town": w["town"], "since": w["consent_ts"],
            "last_scan": w["last_scan"] or None, "hits_30d": len(hits),
            "recent": [dict(h) for h in hits], "search_available": search_available,
            "community_feed": bool(deps.get("watch") is not None),
            "note": None if search_available else "Web search is not available on this Guardian; the community early-warning feed is read instead."}


def _matches(text: str, name: str, town: str) -> bool:
    t = (text or "").lower()
    return name.lower() in t and (town.lower() in t or bool(IMPERSONATION_RE.search(t)))


def _watch_items(deps: dict, name: str, town: str) -> list[dict]:
    ws = deps.get("watch")
    if ws is None:
        return []
    try:
        if hasattr(ws, "find"):
            items = ws.find([name], days=8)
        else:
            items = ws.items(200, days=8)
    except Exception:  # noqa: BLE001
        log.exception("watch feed read failed")
        return []
    return [{"source": i.get("label") or i.get("source") or "early warnings", "title": i.get("title", ""), "link": i.get("link", "")}
            for i in items if _matches(f"{i.get('title', '')} {i.get('excerpt', '')}", name, town)]


async def _search_items(deps: dict, name: str, town: str) -> list[dict]:
    fn = deps.get("search")
    if not callable(fn):
        return []
    try:
        res = await call(fn, f'"{name}" {town}')
    except Exception:  # noqa: BLE001
        log.exception("search hook failed")
        return []
    out = []
    for i in (res or [])[:20]:
        if not isinstance(i, dict):
            continue
        text = f"{i.get('title', '')} {i.get('snippet', '')}"
        if _matches(text, name, town):
            out.append({"source": i.get("source") or "web search", "title": str(i.get("title", ""))[:200], "link": str(i.get("link", ""))[:500]})
    return out


async def scan(store, deps: dict, household: str, force: bool = False) -> dict:
    """The weekly look for every consenting member of the household. New hits go to the circle."""
    now = int(time.time())
    scanned = new_hits = 0
    for w in store.q("SELECT * FROM people_watch WHERE household=?", (household,)):
        if not force and now - int(w["last_scan"] or 0) < WATCH_EVERY_S:
            continue
        scanned += 1
        found = _watch_items(deps, w["display_name"], w["town"]) + await _search_items(deps, w["display_name"], w["town"])
        known = {r["link"] for r in store.q("SELECT link FROM people_watch_hits WHERE device=?", (w["device"],))}
        for hit in found:
            if not hit["link"] or hit["link"] in known:
                continue
            known.add(hit["link"])
            store.x("INSERT INTO people_watch_hits(device,household,ts,source,title,link) VALUES(?,?,?,?,?,?)",
                    (w["device"], household, now, hit["source"][:60], hit["title"][:200], hit["link"][:500]))
            new_hits += 1
            summary = (f"Is this really you? A post mentioning '{w['display_name']}' turned up "
                       f"({hit['source']}): {hit['title'][:120]}")
            if callable(deps.get("circle_ask")):
                try:
                    await call(deps["circle_ask"], w["device"], "other", summary, 60)
                    continue
                except Exception:  # noqa: BLE001
                    log.exception("circle_ask failed; falling back to notify")
            await call(deps["notify"], w["device"], "impersonation", summary, escalate=True)
        store.x("UPDATE people_watch SET last_scan=?, hits=hits+? WHERE device=?", (now, new_hits, w["device"]))
    return {"scanned": scanned, "hits": new_hits}


# ====================================================================== family drills (#27)
IN_PERSON = ("Read or show this to them in person, then talk it through. Guardian never sends it, and neither should you: "
             "a drill is a conversation, not a trick.")
SCRIPTS = [
    {"id": "grandchild_text", "title": "The 'grandchild in trouble' text", "channel": "text",
     "how": "Show this on your own phone screen as if it had just arrived, and ask: what would you do?",
     "script": ("Grandma it's me. I'm in trouble and I can't talk about it on the phone. I got in a car accident and "
                "I need $900 for the lawyer today or they keep me overnight. Please don't tell Mom and Dad, I'll explain "
                "later. Can you get gift cards from Walgreens and send me the numbers? I love you."),
     "tells": ["It says 'don't tell anyone'", "It needs money today", "It wants gift cards", "It gives a reason not to call back",
               "A real grandchild would know the family safe word"],
     "good_answer": "Hang up or stop replying, then call the grandchild (or their parents) on the number you already have. Ask for the safe word."},
    {"id": "bank_fraud_call", "title": "The 'bank fraud department' call", "channel": "call",
     "how": "Read this aloud in your best serious voice. Stop when they do the right thing, and say so.",
     "script": ("Hello, this is Marcus from the fraud department at your bank. We have detected a $2,400 charge on your account "
                "from a store in Texas. Was that you? No? Then your account has been compromised. To protect your money we need to "
                "move it to a secure account right away. I'm going to send a code to your phone; please read it back to me so I can "
                "verify it's really you. Please stay on the line and do not hang up, and do not call anyone else about this until "
                "we are done."),
     "tells": ["They called you, you did not call them", "They want a code read back", "They want money 'moved to protect it'",
               "They say stay on the line and don't call anyone", "Real banks never do any of these"],
     "good_answer": "Say 'I'll call you back', hang up, and call the number on the back of the card. Never read a code to a caller."},
    {"id": "irs_letter", "title": "The fake IRS letter", "channel": "letter",
     "how": "Show this text (print it or show it on a screen) and ask them to spot what's wrong.",
     "script": ("INTERNAL REVENUE SERVICE - FINAL NOTICE OF INTENT TO LEVY. Case ID 77-4410-A. Our records show an unpaid balance "
                "of $3,114.00 for tax year 2024. To avoid a warrant and seizure of property, you must call 1-888-555-0133 within "
                "24 hours. Payment is accepted by prepaid debit card or gift card. Do not contact your local IRS office; this "
                "matter is being handled by the enforcement division."),
     "tells": ["The phone number is not the IRS's (800-829-1040)", "A 24-hour deadline and threats of arrest", "Gift cards or a prepaid card",
               "'Do not contact your local office'", "The real IRS writes first and gives weeks, not hours"],
     "good_answer": "Don't call the number on it. Call the IRS yourself at 800-829-1040 and ask if the letter is real."},
]
SCRIPT_IDS = {s["id"] for s in SCRIPTS}
OUTCOMES = {
    "checked_with_circle": "They stopped and checked with someone first. That is the whole point. Say so, and celebrate it.",
    "used_safe_word": "They asked for the family safe word. Perfect: that one habit beats the voice-cloning scams too.",
    "ignored": "They ignored it. That works today; next time talk about what the tells were, so they can also spot a cleverer one.",
    "fell_for_it": "They went along with it. No blame: these scripts are written by professionals and catch careful people every day. "
                   "Go through the tells together now, while it is fresh, and run a different script in a month.",
}
DRILL_RULES = [
    "A drill is run in person, by a verifier, with the member's agreement given from their own phone.",
    "Guardian never sends a scam text, call or letter to anyone, and neither should you.",
    "Stop the moment they do the right thing, and tell them they did.",
    "Record the outcome honestly; a 'fell for it' is a reason to practise, never a reason to scold.",
]


def script(script_id: str) -> dict | None:
    for s in SCRIPTS:
        if s["id"] == script_id:
            return {**s, "in_person": IN_PERSON}
    return None


def set_consent(store, household: str, device: str, on: bool) -> dict:
    store.x("INSERT OR REPLACE INTO drill_consent(device,household,enabled,ts) VALUES(?,?,?,?)",
            (device, household, int(bool(on)), int(time.time())))
    return {"ok": True, "on": bool(on), "drill_consent": bool(on),
            "message": ("Thank you. A verifier in your circle may now run a practice scam with you, in person. "
                        "You can switch this off any time." if on else
                        "Family drills are off for your phone. Nobody can run one with you until you switch it back on.")}


def consent_of(store, device: str) -> bool:
    r = store.q("SELECT enabled FROM drill_consent WHERE device=?", (device,))
    return bool(r) and bool(r[0]["enabled"])


def resolve_member(store, deps: dict, household: str, member: str) -> str:
    """The web app and the phone name a member by their circle NAME ("Mom", "Mary Ellen"); the feature layer keys
    everything by device id. Accept either: a known device id as is, otherwise the first phone whose name or label
    matches (case-insensitive): device_meta labels, the integrator's linked_devices names, kids' labels."""
    want = " ".join((member or "").split())
    if not want:
        raise HTTPException(400, "Who is the drill with?")
    known = set(roles(deps, household)) | {r["device"] for r in store.q("SELECT device FROM device_meta")} \
        | {r["device"] for r in store.q("SELECT device FROM drill_consent")}
    if want in known:
        return want
    low = want.lower()
    for r in store.q("SELECT device, label FROM device_meta WHERE label IS NOT NULL ORDER BY first_seen"):
        if r["label"].strip().lower() == low:
            return r["device"]
    for d in (_dep(deps, "linked_devices", household, default=None) or []):
        if isinstance(d, dict) and str(d.get("name", "")).strip().lower() == low and d.get("device"):
            return str(d["device"])
    for r in _q(store, "SELECT device, label FROM kid_profiles WHERE label IS NOT NULL"):
        if r["label"].strip().lower() == low:
            return r["device"]
    for r in _q(store, "SELECT device, label FROM member_profiles WHERE label IS NOT NULL"):
        if r["label"].strip().lower() == low:
            return r["device"]
    raise HTTPException(404, f"Nobody in the circle is called '{want[:40]}'. Use the name shown on the Circle screen.")


def start_drill(store, deps: dict, household: str, verifier: str | None, script_id: str, member: str) -> dict:
    s = script(script_id)
    if not s:
        raise HTTPException(400, "Pick one of the three scripts")
    member = resolve_member(store, deps, household, member)
    if verifier is not None and member == verifier:
        raise HTTPException(400, "A drill is run with someone else in the family, not with yourself")
    if verifier is not None and role_of(deps, verifier, household) != "verifier":
        raise HTTPException(403, "Only a verifier in the trusted circle can run a family drill")
    if not consent_of(store, member):
        raise HTTPException(409, f"{_label(store, member)} has not switched family drills on. They do that from their own phone "
                                 "(Settings → Family drills) — Guardian will not run one without it.")
    did = store.x("INSERT INTO family_drills(household,member,verifier,script,started) VALUES(?,?,?,?,?)",
                  (household, member, verifier or "admin", script_id, int(time.time())))
    return {"drill_id": did, "member": member, "member_label": _label(store, member), "member_name": _label(store, member),
            "script": s, "script_text": s["script"], "how": s["how"], "tells": s["tells"], "good_answer": s["good_answer"],
            "in_person": IN_PERSON, "record_at": "/api/f/drill/result", "outcomes": list(OUTCOMES)}


def record_result(store, deps: dict, household: str, verifier: str | None, script_id: str, member: str, outcome: str) -> dict:
    if outcome not in OUTCOMES:
        raise HTTPException(400, "The outcome is checked_with_circle, used_safe_word, ignored or fell_for_it")
    if script_id not in SCRIPT_IDS:
        raise HTTPException(400, "Pick one of the three scripts")
    member = resolve_member(store, deps, household, member)
    if verifier is not None and role_of(deps, verifier, household) != "verifier":
        raise HTTPException(403, "Only a verifier in the trusted circle can record a family drill")
    now = int(time.time())
    open_ = store.q("SELECT id FROM family_drills WHERE household=? AND member=? AND script=? AND outcome IS NULL "
                    "ORDER BY started DESC LIMIT 1", (household, member, script_id))
    if open_:
        store.x("UPDATE family_drills SET outcome=?, result_ts=? WHERE id=?", (outcome, now, open_[0]["id"]))
        did = open_[0]["id"]
    else:
        did = store.x("INSERT INTO family_drills(household,member,verifier,script,started,outcome,result_ts) VALUES(?,?,?,?,?,?,?)",
                      (household, member, verifier or "admin", script_id, now, outcome, now))
    return {"ok": True, "drill_id": did, "outcome": outcome, "message": OUTCOMES[outcome],
            "passed": outcome in ("checked_with_circle", "used_safe_word")}


def drill_status(store, household: str, now: int | None = None) -> dict:
    now = int(now if now is not None else time.time())
    last = store.q("SELECT MAX(COALESCE(result_ts, started)) t FROM family_drills WHERE household=?", (household,))
    last_ts = int(last[0]["t"]) if last and last[0]["t"] else None
    consented = [r["device"] for r in store.q("SELECT device FROM drill_consent WHERE household=? AND enabled=1", (household,))]
    recent = store.q("SELECT outcome, COUNT(*) n FROM family_drills WHERE household=? AND started>=? AND outcome IS NOT NULL GROUP BY outcome",
                     (household, now - QUARTER_S))
    due = last_ts is None or now - last_ts >= QUARTER_S
    if not consented:
        reminder = ("Family drills are not switched on yet. Each person turns them on from their own phone "
                    "(Settings → Family drills); then a verifier can run a practice scam with them in person.")
    elif due:
        reminder = ("Time for a family drill: it has been a while since the last practice. Pick one of the three scripts "
                    "under Circle → Family drills and run it in person this week.")
    else:
        reminder = None
    return {"last_drill": last_ts, "due": due, "consented": consented, "drills_90d": sum(r["n"] for r in recent),
            "outcomes_90d": {r["outcome"]: r["n"] for r in recent}, "reminder": reminder}


def drill_reminder(store, household: str = "home") -> str | None:
    """One line for the weekly brief when a quarterly drill is due (brief.build_brief can append it)."""
    st = drill_status(store, household)
    return st["reminder"] if st["consented"] and st["due"] else None


# ====================================================================== transparency (#32)
RETENTION = [
    {"store": "Website checks (DNS)", "what": "A daily count per category that was blocked. Never which site, never which device.", "kept_for": "the daily counts stay; nothing in them names a site"},
    {"store": "Held and blocked sites (events)", "what": "For a site that was held or blocked: the site name, the device, the score and the decision, so the family can decide.", "kept_for": "shown for 30 days on the circle screens"},
    {"store": "'Is this legit?' checks", "what": "The kind of check, its score, level and category. Never the message, link or number that was checked.", "kept_for": f"{CHECKS_KEEP_DAYS} days"},
    {"store": "Court ledger", "what": "Every serious alert, the verdict (verified / conditional / refuted) and the one-line reason. Refuted alerts are kept so the record is honest.", "kept_for": f"{LEDGER_KEEP_DAYS} days"},
    {"store": "Assurance receipts", "what": "The six daily checks behind the 'Protected' seal, pass or fail.", "kept_for": "30 days"},
    {"store": "Habits", "what": "Hourly counts per kind of activity (calls, sites, payments) for the unusual-activity alerts. No numbers, no names.", "kept_for": "90 days of counts; the raw events only 2 hours"},
    {"store": "Home devices", "what": "Each device's IP, maker and a hash of every place it talks to. Hourly traffic counts.", "kept_for": "hashes stay with the device; hourly counts 30 days"},
    {"store": "Known payees and checks", "what": "Names, phone numbers and last 4 digits the family chose to write down; check amounts and whether they cleared.", "kept_for": "until the family deletes them"},
    {"store": "Kids", "what": "A child profile (label, purchase limit), purchase amounts, and for a message pattern only the category, app and time. Never a message.", "kept_for": "purchases 90 days; message patterns 30 days; deleted when consent is withdrawn"},
    {"store": "Caregiver log", "what": "What a caregiver read or tried to change, and when.", "kept_for": f"{ACTIONS_KEEP_DAYS} days"},
    {"store": "Family drills", "what": "Which script, who ran it, who it was with, the outcome. Each person's consent flag.", "kept_for": "a year of outcomes; consent until switched off"},
    {"store": "Profile-cloning watch", "what": "The name and town you chose to watch (your own). For a hit: the headline and link only.", "kept_for": f"hits {HITS_KEEP_DAYS} days; the watch until you remove it"},
    {"store": "My exposure", "what": "The emails, usernames, phone, name and town you chose to check (your own), encrypted on the home PC. "
                                    "For each finding: the site's name, the kind, the date, a link and what you marked. Never a leaked "
                                    "password or what a leak contained. Pre-filled search links are built when you open them and never stored.",
     "kept_for": "until you remove an item (its findings go with it); fixed or ignored findings 1 year; check results 6 months; "
                 "email codes 30 minutes"},
    {"store": "Opt me out", "what": "The name, state, town and reply email you gave for your removal letters, and the links to "
                                    "your own listings, encrypted on the home PC. For each site: what you marked (sent, confirmed...) "
                                    "and the reply date. Letters are written when you open them and never stored or sent by Guardian. "
                                    "From a connected mailbox: only which site asked you to confirm, and when — never the email.",
     "kept_for": "until you remove your details; confirmation reminders 14 days"},
    # Part 8: Identity Shield
    {"store": "Fingerprint keys", "what": "Each phone's public key for 'Confirm it's you' (the private key never leaves the phone's "
                                          "secure hardware), when it was added and last used.", "kept_for": "until the key is removed or replaced"},
    {"store": "Confirmations (presence tokens)", "what": "A hash of each one-time confirmation, the action it was for and which phone. "
                                                         "Each works once, for 2 minutes.", "kept_for": "1 day"},
    {"store": "Identity vault", "what": "Masked values only (like •••-••-1234), the issuer, expiry dates and your notes, plus a keyed "
                                        "fingerprint of a full Social Security number, phone or email for leak matching. Never a full "
                                        "number. Credit-freeze status per bureau and what you ticked off.", "kept_for": "until you remove an item"},
    {"store": "'Is it really them?' checks", "what": "Who asked, who was asked, how (call, text, email, in person), the answer and when.",
     "kept_for": "90 days"},
    {"store": "What Guardian did for you (action ledger)", "what": "Every sensitive change and every action Guardian took for you: who "
                                                                   "(you or Guardian's assistant), what, the result and whether you "
                                                                   "confirmed it with your fingerprint. Long numbers are blanked out.",
     "kept_for": "about 13 months"},
    {"store": "Safe word", "what": "A salted hash. The word itself is never stored.", "kept_for": "until changed"},
    {"store": "Caller numbers", "what": "Arrive already hashed; a reputation score per hash.", "kept_for": "with the reputation"},
    # Guardian 2 (Part 4): budgeting needs amounts and merchant names — a deliberate change, stated here
    {"store": "Purchase records", "what": "For each purchase Guardian was asked about: the shop's name and web address, the category, the amount and currency, which family member, and who asked (the person, an assistant or a card). Items keep only name, quantity and price. Never a card or account number.", "kept_for": f"{PURCHASE_KEEP_MONTHS} months"},
    {"store": "Approval tokens", "what": "A hash of each one-time approval, tied to one cart, one shop and one amount.", "kept_for": "1 day (each works once, for 15 minutes)"},
    {"store": "Budgets and approval limits", "what": "Monthly limits per category, the three approval limits, blocked categories and the shops you allowed or blocked.", "kept_for": "until you change or delete them"},
    {"store": "Assistant (agent) tokens", "what": "A hash of each assistant's token, its name, who it buys for and its spending limits.", "kept_for": "until the assistant is revoked"},
    {"store": "Card controls", "what": "For each Guardian card: a label, the last 4 digits (random on a sandbox card), lock state and limits. Never the card number.", "kept_for": "until the card is removed"},
]
APPROVAL_LEVELS = ("auto", "notify", "confirm", "family", "block")


def approvals_by_level(store, household: str, since: int) -> dict | None:
    """Purchase requests by approval level since `since` (Guardian 2). None when purchases.py is not installed here.
    Read by column name; the assurance drill's canary rows never count."""
    cols = {r["name"] for r in _q(store, "PRAGMA table_info(purchase_requests)")}
    ts = next((c for c in ("ts", "created", "created_ts", "requested_ts") if c in cols), None)
    if "level" not in cols or not ts:
        return None
    where, args = [f"{ts}>=?"], [since]
    who = next((c for c in ("member", "device") if c in cols), None)
    if who:
        where.append(f"COALESCE({who},'') NOT LIKE 'canary:%'")
    where += [f"{c}=0" for c in ("canary", "synthetic") if c in cols]   # drills and "Try a tap" are not purchases
    if "household" in cols:
        where.append("household=?")
        args.append(household)
    rows = _q(store, f"SELECT level, COUNT(*) n FROM purchase_requests WHERE {' AND '.join(where)} GROUP BY level", tuple(args))
    by = {lv: 0 for lv in APPROVAL_LEVELS}
    for r in rows:
        key = str(r["level"] or "").lower()
        key = {"l0": "auto", "l1": "notify", "l2": "confirm", "l3": "family", "l4": "block"}.get(key, key)
        if key in by:
            by[key] += int(r["n"])
    return {"by_level": by, "total": sum(by.values())}


def transparency(store, deps: dict, household: str, days: int = 30) -> dict:
    now = int(time.time())
    since = now - days * DAY
    # blocked by category
    blocked = None
    cats = deps.get("categories")
    if cats is not None:
        try:
            blocked = {k: int(v) for k, v in cats.totals(days).items()}
        except Exception:  # noqa: BLE001
            blocked = None
    # holds decided (the main database belongs to the integrator: an optional hook)
    holds = _dep(deps, "holds_stats", days, default=None)
    # alerts: pushed vs refuted, from the court ledger
    led = _q(store, "SELECT verdict, pushed, COUNT(*) n FROM court_ledger WHERE ts>=? GROUP BY verdict, pushed", (since,))
    alerts = {"pushed": 0, "verified": 0, "conditional": 0, "refuted": 0, "total": 0}
    for r in led:
        n = int(r["n"])
        alerts["total"] += n
        if r["pushed"]:
            alerts["pushed"] += n
        key = str(r["verdict"]).lower()
        if key in alerts:
            alerts[key] += n
    # checks by kind (canary rows excluded when the column exists)
    cols = {r["name"] for r in _q(store, "PRAGMA table_info(checks)")}
    sql = "SELECT feature, COUNT(*) n FROM checks WHERE ts>=?" + (" AND canary=0" if "canary" in cols else "") + " GROUP BY feature"
    checks = {str(r["feature"]): int(r["n"]) for r in _q(store, sql, (since,))}
    # drills
    drills = store.q("SELECT outcome, COUNT(*) n FROM family_drills WHERE household=? AND started>=? GROUP BY outcome", (household, since))
    drill = {"run": sum(r["n"] for r in drills), "outcomes": {(r["outcome"] or "in_progress"): r["n"] for r in drills}}
    actions = store.q("SELECT COUNT(*) n, SUM(refused) r FROM caregiver_actions WHERE household=? AND ts>=?", (household, since))[0]
    hits = store.q("SELECT COUNT(*) n FROM people_watch_hits WHERE household=? AND ts>=?", (household, since))[0]["n"]
    approvals = approvals_by_level(store, household, since)
    identity = None
    try:
        from . import identity as identity_mod
        if _q(store, "SELECT 1 FROM sqlite_master WHERE type='table' AND name='identity_actions'"):
            identity = identity_mod.ledger_stats(store, household, since)
    except ImportError:
        identity = None
    plain = [
        f"In the last {days} days Guardian ran {sum(checks.values())} checks for the family and sent {alerts['pushed']} serious alerts.",
        (f"{alerts['refuted']} alert{'s were' if alerts['refuted'] != 1 else ' was'} refuted by the double-check and not sent."
         if alerts["total"] else "No serious alert needed the double-check."),
        (f"{sum(blocked.values())} website lookups were blocked by the household's categories." if blocked else
         "Category blocking counts are not available on this Guardian."),
        (f"Held sites decided by the family: {holds.get('decided', 0)}." if isinstance(holds, dict) else
         "Hold decisions are shown on the Circle screen."),
        f"Family drills run: {drill['run']}.",
    ]
    if approvals is not None:
        b = approvals["by_level"]
        plain.append(f"Purchases checked before paying: {approvals['total']} — {b['auto']} approved quietly, {b['notify']} approved "
                     f"with a note, {b['confirm']} confirmed by the person, {b['family']} sent to the family, {b['block']} stopped.")
    if identity is not None:
        plain.append(f"Identity Shield: {identity['actions']} sensitive action{'s' if identity['actions'] != 1 else ''} on the record "
                     f"({identity['by_ai']} by Guardian's assistant, {identity['with_presence']} confirmed with a fingerprint or "
                     f"password); {identity['verify_contact']['asked']} 'is it really them?' check"
                     f"{'s' if identity['verify_contact']['asked'] != 1 else ''}, {identity['verify_contact']['not_them']} "
                     "turned out not to be them.")
    plain.append("Guardian keeps counts, scores and categories. It does not keep your messages, the sites you visit or the numbers you call."
                 + (" For the budget it keeps which shop, what kind of purchase and how much — never a card number."
                    if approvals is not None else ""))
    return {"days": days, "since": since, "generated": now, "blocked_by_category": blocked, "blocked": blocked, "holds": holds,
            "alerts": alerts, "checks_by_kind": checks, "checks": checks, "drills": drill,
            "stores": [dict(r) for r in RETENTION],
            "caregiver": {"actions": int(actions["n"] or 0), "refused": int(actions["r"] or 0), "phones": len(caregivers(deps, household))},
            "people_watch": {"watching": store.q("SELECT COUNT(*) n FROM people_watch WHERE household=?", (household,))[0]["n"], "hits": hits},
            "approvals": approvals, "identity": identity,
            "retention": [dict(r) for r in RETENTION], "plain": plain}


def purge(store) -> None:
    now = int(time.time())
    store.x("DELETE FROM people_watch_hits WHERE ts<?", (now - HITS_KEEP_DAYS * DAY,))
    store.x("DELETE FROM caregiver_actions WHERE ts<?", (now - ACTIONS_KEEP_DAYS * DAY,))
    store.x("DELETE FROM family_drills WHERE started<?", (now - 365 * DAY,))
    for sql, args in (("DELETE FROM court_ledger WHERE ts<?", (now - LEDGER_KEEP_DAYS * DAY,)),
                      ("DELETE FROM checks WHERE ts<?", (now - CHECKS_KEEP_DAYS * DAY,))):
        try:
            store.x(sql, args)
        except Exception:  # noqa: BLE001 - the table belongs to a module that is not mounted here
            pass
    _purge_purchases(store, now)


def _purge_purchases(store, now: int) -> None:
    """Guardian 2 backstop for the retention table (purchases.py purges too): purchase records 13 months, approval
    tokens 1 day. Column names are read, not assumed; a table that is not there is simply skipped."""
    for table, keep_s in (("purchase_requests", PURCHASE_KEEP_DAYS * DAY), ("purchase_tokens", TOKEN_KEEP_DAYS * DAY)):
        cols = {r["name"] for r in _q(store, f"PRAGMA table_info({table})")}
        ts = next((c for c in ("created", "ts", "used_ts") if c in cols), None)
        if ts:
            try:
                store.x(f"DELETE FROM {table} WHERE {ts} IS NOT NULL AND {ts}<?", (now - keep_s,))
            except Exception:  # noqa: BLE001
                log.exception("purchase retention purge failed for %s", table)


# ====================================================================== summary + worker
def summary(store, household: str) -> dict:
    deps = _mounted.get("deps") or {}
    since = int(time.time()) - 7 * DAY
    return {"watching": store.q("SELECT COUNT(*) n FROM people_watch WHERE household=?", (household,))[0]["n"],
            "watch_hits_30d": store.q("SELECT COUNT(*) n FROM people_watch_hits WHERE household=? AND ts>=?",
                                      (household, int(time.time()) - HITS_KEEP_DAYS * DAY))[0]["n"],
            "caregivers": len(caregivers(deps, household)),
            "caregiver_actions_7d": store.q("SELECT COUNT(*) n FROM caregiver_actions WHERE household=? AND ts>=?", (household, since))[0]["n"],
            "drills": drill_status(store, household)}


class PeopleWorker:
    """start()/stop() with the app: every hour, the weekly watch scan when due, the caregiver pattern check, purges."""

    def __init__(self, store, deps: dict, every_s: int = 3600):
        self.store, self.deps, self.every_s = store, deps, every_s
        self._task: asyncio.Task | None = None
        self.routes: list[str] = []

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    def households(self) -> list[str]:
        hs = {"home"}
        for r in self.store.q("SELECT device FROM device_meta"):
            hs.add(household_for(self.deps, r["device"]))
        return sorted(hs)

    async def tick(self) -> dict:
        out = {"scanned": 0, "hits": 0, "caregiver_alerts": 0}
        for h in self.households():
            s = await scan(self.store, self.deps, h)
            out["scanned"] += s["scanned"]
            out["hits"] += s["hits"]
            out["caregiver_alerts"] += await alert_caregiver_pattern(self.store, self.deps, h)
        purge(self.store)
        return out

    async def _loop(self) -> None:
        await asyncio.sleep(120)
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("people worker tick failed")
            await asyncio.sleep(self.every_s)


# ====================================================================== routes
def mount(r, deps: dict) -> PeopleWorker:
    store, device_auth, require_auth = deps["store"], deps["device_auth"], deps["require_auth"]
    store.ensure(SCHEMA)
    _mounted["deps"] = deps
    either = device_or_admin(device_auth, require_auth)
    worker = PeopleWorker(store, deps)

    # ---- #7 profile-cloning watch
    @r.post("/api/f/people/watch")
    async def people_watch_set(body: dict = Body(...), device: str = Depends(device_auth)):
        if body.get("consent") is False:                      # the same switch turns it off
            clear_watch(store, device)
            return {"watching": False, "consent": False, "message": "The watch is off and anything it found has been deleted."}
        if body.get("consent") is not True:
            raise HTTPException(400, "Tick the box to confirm this is your own name and you want Guardian to look for copies of it")
        store.touch_device(device)
        try:
            out = set_watch(store, household_for(deps, device), device, str(body.get("display_name", "")), str(body.get("town", "")))
        except ValueError as e:
            raise HTTPException(400, str(e))
        out["consent"] = True
        out["search_available"] = callable(deps.get("search"))
        out["message"] = ("Guardian will look once a week. If a post pairs your name with your town or with words like "
                          "'fake' or 'impersonating', your circle is asked: is this really you?")
        return out

    @r.get("/api/f/people/watch")
    async def people_watch_get(device: str = Depends(device_auth)):
        return watch_status(store, deps, device)

    @r.delete("/api/f/people/watch")
    async def people_watch_del(device: str = Depends(device_auth)):
        clear_watch(store, device)
        return {"watching": False, "consent": False, "message": "The watch is off and anything it found has been deleted."}

    @r.post("/api/f/people/watch/scan")
    async def people_watch_scan(me: str | None = Depends(either)):
        return await scan(store, deps, household_for(deps, me), force=True)

    # ---- #23 the caregiver log (verifiers, the owner and the admin; never the caregiver)
    @r.get("/api/f/people/caregiver_log")
    async def people_caregiver_log(me: str | None = Depends(either)):
        household = household_for(deps, me)
        if role_of(deps, me, household) == CAREGIVER:
            raise HTTPException(403, "The caregiver log is for the family's verifiers")
        entries = caregiver_log(store, household)
        return {"entries": entries, "log": [{"ts": e["ts"], "device": e["who"], "action": e["action"] + (" (refused)" if e["refused"] else ""),
                                              "target": e["target"]} for e in entries],
                "caregivers": [{"device": d, "label": _label(store, d)} for d in caregivers(deps, household)], "barred": list(BARRED)}

    # ---- #27 family drills
    @r.get("/api/f/drill/scripts")
    async def drill_scripts(_: str | None = Depends(either)):
        return {"scripts": [script(s["id"]) for s in SCRIPTS], "rules": list(DRILL_RULES), "outcomes": list(OUTCOMES),
                "consent_needed": True}

    @r.get("/api/f/drill/consent")
    async def drill_consent_get(device: str = Depends(device_auth)):
        on = consent_of(store, device)
        return {"on": on, "drill_consent": on}

    @r.post("/api/f/drill/consent")
    async def drill_consent_set(body: dict = Body(...), device: str = Depends(device_auth)):
        store.touch_device(device)
        return set_consent(store, household_for(deps, device), device, bool(body.get("on", True)))

    @r.post("/api/f/drill/start")
    async def drill_start(body: dict = Body(...), me: str | None = Depends(either)):
        household = household_for(deps, me)
        return start_drill(store, deps, household, me, str(body.get("script", "")), str(body.get("member", "")))

    @r.post("/api/f/drill/result")
    async def drill_result(body: dict = Body(...), me: str | None = Depends(either)):
        household = household_for(deps, me)
        return record_result(store, deps, household, me, str(body.get("script", "")), str(body.get("member", "")).strip()[:80],
                             str(body.get("outcome", "")))

    @r.get("/api/f/drill/status")
    async def drill_status_route(me: str | None = Depends(either)):
        return drill_status(store, household_for(deps, me))

    # ---- #32 transparency
    @r.get("/api/f/transparency")
    async def transparency_route(me: str | None = Depends(either)):
        return transparency(store, deps, household_for(deps, me))

    worker.routes = ["/api/f/people/watch", "/api/f/people/watch/scan", "/api/f/people/caregiver_log", "/api/f/drill/scripts",
                     "/api/f/drill/consent", "/api/f/drill/start", "/api/f/drill/result", "/api/f/drill/status", "/api/f/transparency"]
    return worker
