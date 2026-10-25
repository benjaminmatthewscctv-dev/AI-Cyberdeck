"""Purchases — the approval engine (Guardian 2, Part 4). Every purchase asks Guardian first, whoever makes it.

One function decides for every channel: the web checkout guard, assistants (agents / MCP), the card authorization
webhook and the app's "I'm about to buy":

    decision = await purchases.evaluate(store, deps, request)

The five levels (the highest one any check asks for wins, and every reason is kept):

    L0 auto     approved quietly, counted in the budget          known shop, inside budget and limits, low risk
    L1 notify   approved, and the member is told                 a new shop, a budget near its limit, any assistant buy
    L2 confirm  waits for the member's own tap                   over the confirm limit or a budget, assistant + new shop
    L3 family   waits for a verifier in the circle               over the family limit, gift cards / crypto / transfers,
                (a caregiver can't; the member can't approve      payment pause on, a scam warning in the last 24 hours,
                 their own family check)                         a website with warning signs, a child or teen over allowance
    L4 block    declined, with the reason and one next step      a known-bad website, a cart that changed, a blocked shop
                                                                 or category, an assistant outside what it may buy

Rules first, AI second. The rules decide alone, in milliseconds (the card channel never waits for anything else:
no website check, no AI). The advisor (deps["advisor_advise"]) may then take a closer look in the background and
RAISE the level with a reason; `apply_ai` enforces that it can never lower one. Raising an approved purchase takes
its approval back (the token stops working) and asks the right person.

Signals: the member's thresholds (by member type, editable), blocked categories, the allow / deny shop lists,
budget.check(), the shop's website reputation (deps["check_site"], known-bad -> L4, warning signs -> L3), shop
history (new = seen fewer than 2 times), category risk (gift_cards, crypto, money_transfer -> L3; a child's phone ->
always at least L2), the household payment pause (-> L3; gift cards / crypto -> L4), money-watch warnings of the last
24 hours incl. remote-control sessions on a family computer (-> L3), an unusual hour or the policy's quiet hours
(+1 level, at most L3), the assistant's limits (deps["agent_limits"](agent_id)) and the advisor's cached risk
posture (deps["advisor_posture"](member) — elevated -> at least L2).

Cart binding (`cart_hash`) and the single-use approval token (`verify`) are documented on those functions.
Pending L2/L3 requests expire (30 minutes for a card / in-store, 24 hours for web / app / agent) and are declined;
the worker returned by mount() does that once a minute, and every read expires overdue requests on the spot.
The same cart asked again answers with the open request (pending / approved and unused), or with the same "no" when it
was declined in the last 10 minutes — no new row, nobody pinged twice.

What is kept (13 months): merchant name, domain, category code, amount, currency, member, actor, channel, the level
and reasons, item name / qty / price, the cart hash. Never card numbers. A request's free-text note lives only while
it is pending. Approval tokens: only a sha256 of each, purged after a day.

Routes (bearer device token unless noted; "agent" = an assistant's gag_ token when deps["agent_of_token"] is wired):
    POST /api/f/purchases/request          device or agent      Request -> Decision
    POST /api/f/purchases/verify           device, agent, admin {approval_token, cart_hash?, amount, merchant, consume?}
                                                                -> {valid, reason, request_id}
    GET  /api/f/purchases/pending          device or admin      {pending: [...]} the requests this caller may decide
    POST /api/f/purchases/{id}/decide      device or admin      {decision: approve|decline, note?} -> Decision
    POST /api/f/purchases/{id}/ask_family  device (the member)  an L4 -> a linked L3 for the same cart (409 for hard evidence)
    GET  /api/f/purchases/{id}             device, agent, admin one request (its Decision + details)
    GET  /api/f/purchases?member=&days=30&limit=100             {purchases: [...]} history
    GET  /api/f/purchases/policy?member=   device or admin      the member's policy
    POST /api/f/purchases/policy?member=   device or admin      {auto_under, confirm_over, family_over, blocked_categories,
                                                                 allow_merchants, deny_merchants, quiet_hours: [start,end]|null}
    GET  /api/f/purchases/levels?member=&amount=                the five levels in plain words (+ a threshold preview)

Notifications (deps["notify"](device, category, text, escalate)): L1 -> member "purchase"; L2 -> member
"purchase_confirm" (escalate False); L3 -> every verifier "purchase_family" (escalate True, through the court);
L4 -> member + verifiers "purchase_blocked"; outcomes -> member "purchase_decided"; expiry -> "purchase_expired";
a loosened policy -> verifiers "purchase_policy". Simulated (cards "Try a tap") and canary requests notify nobody.

Optional deps (each tolerated missing): check_site, roles_of, habits, agent_limits(agent_id) -> limits | None,
agent_of_token(token) -> {id, name?, member?} | None, advisor_posture(member) -> {risk, why},
advisor_advise(decision, request) -> {level?, explanation?, best_option?, why?}, advisor_categorize (see budget.py).
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import time
import weakref
from typing import Any

from fastapi import Body, Depends, Header, HTTPException, Request

from . import budget, payment_pause
from .budget import CATEGORIES, HOUSEHOLD, RISKY, category_text, merchant_key, money, ws
from .common import _DENIED, call, household_for, soft

log = logging.getLogger("guardian.features.purchases")

SCHEMA = """
CREATE TABLE IF NOT EXISTS purchase_requests (
    id TEXT PRIMARY KEY, household TEXT NOT NULL, member TEXT NOT NULL,
    actor_kind TEXT NOT NULL, actor_id TEXT, actor_name TEXT,
    merchant_name TEXT, merchant_domain TEXT, merchant_key TEXT NOT NULL, mcc TEXT, country TEXT,
    category TEXT NOT NULL, amount REAL NOT NULL, currency TEXT NOT NULL, items_json TEXT,
    channel TEXT NOT NULL, cart_hash TEXT, note TEXT,
    level TEXT NOT NULL, decision TEXT NOT NULL, reasons_json TEXT, advice TEXT, budget_json TEXT, ai_json TEXT,
    tolerance_pct REAL NOT NULL DEFAULT 0, created INTEGER NOT NULL, expires_at INTEGER, token_expires INTEGER,
    decided_ts INTEGER, decided_by TEXT, decide_note TEXT, used_ts INTEGER,
    synthetic INTEGER NOT NULL DEFAULT 0, canary INTEGER NOT NULL DEFAULT 0, rules_ms REAL,
    sources_json TEXT, parent_id TEXT);
CREATE INDEX IF NOT EXISTS purchase_requests_member ON purchase_requests(member, created);
CREATE INDEX IF NOT EXISTS purchase_requests_merchant ON purchase_requests(member, merchant_key, decision);
CREATE INDEX IF NOT EXISTS purchase_requests_open ON purchase_requests(decision, expires_at);
CREATE INDEX IF NOT EXISTS purchase_requests_household ON purchase_requests(household, created);
CREATE INDEX IF NOT EXISTS purchase_requests_actor ON purchase_requests(actor_id, created);
CREATE TABLE IF NOT EXISTS purchase_tokens (
    token_hash TEXT PRIMARY KEY, request_id TEXT NOT NULL, used_ts INTEGER, created INTEGER NOT NULL, expires_at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS purchase_tokens_request ON purchase_tokens(request_id);
CREATE TABLE IF NOT EXISTS purchase_policies (
    member TEXT PRIMARY KEY, json TEXT NOT NULL, updated INTEGER NOT NULL, updated_by TEXT);
CREATE TABLE IF NOT EXISTS merchant_lists (
    member TEXT NOT NULL, domain TEXT NOT NULL, list TEXT NOT NULL, ts INTEGER NOT NULL, PRIMARY KEY (member, domain));
CREATE TABLE IF NOT EXISTS purchase_keys (
    id TEXT PRIMARY KEY, secret TEXT NOT NULL, created INTEGER NOT NULL);
"""

LEVELS = ("auto", "notify", "confirm", "family", "block")
L_AUTO, L_NOTIFY, L_CONFIRM, L_FAMILY, L_BLOCK = range(5)
DECISION_OF = {"auto": "approved", "notify": "approved", "confirm": "pending", "family": "pending", "block": "declined"}
CHANNELS = ("web", "in_store", "app", "agent", "card")
ACTOR_KINDS = ("human", "agent", "card")
TOKEN_PREFIX = "ga_"
TOKEN_TTL_S = 15 * 60
PENDING_TTL_S = {"card": 30 * 60, "in_store": 30 * 60, "web": 24 * 3600, "app": 24 * 3600, "agent": 24 * 3600}
RESTAURANT_MCC = ("5812", "5813", "5814")
TIP_TOLERANCE_PCT = 20.0
KEEP_REQUESTS_S = 395 * 86400               # 13 months
KEEP_TOKENS_S = 86400                       # 1 day
DECLINED_REPEAT_S = 10 * 60                 # the same declined cart asked again within 10 minutes: same answer
HARD_BLOCK_SOURCES = ("site", "cart")       # hard evidence: a known-bad website, a cart changed after checking
ASKED_FAMILY = "Asked the family to look at a purchase Guardian stopped."
SEEN_FOR_KNOWN = 2                          # a shop is "known" after 2 approved purchases
MAX_AMOUNT = 10_000_000
MAX_ITEMS = 200
SITE_BUDGET_S = 4.0
AI_BUDGET_S = 6.0
COMPUTER_ALARM = 70
WATCH_REASON_SKIP = "the family payment pause being on"     # reported on its own line already

# auto_under / confirm_over / family_over (USD) by member type (the contract's defaults; editable per member)
DEFAULT_THRESHOLDS = {"elder": (25, 100, 500), "adult": (100, 500, 2500), "teen": (20, 50, 150), "child": (0, 10, 25),
                      "caregiver": (25, 75, 250)}
DEFAULT_BLOCKED = {"child": ["crypto", "money_transfer"], "teen": ["crypto"]}

LEVEL_INFO = [
    {"level": 0, "id": "auto", "badge": "L0", "name": "Approved quietly", "decision": "approved", "color": "green",
     "what": "Guardian approves it without bothering you and counts it in your budget.",
     "example": "Your usual grocery shop, inside your budget."},
    {"level": 1, "id": "notify", "badge": "L1", "name": "Approved, and you're told", "decision": "approved", "color": "teal",
     "what": "Guardian approves it and sends you a short note, so nothing surprises you.",
     "example": "A shop you haven't used before, or a budget getting close to its limit."},
    {"level": 2, "id": "confirm", "badge": "L2", "name": "Waits for your OK", "decision": "pending", "color": "amber",
     "what": "Guardian waits until you tap Approve on your own phone.",
     "example": "A bigger purchase, going over a budget, or an assistant buying from a new shop."},
    {"level": 3, "id": "family", "badge": "L3", "name": "Waits for your family", "decision": "pending", "color": "orange",
     "what": "Guardian waits until someone in your family circle says yes. You can't approve your own family check, "
             "and a caregiver can't either.",
     "example": "A very large amount, gift cards, crypto or a money transfer, or a purchase soon after a scam warning."},
    {"level": 4, "id": "block", "badge": "L4", "name": "Stopped", "decision": "declined", "color": "red",
     "what": "Guardian declines it, tells you why, and tells you the one thing to do next.",
     "example": "A website known for scams, a cart that changed after it was approved, or a kind of purchase "
                "switched off for this phone."},
]
LEVELS_RULE = ("Guardian looks at everything it knows and uses the most careful level any check asks for. "
               "The AI helper can make a level more careful, but never less careful.")

_ENSURED: "weakref.WeakSet" = weakref.WeakSet()
_ai_tasks: set = set()
_mounted: dict[str, Any] = {}


# ====================================================================== storage helpers
def _ensure(store) -> None:
    if store in _ENSURED:
        return
    store.ensure(SCHEMA)
    budget.ensure(store)
    store.ensure(payment_pause.SCHEMA)
    _ENSURED.add(store)


def _q(store, sql: str, args: tuple = ()) -> list:
    try:
        return store.q(sql, args)
    except sqlite3.OperationalError:
        return []


def _row(store, rid: str):
    r = store.q("SELECT * FROM purchase_requests WHERE id=?", (str(rid)[:80],))
    return r[0] if r else None


def _label(store, device: str | None) -> str:
    if not device:
        return "A family member"
    r = _q(store, "SELECT label FROM member_profiles WHERE device=?", (device,))
    if r and r[0]["label"]:
        return r[0]["label"]
    r = store.q("SELECT label FROM device_meta WHERE device=?", (device,))
    return (r[0]["label"] if r and r[0]["label"] else None) or "A family member"


def _role(deps: dict, device: str | None, household: str) -> str:
    return budget._role(deps, device, household)


def _verifiers(deps: dict, household: str, exclude: str | None = None) -> list[str]:
    fn = (deps or {}).get("roles_of")
    if not fn:
        return []
    try:
        roles = fn(household) or {}
    except Exception:  # noqa: BLE001
        log.exception("roles_of failed")
        return []
    return [str(d) for d, role in roles.items() if role == "verifier" and str(d) != exclude]


# ====================================================================== cart hash + money strings
def amount_str(value) -> str:
    """An amount as the cart hash writes it: cents = floor(x * 100 + 0.5 + 1e-9), then (cents / 100) with exactly two
    decimals. JS: (Math.floor(x * 100 + 0.5 + 1e-9) / 100).toFixed(2). Strings have '$', ',' and spaces removed first."""
    x = _num(value)
    if x is None:
        raise ValueError("An amount is not a number")
    c = math.floor(x * 100 + 0.5 + 1e-9)
    return f"{c / 100:.2f}"


def _num(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = re.sub(r"[$,\s]", "", value)
        if not value:
            return None
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _qty(value) -> int:
    x = _num(value)
    return 1 if x is None else int(math.floor(x + 0.5))


def canonical_cart(merchant, items, total, currency) -> bytes:
    """The exact bytes the cart hash is taken over (see cart_hash)."""
    its = []
    for it in items or []:
        it = it if isinstance(it, dict) else {"name": it}
        its.append({"name": ws(it.get("name")), "price": amount_str(it.get("price", 0) if it.get("price") is not None else 0),
                    "qty": _qty(it.get("qty"))})
    its.sort(key=lambda i: (i["name"], i["price"], i["qty"]))
    cur = ws(currency or "USD").upper() or "USD"
    obj = {"currency": cur, "items": its, "merchant": merchant_key(merchant), "total": amount_str(total)}
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def cart_hash(merchant, items, total, currency) -> str:
    """sha256 hex of the canonical cart JSON. The exact bytes (UTF-8, no spaces, keys sorted, non-ASCII kept as is):

        {"currency":"USD","items":[{"name":"Bread","price":"2.50","qty":1},{"name":"Milk","price":"3.49","qty":2}],"merchant":"kroger.com","total":"9.48"}

    for merchant {"name": "Kroger", "domain": "www.Kroger.com"}, items [{"name": "Milk", "qty": 2, "price": 3.49},
    {"name": "Bread", "qty": 1, "price": 2.5}], total 9.48, currency "usd".
      * merchant  = the domain if one is given, else the name; white space runs -> one space and trimmed (`budget.ws`:
                    the characters [ \\t\\n\\r\\f\\v\\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff]),
                    lower-cased (JS toLowerCase), one leading "www." removed.
      * currency  = ws(currency or "USD").toUpperCase().
      * total, price = amount_str(): floor(x * 100 + 0.5 + 1e-9) / 100 with exactly 2 decimals, as a JSON string
                    ("$1,234.50" strings: drop '$', ',' and white space first). A missing price is 0.
      * qty       = a JSON integer: floor(qty + 0.5); missing or not a number -> 1.
      * name      = ws(name); missing -> "".
      * items     = sorted by name, then price string, then qty (plain code-unit string order; no locale compare).
      * keys in each object in sorted order: {"currency","items","merchant","total"} and {"name","price","qty"};
        separators "," and ":" with no spaces; JSON escaping as JSON.stringify / json.dumps(ensure_ascii=False).
    No items -> "items":[]. The hex digest is lower-case."""
    return hashlib.sha256(canonical_cart(merchant, items, total, currency)).hexdigest()


# ====================================================================== the server key + approval tokens
def _server_key(store) -> bytes:
    env = os.environ.get("PURCHASE_TOKEN_KEY", "").strip()
    if env:
        return env.encode()
    r = store.q("SELECT secret FROM purchase_keys WHERE id='token'")
    if r:
        return bytes.fromhex(r[0]["secret"])
    store.x("INSERT OR IGNORE INTO purchase_keys(id,secret,created) VALUES('token',?,?)", (secrets.token_hex(32), int(time.time())))
    return bytes.fromhex(store.q("SELECT secret FROM purchase_keys WHERE id='token'")[0]["secret"])


def _sign(store, rid: str, cart: str | None, amount: float, mkey: str, expires_at: int) -> str:
    """ga_ + base64url(HMAC-SHA256(server key, "request_id|cart_hash|amount|merchant|expires_at")) + "." + request_id
    (base64url without '=' padding; amount via amount_str; merchant = the merchant key; expires_at = epoch seconds)."""
    msg = f"{rid}|{cart or ''}|{amount_str(amount)}|{mkey}|{int(expires_at)}".encode("utf-8")
    mac = hmac.new(_server_key(store), msg, hashlib.sha256).digest()
    return TOKEN_PREFIX + base64.urlsafe_b64encode(mac).rstrip(b"=").decode() + "." + rid


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _issue_token(store, row, now: int) -> tuple[str, int]:
    exp = now + TOKEN_TTL_S
    token = _sign(store, row["id"], row["cart_hash"], row["amount"], row["merchant_key"], exp)
    store.x("DELETE FROM purchase_tokens WHERE request_id=?", (row["id"],))
    store.x("INSERT INTO purchase_tokens(token_hash,request_id,used_ts,created,expires_at) VALUES(?,?,NULL,?,?)",
            (_token_hash(token), row["id"], now, exp))
    store.x("UPDATE purchase_requests SET token_expires=?, expires_at=? WHERE id=?", (exp, exp, row["id"]))
    return token, exp


def _live_token(store, row, now: int | None = None) -> str | None:
    """The approval token of an approved, unused, unexpired request (it is re-derivable, so it can be shown again)."""
    now = int(now or time.time())
    if row is None or row["decision"] != "approved" or row["used_ts"] or not row["token_expires"] or row["token_expires"] < now:
        return None
    token = _sign(store, row["id"], row["cart_hash"], row["amount"], row["merchant_key"], row["token_expires"])
    t = store.q("SELECT used_ts FROM purchase_tokens WHERE token_hash=?", (_token_hash(token),))
    return token if t and not t[0]["used_ts"] else None


def _claim(store, th: str, now: int) -> bool:
    """Mark a token used exactly once, atomically."""
    lock, db = getattr(store, "_lock", None), getattr(store, "_db", None)
    if lock is not None and db is not None:
        with lock:
            cur = db.execute("UPDATE purchase_tokens SET used_ts=? WHERE token_hash=? AND used_ts IS NULL", (now, th))
            db.commit()
            return cur.rowcount == 1
    store.x("UPDATE purchase_tokens SET used_ts=? WHERE token_hash=? AND used_ts IS NULL", (now, th))
    r = store.q("SELECT used_ts FROM purchase_tokens WHERE token_hash=?", (th,))
    return bool(r) and r[0]["used_ts"] == now


def _merchant_matches(given, row) -> bool:
    if given is None or given == "" or given == {}:
        return False
    g = given if isinstance(given, dict) else {"name": str(given)}
    keys = {merchant_key({"domain": g.get("domain")}) if g.get("domain") else "", merchant_key({"name": g.get("name")}),
            merchant_key(g)} - {""}
    mine = {row["merchant_key"], merchant_key({"name": row["merchant_name"]}) if row["merchant_name"] else "",
            merchant_key({"domain": row["merchant_domain"]}) if row["merchant_domain"] else ""} - {""}
    if keys & mine:
        return True
    a = {re.sub(r"[^a-z0-9]", "", k) for k in keys} - {""}
    b = {re.sub(r"[^a-z0-9]", "", k) for k in mine} - {""}
    if a & b:
        return True
    # a card terminal writes "KROGER #1234" for the shop approved as "Kroger": a prefix of 4+ letters matches
    return any(len(min(x, y, key=len)) >= 4 and (x.startswith(y) or y.startswith(x)) for x in a for y in b)


def _tolerance(channel: str, mcc: str | None) -> float:
    return TIP_TOLERANCE_PCT if channel == "in_store" or (mcc or "") in RESTAURANT_MCC else 0.0


def verify(store, deps, token, cart_hash, amount, merchant, consume=False) -> dict:
    """Is this approval token good for this purchase? -> {valid, reason, request_id}.
    Bound to: the request (still approved — an AI raise or an expiry takes it back), the server key (HMAC), the cart
    hash (when the caller gives one and the request had one), the amount (± tolerance_pct: 0 for web / agent / app /
    card, 20 % for in-store and restaurant MCCs 5812/5813/5814 — a merchant dict with such an mcc gets 20 % too, for
    tips), the merchant, and the 15-minute expiry. Single use: consume=True marks it used, and a used token is refused."""
    _ensure(store)
    now = int(time.time())
    t = str(token or "").strip()

    def no(reason: str, rid: str | None = None) -> dict:
        return {"valid": False, "reason": reason, "request_id": rid}

    if not t.startswith(TOKEN_PREFIX) or "." not in t:
        return no("This isn't a Guardian approval.")
    rid = t.rsplit(".", 1)[1]
    row = _row(store, rid) if rid else None
    if row is None:
        return no("Guardian has no record of this approval.")
    if row["decision"] != "approved" or not row["token_expires"]:
        return no("This purchase isn't approved right now. It was declined, or it is waiting for an answer.", rid)
    expected = _sign(store, rid, row["cart_hash"], row["amount"], row["merchant_key"], row["token_expires"])
    if not hmac.compare_digest(expected, t):
        return no("This approval doesn't match Guardian's records.", rid)
    th = _token_hash(t)
    trow = store.q("SELECT used_ts FROM purchase_tokens WHERE token_hash=?", (th,))
    if not trow:
        return no("This approval was replaced or removed. Please ask again.", rid)
    if trow[0]["used_ts"]:
        return no("This approval was already used. Each approval works once.", rid)
    if now > int(row["token_expires"]):
        return no("This approval has run out of time. Please ask Guardian again.", rid)
    if not _merchant_matches(merchant, row):
        return no("This approval was for a different shop.", rid)
    if cart_hash and row["cart_hash"] and str(cart_hash).strip().lower() != row["cart_hash"]:
        return no("The cart changed after it was approved. Please ask Guardian again.", rid)
    a = _num(amount)
    if a is None:
        return no("The amount is missing.", rid)
    tol = float(row["tolerance_pct"] or 0)
    if isinstance(merchant, dict) and str(merchant.get("mcc") or "").strip().zfill(4) in RESTAURANT_MCC:
        tol = max(tol, TIP_TOLERANCE_PCT)
    if abs(a - float(row["amount"])) > float(row["amount"]) * tol / 100.0 + 0.005:
        return no("The amount is different from what was approved.", rid)
    if consume:
        if not _claim(store, th, now):
            return no("This approval was already used. Each approval works once.", rid)
        store.x("UPDATE purchase_requests SET used_ts=? WHERE id=?", (now, rid))
        return {"valid": True, "reason": "Approved by Guardian. This approval has now been used.", "request_id": rid}
    return {"valid": True, "reason": "Approved by Guardian.", "request_id": rid}


def find_live_approval(store, deps, member: str, merchant, amount, mcc: str | None = None) -> dict | None:
    """For the card channel: a live (approved, unused, unexpired) approval of this member whose merchant and amount
    match (amount within the request's tolerance, or 20 % for a restaurant mcc), e.g. one made with "I'm about to
    buy". Nothing is used up here: the caller then calls verify(..., consume=True) with the returned token.
    -> the Decision (with approval_token and cart_hash) or None."""
    _ensure(store)
    now = int(time.time())
    m = merchant if isinstance(merchant, dict) else {"name": str(merchant or "")}
    if mcc and not m.get("mcc"):
        m = {**m, "mcc": mcc}
    rows = store.q("SELECT * FROM purchase_requests WHERE member=? AND decision='approved' AND used_ts IS NULL "
                   "AND canary=0 AND token_expires>=? ORDER BY created DESC LIMIT 20", (member, now))
    for row in rows:
        token = _live_token(store, row, now)
        if token and verify(store, deps, token, None, amount, m, consume=False)["valid"]:
            return decision_of(row, token)
    return None


def match_approval(store, deps, member: str, merchant, amount, consume: bool = True) -> dict | None:
    """find_live_approval + verify in one step. -> {valid, reason, request_id, approval_token} or None."""
    hit = find_live_approval(store, deps, member=member, merchant=merchant, amount=amount)
    if not hit:
        return None
    res = verify(store, deps, hit["approval_token"], None, amount, merchant, consume=consume)
    return {**res, "approval_token": hit["approval_token"]} if res["valid"] else None


def get_request(store, request_id: str) -> dict | None:
    """One request as its Decision (+ details). `approval_token` is included while the request is approved and the
    token is unused and unexpired, also after an L2/L3 request was approved later (the token is re-derived from the
    stored request with the server key; only its hash is stored). None when there is no such request."""
    _ensure(store)
    row = _row(store, request_id)
    if row is None:
        return None
    out = decision_of(row, _live_token(store, row))
    out.update({"member_label": _label(store, row["member"]), "items": _loads(row["items_json"], []),
                "level_name": LEVEL_INFO[LEVELS.index(row["level"])]["name"], "decide_note": row["decide_note"]})
    return out


# ====================================================================== policy
def default_policy(mtype: str) -> dict:
    if mtype == "guest":
        return {"auto_under": None, "confirm_over": None, "family_over": None, "blocked_categories": [],
                "allow_merchants": [], "deny_merchants": [], "quiet_hours": None}
    a, c, f = DEFAULT_THRESHOLDS.get(mtype, DEFAULT_THRESHOLDS[budget.DEFAULT_MEMBER_TYPE])
    return {"auto_under": float(a), "confirm_over": float(c), "family_over": float(f),
            "blocked_categories": list(DEFAULT_BLOCKED.get(mtype, [])), "allow_merchants": [], "deny_merchants": [],
            "quiet_hours": None}


def _lists(store, member: str) -> tuple[list[str], list[str]]:
    rows = store.q("SELECT domain, list FROM merchant_lists WHERE member=? ORDER BY domain", (member,))
    return [r["domain"] for r in rows if r["list"] == "allow"], [r["domain"] for r in rows if r["list"] == "deny"]


def get_policy(store, member: str, mtype: str | None = None, deps: dict | None = None) -> dict:
    """The member's policy: their own saved values over the defaults for their member type."""
    _ensure(store)
    mtype = mtype or budget.member_type(store, member, deps)
    pol = default_policy(mtype)
    r = store.q("SELECT json, updated FROM purchase_policies WHERE member=?", (member,))
    custom = False
    if r and mtype != "guest":
        try:
            saved = json.loads(r[0]["json"])
        except ValueError:
            saved = {}
        for k in ("auto_under", "confirm_over", "family_over", "blocked_categories", "quiet_hours"):
            if k in saved:
                pol[k] = saved[k]
                custom = True
    allow, deny = _lists(store, member)
    pol["allow_merchants"], pol["deny_merchants"] = allow, deny
    return {**pol, "member": member, "member_type": mtype, "custom": custom or bool(allow or deny),
            "defaults": default_policy(mtype)}


def _clean_policy(body: dict, current: dict) -> dict:
    out = {k: current.get(k) for k in ("auto_under", "confirm_over", "family_over", "blocked_categories", "quiet_hours")}
    for k in ("auto_under", "confirm_over", "family_over"):
        if k in body:
            v = _num(body[k])
            if v is None or v < 0 or v > MAX_AMOUNT:
                raise HTTPException(400, "Each limit should be an amount of money of $0 or more")
            out[k] = round(v, 2)
    if not (out["auto_under"] <= out["confirm_over"] <= out["family_over"]):
        raise HTTPException(400, "The limits should go up in order: quiet approvals, then your OK, then the family's OK")
    if "blocked_categories" in body:
        cats = body["blocked_categories"] or []
        if not isinstance(cats, list) or any(str(c).strip().lower() not in CATEGORIES for c in cats):
            raise HTTPException(400, "Blocked categories should come from: " + ", ".join(CATEGORIES))
        out["blocked_categories"] = sorted({str(c).strip().lower() for c in cats})
    if "quiet_hours" in body:
        qh = body["quiet_hours"]
        if qh in (None, [], ""):
            out["quiet_hours"] = None
        else:
            try:
                s, e = int(qh[0]), int(qh[1])
            except (TypeError, ValueError, IndexError, KeyError):
                raise HTTPException(400, "Quiet hours are two hours of the day, like [22, 7]") from None
            if not (0 <= s <= 23 and 0 <= e <= 23) or s == e:
                raise HTTPException(400, "Quiet hours are two different hours between 0 and 23, like [22, 7]")
            out["quiet_hours"] = [s, e]
    return out


def _merchant_list_arg(v) -> list[str] | None:
    if v is None:
        return None
    if not isinstance(v, list):
        raise HTTPException(400, "Shop lists should be lists of web addresses or shop names")
    keys = []
    for x in v[:200]:
        k = merchant_key({"domain": x} if "." in str(x) and " " not in ws(x) else {"name": x})
        if "://" in k:
            k = k.split("://", 1)[1].split("/", 1)[0]
            k = k[4:] if k.startswith("www.") else k
        if k and k not in keys:
            keys.append(k[:120])
    return keys


def loosened(old: dict, new: dict) -> list[str]:
    """Plain-English list of every way `new` is less careful than `old` (empty = same or stricter)."""
    out = []
    names = {"auto_under": "the limit for quiet approvals", "confirm_over": "the limit before they're asked to confirm",
             "family_over": "the limit before the family is asked"}
    for k, label in names.items():
        o, n = old.get(k), new.get(k)
        if o is not None and n is not None and float(n) > float(o):
            out.append(f"{label} went from {money(o)} to {money(n)}")
    for c in sorted(set(old.get("blocked_categories") or []) - set(new.get("blocked_categories") or [])):
        out.append(f"{category_text(c)} are no longer blocked" if c.endswith("s") else f"{category_text(c)} is no longer blocked")
    for m in sorted(set(new.get("allow_merchants") or []) - set(old.get("allow_merchants") or [])):
        out.append(f"{m} was added to the trusted shops")
    for m in sorted(set(old.get("deny_merchants") or []) - set(new.get("deny_merchants") or [])):
        out.append(f"{m} was taken off the blocked shops")
    if old.get("quiet_hours") and not new.get("quiet_hours"):
        out.append("quiet hours were switched off")
    return out


def set_policy(store, member: str, body: dict, by: str | None, mtype: str | None = None, deps: dict | None = None) -> tuple[dict, list[str]]:
    """Save the member's policy. -> (the new policy, the ways it was loosened)."""
    _ensure(store)
    cur = get_policy(store, member, mtype, deps)
    if cur["member_type"] == "guest":
        raise HTTPException(400, "A visitor's device has no purchase policy")
    vals = _clean_policy(body or {}, cur)
    allow = _merchant_list_arg((body or {}).get("allow_merchants"))
    deny = _merchant_list_arg((body or {}).get("deny_merchants"))
    new_allow = cur["allow_merchants"] if allow is None else allow
    new_deny = cur["deny_merchants"] if deny is None else deny
    new_allow = [m for m in new_allow if m not in new_deny]         # a shop on both lists stays blocked
    proposed = {**vals, "allow_merchants": new_allow, "deny_merchants": new_deny}
    lo = loosened(cur, proposed)
    now = int(time.time())
    store.x("INSERT OR REPLACE INTO purchase_policies(member,json,updated,updated_by) VALUES(?,?,?,?)",
            (member, json.dumps(vals), now, by))
    if allow is not None or deny is not None:
        store.x("DELETE FROM merchant_lists WHERE member=?", (member,))
        for m in new_allow:
            store.x("INSERT OR REPLACE INTO merchant_lists(member,domain,list,ts) VALUES(?,?,?,?)", (member, m, "allow", now))
        for m in new_deny:
            store.x("INSERT OR REPLACE INTO merchant_lists(member,domain,list,ts) VALUES(?,?,?,?)", (member, m, "deny", now))
    return get_policy(store, member, cur["member_type"], deps), lo


def threshold_level(policy: dict, amount: float, known: bool = True) -> tuple[int, str]:
    """The level the member's three limits alone give (no other signal), with the plain reason."""
    a, c, f = policy.get("auto_under"), policy.get("confirm_over"), policy.get("family_over")
    if a is None or c is None or f is None:
        return L_BLOCK, "Purchases can't be approved from a visitor's device."
    if amount > f:
        return L_FAMILY, f"This is more than {money(f)}, so someone in the family is asked first."
    if amount > c:
        return L_CONFIRM, f"This is more than {money(c)}, so Guardian asks you to confirm it."
    if amount >= a or a <= 0:
        return L_NOTIFY, f"Purchases of {money(a)} or more get a short note." if a > 0 else "Every purchase on this phone gets a short note."
    if not known:
        return L_NOTIFY, "This is a shop you haven't used much yet."
    return L_AUTO, "A shop you know, inside your limits."


# ====================================================================== the request
def _domain(raw) -> str | None:
    d = ws(raw).lower()
    if not d:
        return None
    if "://" in d:
        d = d.split("://", 1)[1]
    d = d.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].split("@")[-1].split(":", 1)[0].strip(".")
    d = d[4:] if d.startswith("www.") else d
    return d[:253] or None


def normalize_request(req: dict, default_member: str | None = None) -> dict:
    """Validate a Request (see the contract) -> a clean dict. Raises ValueError with a plain message."""
    if not isinstance(req, dict):
        raise ValueError("The purchase details are missing")
    actor = req.get("actor") or {}
    if isinstance(actor, str):
        actor = {"kind": actor}
    kind = str(actor.get("kind") or "human").strip().lower()
    if kind not in ACTOR_KINDS:
        raise ValueError("actor.kind should be human, agent or card")
    actor = {"kind": kind, "id": ws(actor.get("id"))[:80] or None, "name": ws(actor.get("name"))[:80] or None}
    member = ws(req.get("member") or default_member)[:120]
    if not member:
        raise ValueError("Which family member is this purchase for?")
    m = req.get("merchant")
    if isinstance(m, str):
        m = {"domain": m} if "." in m and " " not in ws(m) else {"name": m}
    if not isinstance(m, dict):
        raise ValueError("Which shop is this? A shop name or web address is needed")
    name, domain = ws(m.get("name"))[:120] or None, _domain(m.get("domain") or m.get("url"))
    if not name and not domain:
        raise ValueError("Which shop is this? A shop name or web address is needed")
    mcc_raw = ws(m.get("mcc"))
    mcc = mcc_raw.zfill(4) if mcc_raw.isdigit() and len(mcc_raw) <= 4 else None
    country = ws(m.get("country")).upper()[:3] or None
    amount = _num(req.get("amount", req.get("total")))
    if amount is None or amount <= 0 or amount > MAX_AMOUNT:
        raise ValueError("The amount should be more than $0")
    currency = ws(req.get("currency") or "USD").upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("The currency should be a three-letter code, like USD")
    channel = ws(req.get("channel") or {"agent": "agent", "card": "card"}.get(kind, "web")).lower()
    if channel not in CHANNELS:
        raise ValueError("channel should be web, in_store, app, agent or card")
    raw_items = req.get("items") or []
    if not isinstance(raw_items, list) or len(raw_items) > MAX_ITEMS:
        raise ValueError(f"items should be a list of up to {MAX_ITEMS} things")
    items = []
    for it in raw_items:
        if not isinstance(it, dict):
            raise ValueError("Each item should have a name, a quantity and a price")
        price = it.get("price", 0)
        if price is not None and _num(price) is None:
            raise ValueError("An item's price is not a number")
        cat = ws(it.get("category")).lower() or None
        items.append({"name": ws(it.get("name")), "qty": it.get("qty", 1), "price": price if price is not None else 0,
                      "category": cat if cat in CATEGORIES else None})
    ch = ws(req.get("cart_hash")).lower() or None
    if ch and not re.fullmatch(r"[0-9a-f]{64}", ch):
        raise ValueError("cart_hash should be a sha256 hex string")
    cat = ws(req.get("category")).lower() or None
    return {"actor": actor, "member": member, "merchant": {"name": name, "domain": domain, "mcc": mcc, "country": country},
            "amount": round(amount, 2), "currency": currency, "items": items, "channel": channel, "cart_hash": ch,
            "note": ws(req.get("note"))[:200] or None, "category": cat if cat in CATEGORIES else None}


def _display(merchant: dict) -> str:
    return merchant.get("name") or merchant.get("domain") or "this shop"


# ====================================================================== signals
def _seen(store, member: str, key: str) -> int:
    return int(store.q("SELECT COUNT(*) n FROM purchase_requests WHERE member=? AND merchant_key=? AND decision='approved' "
                       "AND synthetic=0", (member, key))[0]["n"])


def _allowance(store, member: str) -> float | None:
    r = _q(store, "SELECT purchase_limit FROM kid_profiles WHERE device=?", (member,))
    try:
        return float(r[0]["purchase_limit"]) if r and r[0]["purchase_limit"] is not None else None
    except (TypeError, ValueError):
        return None


def _clock(h: int) -> str:
    return f"{(h % 12) or 12} {'am' if h < 12 else 'pm'}"


def _odd_hour(store, deps: dict, member: str, now: int) -> str | None:
    """From the habit baseline (counts per hour, no content): risky activity at an hour this phone is almost never
    active, after the 7-day warm-up. Same rule as habits.py."""
    hb = (deps or {}).get("habits")
    tz = getattr(hb, "tz", -6) if hb is not None else -6
    r = store.q("SELECT state FROM habit_baseline WHERE device=? AND kind='activity'", (member,))
    meta = store.q("SELECT first_seen FROM device_meta WHERE device=?", (member,))
    if not r or not meta or not meta[0]["first_seen"] or (now - meta[0]["first_seen"]) < 7 * 86400:
        return None
    try:
        hours = json.loads(r[0]["state"]).get("hours") or []
    except ValueError:
        return None
    tot = sum(hours)
    hour = ((now + 3600 * tz) // 3600) % 24
    if len(hours) == 24 and tot >= 20 and hours[hour] / tot < 0.015:
        return f"It's {_clock(hour)}, a time this phone is usually quiet."
    return None


def _quiet(policy: dict, now: int) -> str | None:
    qh = policy.get("quiet_hours")
    if not qh:
        return None
    s, e = int(qh[0]), int(qh[1])
    h = time.localtime(now).tm_hour
    inside = (s <= h < e) if s < e else (h >= s or h < e)
    return f"It's during the quiet hours set for this phone ({_clock(s)} to {_clock(e)})." if inside else None


async def _site(deps: dict, domain: str | None) -> dict | None:
    fn = (deps or {}).get("check_site")
    if not fn or not domain:
        return None
    try:
        r = await asyncio.wait_for(call(fn, "https://" + domain), SITE_BUDGET_S)
    except Exception:  # noqa: BLE001 - a slow or failing website check never blocks the rules
        log.info("check_site unavailable for a purchase", exc_info=True)
        return None
    return r if isinstance(r, dict) else None


async def _posture(deps: dict, member: str, fast: bool) -> dict | None:
    fn = (deps or {}).get("advisor_posture")
    if not fn:
        return None
    try:
        p = fn(member)
        if asyncio.iscoroutine(p) or hasattr(p, "__await__"):
            p = await asyncio.wait_for(p, 0.05 if fast else 1.0)
    except Exception:  # noqa: BLE001
        return None
    return p if isinstance(p, dict) else None


def _agent_spent_24h(store, agent_id: str, now: int) -> float:
    r = store.q("SELECT COALESCE(SUM(amount),0) a FROM purchase_requests WHERE actor_kind='agent' AND actor_id=? "
                "AND decision='approved' AND synthetic=0 AND created>=?", (agent_id, now - 86400))
    return float(r[0]["a"] or 0)


def _agent_known(store, agent_id: str, key: str) -> bool:
    return bool(store.q("SELECT 1 FROM purchase_requests WHERE actor_kind='agent' AND actor_id=? AND merchant_key=? "
                        "AND decision='approved' AND synthetic=0 LIMIT 1", (agent_id, key)))


async def _agent_signals(store, deps: dict, actor: dict, key: str, category: str, amount: float, now: int, add,
                         merchant_new: bool = True, merchant_label: str = "") -> None:
    """The assistant's floor. deps["agent_level"](agent_id, amount=, category=, merchant=, merchant_new=) -> {level, reasons}
    (agents.py) wins when it is wired; otherwise the same rules are applied here from deps["agent_limits"]."""
    name = actor.get("name") or "Your assistant"
    lv = (deps or {}).get("agent_level")
    if lv:
        try:
            res = await call(lv, actor.get("id"), amount=amount, category=category, merchant=merchant_label or key,
                             merchant_new=merchant_new)
        except Exception:  # noqa: BLE001
            log.exception("agent_level failed")
            add(L_CONFIRM, "Guardian couldn't read this assistant's limits, so it asks you first.", "agent")
            return
        idx = _level_index((res or {}).get("level"))
        idx = L_CONFIRM if idx is None else idx
        for why in ((res or {}).get("reasons") or ["Purchases by an assistant are always reported to you."]):
            add(max(L_NOTIFY, idx), str(why), "agent")
        return
    fn = (deps or {}).get("agent_limits")
    limits: Any = {}
    if fn:
        try:
            limits = await call(fn, actor.get("id"))
        except Exception:  # noqa: BLE001
            log.exception("agent_limits failed")
            add(L_CONFIRM, "Guardian couldn't read this assistant's limits, so it asks you first.", "agent")
            return
        if not limits:
            add(L_BLOCK, "This assistant isn't connected to Guardian (or was switched off), so it can't buy anything.", "agent")
            return
    if isinstance(limits, dict) and limits.get("active") is False:
        add(L_BLOCK, "This assistant isn't connected to Guardian (or was switched off), so it can't buy anything.", "agent")
        return
    if isinstance(limits, dict) and isinstance(limits.get("limits"), dict):   # agents.py's record: {id, name, limits, ...}
        limits = limits["limits"]
    limits = limits if isinstance(limits, dict) else {}
    add(L_NOTIFY, f"{name} made this purchase for you, so Guardian tells you about it.", "agent")
    allowed_cats = [str(c).lower() for c in (limits.get("allowed_categories") or [])]
    allowed_merch = [merchant_key({"domain": m} if "." in str(m) else {"name": m}) for m in (limits.get("allowed_merchants") or [])]
    if category in RISKY:
        if category in allowed_cats:
            add(L_FAMILY, f"{name} may buy {category_text(category)}, but a family member still checks each one.", "agent")
        else:
            add(L_BLOCK, f"Assistants can't buy {category_text(category)} unless the family has allowed it.", "agent")
    elif allowed_cats and category not in allowed_cats:
        add(L_BLOCK, f"{name} isn't allowed to buy {category_text(category)}.", "agent")
    if allowed_merch and key not in allowed_merch:
        add(L_CONFIRM, f"This shop isn't on {name}'s list of shops.", "agent")
    elif limits.get("require_confirm_new_merchant", True) and merchant_new:
        add(L_CONFIRM, f"{name} is buying from a shop it hasn't used before.", "agent")
    per = _num(limits.get("per_purchase_max"))
    if per is not None and amount > per:
        add(L_FAMILY, f"This is more than the {money(per)} {name} may spend at once.", "agent")
    daily = _num(limits.get("daily_max"))
    if daily is not None and _agent_spent_24h(store, actor.get("id") or "", now) + amount > daily:
        add(L_BLOCK, f"This would take {name} past its {money(daily)} daily limit.", "agent")


# ====================================================================== advice + decision shape
def _advice(level: int, source: str, channel: str, verifier_name: str | None, bud: dict, category: str,
            actor_kind: str) -> str:
    card = channel in ("card", "in_store")
    if level == L_BLOCK:
        return {
            "deny": "If you think this shop is fine, ask a family member to take it off the blocked list.",
            "blocked_category": "This kind of purchase is switched off for this phone. Ask a family member if you really need it.",
            "site": "Please don't enter your card details on this website. If you need the item, buy it from a shop you already know.",
            "cart": "Go back to your cart and check it, then try again so Guardian can take a fresh look.",
            "pause": "Stop here. If anyone is on the phone with you or controlling your computer, hang up and call a family member before paying.",
            "warning": "Stop here. If anyone is on the phone with you, hang up and call a family member before paying.",
            "agent": "Your assistant isn't allowed to buy this. You can buy it yourself, or change what the assistant may buy in Guardian.",
            "guest": "Purchases can't be approved from a visitor's device. Use your own phone instead.",
        }.get(source, "Guardian stopped this to keep your money safe. Call a family member if you'd like to talk it over.")
    if level == L_FAMILY:
        who = verifier_name or "your family"
        first = "If anyone is on the phone with you, hang up first. " if source in ("pause", "warning", "site") else ""
        if card:
            return f"{first}We've asked {who} to take a look. Once they approve it in Guardian, try the card again."
        return f"{first}We've asked {who} to take a look. You'll get the answer in Guardian."
    if level == L_CONFIRM:
        if card:
            return "Open Guardian on your phone, approve it, then try the card again."
        if actor_kind == "agent":
            return "Your assistant is waiting. Open Guardian and tap Approve or Decline."
        return "Open Guardian on your phone and tap Approve if this is really you."
    if level == L_NOTIFY and bud.get("envelope") and bud.get("limit") is not None:
        left = float(bud["limit"]) - float(bud["after"])
        if left >= 0:
            return f"Approved. {category_text(category).capitalize()} has {money(left)} left this month."
        return f"Approved. {category_text(category).capitalize()} is {money(-left)} over its budget this month."
    if level == L_NOTIFY:
        return "Approved. Guardian let you know so nothing surprises you."
    return "Approved. Nothing else to do."


def _loads(raw, default):
    try:
        return json.loads(raw) if raw else default
    except ValueError:
        return default


def decision_of(row, token: str | None = None) -> dict:
    """The contract's Decision for a stored request (+ the details apps show)."""
    bud = _loads(row["budget_json"], {})
    out = {
        "request_id": row["id"], "level": row["level"], "level_number": LEVELS.index(row["level"]),
        "decision": row["decision"], "reasons": _loads(row["reasons_json"], []), "advice": row["advice"] or "",
        "category": row["category"],
        "budget": {"envelope": bud.get("envelope"), "spent": bud.get("spent"), "limit": bud.get("limit"), "after": bud.get("after")},
        "expires_at": row["expires_at"] if row["decision"] in ("approved", "pending") else None,
        "ai": _loads(row["ai_json"], {"used": False}),
        "cart_hash": row["cart_hash"], "member": row["member"], "channel": row["channel"],
        "amount": row["amount"], "currency": row["currency"],
        "merchant": {"name": row["merchant_name"], "domain": row["merchant_domain"], "mcc": row["mcc"], "country": row["country"]},
        "actor": {"kind": row["actor_kind"], "id": row["actor_id"], "name": row["actor_name"]},
        "created": row["created"], "decided_ts": row["decided_ts"], "decided_by": row["decided_by"],
        "used": bool(row["used_ts"]), "simulated": bool(row["synthetic"]) and not bool(row["canary"]),
    }
    if token and row["decision"] == "approved":
        out["approval_token"] = token
    return out


# ====================================================================== notifications
async def _send(deps: dict, device: str, category: str, text: str, escalate: bool = False) -> None:
    fn = (deps or {}).get("notify")
    if not fn:
        return
    try:
        await call(fn, device, category, text, escalate=escalate)
    except Exception:  # noqa: BLE001
        log.exception("purchase notify failed")


async def announce(store, deps: dict, row) -> None:
    """Tell the right people about a request at its current level (nothing for simulated / canary requests)."""
    if row["synthetic"]:
        return
    member, level = row["member"], row["level"]
    amt, shop = money(row["amount"]), row["merchant_name"] or row["merchant_domain"] or "a shop"
    agent = row["actor_kind"] == "agent"
    an = row["actor_name"] or "Your assistant"
    reasons = _loads(row["reasons_json"], [])
    top = reasons[0] if reasons else ""
    household = row["household"]
    who = _label(store, member)
    bud = _loads(row["budget_json"], {})
    if level == "notify":
        left = ""
        if bud.get("envelope") and bud.get("limit") is not None:
            rest = float(bud["limit"]) - float(bud["after"])
            left = (f" — {category_text(row['category'])} has {money(rest)} left this month" if rest >= 0 else
                    f" — {category_text(row['category'])} is {money(-rest)} over budget this month")
        text = (f"{an} spent {amt} at {shop} for you{left}." if agent else f"You spent {amt} at {shop}{left}.")
        await _send(deps, member, "purchase", text)
    elif level == "confirm":
        text = (f"{an} wants to spend {amt} at {shop}. Open Guardian to approve or decline." if agent else
                f"Please confirm: {amt} at {shop}. Open Guardian and tap Approve if this is you. {top}".strip())
        await _send(deps, member, "purchase_confirm", text, escalate=False)
    elif level == "family":
        what = f"{who}'s assistant ({an}) wants" if agent else f"{who} wants"
        text = (f"{what} to spend {amt} at {shop} ({category_text(row['category'])}). Guardian asked the family to check: "
                f"{top} Open Guardian to approve or decline. A quick call first is a good idea.")
        vs = _verifiers(deps, household, exclude=member)
        for v in vs:
            await _send(deps, v, "purchase_family", text, escalate=True)
        if not vs:                                  # no verifier known: the push goes out escalated for the circle
            await _send(deps, member, "purchase_family", text, escalate=True)
    elif level == "block":
        await _send(deps, member, "purchase_blocked", f"Guardian stopped a {amt} purchase at {shop}. {top} {row['advice'] or ''}".strip())
        for v in _verifiers(deps, household, exclude=member):
            await _send(deps, v, "purchase_blocked", f"Guardian stopped a {amt} purchase at {shop} on {who}'s phone. {top} "
                                                     f"Nothing was paid. A quick call to check in would help.", escalate=False)


# ====================================================================== evaluate — the ONE function every channel calls
async def evaluate(store, deps, req: dict) -> dict:
    """Request -> Decision (shapes in the contract). Rules only for the card channel (no website check, nothing
    awaited beyond the store); other channels may also ask the website check (4 s budget). The advisor runs after the
    decision (background; `req["wait_ai"]=True` waits for it, up to 6 s) and may only raise the level.
    Extra request keys: simulated (cards' "Try a tap"), canary (assurance drills) — both notify nobody and never count
    in budgets or shop history. Raises ValueError with a plain message for a bad request."""
    t0 = time.perf_counter()
    deps = deps or {}
    _ensure(store)
    now = int(time.time())
    r = normalize_request(req)
    member, merchant, amount, channel, actor = r["member"], r["merchant"], r["amount"], r["channel"], r["actor"]
    synthetic = bool(req.get("simulated") or req.get("canary"))
    fast = channel == "card"
    household = household_for(deps, member)
    key = merchant_key(merchant)
    mtype = budget.member_type(store, member, deps)
    policy = get_policy(store, member, mtype, deps)
    category = budget.categorize(merchant, r["items"])
    if r["category"] and category not in RISKY:
        category = r["category"]                    # the person's own pick, unless the rules found a risky one
    sig: list[tuple[int, str, str]] = []

    def add(level: int, reason: str, source: str) -> None:
        sig.append((int(level), reason, source))

    # ---- cart binding: the server recomputes the hash whenever items are given and refuses a mismatch
    computed = cart_hash(merchant, r["items"], amount, r["currency"])
    if r["items"] and r["cart_hash"] and r["cart_hash"] != computed:
        add(L_BLOCK, "The shopping cart doesn't match what was sent for checking, so it may have been changed.", "cart")
    cart = computed if (r["items"] or not r["cart_hash"]) else r["cart_hash"]

    # ---- the same purchase asked again (a page reload, a card retry): the open request answers
    declined = store.q("SELECT * FROM purchase_requests WHERE member=? AND merchant_key=? AND cart_hash=? AND amount=? "
                       "AND channel=? AND synthetic=? AND actor_kind=? AND COALESCE(actor_id,'')=? AND decision='declined' "
                       "AND COALESCE(decided_by,'')!='expired' AND created>=? ORDER BY created DESC LIMIT 1",
                       (member, key, cart, amount, channel, int(synthetic), actor["kind"], actor["id"] or "",
                        now - DECLINED_REPEAT_S))
    if not sig:
        same = store.q("SELECT * FROM purchase_requests WHERE member=? AND merchant_key=? AND cart_hash=? AND amount=? "
                       "AND channel=? AND synthetic=? AND actor_kind=? AND COALESCE(actor_id,'')=? "
                       "AND decision IN ('pending','approved') AND used_ts IS NULL AND expires_at>? ORDER BY created DESC LIMIT 1",
                       (member, key, cart, amount, channel, int(synthetic), actor["kind"], actor["id"] or "", now))
        if same:
            tok = _live_token(store, same[0], now)
            if same[0]["decision"] == "pending" or tok:
                return decision_of(same[0], tok)
    if declined:                                    # asked again right after a "no": the same answer, nobody pinged again
        return decision_of(declined[0])

    # ---- who is buying
    if mtype == "guest":
        add(L_BLOCK, "This is a visitor's device, so Guardian doesn't approve purchases from it.", "guest")

    allow, deny = policy["allow_merchants"], policy["deny_merchants"]
    if key in deny or (merchant.get("name") and merchant_key({"name": merchant["name"]}) in deny):
        add(L_BLOCK, "This shop is on the blocked list for this phone.", "deny")
    trusted = key in allow or (merchant.get("name") and merchant_key({"name": merchant["name"]}) in allow)
    known = bool(trusted) or _seen(store, member, key) >= SEEN_FOR_KNOWN

    if mtype != "guest":
        lvl, why = threshold_level(policy, amount, known)
        add(lvl, why, "threshold")
        if not known and lvl < L_CONFIRM and lvl != L_NOTIFY:
            add(L_NOTIFY, "This is a shop you haven't used much yet.", "new_merchant")
        elif not known and lvl == L_NOTIFY and "haven't used" not in why:
            add(L_NOTIFY, "This is a shop you haven't used much yet.", "new_merchant")
    if category in (policy.get("blocked_categories") or []):
        add(L_BLOCK, f"Buying {category_text(category)} is switched off for this phone.", "blocked_category")
    if mtype == "child":
        add(L_CONFIRM, "Purchases on a child's phone always get a second look.", "child")
    if mtype in ("child", "teen"):
        allowance = _allowance(store, member)
        if allowance is not None and amount > allowance:
            add(L_FAMILY, f"This is more than the {money(allowance)} allowance set for this phone.", "allowance")

    # ---- category risk
    if category in RISKY:
        add(L_FAMILY, {"gift_cards": "Gift cards are the payment scammers ask for most, so a family member takes a look.",
                       "crypto": "Crypto payments can't be undone, so a family member takes a look.",
                       "money_transfer": "Money sent by transfer is very hard to get back, so a family member takes a look."}[category],
            "category")

    # ---- the household's warnings: payment pause, money-watch / computer / SIM warnings of the last 24 hours
    armed = payment_pause.armed_reason(store, household)
    if armed:
        add(L_BLOCK if category in ("gift_cards", "crypto") else L_FAMILY,
            f"Payments are paused for the family right now: {armed.rstrip('.')}.", "pause")
    try:
        from . import moneywatch
        warns = [w for w in moneywatch.recent_warnings(store, household, member, now) if w != WATCH_REASON_SKIP]
    except Exception:  # noqa: BLE001 - the money watch is an extra signal
        warns = []
        if _q(store, "SELECT 1 FROM computer_events WHERE household=? AND score>=? AND ts>=? LIMIT 1",
              (household, COMPUTER_ALARM, now - 86400)):
            warns = ["a remote-control session on a family computer"]
    if warns:
        add(L_FAMILY, "This comes soon after a scam warning: " + "; ".join(warns) + ".", "warning")

    # ---- the shop's website (never on the card channel: it must answer on rules alone)
    if not fast and merchant.get("domain") and not trusted:
        site = await _site(deps, merchant["domain"])
        if site:
            score, action = int(site.get("score", 0) or 0), str(site.get("action") or "allow")
            first = (list(site.get("reasons") or []) or [""])[0]
            if action in ("block", "hold") and score >= 80:
                add(L_BLOCK, "Guardian's website check says this shop is not safe" + (f": {first}" if first else "") + ".", "site")
            elif action in ("warn", "block", "hold") or score >= 50:
                add(L_FAMILY, "This shop's website has some warning signs" + (f": {first}" if first else "") + ".", "site")

    # ---- the budget
    bud = budget.check(store, member, category, amount)
    hint = bud.get("level_hint", "auto")
    if hint != "auto" and bud.get("limit") is not None:
        name = category_text(category).capitalize()
        if hint == "notify":
            add(L_NOTIFY, f"{name} is getting close to its {money(bud['limit'])} budget this month.", "budget")
        elif hint == "confirm":
            add(L_CONFIRM, f"This would take {category_text(category)} to {money(bud['after'])}, over its "
                           f"{money(bud['limit'])} budget this month.", "budget")
        else:
            add(L_FAMILY, f"This would take {category_text(category)} to {money(bud['after'])}, well over its "
                          f"{money(bud['limit'])} budget this month.", "budget")

    # ---- an assistant buying
    if actor["kind"] == "agent" or channel == "agent":
        never = not trusted and _seen(store, member, key) == 0 and not _agent_known(store, actor.get("id") or "", key)
        await _agent_signals(store, deps, actor, key, category, amount, now, add, merchant_new=never,
                             merchant_label=merchant.get("domain") or merchant.get("name") or key)

    # ---- the advisor's cached posture (may only raise)
    posture = await _posture(deps, member, fast)
    if posture and str(posture.get("risk", "")).lower() in ("elevated", "high"):
        why = ws(posture.get("why"))[:160]
        add(L_CONFIRM, "Guardian has noticed more risk around this phone lately" + (f": {why.rstrip('.')}" if why else "") + ".",
            "advisor")

    # ---- an unusual time: one level more careful, at most a family check
    base = max(s[0] for s in sig) if sig else L_AUTO
    odd = _quiet(policy, now) or _odd_hour(store, deps, member, now)
    if odd and base < L_FAMILY:
        add(min(base + 1, L_FAMILY), odd, "time")

    level = max(s[0] for s in sig) if sig else L_AUTO
    ordered = sorted(sig, key=lambda s: -s[0])
    reasons = list(dict.fromkeys(s[1] for s in ordered if s[1]))
    top_source = ordered[0][2] if ordered else "threshold"
    lvl_id = LEVELS[level]
    decision = DECISION_OF[lvl_id]
    vs = _verifiers(deps, household, exclude=member)
    vname = _label(store, vs[0]) if vs else None
    vname = None if vname == "A family member" else vname
    advice = _advice(level, top_source, channel, vname, bud, category, actor["kind"])
    rid = "pr_" + secrets.token_urlsafe(12)
    expires = now + PENDING_TTL_S[channel] if decision == "pending" else None
    items_kept = [{"name": i["name"][:120], "qty": _qty(i["qty"]), "price": float(_num(i["price"]) or 0)} for i in r["items"]]
    ms = round((time.perf_counter() - t0) * 1000, 2)
    store.x("""INSERT INTO purchase_requests(id,household,member,actor_kind,actor_id,actor_name,merchant_name,merchant_domain,
               merchant_key,mcc,country,category,amount,currency,items_json,channel,cart_hash,note,level,decision,reasons_json,
               advice,budget_json,ai_json,tolerance_pct,created,expires_at,synthetic,canary,rules_ms,sources_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (rid, household, member, actor["kind"], actor["id"], actor["name"], merchant["name"], merchant["domain"], key,
             merchant["mcc"], merchant["country"], category, amount, r["currency"], json.dumps(items_kept), channel, cart,
             r["note"] if decision == "pending" else None, lvl_id, decision, json.dumps(reasons), advice,
             json.dumps({k: bud.get(k) for k in ("envelope", "spent", "limit", "after", "scope", "estimated")}),
             json.dumps({"used": False}), _tolerance(channel, merchant["mcc"]), now, expires, int(synthetic),
             int(bool(req.get("canary"))), ms, json.dumps(sorted({s[2] for s in sig if s[0] == level}))))
    row = _row(store, rid)
    token = None
    if decision == "approved":
        token, _exp = _issue_token(store, row, now)
        row = _row(store, rid)
    await announce(store, deps, row)
    out = decision_of(row, token)
    if not fast and not synthetic and (deps.get("advisor_advise")):
        if req.get("wait_ai"):
            await _advise(store, deps, rid, out, r)
            row = _row(store, rid)
            out = decision_of(row, _live_token(store, row))
        else:
            _schedule(_advise(store, deps, rid, out, r))
    elif not fast and category == "other" and deps.get("advisor_categorize"):
        _schedule(budget.guess_category(store, deps, merchant, r["items"]))
    return out


def _schedule(coro) -> None:
    try:
        task = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        coro.close()
        return
    _ai_tasks.add(task)
    task.add_done_callback(_ai_tasks.discard)


async def drain() -> None:
    """Wait for every background advisor look started so far (tests, shutdown)."""
    while _ai_tasks:
        await asyncio.gather(*list(_ai_tasks), return_exceptions=True)


async def _advise(store, deps: dict, rid: str, decision: dict, req: dict) -> None:
    fn = deps.get("advisor_advise")
    if not fn:
        return
    try:
        advice = await asyncio.wait_for(call(fn, decision, req), AI_BUDGET_S)
    except Exception:  # noqa: BLE001 - the advisor is an extra; the rules decision stands
        log.info("advisor advise unavailable", exc_info=True)
        return
    if isinstance(advice, dict):
        await apply_ai(store, deps, rid, advice)


def _level_index(v) -> int | None:
    if v is None or v == "":
        return None
    s = str(v).strip().lower()
    if s in LEVELS:
        return LEVELS.index(s)
    s = s[1:] if s.startswith("l") else s
    return int(s) if s.isdigit() and 0 <= int(s) <= 4 else None


async def apply_ai(store, deps: dict, rid: str, advice: dict) -> dict | None:
    """Attach the advisor's look to a request. The AI may RAISE the level (with its reason) and never lower it:
    a lower or equal level only adds the explanation. Raising an approved purchase takes the approval back."""
    _ensure(store)
    row = _row(store, rid)
    if row is None or not isinstance(advice, dict):
        return None
    cur = LEVELS.index(row["level"])
    want = _level_index(advice.get("level"))
    ai = {"used": True}
    note = ws(advice.get("explanation") or advice.get("note"))[:400]
    best = ws(advice.get("best_option"))[:300]
    why = ws(advice.get("why"))[:300]
    if note:
        ai["note"] = note
    if best:
        ai["best_option"] = best
    if want is not None and want < cur:
        ai["kept_level"] = row["level"]             # never lower: recorded, not applied
    can_raise = row["decision"] in ("approved", "pending") and not row["used_ts"]
    if want is not None and want > cur and can_raise:
        new = LEVELS[want]
        ai["raised_to"] = new
        reasons = [why or "Guardian's helper took a closer look and wants a more careful check."] + _loads(row["reasons_json"], [])
        decision = DECISION_OF[new]
        now = int(time.time())
        expires = (row["expires_at"] if row["decision"] == "pending" and row["expires_at"] else now + PENDING_TTL_S[row["channel"]]) \
            if decision == "pending" else None
        vs = _verifiers(deps, row["household"], exclude=row["member"])
        vname = _label(store, vs[0]) if vs else None
        vname = None if vname == "A family member" else vname
        adv = _advice(want, "advisor", row["channel"], vname, _loads(row["budget_json"], {}), row["category"], row["actor_kind"])
        store.x("UPDATE purchase_requests SET level=?, decision=?, reasons_json=?, advice=?, ai_json=?, expires_at=?, "
                "token_expires=NULL WHERE id=?", (new, decision, json.dumps(list(dict.fromkeys(reasons))), adv, json.dumps(ai),
                                                  expires, rid))
        store.x("DELETE FROM purchase_tokens WHERE request_id=?", (rid,))        # the approval is taken back
        row = _row(store, rid)
        await announce(store, deps, row)
    else:
        if want is not None and want > cur:
            ai["too_late"] = True                   # already decided or used: recorded only
        store.x("UPDATE purchase_requests SET ai_json=? WHERE id=?", (json.dumps(ai), rid))
        row = _row(store, rid)
    return decision_of(row, _live_token(store, row))


# ====================================================================== deciding, expiry, reading
async def expire_due(store, deps: dict, now: int | None = None) -> int:
    """Decline every pending request whose time ran out, and tell the member. Returns how many."""
    _ensure(store)
    now = int(now or time.time())
    rows = store.q("SELECT * FROM purchase_requests WHERE decision='pending' AND expires_at IS NOT NULL AND expires_at<=?", (now,))
    for row in rows:
        reasons = _loads(row["reasons_json"], []) + ["No one answered in time, so Guardian declined it."]
        store.x("UPDATE purchase_requests SET decision='declined', decided_ts=?, decided_by='expired', note=NULL, "
                "reasons_json=?, advice=? WHERE id=? AND decision='pending'",
                (now, json.dumps(reasons), "You can ask again any time.", row["id"]))
        if not row["synthetic"]:
            await _send(deps, row["member"], "purchase_expired",
                        f"The {money(row['amount'])} purchase at {row['merchant_name'] or row['merchant_domain'] or 'a shop'} "
                        f"waited too long for an answer, so Guardian declined it. You can ask again any time.")
    return len(rows)


def can_decide(store, deps: dict, row, caller: str | None) -> list[str]:
    """What this caller may do with a pending request: [], ["decline"] or ["approve", "decline"].
    L2: the member approves (for a child's or teen's phone a verifier or the admin may too); the member, a verifier or
    the admin may decline. L3: a verifier or the admin approves — never the member themselves; the member may cancel.
    A caregiver may do neither."""
    if row is None or row["decision"] != "pending":
        return []
    household = row["household"]
    role = _role(deps, caller, household)
    if role == "caregiver":
        return []
    if caller is not None and household_for(deps, caller) != household:
        return []
    is_member = caller is not None and caller == row["member"]
    helper = role in ("verifier", "admin") and not is_member
    if row["level"] == "confirm":
        young = budget.member_type(store, row["member"], deps) in ("child", "teen")
        if is_member or (helper and young):
            return ["approve", "decline"]
        return ["decline"] if helper else []
    if row["level"] == "family":
        if helper:
            return ["approve", "decline"]
        return ["decline"] if is_member else []
    return []


async def decide(store, deps: dict, rid: str, caller: str | None, decision: str, note: str | None = None) -> dict:
    """approve / decline a pending request. Raises HTTPException 404 / 409 / 403 with plain words."""
    _ensure(store)
    await expire_due(store, deps)
    row = _row(store, rid)
    if row is None or row["canary"]:
        raise HTTPException(404, "Guardian has no purchase request by that number")
    d = str(decision or "").strip().lower()
    d = {"approved": "approve", "yes": "approve", "declined": "decline", "no": "decline"}.get(d, d)
    if d not in ("approve", "decline"):
        raise HTTPException(400, "decision should be approve or decline")
    if row["decision"] != "pending":
        done = {"approved": "already approved", "declined": "already declined"}.get(row["decision"], row["decision"])
        if row["decided_by"] == "expired":
            done = "no longer waiting: it ran out of time"
        raise HTTPException(409, f"This purchase is {done}.")
    allowed = can_decide(store, deps, row, caller)
    if d not in allowed:
        if _role(deps, caller, row["household"]) == "caregiver":
            raise HTTPException(403, "A caregiver can see this but not decide it. Ask one of the family's verifiers.")
        if row["level"] == "family" and caller == row["member"]:
            raise HTTPException(403, "This one needs someone else in your family to say yes. You can't approve your own family check.")
        if row["level"] == "confirm":
            raise HTTPException(403, "Only the person making this purchase can approve it, from their own phone.")
        raise HTTPException(403, "Only one of the family's verifiers can decide this one.")
    now = int(time.time())
    by = caller or "admin"
    note = ws(note)[:140] or None
    who = "You" if caller == row["member"] else (_label(store, caller) if caller else "Your family")
    shop = row["merchant_name"] or row["merchant_domain"] or "the shop"
    token = None
    if d == "approve":
        store.x("UPDATE purchase_requests SET decision='approved', decided_ts=?, decided_by=?, decide_note=?, note=NULL, "
                "advice=? WHERE id=? AND decision='pending'",
                (now, by, note, "Approved. " + ("Try the card again now." if row["channel"] in ("card", "in_store") else
                                                "You can go ahead now."), rid))
        token, _ = _issue_token(store, _row(store, rid), now)
        if caller != row["member"] and not row["synthetic"]:
            again = " Try the card again now." if row["channel"] in ("card", "in_store") else " You can go ahead now."
            await _send(deps, row["member"], "purchase_decided",
                        f"{who} approved the {money(row['amount'])} purchase at {shop}.{again}")
    else:
        store.x("UPDATE purchase_requests SET decision='declined', decided_ts=?, decided_by=?, decide_note=?, note=NULL, "
                "expires_at=NULL, advice=? WHERE id=? AND decision='pending'",
                (now, by, note, "Declined. Nothing was paid.", rid))
        if caller != row["member"] and not row["synthetic"]:
            await _send(deps, row["member"], "purchase_decided",
                        f"{who} declined the {money(row['amount'])} purchase at {shop}. Nothing was paid."
                        + (f" Their note: {note}" if note else ""))
    row = _row(store, rid)
    show = token if caller in (None, row["member"]) else None
    return decision_of(row, show)


async def ask_family(store, deps: dict, rid: str, caller: str | None) -> dict:
    """"Ask my family" on a stopped (L4) purchase: a linked L3 request for the same cart, sent to the verifiers. A
    verifier approving it gives the usual approval token for that cart. Hard evidence (a known-bad website, a cart
    changed after checking) stays stopped: 409 with a calm reason. Asking twice returns the same family request."""
    _ensure(store)
    row = _row(store, rid)
    if row is None or row["canary"]:
        raise HTTPException(404, "Guardian has no purchase request by that number")
    if caller is not None and caller != row["member"]:
        raise HTTPException(403, "Only the person whose purchase was stopped can ask the family about it.")
    if row["level"] != "block" or row["decision"] != "declined":
        raise HTTPException(409, "Only a purchase Guardian stopped can be sent to the family this way.")
    sources = set(_loads(row["sources_json"], []))
    if sources & set(HARD_BLOCK_SOURCES):
        why = ("this website is known to be unsafe" if "site" in sources else
               "the shopping cart changed after it was checked")
        raise HTTPException(409, f"Guardian can't send this one to the family, because {why}. Please don't pay here. "
                                 f"If you need the item, buy it from a shop you already know.")
    now = int(time.time())
    linked = store.q("SELECT * FROM purchase_requests WHERE parent_id=? AND decision IN ('pending','approved') "
                     "ORDER BY created DESC LIMIT 1", (rid,))
    if linked and (linked[0]["decision"] == "pending" or _live_token(store, linked[0], now)):
        return decision_of(linked[0], _live_token(store, linked[0], now))
    nid = "pr_" + secrets.token_urlsafe(12)
    reasons = [ASKED_FAMILY] + _loads(row["reasons_json"], [])
    vs = _verifiers(deps, row["household"], exclude=row["member"])
    vname = _label(store, vs[0]) if vs else None
    vname = None if vname == "A family member" else vname
    advice = _advice(L_FAMILY, "asked", row["channel"], vname, _loads(row["budget_json"], {}), row["category"], row["actor_kind"])
    store.x("""INSERT INTO purchase_requests(id,household,member,actor_kind,actor_id,actor_name,merchant_name,merchant_domain,
               merchant_key,mcc,country,category,amount,currency,items_json,channel,cart_hash,note,level,decision,reasons_json,
               advice,budget_json,ai_json,tolerance_pct,created,expires_at,synthetic,canary,rules_ms,sources_json,parent_id)
               SELECT ?,household,member,actor_kind,actor_id,actor_name,merchant_name,merchant_domain,merchant_key,mcc,country,
               category,amount,currency,items_json,channel,cart_hash,NULL,'family','pending',?,?,budget_json,?,tolerance_pct,?,?,
               synthetic,canary,NULL,?,id FROM purchase_requests WHERE id=?""",
            (nid, json.dumps(reasons), advice, json.dumps({"used": False}), now, now + PENDING_TTL_S[row["channel"]],
             json.dumps(["asked"]), rid))
    new = _row(store, nid)
    await announce(store, deps, new)
    return decision_of(new)


def _item(store, deps, row, caller) -> dict:
    out = decision_of(row)
    out.update({"member_label": _label(store, row["member"]), "level_name": LEVEL_INFO[LEVELS.index(row["level"])]["name"],
                "note": row["note"], "decide_note": row["decide_note"], "items": _loads(row["items_json"], [])})
    if caller is not False:
        out["can"] = can_decide(store, deps, row, caller)
    return out


def pending_for(store, deps: dict, caller: str | None) -> list[dict]:
    """The pending requests this caller may act on (newest first)."""
    if caller is None:
        rows = store.q("SELECT * FROM purchase_requests WHERE decision='pending' AND canary=0 ORDER BY created DESC LIMIT 200")
    else:
        rows = store.q("SELECT * FROM purchase_requests WHERE decision='pending' AND canary=0 AND household=? "
                       "ORDER BY created DESC LIMIT 200", (household_for(deps, caller),))
    out = []
    for row in rows:
        can = can_decide(store, deps, row, caller)
        if can:
            item = _item(store, deps, row, False)
            item["can"] = can
            out.append(item)
    return out


def history(store, deps: dict, member: str | None, household: str | None, days: int = 30, limit: int = 100) -> list[dict]:
    since = int(time.time()) - max(1, min(int(days), 400)) * 86400
    limit = max(1, min(int(limit), 500))
    if member:
        rows = store.q("SELECT * FROM purchase_requests WHERE member=? AND canary=0 AND created>=? ORDER BY created DESC LIMIT ?",
                       (member, since, limit))
    elif household:
        rows = store.q("SELECT * FROM purchase_requests WHERE household=? AND canary=0 AND created>=? ORDER BY created DESC LIMIT ?",
                       (household, since, limit))
    else:
        rows = store.q("SELECT * FROM purchase_requests WHERE canary=0 AND created>=? ORDER BY created DESC LIMIT ?", (since, limit))
    return [_item(store, deps, r, False) for r in rows]


def purge(store, now: int | None = None) -> None:
    now = int(now or time.time())
    store.x("DELETE FROM purchase_requests WHERE created<?", (now - KEEP_REQUESTS_S,))
    store.x("DELETE FROM purchase_tokens WHERE created<?", (now - KEEP_TOKENS_S,))
    store.x("UPDATE purchase_requests SET note=NULL WHERE note IS NOT NULL AND decision!='pending'")


def summary(store, household: str) -> dict:
    """{pending, approved_week, declined_week, by_level: {auto..block}, spent_week} for the family dashboard."""
    since = int(time.time()) - 7 * 86400
    try:
        rows = store.q("SELECT level, decision, COUNT(*) n, COALESCE(SUM(amount),0) a FROM purchase_requests "
                       "WHERE household=? AND synthetic=0 AND created>=? GROUP BY level, decision", (household, since))
        pend = store.q("SELECT COUNT(*) n FROM purchase_requests WHERE household=? AND synthetic=0 AND decision='pending'",
                       (household,))[0]["n"]
    except sqlite3.OperationalError:
        return {"pending": 0, "approved_week": 0, "declined_week": 0, "by_level": {lv: 0 for lv in LEVELS}, "spent_week": 0.0}
    by = {lv: 0 for lv in LEVELS}
    ap = de = 0
    spent = 0.0
    for r in rows:
        by[r["level"]] = by.get(r["level"], 0) + int(r["n"])
        if r["decision"] == "approved":
            ap += int(r["n"])
            spent += float(r["a"])
        elif r["decision"] == "declined":
            de += int(r["n"])
    return {"pending": int(pend), "approved_week": ap, "declined_week": de, "by_level": by, "spent_week": round(spent, 2)}


# ====================================================================== the worker
class PurchasesWorker:
    """start()/stop() with the app: every minute, pending requests past their time are declined; hourly purge."""

    def __init__(self, store, deps: dict, every_s: int = 60):
        self.store, self.deps, self.every_s = store, deps, every_s
        self._task: asyncio.Task | None = None
        self._last_purge = 0
        self.routes: list[str] = []

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    async def tick(self, now: int | None = None) -> dict:
        now = int(now or time.time())
        n = await expire_due(self.store, self.deps, now)
        if now - self._last_purge >= 3600:
            purge(self.store, now)
            self._last_purge = now
        return {"expired": n}

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("purchases worker tick failed")
            await asyncio.sleep(self.every_s)


# ====================================================================== routes
NOT_YOURS = "Only the person, the family's verifiers and the Security Center admin can see this."


def _agents_lookup(deps: dict):
    try:
        from . import agents
    except ImportError:
        return None
    fn = getattr(agents, "resolve_token", None)
    return (lambda tok: fn(deps["store"], tok)) if callable(fn) else None


def caller_dep(deps: dict):
    """device, agent (a gag_ token, when deps["agent_of_token"] is wired) or admin ->
    {"kind": "device"|"agent"|"admin", "device": str|None, "agent": dict|None}."""
    sd, sa = soft(deps["device_auth"]), soft(deps["require_auth"])

    async def dep(request: Request, device=Depends(sd), admin=Depends(sa)):
        auth = request.headers.get("authorization", "")
        tok = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        lookup = deps.get("agent_of_token") or _agents_lookup(deps)
        if tok.startswith("gag_") and lookup:
            try:
                ag = await call(lookup, tok)
            except Exception:  # noqa: BLE001
                ag = None
            if not ag:
                raise HTTPException(401, "This assistant's key isn't valid any more. Connect it again in Guardian.")
            return {"kind": "agent", "device": None, "agent": dict(ag)}
        if device is not _DENIED:
            return {"kind": "device", "device": str(device), "agent": None}
        if admin is not _DENIED:
            return {"kind": "admin", "device": None, "agent": None}
        raise HTTPException(401, "Sign in to Security Center, or open this from a linked phone")
    return dep


def mount(r, deps: dict) -> PurchasesWorker:
    store = deps["store"]
    _ensure(store)
    _mounted["deps"] = deps
    who = caller_dep(deps)
    worker = PurchasesWorker(store, deps)
    from .people import caregiver_guard            # a caregiver may read purchases but never decide or loosen them

    try:
        from . import agents as _agents
        buyer = _agents.device_or_agent(deps)          # {"kind": "agent"|"human", "id", "name", "member", "household"}
    except (ImportError, AttributeError):
        buyer = None

    async def _fallback_buyer(c: dict = Depends(who)):
        if c["kind"] == "agent":
            ag = c["agent"] or {}
            return {"kind": "agent", "id": ag.get("id"), "name": ag.get("name"), "member": ag.get("member")}
        if c["kind"] == "device":
            return {"kind": "human", "id": c["device"], "name": None, "member": c["device"]}
        raise HTTPException(401, "Open this from a linked phone, or connect the assistant with its Guardian token")

    @r.post("/api/f/purchases/request")
    async def purchase_request(body: dict = Body(...), a: dict = Depends(buyer or _fallback_buyer)):
        req = dict(body or {})
        for k in ("simulated", "canary", "wait_ai"):                 # in-process callers only
            req.pop(k, None)
        c = ({"kind": "agent", "device": None, "agent": a} if a.get("kind") == "agent" else
             {"kind": "device", "device": str(a.get("id")), "agent": None, "name": a.get("name")})
        if c["kind"] == "agent":
            ag = c["agent"]
            if ag.get("member") and req.get("member") and req["member"] != ag["member"]:
                raise HTTPException(403, "An assistant can only buy for the person it belongs to")
            req["actor"] = {"kind": "agent", "id": str(ag.get("id") or ""), "name": ag.get("name")}
            req["member"] = ag.get("member") or req.get("member")
            req.setdefault("channel", "agent")
            if not req.get("member"):
                raise HTTPException(400, "This assistant isn't linked to a family member yet")
        elif c["kind"] == "device":
            me = c["device"]
            req["actor"] = {"kind": "human", "id": me, "name": c.get("name")}
            req["member"] = req.get("member") or me
            if req["member"] != me and household_for(deps, req["member"]) != household_for(deps, me):
                raise HTTPException(403, "This phone can only ask for purchases in its own family")
            store.touch_device(me)
        elif not req.get("member"):
            raise HTTPException(400, "Which family member is this purchase for?")
        try:
            return await evaluate(store, deps, req)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    @r.post("/api/f/purchases/verify")
    async def purchase_verify(body: dict = Body(...), c: dict = Depends(who)):
        b = body or {}
        res = verify(store, deps, b.get("approval_token"), b.get("cart_hash"), b.get("amount"), b.get("merchant"),
                     consume=bool(b.get("consume")))
        if res["request_id"] and c["kind"] == "device":
            row = _row(store, res["request_id"])
            if row is not None and household_for(deps, c["device"]) != row["household"]:
                return {"valid": False, "reason": "This approval belongs to another family.", "request_id": None}
        return res

    @r.get("/api/f/purchases/pending")
    async def purchase_pending(c: dict = Depends(who)):
        if c["kind"] == "agent":
            raise HTTPException(403, "Only people can decide purchases")
        await expire_due(store, deps)
        return {"pending": pending_for(store, deps, c["device"])}

    @r.get("/api/f/purchases/levels")
    async def purchase_levels(member: str | None = None, amount: float | None = None, c: dict = Depends(who)):
        out = {"levels": LEVEL_INFO, "rule": LEVELS_RULE, "defaults": {t: dict(zip(("auto_under", "confirm_over", "family_over"), v))
                                                                       for t, v in DEFAULT_THRESHOLDS.items()},
               "expiry_minutes": {k: v // 60 for k, v in PENDING_TTL_S.items()}}
        m = member or c["device"] or (c["agent"] or {}).get("member")
        if m:
            if c["kind"] == "device" and not budget.may_view(deps, c["device"], m):
                raise HTTPException(403, NOT_YOURS)
            pol = get_policy(store, m, deps=deps)
            out["policy"] = {k: pol[k] for k in ("auto_under", "confirm_over", "family_over", "member_type")}
            if amount is not None:
                lvl, why = threshold_level(pol, float(amount))
                out["preview"] = {"amount": float(amount), "level": LEVELS[lvl], "level_number": lvl, "reason": why,
                                  "note": "This uses the limits only. A real purchase is also checked for the shop, the budget and scam warnings."}
        return out

    @r.get("/api/f/purchases/policy")
    async def policy_get(member: str | None = None, c: dict = Depends(who)):
        if c["kind"] == "agent":
            raise HTTPException(403, "Assistants can't read the family's purchase settings")
        m = (member or c["device"] or "").strip()
        if not m:
            raise HTTPException(400, "Which family member? Add ?member=")
        if not budget.may_view(deps, c["device"], m):
            raise HTTPException(403, NOT_YOURS)
        return get_policy(store, m, deps=deps)

    @r.post("/api/f/purchases/policy")
    async def policy_set(body: dict = Body(...), member: str | None = None, c: dict = Depends(who),
                         _cg=Depends(caregiver_guard(deps, "set_purchase_policy"))):
        if c["kind"] == "agent":
            raise HTTPException(403, "Assistants can't change the family's purchase settings")
        me = c["device"]
        m = (member or (body or {}).get("member") or me or "").strip()
        if not m:
            raise HTTPException(400, "Which family member? Add ?member=")
        if not budget.may_manage(deps, me, m):
            raise HTTPException(403, "Only the person, a family verifier or the Security Center admin can change these limits.")
        household = household_for(deps, m)
        mtype = budget.member_type(store, m, deps)
        cur = get_policy(store, m, mtype, deps)
        body = {k: v for k, v in (body or {}).items() if k != "member"}
        proposed = {**cur, **_clean_policy(body, cur)}
        for k in ("allow_merchants", "deny_merchants"):
            v = _merchant_list_arg(body.get(k))
            if v is not None:
                proposed[k] = v
        lo = loosened(cur, proposed)
        self_only = me is not None and me == m and _role(deps, me, household) != "verifier"
        if lo and self_only and mtype != "adult":
            raise HTTPException(403, "To loosen these limits, ask one of your family's verifiers. "
                                     "You can always make them stricter yourself.")
        pol, lo = set_policy(store, m, body, me or "admin", mtype, deps)
        if lo:
            text = (f"{_label(store, m)}'s purchase limits were loosened: " + "; ".join(lo) +
                    ". If nobody in the family arranged this, please call and ask.")
            for v in _verifiers(deps, household, exclude=me):
                await _send(deps, v, "purchase_policy", text)
        return {**pol, "loosened": lo}

    @r.get("/api/f/purchases")
    async def purchase_history(member: str | None = None, days: int = 30, limit: int = 100, c: dict = Depends(who)):
        if c["kind"] == "agent":
            ag = c["agent"] or {}
            rows = store.q("SELECT * FROM purchase_requests WHERE actor_kind='agent' AND actor_id=? AND canary=0 AND created>=? "
                           "ORDER BY created DESC LIMIT ?", (str(ag.get("id")), int(time.time()) - max(1, min(days, 400)) * 86400,
                                                             max(1, min(limit, 500))))
            return {"purchases": [_item(store, deps, x, False) for x in rows], "days": days, "member": ag.get("member")}
        me = c["device"]
        m = (member or me or "").strip() or None
        if m == HOUSEHOLD:
            hh = household_for(deps, me) if me else "home"
            if me and _role(deps, me, hh) not in ("verifier", "caregiver"):
                raise HTTPException(403, NOT_YOURS)
            return {"purchases": history(store, deps, None, hh, days, limit), "days": days, "member": HOUSEHOLD}
        if m and not budget.may_view(deps, me, m):
            raise HTTPException(403, NOT_YOURS)
        return {"purchases": history(store, deps, m, None, days, limit), "days": days, "member": m}

    @r.get("/api/f/purchases/{rid}")
    async def purchase_get(rid: str, c: dict = Depends(who)):
        await expire_due(store, deps)
        row = _row(store, rid)
        if row is None or row["canary"]:
            raise HTTPException(404, "Guardian has no purchase request by that number")
        if c["kind"] == "agent":
            if row["actor_kind"] != "agent" or row["actor_id"] != str((c["agent"] or {}).get("id")):
                raise HTTPException(404, "Guardian has no purchase request by that number")
            show = True
        elif c["kind"] == "device":
            if not budget.may_view(deps, c["device"], row["member"]):
                raise HTTPException(403, NOT_YOURS)
            show = c["device"] == row["member"]
        else:
            show = True
        item = _item(store, deps, row, c["device"] if c["kind"] != "agent" else False)
        tok = _live_token(store, row) if show else None
        if tok:
            item["approval_token"] = tok
        if c["kind"] == "agent" and row["decision"] == "pending":
            item["next"] = "Still waiting for a person. Ask again in a little while (guardian_purchase_status)."
        return item

    @r.post("/api/f/purchases/{rid}/ask_family")
    async def purchase_ask_family(rid: str, device: str = Depends(deps["device_auth"])):
        return await ask_family(store, deps, rid, str(device))

    @r.post("/api/f/purchases/{rid}/decide")
    async def purchase_decide(rid: str, body: dict = Body(...), c: dict = Depends(who),
                              _cg=Depends(caregiver_guard(deps, "decide_purchase")),
                              x_guardian_presence: str | None = Header(default=None)):
        if c["kind"] == "agent":
            raise HTTPException(403, "An assistant can't approve purchases. A person has to.")
        # Part 8: an L2 ("waits for your OK") approval needs the fingerprint when the member turned "Confirm with
        # fingerprint" on (identity settings) and the phone has a key; otherwise it works exactly as before.
        pres = None
        d = str((body or {}).get("decision") or "").strip().lower()
        if c["kind"] == "device" and c["device"] and d in ("approve", "approved", "yes"):
            row = _row(store, rid)
            try:
                from . import identity as identity_mod
            except ImportError:
                identity_mod = None
            if (identity_mod is not None and row is not None and row["level"] == "confirm" and row["decision"] == "pending"
                    and identity_mod.purchase_fingerprint_on(store, c["device"])):
                pres = identity_mod.check_presence(deps, c["device"], "purchase_approve", x_guardian_presence)
        out = await decide(store, deps, rid, c["device"], (body or {}).get("decision"), (body or {}).get("note"))
        if pres is not None:
            identity_mod.record_presence(store, pres, f"purchase {rid}", "approved")
            out = {**out, "presence": pres["presence"]} if isinstance(out, dict) else out
        return out

    worker.routes = ["/api/f/purchases/request", "/api/f/purchases/verify", "/api/f/purchases/pending",
                     "/api/f/purchases/levels", "/api/f/purchases/policy", "/api/f/purchases", "/api/f/purchases/{id}",
                     "/api/f/purchases/{id}/decide", "/api/f/purchases/{id}/ask_family"]
    return worker
