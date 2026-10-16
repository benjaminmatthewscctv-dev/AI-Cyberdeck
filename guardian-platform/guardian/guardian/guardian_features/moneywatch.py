"""Money watch (Part 3: #1 bank alerts, #3 gift cards / crypto ATMs, #4 people allowed near the money).

The phone reads the notifications its bank, payment and shop apps already show ("You sent $500 to a
new recipient", "Gift card purchase $200") and turns each one into a small event: where it came from,
what kind of thing happened, a rough size of the amount and whether the money went to someone new.
Nothing else arrives here — no account numbers, no payee names, no balances. Amounts are kept only
as buckets (under $100, $100-999, $1,000-4,999, $5,000+).

Scoring (rules only, answers in milliseconds):
  * money going OUT to a NEW recipient within 24 hours of a scam warning — a remote-control session on
    a family computer (score >= 70), a payment pause that said "stop", a call from a number other
    people reported, or a SIM change — tells the circle: "Money is leaving to someone new right after
    a scam warning".
  * a gift card of $100 or more, or two gift cards in one day, tells the circle.
  * standing next to a crypto ATM while on a phone call tells the circle AND arms the household payment
    pause for 24 hours, so every "before I pay" check says stop until the family has talked.
  * everything else (a login, an ordinary purchase, money coming in) is only counted.

#4: the list of people the family has agreed may be near the money (power of attorney, a joint account
holder, a caregiver with a card). Adding one tells every verifier in the circle, so a quiet change by
one person is never quiet.

Routes (bearer device token unless noted):
    POST   /api/f/money/event            {source, app?, kind, amount?, direction?, recipient_new?, call_active?}
    GET    /api/f/money/templates        device or admin  — notification templates + crypto-ATM operator names
    GET    /api/f/money/events           device or admin  — {week: {events, escalations}, events: [last 20, kinds/buckets/flags]}
    GET    /api/f/money/authorised       device or admin
    POST   /api/f/money/authorised       {name, role: poa|joint|caregiver_card, added_by?}
    DELETE /api/f/money/authorised/{id}
"""
from __future__ import annotations

import json
import logging
import time

from fastapi import Body, Depends, HTTPException

from . import payment_pause
from .common import call, device_or_admin, household_for

log = logging.getLogger("guardian.features.moneywatch")

SCHEMA = """
CREATE TABLE IF NOT EXISTS money_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, household TEXT NOT NULL, device TEXT NOT NULL, ts INTEGER NOT NULL,
    source TEXT NOT NULL, app TEXT, kind TEXT NOT NULL, amount_bucket TEXT, direction TEXT,
    score INTEGER NOT NULL DEFAULT 0, escalated INTEGER NOT NULL DEFAULT 0, flags TEXT);
CREATE TABLE IF NOT EXISTS authorised_people (
    id INTEGER PRIMARY KEY AUTOINCREMENT, household TEXT NOT NULL, name TEXT NOT NULL, role TEXT NOT NULL,
    added_by TEXT, ts INTEGER NOT NULL);
"""

SOURCES = {"bank", "p2p", "retailer", "atm"}
KINDS = {"transfer", "new_recipient", "purchase", "gift_card", "crypto_atm_nearby", "login"}
DIRECTIONS = {"out", "in"}
ROLES = {"poa": "power of attorney", "joint": "joint account holder", "caregiver_card": "caregiver with a card"}
BUCKETS = ("under_100", "100_999", "1000_4999", "5000_plus")

WARNING_WINDOW_S = 24 * 3600
GIFT_CARD_DAY_S = 24 * 3600
GIFT_CARD_ESCALATE_BUCKETS = {"100_999", "1000_4999", "5000_plus"}
ESCALATE_AT = 70
ARM_HOURS = 24
ATM_REASON = "A crypto ATM was close by while a phone call was going on"

ATM_OPERATORS = ["Bitcoin Depot", "Coinhub", "CoinFlip", "Athena Bitcoin", "Bitstop", "Coinme", "RockItCoin",
                 "Bitcoin ATM", "Crypto ATM", "BTC ATM"]

# Package -> what the phone should look for in that app's notifications. Regexes are Kotlin/Java compatible
# (no look-behind). `amount` captures the dollar figure (group 1); the phone turns it into a bucket before it
# is sent. `recipient_new` / `gift_card` / `login` are matched against the notification title + text.
_BANK_COMMON = {
    "amount": r"\$\s?([0-9][0-9,]*(?:\.[0-9]{2})?)",
    "recipient_new": [r"(?i)\bnew (recipient|payee|contact)\b", r"(?i)\bfirst (payment|transfer) to\b",
                      r"(?i)\badded .* as a (recipient|payee)\b", r"(?i)\brecipient (was )?added\b"],
    "transfer_out": [r"(?i)\b(you sent|sent|transfer(red)? (of|to)|payment (to|sent)|wire (sent|transfer)|zelle)\b"],
    "transfer_in": [r"(?i)\b(you received|received|deposit(ed)?|paid you)\b"],
    "login": [r"(?i)\b(new (sign|log)[- ]?in|signed in|logged in|new device|unrecognized device|security code)\b"],
}
_P2P_COMMON = {
    "amount": r"\$\s?([0-9][0-9,]*(?:\.[0-9]{2})?)",
    "recipient_new": [r"(?i)\bnew (recipient|contact|person)\b", r"(?i)\bfirst time\b", r"(?i)\byou haven'?t paid .* before\b"],
    "transfer_out": [r"(?i)\b(you (sent|paid)|payment (to|sent)|sent)\b"],
    "transfer_in": [r"(?i)\b(paid you|sent you|you received|received)\b"],
    "login": [r"(?i)\b(new (sign|log)[- ]?in|new device|verification code|login code)\b"],
}
_RETAIL_COMMON = {
    "amount": r"\$\s?([0-9][0-9,]*(?:\.[0-9]{2})?)",
    "gift_card": [r"(?i)\bgift ?card", r"(?i)\b(apple|google play|steam|visa|amazon|vanilla|target|walmart) (gift )?card\b",
                  r"(?i)\be-?gift\b", r"(?i)\bprepaid card\b"],
    "purchase": [r"(?i)\b(purchase|order|receipt|you paid|transaction)\b"],
}

TEMPLATES = {
    "com.fifththird.mobilebanking": {"name": "Fifth Third", "source": "bank", **_BANK_COMMON},
    "com.chase.sig.android": {"name": "Chase", "source": "bank", **_BANK_COMMON},
    "com.infonow.bofa": {"name": "Bank of America", "source": "bank", **_BANK_COMMON},
    "com.regions.mobbanking": {"name": "Regions", "source": "bank", **_BANK_COMMON},
    "com.redstone.mobile": {"name": "Redstone FCU", "source": "bank", **_BANK_COMMON},
    "com.wf.wellsfargomobile": {"name": "Wells Fargo", "source": "bank", **_BANK_COMMON},
    "com.konylabs.capitalone": {"name": "Capital One", "source": "bank", **_BANK_COMMON},
    "com.paypal.android.p2pmobile": {"name": "PayPal", "source": "p2p", **_P2P_COMMON},
    "com.venmo": {"name": "Venmo", "source": "p2p", **_P2P_COMMON},
    "com.squareup.cash": {"name": "Cash App", "source": "p2p", **_P2P_COMMON},
    "com.zellepay.zelle": {"name": "Zelle", "source": "p2p", **_P2P_COMMON},
    "com.walmart.android": {"name": "Walmart", "source": "retailer", **_RETAIL_COMMON},
    "com.target.ui": {"name": "Target", "source": "retailer", **_RETAIL_COMMON},
    "com.cvs.launchers.cvs": {"name": "CVS", "source": "retailer", **_RETAIL_COMMON},
    "com.usablenet.mobile.walgreen": {"name": "Walgreens", "source": "retailer", **_RETAIL_COMMON},
    "com.kroger.mobile": {"name": "Kroger", "source": "retailer", **_RETAIL_COMMON},
}
TEMPLATES_VERSION = "2026-10-16"
TEMPLATE_NOTES = ("Zelle usually shows inside the bank's own app, so the bank templates cover it. Apple Cash has no "
                  "Android app. Only the kind of event and a rough amount leave the phone — never names or numbers.")

_PLAIN_BUCKET = {"under_100": "under $100", "100_999": "between $100 and $999", "1000_4999": "between $1,000 and $4,999",
                 "5000_plus": "$5,000 or more"}


def bucket_of(amount) -> str | None:
    """A dollar amount (number or '$1,234.56') -> bucket; None when unknown."""
    if amount is None or amount == "":
        return None
    if isinstance(amount, str):
        if amount in BUCKETS:
            return amount
        amount = amount.replace("$", "").replace(",", "").strip()
    try:
        a = float(amount)
    except (TypeError, ValueError):
        return None
    if a < 100:
        return "under_100"
    if a < 1000:
        return "100_999"
    if a < 5000:
        return "1000_4999"
    return "5000_plus"


def _whose(store, device: str) -> str:
    r = store.q("SELECT label FROM device_meta WHERE device=?", (device,))
    label = (r[0]["label"] or "").strip() if r else ""
    return label or "a family member"


def _possessive(name: str) -> str:
    return name if name.endswith("'s") else f"{name}'s"


# ---------------- the warning context (why a transfer to someone new is alarming) ----------------
def recent_warnings(store, household: str, device: str, now: int | None = None) -> list[str]:
    """Plain-English list of scam warnings in the last 24 hours for this household / phone. Empty = none."""
    now = now or int(time.time())
    since = now - WARNING_WINDOW_S
    out: list[str] = []
    try:
        if store.q("SELECT 1 FROM computer_events WHERE household=? AND score>=70 AND ts>=? LIMIT 1", (household, since)):
            out.append("a remote-control session on a family computer")
    except Exception:  # noqa: BLE001 - the computers module may not be mounted
        pass
    if store.q("SELECT 1 FROM checks WHERE device=? AND feature='payment_pause' AND level='stop' AND ts>=? LIMIT 1", (device, since)):
        out.append("a payment check that said stop")
    if store.q("SELECT 1 FROM habit_counts WHERE device=? AND kind='call_flagged' AND hour_ts>=? LIMIT 1", (device, since - 3600)):
        out.append("a call from a number other people reported as a scam")
    try:
        if store.q("SELECT 1 FROM sim_events WHERE household=? AND alerted=1 AND ts>=? LIMIT 1", (household, since)):
            out.append("a SIM change on a family phone")
    except Exception:  # noqa: BLE001 - accounts module may not be mounted
        pass
    if payment_pause.armed_reason(store, household):
        out.append("the family payment pause being on")
    return list(dict.fromkeys(out))


def _gift_cards_today(store, device: str, now: int) -> int:
    r = store.q("SELECT COUNT(*) n FROM money_events WHERE device=? AND kind='gift_card' AND ts>=?", (device, now - GIFT_CARD_DAY_S))
    return int(r[0]["n"])


def score_event(kind: str, direction: str | None, bucket: str | None, recipient_new: bool, call_active: bool,
                warnings: list[str], gift_cards_today: int) -> tuple[int, list[str], bool]:
    """Fixed rules -> (score, reasons, arm_pause). gift_cards_today counts THIS event too."""
    reasons: list[str] = []
    score = 0
    arm = False
    outbound_new = (kind == "new_recipient" or (kind == "transfer" and recipient_new)) and direction != "in"
    if outbound_new:
        score = 35
        reasons.append("Money is going to someone new.")
        if warnings:
            score = 90
            reasons.append("It comes right after " + _join(warnings) + ".")
        if bucket in ("1000_4999", "5000_plus"):
            score += 10
    if kind == "gift_card":
        score = max(score, 30)
        reasons.append("A gift card was bought.")
        if bucket in GIFT_CARD_ESCALATE_BUCKETS:
            score = max(score, 80)
            reasons.append("It was " + _PLAIN_BUCKET.get(bucket, "a large amount") + " — scammers ask for big gift cards.")
        if gift_cards_today >= 2:
            score = max(score, 80)
            reasons.append(f"That is {gift_cards_today} gift cards in one day.")
    if kind == "crypto_atm_nearby":
        score = max(score, 40)
        reasons.append("A crypto ATM is close by.")
        if call_active:
            score = 95
            arm = True
            reasons.append("A phone call is going on at the same time — scammers talk people through these machines.")
    if kind == "transfer" and direction == "out" and not outbound_new and warnings:
        score = max(score, 40)
        reasons.append("Money went out soon after " + _join(warnings) + ".")
    if kind == "login" and warnings:
        score = max(score, 30)
        reasons.append("A sign-in to a money app soon after " + _join(warnings) + ".")
    return min(100, score), reasons, arm


def _join(items: list[str]) -> str:
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def plain_message(kind: str, who: str, score: int, bucket: str | None, warnings: list[str], gift_cards_today: int) -> str:
    whose = _possessive(who)
    amt = (" (" + _PLAIN_BUCKET[bucket] + ")") if bucket in _PLAIN_BUCKET else ""
    if kind in ("new_recipient", "transfer") and score >= ESCALATE_AT:
        return (f"Money is leaving to someone new right after a scam warning. {whose} account just sent money{amt} to a "
                f"new recipient, soon after {_join(warnings)}. Please call them now, before any more is sent.")
    if kind == "gift_card" and score >= ESCALATE_AT:
        many = f" That makes {gift_cards_today} today." if gift_cards_today >= 2 else ""
        return (f"{who} just bought a gift card{amt}.{many} Nobody legitimate asks to be paid in gift cards — "
                f"a quick call to ask what it is for would help.")
    if kind == "crypto_atm_nearby" and score >= ESCALATE_AT:
        return (f"{who} is next to a crypto ATM while on a phone call. Scammers talk people through feeding cash into "
                f"these machines. Please call them right now. Payments are paused for 24 hours.")
    return ""


def advice_for(kind: str, score: int) -> str:
    if score >= ESCALATE_AT:
        if kind == "crypto_atm_nearby":
            return ("Stop. If someone on the phone is telling you to put cash into this machine, it is a scam every time. "
                    "Hang up and call a family member.")
        if kind == "gift_card":
            return "If anyone asked you to buy this gift card and read them the numbers, stop — that is a scam. Call a family member first."
        return "Before sending any more money, hang up on anyone who is on the phone and call a family member."
    if score >= 40:
        return "Take a moment. If anyone asked you to do this, check with a family member first."
    return "Noted. Nothing to do."


def record_event(store, household: str, device: str, body: dict, now: int | None = None) -> dict:
    """Validate, bucket, score and store one event. Returns the scored event (no notify here)."""
    now = now or int(time.time())
    source = str(body.get("source", "")).strip().lower()
    kind = str(body.get("kind", "")).strip().lower()
    if source not in SOURCES:
        raise HTTPException(400, "source must be bank, p2p, retailer or atm")
    if kind not in KINDS:
        raise HTTPException(400, "Unknown event kind")
    direction = str(body["direction"]).strip().lower() if body.get("direction") else None
    if direction is not None and direction not in DIRECTIONS:
        raise HTTPException(400, "direction must be out or in")
    bucket = bucket_of(body.get("amount_bucket") if body.get("amount_bucket") else body.get("amount"))
    recipient_new = bool(body.get("recipient_new"))
    call_active = bool(body.get("call_active"))
    app = (str(body["app"]).strip()[:80] or None) if body.get("app") else None
    if kind == "new_recipient":
        recipient_new = True
        direction = direction or "out"
    warnings = recent_warnings(store, household, device, now) if kind != "crypto_atm_nearby" else []
    gifts = _gift_cards_today(store, device, now) + 1 if kind == "gift_card" else 0
    score, reasons, arm = score_event(kind, direction, bucket, recipient_new, call_active, warnings, gifts)
    escalate = score >= ESCALATE_AT
    flags = {"recipient_new": recipient_new, "call_active": call_active, "warnings": warnings}
    store.x("""INSERT INTO money_events(household,device,ts,source,app,kind,amount_bucket,direction,score,escalated,flags)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (household, device, now, source, app, kind, bucket, direction, score, int(escalate), json.dumps(flags)))
    who = _whose(store, device)
    return {"kind": kind, "source": source, "amount_bucket": bucket, "direction": direction, "score": score,
            "reasons": reasons, "escalate": escalate, "arm_pause": arm, "ts": now,
            "message": plain_message(kind, who, score, bucket, warnings, gifts), "advice": advice_for(kind, score),
            "warnings": warnings}


def list_events(store, household: str | None, days: int = 7, limit: int = 20) -> list[dict]:
    """The last `limit` events of the week: kinds, buckets and flags only."""
    since = int(time.time()) - days * 86400
    sql = "SELECT ts, source, kind, amount_bucket, direction, score, escalated, flags FROM money_events WHERE ts>=?"
    rows = store.q(sql + " AND household=? ORDER BY ts DESC, id DESC LIMIT ?", (since, household, limit)) if household else \
        store.q(sql + " ORDER BY ts DESC, id DESC LIMIT ?", (since, limit))
    out = []
    for r in rows:
        try:
            flags = json.loads(r["flags"] or "{}")
        except ValueError:
            flags = {}
        out.append({"ts": r["ts"], "source": r["source"], "kind": r["kind"], "amount_bucket": r["amount_bucket"],
                    "direction": r["direction"], "score": r["score"], "escalated": bool(r["escalated"]), "flags": flags})
    return out


def week_counts(store, household: str | None) -> dict:
    since = int(time.time()) - 7 * 86400
    sql = "SELECT COUNT(*) n, COALESCE(SUM(escalated),0) e FROM money_events WHERE ts>=?"
    r = (store.q(sql + " AND household=?", (since, household)) if household else store.q(sql, (since,)))[0]
    return {"events": int(r["n"]), "escalations": int(r["e"])}


# ---------------- #4 authorised people ----------------
def list_authorised(store, household: str) -> list[dict]:
    return [{"id": r["id"], "name": r["name"], "role": r["role"], "role_text": ROLES[r["role"]], "added_by": r["added_by"],
             "ts": r["ts"]} for r in store.q("SELECT * FROM authorised_people WHERE household=? ORDER BY ts", (household,))]


def add_authorised(store, household: str, name: str, role: str, added_by: str | None) -> dict:
    name = (name or "").strip()[:80]
    if not name:
        raise HTTPException(400, "Who is being added? A name is needed")
    if role not in ROLES:
        raise HTTPException(400, "role must be poa, joint or caregiver_card")
    rid = store.x("INSERT INTO authorised_people(household,name,role,added_by,ts) VALUES(?,?,?,?,?)",
                  (household, name, role, (added_by or "").strip()[:80] or None, int(time.time())))
    return {"id": rid, "name": name, "role": role, "role_text": ROLES[role], "added_by": (added_by or "").strip()[:80] or None}


def remove_authorised(store, household: str, rid: int) -> bool:
    before = store.q("SELECT 1 FROM authorised_people WHERE id=? AND household=?", (rid, household))
    store.x("DELETE FROM authorised_people WHERE id=? AND household=?", (rid, household))
    return bool(before)


def _verifiers(deps: dict, household: str, fallback: str) -> list[str]:
    fn = deps.get("roles_of")
    if fn:
        try:
            roles = fn(household) or {}
            v = [str(d) for d, role in roles.items() if role == "verifier"]
            if v:
                return v
        except Exception:  # noqa: BLE001
            log.exception("roles_of failed")
    return [fallback]


def summary(store, household: str) -> dict:
    since = int(time.time()) - 7 * 86400
    ev = store.q("SELECT COUNT(*) n, COALESCE(SUM(escalated),0) e FROM money_events WHERE household=? AND ts>=?", (household, since))[0]
    n = store.q("SELECT COUNT(*) n FROM authorised_people WHERE household=?", (household,))[0]["n"]
    return {"events_week": int(ev["n"]), "escalations_week": int(ev["e"]), "authorised": int(n),
            "payment_pause_armed_until": payment_pause.armed_until(store, household)}


def mount(r, deps: dict):
    store, notify = deps["store"], deps["notify"]
    device_auth, require_auth = deps["device_auth"], deps["require_auth"]
    store.ensure(SCHEMA)
    store.ensure(payment_pause.SCHEMA)
    either = device_or_admin(device_auth, require_auth)

    @r.post("/api/f/money/event")
    async def money_event(body: dict = Body(...), device: str = Depends(device_auth)):
        household = household_for(deps, device)
        store.touch_device(device)
        ev = record_event(store, household, device, body)
        if ev["arm_pause"]:
            payment_pause.arm(store, household, ARM_HOURS, reason=ATM_REASON)
        if ev["escalate"] and ev["message"]:
            await call(notify, device, "money", ev["message"], escalate=True)
        return {"score": ev["score"], "escalated": ev["escalate"], "reasons": ev["reasons"], "advice": ev["advice"],
                "amount_bucket": ev["amount_bucket"], "kind": ev["kind"],
                "payment_pause_armed_until": payment_pause.armed_until(store, household)}

    @r.get("/api/f/money/templates")
    async def templates(device: str | None = Depends(either)):
        return {"version": TEMPLATES_VERSION, "apps": TEMPLATES, "atm_operators": ATM_OPERATORS, "buckets": list(BUCKETS),
                "note": TEMPLATE_NOTES}

    @r.get("/api/f/money/events")
    async def events(device: str | None = Depends(either)):
        household = household_for(deps, device) if device else None
        return {"week": week_counts(store, household), "events": list_events(store, household), "days": 7}

    @r.get("/api/f/money/authorised")
    async def authorised(device: str | None = Depends(either)):
        return {"people": list_authorised(store, household_for(deps, device)), "roles": ROLES}

    from .people import caregiver_guard   # the people near the money are decided by the family, never a caregiver

    @r.post("/api/f/money/authorised")
    async def add(body: dict = Body(...), device: str = Depends(device_auth),
                  _cg=Depends(caregiver_guard(deps, "add_authorised"))):
        household = household_for(deps, device)
        person = add_authorised(store, household, str(body.get("name", "")), str(body.get("role", "")).strip().lower(),
                                str(body["added_by"]) if body.get("added_by") else None)
        whose = _possessive(_whose(store, device))
        msg = (f"A new person was given access to {whose} money: {person['name']} ({person['role_text']}). "
               f"If nobody in the family arranged this, please call and ask.")
        for v in _verifiers(deps, household, device):
            await call(notify, v, "money_access", msg, escalate=False)
        return {"ok": True, **person}

    @r.delete("/api/f/money/authorised/{rid}")
    async def remove(rid: int, device: str | None = Depends(either), _cg=Depends(caregiver_guard(deps, "remove_authorised"))):
        if not remove_authorised(store, household_for(deps, device), rid):
            raise HTTPException(404, "No one by that entry")
        return {"ok": True, "id": rid}

    return {"routes": ["/api/f/money/event", "/api/f/money/templates", "/api/f/money/events", "/api/f/money/authorised",
                       "/api/f/money/authorised/{id}"]}
